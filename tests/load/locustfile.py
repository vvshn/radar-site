"""
Нагрузочное тестирование РАДАР — Locust.

Проверяет, сколько concurrent SSE-подключений выдержит один под:
  * SSEUser     — открывает /stream и держит соединение, считая события.
  * DashboardUser — имитирует обычного пользователя (логин → дашборд → SSE).

Запуск (локально, приложение должно быть запущено):

    # Только SSE-нагрузка, 50 одновременных пользователей
    locust -f tests/load/locustfile.py --host http://localhost:5000 \
        --users 50 --spawn-rate 10 --headless

    # С Web UI (http://localhost:8089)
    locust -f tests/load/locustfile.py --host http://localhost:5000

    # Полный сценарий (дашборд + SSE)
    locust -f tests/load/locustfile.py --host http://localhost:5000 \
        SSEUser --users 100 --spawn-rate 5 --headless

Примечания:
  * MAX_SSE_PER_IP по умолчанию = 3 — для тестов нужно увеличить:
        MAX_SSE_PER_IP=100 MAX_SSE_TOTAL=500 python -m radar.app
  * При запуске через docker-compose порт 5000 пробрасывается на хост.
  * CSRF отключается через WTF_CSRF_ENABLED=False в test-режиме,
    Locust работает с реальным приложением, поэтому CSRF-токен
    извлекается из формы логина.
"""

import json
import re
import time

from locust import HttpUser, between, events, task


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _extract_csrf(html: str) -> str:
    """Извлекает CSRF-токен из HTML-формы логина."""
    m = re.search(
        r'<input[^>]+name=["\']csrf_token["\'][^>]+value=["\']([^"\']+)',
        html,
    )
    return m.group(1) if m else ""


# ---------------------------------------------------------------------------
# SSE User — держит постоянное SSE-соединение
# ---------------------------------------------------------------------------

class SSEUser(HttpUser):
    """Открывает SSE-соединение и держит его максимально долго.

    Каждая «задача» — один lifecycle: login → connect SSE → hold → reconnect.
    Locust считает каждый полный цикл за 1 request для метрик.
    """
    wait_time = between(1, 3)
    host = "http://localhost:5000"

    # Лимит событий перед разрывом (чтобы Locust мог обновить метрики).
    # None = держать бесконечно (до timeout сервера).
    max_events_per_connection = None

    def on_start(self):
        self.username = "admin"
        self.password = "admin-pass-123"
        self._login()

    def _login(self):
        with self.client.get("/login", name="GET /login", catch_response=True) as resp:
            if resp.status_code != 200:
                resp.failure(f"login page returned {resp.status_code}")
                return
            csrf = _extract_csrf(resp.text)
            if not csrf:
                resp.failure("CSRF token not found")
                return

        with self.client.post(
            "/login",
            data={
                "username": self.username,
                "password": self.password,
                "csrf_token": csrf,
            },
            name="POST /login",
            catch_response=True,
            allow_redirects=False,
        ) as resp:
            if resp.status_code not in (200, 302):
                resp.failure(f"login failed: {resp.status_code}")

    @task
    def stream_sse(self):
        """Открывает SSE-соединение и читает события."""
        received = 0
        start = time.monotonic()

        with self.client.get(
            "/stream",
            name="SSE /stream",
            stream=True,
            timeout=120,
            catch_response=True,
            headers={"Accept": "text/event-stream"},
        ) as resp:
            if resp.status_code == 429:
                resp.failure("SSE limit reached (429)")
                return
            if resp.status_code != 200:
                resp.failure(f"unexpected status {resp.status_code}")
                return

            for line in resp.iter_lines(decode_unicode=True):
                if line is None:
                    break
                if line.startswith("data:"):
                    received += 1

                if self.max_events_per_connection and received >= self.max_events_per_connection:
                    break

        elapsed = time.monotonic() - start
        events.request.fire(
            request_type="SSE",
            name="sse_events_received",
            response_time=elapsed * 1000,
            response_length=received,
            exception=None,
        )


# ---------------------------------------------------------------------------
# Dashboard User — имитирует реальную сессию
# ---------------------------------------------------------------------------

class DashboardUser(HttpUser):
    """Полный сценарий: логин → дашборд → SSE → API → логаут."""

    wait_time = between(2, 5)
    host = "http://localhost:5000"

    def on_start(self):
        self.username = "engineer"
        self.password = "engineer-pass-123"
        self._login()

    def _login(self):
        with self.client.get("/login", name="GET /login", catch_response=True) as resp:
            if resp.status_code != 200:
                resp.failure(f"login page returned {resp.status_code}")
                return
            csrf = _extract_csrf(resp.text)
            if not csrf:
                resp.failure("CSRF token not found")
                return

        with self.client.post(
            "/login",
            data={
                "username": self.username,
                "password": self.password,
                "csrf_token": csrf,
            },
            name="POST /login",
            catch_response=True,
            allow_redirects=False,
        ) as resp:
            if resp.status_code not in (200, 302):
                resp.failure(f"login failed: {resp.status_code}")

    @task(3)
    def view_dashboard(self):
        self.client.get("/", name="GET / (dashboard)")

    @task(5)
    def sse_stream(self):
        """Краткое SSE-соединение (до 30 событий), затем разрыв."""
        received = 0
        with self.client.get(
            "/stream",
            name="SSE /stream (short)",
            stream=True,
            timeout=60,
            catch_response=True,
        ) as resp:
            if resp.status_code == 429:
                resp.failure("SSE limit (429)")
                return
            if resp.status_code != 200:
                resp.failure(f"unexpected status {resp.status_code}")
                return
            for line in resp.iter_lines(decode_unicode=True):
                if line and line.startswith("data:"):
                    received += 1
                    if received >= 30:
                        break

    @task(2)
    def api_data(self):
        self.client.get("/api/data", name="GET /api/data")

    @task(1)
    def api_stats(self):
        self.client.get("/api/stats", name="GET /api/stats")

    @task(1)
    def api_events(self):
        self.client.get("/api/events", name="GET /api/events")
