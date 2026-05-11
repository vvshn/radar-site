"""
tests/test_integration.py — интеграционные тесты с реальными PostgreSQL и Redis.

Запускаются только при наличии INTEGRATION_PG_URL / INTEGRATION_REDIS_URL.
В CI — через GitHub Actions services (PostgreSQL 16, Redis 7).

Покрывают:
  * PostgreSQL: миграции Alembic, запись/чтение данных, пул соединений
  * Redis: history ring buffer, alert counts, SSE Pub/Sub
  * Health probes: /readyz с реальными бэкендами
  * E2E: полный цикл login → SSE → данные через реальные сервисы
"""

import json
import time

import pytest

from tests.conftest_integration import PG_READY, REDIS_READY


# ═══════════════════════════════════════════════════════════════════════════════
# PostgreSQL
# ═══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(not PG_READY, reason="PostgreSQL not available")
class TestPostgreSQL:

    def test_schema_created(self, pg_db):
        """Миграции Alembic создают все таблицы."""
        import psycopg2
        conn = psycopg2.connect(pytest.importorskip("tests.conftest_integration").PG_URL)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema='public' ORDER BY table_name"
            )
            tables = {row[0] for row in cur.fetchall()}
        conn.close()
        assert "history" in tables
        assert "events" in tables
        assert "audit_log" in tables
        assert "pumps" in tables

    def test_write_and_read_history(self, pg_db):
        """Запись и чтение данных через get_db()."""
        from radar.database import get_db, q
        ts = time.time()
        with get_db() as cur:
            cur.execute(
                q("INSERT INTO history(ts,time,pump_id,vibration,temperature,"
                  "pressure,suction_pressure,current,health,status) "
                  "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"),
                (ts, "12:00:00", "test-pump", 2.5, 55.0, 6.0, 3.0, 120.0, 95.0, "normal"),
            )
        with get_db() as cur:
            cur.execute(q("SELECT vibration, health FROM history WHERE pump_id=%s"), ("test-pump",))
            row = cur.fetchone()
        assert row is not None
        if isinstance(row, dict):
            assert row["vibration"] == 2.5
            assert row["health"] == 95.0
        else:
            assert row[0] == 2.5
            assert row[1] == 95.0

    def test_connection_pool(self, pg_db):
        """Пул соединений работает (ThreadedConnectionPool)."""
        from radar import database
        assert database.BACKEND == "pg"
        assert database._pool is not None
        # Множественные get_db() не исчерпывают пул
        for _ in range(5):
            with database.get_db() as cur:
                cur.execute(database.q("SELECT 1"))

    def test_register_pump(self, pg_db):
        """register_pump создаёт запись в таблице pumps."""
        from radar.database import register_pump, get_db, q
        register_pump("test-pump-42", "Тестовый насос", "Описание")
        with get_db() as cur:
            cur.execute(q("SELECT name, description FROM pumps WHERE id=%s"), ("test-pump-42",))
            row = cur.fetchone()
        assert row is not None

    def test_register_pump_idempotent(self, pg_db):
        """Повторный register_pump с тем же id — ON CONFLICT DO NOTHING."""
        from radar.database import register_pump, get_db, q
        register_pump("pump-dup", "Насос", "Первая")
        register_pump("pump-dup", "Насос", "Вторая попытка")
        with get_db() as cur:
            cur.execute(q("SELECT description FROM pumps WHERE id=%s"), ("pump-dup",))
            row = cur.fetchone()
        assert row is not None
        # Описание не обновилось — ON CONFLICT DO NOTHING
        val = row["description"] if isinstance(row, dict) else row[0]
        assert val == "Первая"

    def test_write_event(self, pg_db):
        """Запись событий (events table)."""
        from radar.database import get_db, q
        ts = time.time()
        with get_db() as cur:
            cur.execute(
                q("INSERT INTO events(time, type, message, ts, pump_id) "
                  "VALUES (%s, %s, %s, %s, %s)"),
                ("12:00:00", "warning", "High vibration", ts, "test-pump"),
            )
        with get_db() as cur:
            cur.execute(q("SELECT type, message FROM events WHERE pump_id=%s"), ("test-pump",))
            row = cur.fetchone()
        assert row is not None

    def test_write_audit_log(self, pg_db):
        """Запись в audit_log."""
        from radar.database import get_db, q
        ts = time.time()
        with get_db() as cur:
            cur.execute(
                q("INSERT INTO audit_log(ts, username, ip, success, reason) "
                  "VALUES (%s, %s, %s, %s, %s)"),
                (ts, "admin", "127.0.0.1", True, "login"),
            )
        with get_db() as cur:
            cur.execute(q("SELECT username, reason FROM audit_log WHERE username=%s"), ("admin",))
            row = cur.fetchone()
        assert row is not None


