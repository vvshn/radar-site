"""
tests/test_security.py — целевые security-инварианты.

Дополняет test_web.py: собирает все проверки, от которых зависит
security-модель, в одно место, чтобы регрессии сразу видно в CI:
  * CSRF защищает state-changing POST'ы
  * Брутфорс-блокировка возвращает 429 после MAX_LOGIN_ATTEMPTS
  * Timing-attack mitigation: неизвестный юзер прогоняется через bcrypt
  * ACL-матрица: admin/engineer/operator строго разграничены
  * Security-заголовки (CSP, X-Frame, Referrer-Policy) присутствуют
  * Session cookie: HttpOnly + SameSite + Secure по умолчанию
  * /api/push/subscribe отвергает endpoint вне whitelist
"""

import pytest

import config as cfg
from tests.conftest import login


# ── CSRF ────────────────────────────────────────────────────────────────
class TestCSRF:
    """CSRF включён по умолчанию; все state-changing POST'ы без токена → 400."""

    @pytest.mark.parametrize("path", [
        "/login",
        "/logout",
        "/change_password",
        "/test_alert",
        "/api/push/subscribe",
    ])
    def test_post_without_csrf_rejected(self, client, path):
        r = client.post(path, data={"x": "y"})
        # 400 (CSRF) либо 302 (unauth redirect перед CSRF для login_required
        # роутов) — но НЕ 200/201/204/500: действие не должно выполниться.
        assert r.status_code in (400, 302), f"{path} → {r.status_code}"

    def test_csp_report_is_csrf_exempt(self, client):
        # /api/csp-report должен принимать POST без токена — иначе браузер
        # никогда не сможет отправить отчёт.
        r = client.post(
            "/api/csp-report",
            json={"csp-report": {"violated-directive": "script-src",
                                 "blocked-uri": "https://x/"}},
            content_type="application/csp-report",
        )
        assert r.status_code == 204


# ── Брутфорс / блокировка ───────────────────────────────────────────────
class TestLockout:
    def test_lockout_after_max_attempts(self, client_no_csrf, monkeypatch):
        monkeypatch.setattr(cfg, "MAX_LOGIN_ATTEMPTS", 3)
        for _ in range(3):
            login(client_no_csrf, password="wrong")
        # Правильный пароль НЕ должен открывать дверь — IP заблокирован.
        r = login(client_no_csrf)
        assert r.status_code == 429

    def test_success_resets_counter(self, client_no_csrf, monkeypatch):
        monkeypatch.setattr(cfg, "MAX_LOGIN_ATTEMPTS", 5)
        for _ in range(2):
            login(client_no_csrf, password="wrong")
        r = login(client_no_csrf)
        assert r.status_code == 302
        from web_dashboard import _login_attempts
        assert all(len(v) == 0 for v in _login_attempts.values())


# ── Timing-attack mitigation ────────────────────────────────────────────
class TestTimingMitigation:
    """
    Несуществующий пользователь должен проходить через тот же bcrypt-путь,
    что и реальный — иначе по времени ответа отличишь валидные логины.
    Проверяем через счётчик вызовов verify_password.
    """

    def test_unknown_user_still_hashes(self, client_no_csrf, monkeypatch):
        calls = []
        import radar.routes_auth as ra
        import web_dashboard as wd
        real_verify = ra.verify_password

        def counting_verify(pw, hsh):
            calls.append(hsh)
            return real_verify(pw, hsh)

        # monkeypatch патчит verify_password в модуле, где он используется
        # _verify_user (radar.routes_auth) — раньше патчили web_dashboard,
        # но _verify_user мигрировал в radar/routes_auth.py.
        monkeypatch.setattr(ra, "verify_password", counting_verify)
        r = login(client_no_csrf, username="ghost-user", password="whatever1")
        assert r.status_code == 200
        # bcrypt должен быть вызван хотя бы один раз — с dummy-хэшем
        assert calls, "verify_password не вызван для несуществующего юзера"
        assert any(h == wd._DUMMY_HASH for h in calls), \
            "dummy-хэш не использован — возможен timing-leak"

    def test_dummy_hash_is_bcrypt(self):
        # sanity: _DUMMY_HASH — валидный bcrypt-хэш, иначе timing-mitigation
        # дегенерирует в no-op.
        from web_dashboard import _DUMMY_HASH
        assert _DUMMY_HASH.startswith("$2"), "ожидается bcrypt-хэш ($2b$/$2a$)"


