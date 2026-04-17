"""
tests/test_web.py — интеграционные тесты веб-эндпоинтов (Flask test_client).

Покрывают:
  * login / logout / неверные credentials
  * Brute-force protection (блокировка IP после MAX_LOGIN_ATTEMPTS)
  * CSRF-защиту POST-запросов
  * Ролевые права доступа (admin / engineer / operator)
  * Session timeout
  * must_change_password flow и смену пароля
  * API-эндпоинты (авторизованные и нет)
  * Генерацию PDF-отчёта (/report)
  * SSE-стрим (/stream) и лимиты подключений
"""

import time

import pytest

import config as cfg
from tests.conftest import login


# ─── Auth ────────────────────────────────────────────────────────────────
class TestAuth:
    def test_login_page_accessible(self, client):
        r = client.get("/login")
        assert r.status_code == 200
        assert b"form" in r.data.lower()

    def test_login_success_redirects(self, client_no_csrf):
        r = login(client_no_csrf)
        assert r.status_code == 302
        assert r.headers["Location"] in ("/", "http://localhost/")

    def test_login_wrong_password(self, client_no_csrf):
        r = login(client_no_csrf, password="wrong")
        assert r.status_code == 200
        assert "Неверный".encode("utf-8") in r.data or b"error" in r.data.lower()

    def test_login_unknown_user(self, client_no_csrf):
        r = login(client_no_csrf, username="ghost", password="whatever1")
        assert r.status_code == 200

    def test_login_rejects_oversized_input(self, client_no_csrf):
        r = client_no_csrf.post("/login", data={
            "username": "a" * (cfg.MAX_USERNAME_LEN + 1),
            "password": "b" * 10,
        })
        assert r.status_code == 400

    def test_logout_clears_session(self, client_no_csrf):
        login(client_no_csrf)
        r = client_no_csrf.post("/logout", follow_redirects=False)
        assert r.status_code == 302
        # После logout доступ к / перенаправляет на /login
        r2 = client_no_csrf.get("/", follow_redirects=False)
        assert r2.status_code == 302
        assert "/login" in r2.headers["Location"]


# ─── Brute-force ────────────────────────────────────────────────────────
class TestBruteForce:
    def test_ip_locked_after_max_attempts(self, client_no_csrf, monkeypatch):
        monkeypatch.setattr(cfg, "MAX_LOGIN_ATTEMPTS", 3)
        for _ in range(3):
            login(client_no_csrf, password="wrong")
        # Следующая попытка (даже с верным паролем) должна быть 429
        r = login(client_no_csrf)
        assert r.status_code == 429

    def test_successful_login_clears_attempts(self, client_no_csrf, monkeypatch):
        monkeypatch.setattr(cfg, "MAX_LOGIN_ATTEMPTS", 5)
        for _ in range(2):
            login(client_no_csrf, password="wrong")
        r = login(client_no_csrf)
        assert r.status_code == 302
        # После успешного логина счётчик должен быть сброшен
        from web_dashboard import _login_attempts
        assert all(len(v) == 0 for v in _login_attempts.values())


# ─── CSRF ────────────────────────────────────────────────────────────────
class TestCSRF:
    def test_post_login_without_csrf_rejected(self, client):
        # CSRF включён по умолчанию
        r = client.post("/login", data={"username": "admin", "password": "admin-pass-123"})
        assert r.status_code == 400

    def test_post_logout_without_csrf_rejected(self, client):
        r = client.post("/logout")
        assert r.status_code == 400


# ─── Access control ─────────────────────────────────────────────────────
class TestAccessControl:
    def test_index_requires_login(self, client):
        r = client.get("/", follow_redirects=False)
        assert r.status_code == 302
        assert "/login" in r.headers["Location"]

    def test_api_data_requires_login(self, client):
        r = client.get("/api/data", follow_redirects=False)
        assert r.status_code == 302

    def test_api_stats_requires_login(self, client):
        r = client.get("/api/stats", follow_redirects=False)
        assert r.status_code == 302

    def test_operator_cannot_access_report(self, client_no_csrf):
        login(client_no_csrf, username="operator", password="operator-pass-123")
        r = client_no_csrf.get("/report")
        assert r.status_code == 403

    def test_engineer_can_access_report(self, client_no_csrf):
        login(client_no_csrf, username="engineer", password="engineer-pass-123")
        r = client_no_csrf.get("/report")
        # /report требует прав engineer — ответ 200 или 503 (если нет данных),
        # главное не 403.
        assert r.status_code != 403

    def test_operator_cannot_trigger_test_alert(self, client_no_csrf):
        login(client_no_csrf, username="operator", password="operator-pass-123")
        r = client_no_csrf.post("/test_alert")
        assert r.status_code == 403


