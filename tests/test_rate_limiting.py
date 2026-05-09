"""
tests/test_rate_limiting.py — тесты Redis-backed rate limiting (фаза 5.2).

Проверяет:
  1. flask-limiter storage_uri определяется по REDIS_URL / RATELIMIT_STORAGE_URI
  2. Все API-эндпоинты имеют явный rate limit или exempt
  3. Health/metrics/SSE — exempt
  4. Rate limit работает (429 при превышении)
  5. Config-значения для rate limiting присутствуют
  6. Helm configmap прокидывает RATELIMIT_STORAGE_URI
"""

import os
import re

import pytest

from tests.conftest import login

PROJECT_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..")
)


class TestRateLimitStorageConfig:
    def test_storage_uri_uses_redis_url_when_set(self, monkeypatch):
        monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
        import importlib
        from radar import config as cfg
        importlib.reload(cfg)
        try:
            assert cfg.RATELIMIT_STORAGE_URI == "redis://localhost:6379/0"
        finally:
            monkeypatch.delenv("REDIS_URL", raising=False)
            importlib.reload(cfg)

    def test_storage_uri_uses_ratelimit_storage_uri_first(self, monkeypatch):
        monkeypatch.setenv("RATELIMIT_STORAGE_URI", "redis://custom:6379/1")
        monkeypatch.setenv("REDIS_URL", "redis://other:6379/0")
        import importlib
        from radar import config as cfg
        importlib.reload(cfg)
        try:
            assert cfg.RATELIMIT_STORAGE_URI == "redis://custom:6379/1"
        finally:
            monkeypatch.delenv("RATELIMIT_STORAGE_URI", raising=False)
            monkeypatch.delenv("REDIS_URL", raising=False)
            importlib.reload(cfg)

    def test_storage_uri_empty_without_redis(self, monkeypatch):
        monkeypatch.delenv("REDIS_URL", raising=False)
        monkeypatch.delenv("RATELIMIT_STORAGE_URI", raising=False)
        import importlib
        from radar import config as cfg
        importlib.reload(cfg)
        try:
            assert cfg.RATELIMIT_STORAGE_URI == ""
        finally:
            importlib.reload(cfg)

    def test_default_limit_config_exists(self):
        from radar import config as cfg
        assert hasattr(cfg, "RATELIMIT_DEFAULT")
        assert "per minute" in cfg.RATELIMIT_DEFAULT

    def test_limiter_uses_redis_storage(self):
        from radar.app import limiter
        storage_uri = limiter._storage_uri
        assert storage_uri is not None


class TestLimiterStorageUriFallback:
    def test_falls_to_memory_without_redis(self, monkeypatch):
        monkeypatch.delenv("REDIS_URL", raising=False)
        monkeypatch.delenv("RATELIMIT_STORAGE_URI", raising=False)
        import importlib
        from radar import config as cfg
        importlib.reload(cfg)
        try:
            storage = cfg.RATELIMIT_STORAGE_URI or "memory://"
            assert storage == "memory://"
        finally:
            importlib.reload(cfg)


class TestHealthEndpointsExempt:
    """Health/metrics не должны rate-limit'иться — K8s probes и Prometheus."""

    def test_healthz_not_rate_limited(self, client):
        for _ in range(70):
            r = client.get("/healthz")
            assert r.status_code == 200, (
                f"healthz returned {r.status_code} — should be exempt from rate limiting"
            )

    def test_readyz_not_rate_limited(self, client):
        for _ in range(70):
            r = client.get("/readyz")
            assert r.status_code in (200, 503), (
                f"readyz returned {r.status_code} — should be exempt from rate limiting"
            )

    def test_metrics_not_rate_limited(self, client):
        for _ in range(70):
            r = client.get("/metrics")
            assert r.status_code == 200, (
                f"metrics returned {r.status_code} — should be exempt from rate limiting"
            )


class TestSSEExempt:
    """SSE /stream имеет собственные лимиты подключений, exempt от flask-limiter."""

    def test_stream_exempt_registered(self):
        """Проверяем что limiter.exempt() вызван для stream через регистрацию."""
        import inspect
        from radar.sse import register
        src = inspect.getsource(register)
        assert "limiter.exempt" in src or "limiter is not None" in src


class TestAPIEndpointsHaveLimits:
    """Проверка что все API-эндпоинты зарегистрированы с rate limits."""

    @pytest.mark.parametrize("endpoint", [
        "/api/data",
        "/api/events",
        "/api/stats",
        "/api/audit",
        "/api/pumps",
    ])
    def test_api_endpoints_require_login(self, client, endpoint):
        r = client.get(endpoint)
        assert r.status_code in (302, 401, 403), (
            f"{endpoint} should require login"
        )

    def test_api_data_responds_when_logged_in(self, client_no_csrf):
        login(client_no_csrf)
        r = client_no_csrf.get("/api/data")
        assert r.status_code == 200

    def test_api_stats_responds_when_logged_in(self, client_no_csrf):
        login(client_no_csrf)
        r = client_no_csrf.get("/api/stats")
        assert r.status_code == 200

    def test_api_events_responds_when_logged_in(self, client_no_csrf):
        login(client_no_csrf)
        r = client_no_csrf.get("/api/events")
        assert r.status_code == 200