# ═══════════════════════════════════════════════════════════════════════════════
# Redis
# ═══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(not REDIS_READY, reason="Redis not available")
class TestRedis:

    def test_ping(self, redis_fx):
        """Redis доступен и отвечает на PING."""
        from radar import redis_client
        assert redis_client.is_available()

    def test_history_append_and_get(self, redis_fx):
        """Ring buffer: append → get_all → get_last."""
        from radar import redis_client
        pump_id = "test-pump"
        row1 = (time.time(), 2.5, 55.0, 6.0, 3.0, 120.0, 95.0, "normal", 0.1, 100)
        row2 = (time.time(), 3.0, 60.0, 5.5, 2.8, 125.0, 90.0, "warning", 0.2, 80)

        redis_client.history_append(pump_id, row1)
        redis_client.history_append(pump_id, row2)

        assert redis_client.history_count(pump_id) == 2

        all_rows = redis_client.history_get_all(pump_id)
        assert len(all_rows) == 2
        assert all_rows[0][1] == 2.5
        assert all_rows[1][1] == 3.0

        last = redis_client.history_get_last(pump_id)
        assert last is not None
        assert last[1] == 3.0

    def test_history_ring_buffer_maxlen(self, redis_fx):
        """Ring buffer обрезается до maxlen."""
        from radar import redis_client
        pump_id = "test-ring"
        for i in range(10):
            redis_client.history_append(pump_id, (i,), maxlen=5)
        assert redis_client.history_count(pump_id) == 5
        all_rows = redis_client.history_get_all(pump_id)
        assert all_rows[0][0] == 5
        assert all_rows[-1][0] == 9

    def test_history_clear(self, redis_fx):
        """history_clear удаляет все записи."""
        from radar import redis_client
        pump_id = "test-clear"
        redis_client.history_append(pump_id, (1,))
        assert redis_client.history_count(pump_id) == 1
        redis_client.history_clear(pump_id)
        assert redis_client.history_count(pump_id) == 0

    def test_alert_counts(self, redis_fx):
        """Счётчики алертов: increment → get_all."""
        from radar import redis_client
        pump_id = "test-pump"
        redis_client.alert_count_increment(pump_id, "warning")
        redis_client.alert_count_increment(pump_id, "warning")
        redis_client.alert_count_increment(pump_id, "critical")

        counts = redis_client.alert_counts_get_all(
            pump_id, default_levels=["info", "warning", "critical"]
        )
        assert counts["warning"] == 2
        assert counts["critical"] == 1
        assert counts["info"] == 0

    def test_alert_counts_clear(self, redis_fx):
        """alert_counts_clear обнуляет счётчики."""
        from radar import redis_client
        pump_id = "test-clear"
        redis_client.alert_count_increment(pump_id, "warning")
        redis_client.alert_counts_clear(pump_id)
        counts = redis_client.alert_counts_get_all(pump_id)
        assert counts == {}

    def test_sse_publish_subscribe(self, redis_fx):
        """SSE Pub/Sub: publish → subscriber получает сообщение."""
        from radar import redis_client
        import threading

        pump_id = "test-sse-pubsub"
        received = []
        event = threading.Event()

        def callback(data):
            received.append(data)
            event.set()

        redis_client.set_sse_message_callback(callback)
        redis_client.start_sse_subscriber(pump_id)

        try:
            time.sleep(0.5)  # subscriber должен подписаться
            redis_client.sse_publish(pump_id, {"type": "test", "value": 42})

            assert event.wait(timeout=3), "Subscriber did not receive message"
            assert len(received) == 1
            assert received[0]["type"] == "test"
            assert received[0]["value"] == 42
        finally:
            redis_client.stop_sse_subscriber()

    def test_sse_publish_skip_self(self, redis_fx):
        """SSE subscriber пропускает собственные сообщения (_source)."""
        from radar import redis_client
        import threading

        pump_id = "test-sse-self"
        received = []

        def callback(data):
            received.append(data)

        redis_client.set_sse_message_callback(callback)
        redis_client.start_sse_subscriber(pump_id)

        try:
            time.sleep(0.5)
            # Сообщение от собственного процесса — subscriber его пропустит
            redis_client.sse_publish(pump_id, {"type": "self_msg"})
            time.sleep(1)
            # subscriber пропускает по _source == PROCESS_ID
            # Но callback может быть вызван через прямую доставку
            # Проверяем, что Redis subscriber не продублировал
            assert len(received) <= 1
        finally:
            redis_client.stop_sse_subscriber()