# ─── Session lifecycle ──────────────────────────────────────────────────
class TestSession:
    def test_session_timeout_redirects(self, client_no_csrf, monkeypatch):
        login(client_no_csrf)
        # Эмулируем истекшую сессию: last_active глубоко в прошлом
        monkeypatch.setattr(cfg, "SESSION_TIMEOUT", 1)
        with client_no_csrf.session_transaction() as sess:
            sess["last_active"] = time.time() - 3600
        r = client_no_csrf.get("/", follow_redirects=False)
        assert r.status_code == 302
        assert "/login" in r.headers["Location"]

    def test_must_change_password_redirects(self, client_no_csrf):
        login(client_no_csrf, username="mustchange", password="temp-pass-123")
        r = client_no_csrf.get("/", follow_redirects=False)
        assert r.status_code == 302
        assert "/change_password" in r.headers["Location"]

    def test_change_password_updates_hash(self, client_no_csrf):
        login(client_no_csrf, username="mustchange", password="temp-pass-123")
        r = client_no_csrf.post("/change_password", data={
            "old_password":     "temp-pass-123",
            "new_password":     "new-strong-pass-1",
            "confirm_password": "new-strong-pass-1",
        }, follow_redirects=False)
        # успешная смена → 302 на /
        assert r.status_code == 302
        # Проверяем, что новый пароль работает на логине,
        # а старый — уже нет
        client_no_csrf.post("/logout")
        r_old = login(client_no_csrf, username="mustchange", password="temp-pass-123")
        assert r_old.status_code == 200  # логин со старым паролем провалился
        r_new = login(client_no_csrf, username="mustchange", password="new-strong-pass-1")
        assert r_new.status_code == 302

    def test_change_password_rejects_wrong_old(self, client_no_csrf):
        login(client_no_csrf, username="mustchange", password="temp-pass-123")
        r = client_no_csrf.post("/change_password", data={
            "old_password":     "WRONG-OLD-pass",
            "new_password":     "new-strong-pass-1",
            "confirm_password": "new-strong-pass-1",
        }, follow_redirects=False)
        # при неверном старом пароле возвращается форма со 200
        assert r.status_code == 200

    def test_change_password_rejects_short(self, client_no_csrf):
        login(client_no_csrf, username="mustchange", password="temp-pass-123")
        short = "a" * (cfg.MIN_PASSWORD_LEN - 1)
        r = client_no_csrf.post("/change_password", data={
            "old_password":     "temp-pass-123",
            "new_password":     short,
            "confirm_password": short,
        }, follow_redirects=False)
        assert r.status_code == 200  # форма с ошибкой, без редиректа

    def test_change_password_rejects_mismatch(self, client_no_csrf):
        login(client_no_csrf, username="mustchange", password="temp-pass-123")
        r = client_no_csrf.post("/change_password", data={
            "old_password":     "temp-pass-123",
            "new_password":     "new-strong-pass-1",
            "confirm_password": "another-strong-pass-2",
        }, follow_redirects=False)
        assert r.status_code == 200


# ─── Security headers ───────────────────────────────────────────────────
class TestSecurityHeaders:
    def test_headers_present(self, client):
        r = client.get("/login")
        assert r.headers.get("X-Content-Type-Options") == "nosniff"
        assert r.headers.get("X-Frame-Options") == "DENY"
        assert "Content-Security-Policy" in r.headers
        assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]

    def test_xss_protection_disabled(self, client):
        """
        X-XSS-Protection должен быть "0" (явно отключённый auditor).
        Значение "1; mode=block" устарело и в некоторых браузерах
        создавало уязвимости — от XSS защищает CSP.
        """
        r = client.get("/login")
        assert r.headers.get("X-XSS-Protection") == "0"

    def test_csp_has_report_uri(self, client):
        r = client.get("/login")
        csp = r.headers.get("Content-Security-Policy", "")
        assert "report-uri /api/csp-report" in csp
        assert "report-to csp-endpoint" in csp

    def test_report_to_header_valid_json(self, client):
        import json as _json
        r = client.get("/login")
        report_to = r.headers.get("Report-To")
        assert report_to
        parsed = _json.loads(report_to)
        assert parsed["group"] == "csp-endpoint"
        assert parsed["endpoints"][0]["url"] == "/api/csp-report"


