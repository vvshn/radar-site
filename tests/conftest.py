"""
tests/conftest.py — общие фикстуры для интеграционных тестов.

Подменяет пути к users.json и БД на временные, чтобы тесты не трогали
рабочие файлы. init_app() НЕ вызывается, чтобы не запускать фоновые
потоки (DataLoop / DBCleanup) и Telegram-бот.
"""

import json
import os
import time

import pytest

from radar import config as cfg
from radar.password import hash_password


@pytest.fixture
def app_ctx(tmp_path, monkeypatch):
    """Готовит изолированный экземпляр Flask-приложения для тестов."""
    # Изолированные пути до импорта модулей, использующих cfg
    users_file = tmp_path / "users.json"
    db_file    = tmp_path / "monitoring.db"
    monkeypatch.setattr(cfg, "USERS_FILE", str(users_file))
    monkeypatch.setattr(cfg, "DB_FILE",    str(db_file))
    monkeypatch.setattr(cfg, "DATABASE_URL", "")  # форсим SQLite

    # Сбрасываем состояние пула БД, чтобы пересоздался под новым путём
    from radar import database
    monkeypatch.setattr(database, "_pool", None)
    monkeypatch.setattr(database, "BACKEND", "sqlite")
    database.init_schema()

    # Готовим пользователей
    users = {
        "admin":    {"password": hash_password("admin-pass-123"),    "role": "admin",    "name": "Admin"},
        "engineer": {"password": hash_password("engineer-pass-123"), "role": "engineer", "name": "Eng"},
        "operator": {"password": hash_password("operator-pass-123"), "role": "operator", "name": "Op"},
        "mustchange": {"password": hash_password("temp-pass-123"), "role": "operator",
                       "name": "X", "must_change_password": True},
    }
    users_file.write_text(json.dumps(users), encoding="utf-8")

    from radar.app import app, limiter
    from radar import state
    # Сбрасываем всю мутабельную часть radar.state (history, sse-очереди,
    # брутфорс-счётчик, alert counts, pwa cache, db-writer queue, stop_event).
    state.reset_for_tests()
    # Сбрасываем rate-limiter (memory://), чтобы счётчики /login
    # не переносились из предыдущих тестов и не давали 429.
    try:
        limiter.reset()
    except Exception:
        pass

    app.config["TESTING"] = True
    app.config["SESSION_COOKIE_SECURE"] = False  # test_client не шлёт HTTPS
    app.config["RATELIMIT_ENABLED"] = False      # отключаем flask-limiter в тестах

    yield app

    # Закрываем пул после теста (для SQLite фактически no-op)
    try:
        database.close_pool()
    except Exception:
        pass


@pytest.fixture
def client(app_ctx):
    return app_ctx.test_client()


@pytest.fixture
def client_no_csrf(app_ctx):
    """Клиент с отключённым CSRF — для тестов не-CSRF-логики."""
    app_ctx.config["WTF_CSRF_ENABLED"] = False
    yield app_ctx.test_client()
    app_ctx.config["WTF_CSRF_ENABLED"] = True


def login(client, username="admin", password="admin-pass-123"):
    """Хелпер: авторизует клиента. Возвращает Response."""
    return client.post("/login",
                       data={"username": username, "password": password},
                       follow_redirects=False)
