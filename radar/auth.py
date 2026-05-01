"""
radar/auth.py — аутентификация, ACL, brute-force защита.

Содержит чистую логику (без роутов): работу с users.json, счётчики
неудачных попыток логина, восстановление блокировок из audit_log, а также
Flask-декораторы login_required / requires_permission.

Роуты /login, /logout, /change_password и функция _verify_user пока
остаются в web_dashboard.py — _verify_user тесно связан с глобальной
привязкой `verify_password` в web_dashboard (тест timing-mitigation
monkeypatch'ит её по имени). Выделение роутов в отдельный Blueprint —
отдельный будущий PR, чтобы сохранить test coverage без правок тестов.

Все данные (_login_attempts, _login_lock, _users_lock, ROLE_PERMISSIONS,
_DUMMY_HASH) лежат в radar.state — модуль auth только оперирует ими.
"""

import json
import logging
import os
import time
from datetime import datetime, timezone
from functools import wraps
from typing import Tuple
from urllib.parse import urlparse

from flask import jsonify, redirect, render_template, request, session, url_for

from radar import config as cfg
from radar.database import get_db, q
from radar.state import (
    ROLE_PERMISSIONS,
    _login_attempts,
    _login_lock,
    _users_lock,
)

logger = logging.getLogger(__name__)


# ── Brute-force protection ──────────────────────────────────────────────────
def _is_locked_out(ip: str) -> Tuple[bool, int]:
    """True + remaining_seconds если IP заблокирован за частые неудачи."""
    with _login_lock:
        attempts = _login_attempts[ip]
        now = time.time()
        attempts[:] = [t for t in attempts if now - t < cfg.LOCKOUT_SECONDS]
        if len(attempts) >= cfg.MAX_LOGIN_ATTEMPTS:
            return True, max(int(cfg.LOCKOUT_SECONDS - (now - attempts[0])), 0)
        return False, 0


# MAX_TRACKED_IPS — верхний предел уникальных IP в _login_attempts.
# При массированной brute-force атаке (>10k уникальных IP за час) словарь
# растёт неограниченно до следующего вызова _purge_login_attempts()
# (каждые DB_CLEANUP_INTERVAL сек). Порог 10 000 ≈ 80 КБ — пренебрежимо
# по памяти, но предотвращает рост до сотен МБ при DDoS.
MAX_TRACKED_IPS = 10_000


def _record_failed_attempt(ip: str) -> None:
    with _login_lock:
        # Досрочная очистка при превышении порога — чтобы не ждать
        # плановый purge из workers.py.
        if len(_login_attempts) > MAX_TRACKED_IPS:
            _purge_login_attempts()
        _login_attempts[ip].append(time.time())


def _clear_attempts(ip: str) -> None:
    with _login_lock:
        _login_attempts.pop(ip, None)


def _purge_login_attempts() -> None:
    """Очистка устаревших записей (защита от memory-leak при постоянной ротации IP)."""
    cutoff = time.time() - cfg.LOCKOUT_SECONDS
    with _login_lock:
        for ip in list(_login_attempts.keys()):
            _login_attempts[ip] = [t for t in _login_attempts[ip] if t > cutoff]