# ─── CSP violation reports ──────────────────────────────────────────────
class TestCSPReport:
    """Проверяет эндпоинт приёма CSP-violation."""

    _LEGACY_REPORT = {
        "csp-report": {
            "document-uri":       "https://example.com/page",
            "violated-directive": "script-src",
            "blocked-uri":        "https://evil.com/x.js",
            "source-file":        "https://example.com/page",
            "line-number":        42,
        }
    }

    def test_accepts_legacy_report(self, client, caplog):
        import logging
        caplog.set_level(logging.WARNING, logger="web_dashboard")
        r = client.post(
            "/api/csp-report",
            json=self._LEGACY_REPORT,
            content_type="application/csp-report",
        )
        assert r.status_code == 204
        assert r.data == b""
        assert any("[csp-violation]" in rec.message for rec in caplog.records)

    def test_accepts_reporting_api_list(self, client, caplog):
        import logging
        caplog.set_level(logging.WARNING, logger="web_dashboard")
        payload = [{
            "type": "csp-violation",
            "age":  10,
            "url":  "https://example.com/page",
            "body": {
                "documentURL":       "https://example.com/page",
                "effectiveDirective": "img-src",
                "blockedURL":         "https://bad.example/img.png",
                "sourceFile":         "https://example.com/page",
                "lineNumber":         7,
            },
        }]
        r = client.post(
            "/api/csp-report",
            json=payload,
            content_type="application/reports+json",
        )
        assert r.status_code == 204
        assert any("img-src" in rec.message for rec in caplog.records)

    def test_no_login_required(self, client):
        # Запрос без авторизации не должен редиректиться на /login
        r = client.post("/api/csp-report", json=self._LEGACY_REPORT)
        assert r.status_code == 204

    def test_csrf_exempt(self, client):
        # Обычный POST без CSRF-токена даёт 400; CSP report — 204
        r = client.post("/api/csp-report", json=self._LEGACY_REPORT)
        assert r.status_code == 204

    def test_rejects_invalid_json(self, client):
        r = client.post("/api/csp-report",
                        data="not-json",
                        content_type="application/csp-report")
        assert r.status_code == 400

    def test_rejects_empty_body(self, client):
        r = client.post("/api/csp-report",
                        data=b"",
                        content_type="application/csp-report")
        assert r.status_code == 400

    def test_rejects_oversized(self, client):
        # Тело > 8KB должно отвергаться до парсинга (413)
        big = "x" * 9000
        r = client.post(
            "/api/csp-report",
            data=f'{{"csp-report":{{"blocked-uri":"{big}"}}}}',
            content_type="application/csp-report",
        )
        assert r.status_code == 413

    def test_get_not_allowed(self, client):
        r = client.get("/api/csp-report")
        assert r.status_code == 405

    def test_long_fields_truncated(self, client, caplog):
        import logging
        caplog.set_level(logging.WARNING, logger="web_dashboard")
        long = "A" * 5000
        payload = {"csp-report": {
            "document-uri":       long,
            "violated-directive": "script-src",
            "blocked-uri":        long,
        }}
        # payload ~10KB — слишком большой, используем формат покороче
        payload = {"csp-report": {
            "document-uri":       "A" * 500,
            "violated-directive": "script-src",
            "blocked-uri":        "B" * 500,
        }}
        r = client.post("/api/csp-report", json=payload)
        assert r.status_code == 204
        # длина любого значения в логе не превышает 200 символов
        for rec in caplog.records:
            if "[csp-violation]" in rec.message:
                # ни одного "A"*300+ не должно быть — значения усечены
                assert "A" * 250 not in rec.getMessage()
                assert "B" * 250 not in rec.getMessage()