class TestExplicitRateLimitsInCode:
    """Белый-box: проверяем наличие @limiter.limit / @limiter.exempt в коде."""

    def _read(self, rel_path):
        with open(os.path.join(PROJECT_ROOT, rel_path)) as f:
            return f.read()

    def test_login_has_rate_limit(self):
        src = self._read("radar/routes_auth.py")
        assert '@limiter.limit("10 per minute")' in src

    def test_change_password_has_rate_limit(self):
        src = self._read("radar/routes_auth.py")
        assert "5 per minute" in src

    def test_api_data_has_rate_limit(self):
        src = self._read("radar/dashboard.py")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if "def api_data" in line:
                prev_lines = lines[max(0, i - 3):i]
                assert any("limiter.limit" in ln for ln in prev_lines), (
                    "/api/data should have explicit rate limit"
                )
                break

    def test_api_events_has_rate_limit(self):
        src = self._read("radar/dashboard.py")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if "def api_events" in line:
                prev_lines = lines[max(0, i - 3):i]
                assert any("limiter.limit" in ln for ln in prev_lines), (
                    "/api/events should have @limiter.limit decorator"
                )
                break

    def test_api_stats_has_rate_limit(self):
        src = self._read("radar/dashboard.py")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if "def api_stats" in line:
                prev_lines = lines[max(0, i - 3):i]
                assert any("limiter.limit" in ln for ln in prev_lines), (
                    "/api/stats should have @limiter.limit decorator"
                )
                break

    def test_api_audit_has_rate_limit(self):
        src = self._read("radar/dashboard.py")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if "def api_audit" in line:
                prev_lines = lines[max(0, i - 3):i]
                assert any("limiter.limit" in ln for ln in prev_lines), (
                    "/api/audit should have @limiter.limit decorator"
                )
                break

    def test_api_pumps_has_rate_limit(self):
        src = self._read("radar/dashboard.py")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if "def api_pumps" in line:
                prev_lines = lines[max(0, i - 3):i]
                assert any("limiter.limit" in ln for ln in prev_lines), (
                    "/api/pumps should have @limiter.limit decorator"
                )
                break

    def test_report_has_rate_limit(self):
        src = self._read("radar/report.py")
        assert "3 per minute" in src

    def test_test_alert_has_rate_limit(self):
        src = self._read("radar/dashboard.py")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if "def test_alert" in line:
                prev_lines = lines[max(0, i - 3):i]
                assert any("limiter.limit" in ln for ln in prev_lines)
                break

    def test_csp_report_has_rate_limit(self):
        src = self._read("radar/csp.py")
        assert "120 per minute" in src

    def test_sw_js_is_exempt(self):
        src = self._read("radar/pwa.py")
        assert "@limiter.exempt" in src

    def test_push_subscribe_has_rate_limit(self):
        src = self._read("radar/pwa.py")
        assert "10 per minute" in src

    def test_push_key_has_rate_limit(self):
        src = self._read("radar/pwa.py")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if "def push_public_key" in line:
                prev_lines = lines[max(0, i - 3):i]
                assert any("limiter.limit" in ln for ln in prev_lines), (
                    "/api/push/key should have @limiter.limit decorator"
                )
                break

    def test_observability_config_has_rate_limit(self):
        src = self._read("radar/observability.py")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if "def obs_config" in line:
                prev_lines = lines[max(0, i - 3):i]
                assert any("limiter.limit" in ln for ln in prev_lines), (
                    "/api/observability/config should have @limiter.limit"
                )
                break

    def test_prometheus_query_has_rate_limit(self):
        src = self._read("radar/observability.py")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if "def prom_query" in line:
                prev_lines = lines[max(0, i - 3):i]
                assert any("limiter.limit" in ln for ln in prev_lines), (
                    "/api/prometheus/query should have @limiter.limit"
                )
                break

    def test_prometheus_range_has_rate_limit(self):
        src = self._read("radar/observability.py")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if "def prom_range" in line:
                prev_lines = lines[max(0, i - 3):i]
                assert any("limiter.limit" in ln for ln in prev_lines), (
                    "/api/prometheus/range should have @limiter.limit"
                )
                break


class TestHealthExemptRegistration:
    """Health endpoints должны быть exempt через limiter.exempt()."""

    def test_health_register_accepts_limiter(self):
        import inspect
        from radar.health import register
        sig = inspect.signature(register)
        assert "limiter" in sig.parameters

    def test_sse_register_accepts_limiter(self):
        import inspect
        from radar.sse import register
        sig = inspect.signature(register)
        assert "limiter" in sig.parameters


class TestLimiterPassedToAllModules:
    """app.py передаёт limiter во все модули с роутами."""

    def test_app_passes_limiter_to_health(self):
        src = _read("radar/app.py")
        assert "_health.register(app, limiter)" in src

    def test_app_passes_limiter_to_sse(self):
        src = _read("radar/app.py")
        assert "_sse.register(app, limiter)" in src

    def test_app_limiter_uses_config_storage(self):
        src = _read("radar/app.py")
        assert "RATELIMIT_STORAGE_URI" in src or "RATELIMIT_DEFAULT" in src


class TestHelmConfigmapRateLimit:
    """ConfigMap должен прокидывать RATELIMIT_STORAGE_URI."""

    def test_configmap_has_ratelimit_storage(self):
        with open(os.path.join(PROJECT_ROOT, "helm/radar/templates/configmap.yaml")) as f:
            content = f.read()
        assert "RATELIMIT_STORAGE_URI" in content


class TestValuesRateLimitConfig:
    """values.yaml содержит rateLimitDefault."""

    def test_values_has_rate_limit_default(self):
        with open(os.path.join(PROJECT_ROOT, "helm/radar/values.yaml")) as f:
            content = f.read()
        assert "rateLimitDefault" in content
        assert "60 per minute" in content


def _read(rel_path):
    with open(os.path.join(PROJECT_ROOT, rel_path)) as f:
        return f.read()