def _restore_login_attempts() -> None:
    """Восстанавливает блокировки IP из audit_log после рестарта.

    Парсит строковый ts ('%d.%m.%Y %H:%M:%S' UTC) и загружает неудачные
    попытки за последний LOCKOUT_SECONDS — чтобы атакующий не сбрасывал
    счётчик рестартом сервиса.
    """
    try:
        with get_db() as cur:
            cur.execute(q(
                "SELECT ts, ip FROM audit_log WHERE success = 0 "
                "ORDER BY id DESC LIMIT 500"
            ))
            rows = cur.fetchall()
    except Exception:
        logger.warning("[brute-force] Не удалось восстановить блокировки", exc_info=True)
        return

    now = time.time()
    cutoff = now - cfg.LOCKOUT_SECONDS
    restored = 0

    with _login_lock:
        for row in rows:
            ts_str = row["ts"]
            ip = row["ip"]
            try:
                dt = datetime.strptime(ts_str, "%d.%m.%Y %H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
                ts_epoch = dt.timestamp()
            except (ValueError, TypeError):
                continue
            if ts_epoch < cutoff:
                continue
            _login_attempts[ip].append(ts_epoch)
            restored += 1

    if restored > 0:
        logger.info("[brute-force] Восстановлено %d записей из audit_log", restored)


# ── Users ────────────────────────────────────────────────────────────────────
def _load_users() -> dict:
    """Читает users.json. НЕ создаёт дефолтных пользователей при отсутствии
    файла — это ответственность init_users.py. Молчаливое восстановление
    дефолтных паролей было бы security incident.
    """
    with _users_lock:
        try:
            with open(cfg.USERS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            logger.error(
                "users.json не найден по пути %s. "
                "Запустите `python init_users.py` для инициализации.",
                cfg.USERS_FILE,
            )
            return {}
        except (json.JSONDecodeError, OSError):
            logger.exception("Ошибка чтения users.json")
            return {}


def _save_users(users: dict) -> None:
    """Атомарная запись: tmp-файл → fsync → rename. Защищает от потери
    данных при сбое в середине записи и от чтения частично записанного
    файла другим потоком.
    """
    with _users_lock:
        tmp_path = cfg.USERS_FILE + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(users, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, cfg.USERS_FILE)
        except OSError:
            logger.exception("Не удалось сохранить users.json")
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise


def _has_permission(perm: str) -> bool:
    return perm in ROLE_PERMISSIONS.get(session.get("role", ""), set())


def _safe_next_url(u: str) -> str:
    """Отбрасывает absolute-URL'ы и внешние схемы, чтобы ?next=... не
    превратился в open-redirect. Пропускает только path'и, начинающиеся с /.
    """
    if not u:
        return "/"
    p = urlparse(u)
    if p.netloc or p.scheme or not u.startswith("/"):
        return "/"
    return u


def _get_client_ip() -> str:
    # ProxyFix подменяет remote_addr на реальный client IP при TRUST_PROXY=True.
    return request.remote_addr or "unknown"


# ── Decorators ───────────────────────────────────────────────────────────────
def _is_xhr_request() -> bool:
    """Fetch/XHR-вызовы не должны следовать 302 на /login — браузер
    это сделает прозрачно и фронт получит HTML со статусом 200, из-за
    чего .json() падает с «Unexpected token <». Определяем API-запрос
    по заголовку X-Requested-With (его проставляет apiFetch)."""
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def login_required(f):
    """Проверяет logged_in + SESSION_TIMEOUT + must_change_password.

    Перенаправляет на /login с ?next=<текущий_path> (потом пройдёт через
    _safe_next_url чтобы не стать open-redirect). Для XHR возвращает 401
    JSON, чтобы клиент мог показать понятное сообщение.
    """
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("logged_in"):
            if _is_xhr_request():
                return jsonify(error="unauthorized"), 401
            return redirect(url_for("login", next=request.path))
        if time.time() - session.get("last_active", 0) > cfg.SESSION_TIMEOUT:
            session.clear()
            if _is_xhr_request():
                return jsonify(error="session_expired"), 401
            return redirect(url_for("login", reason="timeout"))
        if session.get("must_change_password") and request.endpoint != "change_password":
            return redirect(url_for("change_password"))
        session["last_active"] = time.time()
        session.permanent = True
        return f(*args, **kwargs)
    return decorated


def requires_permission(permission: str):
    """login_required + ACL-проверка по ROLE_PERMISSIONS.

    Возвращает 403 с шаблоном 403.html, если у роли нет permission'а.
    """
    def decorator(f):
        @wraps(f)
        @login_required
        def decorated(*args, **kwargs):
            if not _has_permission(permission):
                return render_template("403.html"), 403
            return f(*args, **kwargs)
        return decorated
    return decorator