# ─── PDF report ─────────────────────────────────────────────────────────
class TestPDFReport:
    """Проверяет /report: доступ по ролям и формат PDF."""

    def test_report_requires_login(self, client):
        r = client.get("/report", follow_redirects=False)
        assert r.status_code == 302
        assert "/login" in r.headers["Location"]

    def test_operator_forbidden(self, client_no_csrf):
        login(client_no_csrf, username="operator", password="operator-pass-123")
        r = client_no_csrf.get("/report")
        assert r.status_code == 403

    def test_engineer_returns_pdf(self, client_no_csrf):
        """При установленном reportlab engineer получает корректный PDF."""
        from web_dashboard import _REPORTLAB
        if not _REPORTLAB:
            pytest.skip("reportlab не установлен")
        login(client_no_csrf, username="engineer", password="engineer-pass-123")
        r = client_no_csrf.get("/report")
        assert r.status_code == 200
        assert r.mimetype == "application/pdf"
        # сигнатура PDF
        assert r.data[:4] == b"%PDF"
        # attachment с корректным именем файла
        disp = r.headers.get("Content-Disposition", "")
        assert "attachment" in disp
        assert "radar_report_" in disp
        assert disp.endswith(".pdf") or ".pdf" in disp

    def test_admin_pdf_with_history(self, client_no_csrf):
        """При непустой истории PDF всё ещё валиден (ветка с таблицей+графиком)."""
        from web_dashboard import _REPORTLAB, _history, _lock
        if not _REPORTLAB:
            pytest.skip("reportlab не установлен")
        with _lock:
            _history.clear()
            for i in range(5):
                # (time, vibration, temp, pressure, suction, current, health, status)
                _history.append((
                    f"2025-01-01 10:00:0{i}",
                    2.0 + i * 0.1, 55.0, 16.5, 2.0, 67.0, 90.0 - i, "Норма",
                ))
        try:
            login(client_no_csrf, username="admin", password="admin-pass-123")
            r = client_no_csrf.get("/report")
            assert r.status_code == 200
            assert r.mimetype == "application/pdf"
            assert r.data[:4] == b"%PDF"
            # EOF-маркер PDF встречается в последних байтах (обычно строкой
            # "%%EOF" с возможными переводами строк после)
            assert b"%%EOF" in r.data[-32:]
        finally:
            with _lock:
                _history.clear()