# ── ACL-матрица ──────────────────────────────────────────────────────────
class TestACL:
    """
    Явная матрица доступа: строки — роли, колонки — приватные эндпоинты.
    Роль либо 'allow' (ответ != 403), либо 'deny' (ровно 403).
    """

    MATRIX = [
        # (role, path, method, expected_denied)
        ("operator", "/report",     "GET",  True),
        ("operator", "/test_alert", "POST", True),
        ("operator", "/api/audit",  "GET",  True),
        ("engineer", "/report",     "GET",  False),
        ("engineer", "/test_alert", "POST", True),   # только admin
        ("engineer", "/api/audit",  "GET",  False),
        ("admin",    "/report",     "GET",  False),
        ("admin",    "/test_alert", "POST", False),
        ("admin",    "/api/audit",  "GET",  False),
    ]

    @pytest.mark.parametrize("role,path,method,denied", MATRIX)
    def test_role_acl(self, client_no_csrf, role, path, method, denied):
        passwords = {
            "admin":    "admin-pass-123",
            "engineer": "engineer-pass-123",
            "operator": "operator-pass-123",
        }
        login(client_no_csrf, username=role, password=passwords[role])
        resp = (client_no_csrf.post(path) if method == "POST"
                else client_no_csrf.get(path))
        if denied:
            assert resp.status_code == 403, \
                f"{role} {method} {path} → {resp.status_code}, ожидалось 403"
        else:
            assert resp.status_code != 403, \
                f"{role} {method} {path} → 403, но роль должна иметь доступ"


# ── Security headers ────────────────────────────────────────────────────
class TestSecurityHeaders:
    def test_core_headers_present(self, client):
        r = client.get("/login")
        assert r.headers.get("X-Content-Type-Options") == "nosniff"
        assert r.headers.get("X-Frame-Options") == "DENY"
        assert r.headers.get("Referrer-Policy")
        csp = r.headers.get("Content-Security-Policy", "")
        assert "frame-ancestors 'none'" in csp
        assert "default-src" in csp


# ── Session cookie ──────────────────────────────────────────────────────
class TestSessionCookie:
    def test_cookie_flags(self, app_ctx):
        # В тестах SESSION_COOKIE_SECURE снят (см. conftest), но HttpOnly и
        # SameSite — инварианты безопасности, которые не должны ослабляться.
        assert app_ctx.config["SESSION_COOKIE_HTTPONLY"] is True
        assert app_ctx.config["SESSION_COOKIE_SAMESITE"] in ("Lax", "Strict")

    def test_cookie_secure_default(self):
        # conftest выставляет SESSION_COOKIE_SECURE=False (test_client ходит
        # по HTTP). Защищаем именно дефолт из модульного app.config.update(...)
        # через инспекцию исходника, без reload — reload сбрасывает глобалки
        # и ломает остальные тесты в прогоне.
        import inspect
        import web_dashboard
        src = inspect.getsource(web_dashboard)
        assert "SESSION_COOKIE_SECURE=True" in src.replace(" ", ""), \
            "Дефолт SESSION_COOKIE_SECURE=True не должен ослабляться"


# ── Push-subscribe: whitelist endpoint ──────────────────────────────────
class TestPushSubscribeValidation:
    """SEC-05: endpoint должен проходить валидацию хоста/схемы."""

    def _sub(self, endpoint):
        return {
            "endpoint": endpoint,
            "keys": {"p256dh": "a" * 88, "auth": "b" * 24},
        }

    def test_rejects_attacker_host(self, client_no_csrf):
        login(client_no_csrf)
        r = client_no_csrf.post("/api/push/subscribe",
                                json=self._sub("https://attacker.example/x"))
        assert r.status_code == 400

    def test_rejects_http_scheme(self, client_no_csrf):
        login(client_no_csrf)
        r = client_no_csrf.post(
            "/api/push/subscribe",
            json=self._sub("http://fcm.googleapis.com/fcm/send/x"))
        assert r.status_code == 400

    def test_rejects_suffix_trick(self, client_no_csrf):
        # fcm.googleapis.com.evil.com — endswith-match без якоря точки бы прошёл
        login(client_no_csrf)
        r = client_no_csrf.post(
            "/api/push/subscribe",
            json=self._sub("https://fcm.googleapis.com.evil.com/x"))
        assert r.status_code == 400

    def test_accepts_valid_fcm(self, client_no_csrf):
        login(client_no_csrf)
        r = client_no_csrf.post(
            "/api/push/subscribe",
            json=self._sub("https://fcm.googleapis.com/fcm/send/abc"))
        assert r.status_code == 200