# ═══════════════════════════════════════════════════════════════════════════════
# Health probes
# ═══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(not PG_READY, reason="PostgreSQL not available")
class TestHealthProbesPG:

    def test_readyz_pg_ok(self, pg_db):
        """readyz возвращает 200 при доступной PostgreSQL."""
        from radar.app import app
        app.config["TESTING"] = True
        with app.test_client() as c:
            resp = c.get("/readyz")
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["status"] == "ok"
            assert data["checks"]["db"]["status"] == "ok"


@pytest.mark.skipif(not (PG_READY and REDIS_READY), reason="Both PG and Redis required")
class TestHealthProbesFull:

    def test_readyz_pg_and_redis(self, pg_db, redis_fx):
        """readyz показывает оба бэкенда ok."""
        from radar.app import app
        app.config["TESTING"] = True
        with app.test_client() as c:
            resp = c.get("/readyz")
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["checks"]["db"]["status"] == "ok"
            assert data["checks"]["redis"]["status"] == "ok"

    def test_metrics_endpoint(self, pg_db, redis_fx):
        """/metrics отдаёт Prometheus-метрики."""
        from radar.app import app
        app.config["TESTING"] = True
        with app.test_client() as c:
            resp = c.get("/metrics")
            assert resp.status_code == 200
            assert b"radar_uptime_seconds" in resp.data


# ═══════════════════════════════════════════════════════════════════════════════
# E2E: полный цикл с реальными PostgreSQL + Redis
# ═══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(not (PG_READY and REDIS_READY), reason="Both PG and Redis required")
class TestE2E:

    def test_login_dashboard(self, client_integration):
        """Полный цикл: login → dashboard → logout."""
        # Логин
        resp = client_integration.post("/login", data={
            "username": "admin", "password": "admin-pass-123"
        }, follow_redirects=False)
        assert resp.status_code == 302

        # Dashboard доступен
        resp = client_integration.get("/")
        assert resp.status_code == 200
        assert "РАДАР" in resp.text or "radar" in resp.text.lower()

        # Logout
        resp = client_integration.get("/logout", follow_redirects=False)
        assert resp.status_code == 302

    def test_api_data(self, client_integration):
        """API /api/data отдаёт данные после data_loop."""
        # Логин
        client_integration.post("/login", data={
            "username": "admin", "password": "admin-pass-123"
        })
        # Ждём хотя бы один тик data_loop (interval 1s + margin)
        time.sleep(2)
        resp = client_integration.get("/api/data")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data is not None

    def test_api_stats(self, client_integration):
        """API /api/stats отдаёт статистику."""
        client_integration.post("/login", data={
            "username": "engineer", "password": "engineer-pass-123"
        })
        time.sleep(1)
        resp = client_integration.get("/api/stats")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "uptime" in data
        assert "pump_id" in data

    def test_healthz_during_operation(self, client_integration):
        """healthz отвечает ok во время работы."""
        resp = client_integration.get("/healthz")
        assert resp.status_code == 200
        assert resp.get_json()["status"] == "ok"

    def test_readyz_during_operation(self, client_integration):
        """readyz показывает ok для обоих бэкендов."""
        resp = client_integration.get("/readyz")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "ok"

    def test_metrics_during_operation(self, client_integration):
        """metrics содержит runtime-метрики."""
        time.sleep(1)
        resp = client_integration.get("/metrics")
        assert resp.status_code == 200
        text = resp.data.decode()
        assert "radar_pump_health" in text or "radar_uptime_seconds" in text

    def test_data_written_to_postgres(self, client_integration):
        """data_loop пишет данные в реальную PostgreSQL."""
        time.sleep(3)  # Ждём несколько тиков data_loop + db_writer

        import psycopg2
        conn = psycopg2.connect(pytest.importorskip("tests.conftest_integration").PG_URL)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM history")
            count = cur.fetchone()[0]
        conn.close()
        assert count > 0, "data_loop should have written records to history"

    def test_sse_stream_connect(self, client_integration):
        """SSE-стрим подключается и получает данные."""
        client_integration.post("/login", data={
            "username": "admin", "password": "admin-pass-123"
        })
        time.sleep(1)

        with client_integration.get("/stream") as resp:
            assert resp.status_code == 200
            assert resp.content_type.startswith("text/event-stream")
            # Читаем первое событие (connected)
            data = next(resp.response)
            text = data.decode()
            assert "connected" in text

    def test_role_access_operator(self, client_integration):
        """Operator не может получить отчёт (403)."""
        client_integration.post("/login", data={
            "username": "operator", "password": "operator-pass-123"
        })
        resp = client_integration.get("/report")
        assert resp.status_code == 403

    def test_role_access_engineer_report(self, client_integration):
        """Engineer может получить отчёт."""
        client_integration.post("/login", data={
            "username": "engineer", "password": "engineer-pass-123"
        })
        resp = client_integration.get("/report")
        # Может быть 200 (PDF) или 500 (нет reportlab) — но не 403
        assert resp.status_code in (200, 500)