# ─── SSE stream ─────────────────────────────────────────────────────────
class TestSSE:
    """Интеграционные тесты /stream (Server-Sent Events)."""

    def test_stream_requires_login(self, client):
        r = client.get("/stream", follow_redirects=False)
        assert r.status_code == 302
        assert "/login" in r.headers["Location"]

    def test_stream_returns_event_stream(self, client_no_csrf):
        """После логина /stream отдаёт text/event-stream с первым 'connected'."""
        from web_dashboard import _stop_event
        login(client_no_csrf)
        # Заставляем генератор выйти сразу после первого chunk'а,
        # чтобы test_client не завис на q.get(timeout=15).
        _stop_event.set()
        try:
            r = client_no_csrf.get("/stream")
            assert r.status_code == 200
            assert r.mimetype == "text/event-stream"
            assert r.headers.get("Cache-Control") == "no-cache"
            assert r.headers.get("X-Accel-Buffering") == "no"
            body = r.get_data(as_text=True)
            assert "connected" in body
            assert body.startswith("data: ")
        finally:
            _stop_event.clear()

    def test_stream_rejects_on_per_ip_limit(self, client_no_csrf, monkeypatch):
        """При превышении MAX_SSE_PER_IP возвращается 429."""
        from web_dashboard import _sse_lock, _sse_queues, _sse_ip_map
        import queue as _q

        monkeypatch.setattr(cfg, "MAX_SSE_PER_IP", 1)
        # Заранее «занимаем» один слот для клиентского IP (127.0.0.1).
        fake_q: _q.Queue = _q.Queue(maxsize=50)
        with _sse_lock:
            _sse_queues.append(fake_q)
            _sse_ip_map["127.0.0.1"].append(fake_q)
        try:
            login(client_no_csrf)
            r = client_no_csrf.get("/stream")
            assert r.status_code == 429
            assert r.is_json
            assert "IP" in r.get_json().get("error", "")
        finally:
            with _sse_lock:
                try:
                    _sse_queues.remove(fake_q)
                except ValueError:
                    pass
                _sse_ip_map.pop("127.0.0.1", None)

    def test_stream_rejects_on_global_limit(self, client_no_csrf, monkeypatch):
        """При достижении MAX_SSE_TOTAL возвращается 429."""
        from web_dashboard import _sse_lock, _sse_queues, _sse_ip_map
        import queue as _q

        monkeypatch.setattr(cfg, "MAX_SSE_TOTAL", 1)
        fake_q: _q.Queue = _q.Queue(maxsize=50)
        with _sse_lock:
            _sse_queues.append(fake_q)
        try:
            login(client_no_csrf)
            r = client_no_csrf.get("/stream")
            assert r.status_code == 429
        finally:
            with _sse_lock:
                try:
                    _sse_queues.remove(fake_q)
                except ValueError:
                    pass
                _sse_ip_map.pop("127.0.0.1", None)

    def test_stream_breaks_immediately_on_expired_session(self, client_no_csrf, monkeypatch):
        """
        Регрессия: раньше таймаут сессии проверялся раз в 60 сообщений
        (web_dashboard.py:902) и клиент мог получить до 60 событий
        после истечения. Теперь проверка на КАЖДОЙ итерации — SSE
        должен завершиться первым же циклом с явным событием session_expired.
        """
        import web_dashboard as wd

        login(client_no_csrf)
        # 1) Выполняем запрос — декоратор пройдёт на реальном time.time(),
        #    сгенерируется Response с ленивым генератором.
        resp = client_no_csrf.get("/stream")
        assert resp.status_code == 200
        # 2) Теперь подменяем time.time, чтобы ПЕРВАЯ же проверка
        #    `time.time() - session_time > SESSION_TIMEOUT` внутри
        #    генератора была True.
        real_tt = wd.time.time
        monkeypatch.setattr(wd.time, "time", lambda: real_tt() + 10**9)
        try:
            body = resp.get_data(as_text=True)
        finally:
            monkeypatch.setattr(wd.time, "time", real_tt)
        # Ожидаем: один 'connected', затем сразу 'session_expired' — и всё.
        assert "connected" in body
        assert "session_expired" in body
        # никаких heartbeat'ов не должно быть: break сработал на iter 1
        assert ": heartbeat" not in body

    def test_stream_source_has_per_iteration_timeout_check(self):
        """
        Белый-box: регрессия против возврата к проверке `cnt % 60`.
        Таймаут сессии должен проверяться на каждой итерации, без счётчика.
        """
        import inspect
        from web_dashboard import stream
        src = inspect.getsource(stream)
        assert "cnt % 60" not in src, \
            "Проверка session timeout не должна быть лимитирована счётчиком"
        assert "SESSION_TIMEOUT" in src
        assert "session_time" in src


# ─── API endpoints (logged in) ──────────────────────────────────────────
class TestAPIEndpoints:
    """Положительные ответы API для авторизованных пользователей."""

    def test_api_data_no_history(self, client_no_csrf):
        from web_dashboard import _history, _lock
        with _lock:
            _history.clear()
        login(client_no_csrf)
        r = client_no_csrf.get("/api/data")
        assert r.status_code == 200
        assert r.is_json
        assert r.get_json().get("status") == "no_data"

    def test_api_stats_shape(self, client_no_csrf):
        login(client_no_csrf)
        r = client_no_csrf.get("/api/stats")
        assert r.status_code == 200
        data = r.get_json()
        assert "uptime_seconds" in data
        assert "total_records" in data
        assert "alert_counts" in data
        assert isinstance(data["uptime_seconds"], int)

    def test_api_audit_requires_audit_role(self, client_no_csrf):
        # operator не имеет права audit_log
        login(client_no_csrf, username="operator", password="operator-pass-123")
        r = client_no_csrf.get("/api/audit")
        assert r.status_code == 403

    def test_api_audit_admin_ok(self, client_no_csrf):
        login(client_no_csrf, username="admin", password="admin-pass-123")
        r = client_no_csrf.get("/api/audit")
        assert r.status_code == 200
        assert r.is_json
        assert isinstance(r.get_json(), list)

    def test_api_events_logged_in(self, client_no_csrf):
        login(client_no_csrf)
        r = client_no_csrf.get("/api/events")
        assert r.status_code == 200
        assert r.is_json
        assert isinstance(r.get_json(), list)
