"""
radar/routes_auth.py — auth-роуты: /login, /logout, /change_password.

Вынесены из web_dashboard.py для чистоты архитектуры. Роуты регистрируются
через register(app, limiter) — тот же паттерн, что и в radar/dashboard.py,
radar/sse.py и т.д.

_verify_user и verify_password живут в этом модуле: тест
test_security.py::TestTimingMitigation monkeypatch'ит verify_password
именно здесь (раньше — через web_dashboard).
"""

import logging
import time
from typing import Optional

from radar import config as cfg
from radar.password import hash_password, verify_password
from flask import redirect, render_template, request, session, url_for

from radar.auth import (
    _clear_attempts,
    _get_client_ip,
    _is_locked_out,
    _load_users,
    _record_failed_attempt,
    _safe_next_url,
    _save_users,
    login_required,
)
from radar.state import _DUMMY_HASH
from radar.workers import log_audit

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Внутренняя логика
# ─────────────────────────────────────────────────────────────────────────────
def _verify_user(username: str, password: str) -> Optional[dict]:
    # Весь код обёрнут в try/except, чтобы любая внутренняя ошибка
    # (users.json повреждён, отсутствует ключ "password" в записи, сбой ФС)
    # не давала аномально быстрого ответа: атакующий по timing'у иначе
    # отличает «сервис деградировал» от обычного 401 и enumerate'ит логины
    # в окне инцидента. В fallback-ветке выполняем верификацию против
    # _DUMMY_HASH, чтобы время ответа совпадало с обычным /login.
    try:
        users = _load_users()
        user = users.get(username)
        if user:
            ok = verify_password(password, user["password"])
        else:
            verify_password(password, _DUMMY_HASH)
            return None
        if not ok:
            return None
        return {
            "role": user["role"],
            "name": user.get("name", username),
            "must_change_password": user.get("must_change_password", False),
        }
    except Exception:
        logger.exception("[_verify_user] внутренняя ошибка, timing-parity fallback")
        try:
            verify_password(password, _DUMMY_HASH)
        except Exception:
            logger.exception("[_verify_user] bcrypt fallback провалился")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Регистрация роутов
# ─────────────────────────────────────────────────────────────────────────────
def register(app, limiter):

    @app.route("/login", methods=["GET", "POST"])
    @limiter.limit("10 per minute")
    def login():
        reason = request.args.get("reason", "")
        error = ("Сессия истекла — войдите снова"
                 if reason in ("timeout", "expired")
                 else None)

        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            ip = _get_client_ip()

            if len(username) > cfg.MAX_USERNAME_LEN or len(password) > cfg.MAX_PASSWORD_LEN:
                return render_template("login.html", error="Слишком длинный логин или пароль"), 400

            locked, remaining = _is_locked_out(ip)
            if locked:
                log_audit(username, ip, False, "IP заблокирован")
                return render_template("login.html",
                                       error=f"Подождите {remaining} сек."), 429

            user = _verify_user(username, password)
            if user:
                _clear_attempts(ip)
                session.clear()
                session.update(logged_in=True, username=username, role=user["role"],
                               name=user["name"],
                               must_change_password=user.get("must_change_password", False),
                               last_active=time.time())
                session.permanent = True
                log_audit(username, ip, True, f"роль: {user['role']}")
                if user.get("must_change_password"):
                    return redirect(url_for("change_password"))
                return redirect(_safe_next_url(request.args.get("next", "/")))
            else:
                _record_failed_attempt(ip)
                log_audit(username, ip, False, "неверный пароль")
                locked_now, _ = _is_locked_out(ip)
                error = (f"IP заблокирован на {cfg.LOCKOUT_SECONDS // 60} мин."
                         if locked_now else "Неверный логин или пароль")

        return render_template("login.html", error=error)

    @app.route("/change_password", methods=["GET", "POST"])
    @limiter.limit("5 per minute")
    @login_required
    def change_password():
        error = success = None
        if request.method == "POST":
            old_pass = request.form.get("old_password", "")
            new_pass = request.form.get("new_password", "")
            confirm = request.form.get("confirm_password", "")
            username = session.get("username", "")
            user = _verify_user(username, old_pass)
            if not user:
                error = "Неверный текущий пароль"
                log_audit(username, _get_client_ip(), False, "неверный текущий пароль")
            elif len(new_pass) < cfg.MIN_PASSWORD_LEN:
                error = f"Минимум {cfg.MIN_PASSWORD_LEN} символов"
            elif new_pass != confirm:
                error = "Пароли не совпадают"
            elif new_pass == old_pass:
                error = "Новый пароль должен отличаться"
            else:
                users = _load_users()
                if username in users:
                    users[username]["password"] = hash_password(new_pass)
                    users[username]["must_change_password"] = False
                    _save_users(users)
                    session["must_change_password"] = False
                    log_audit(username, _get_client_ip(), True, "смена пароля")
                    return redirect("/")
                error = "Пользователь не найден"
        return render_template("login.html", error=error, success=success,
                               change_password=True,
                               must_change=session.get("must_change_password", False))

    # @login_required гарантирует, что неаутентифицированный запрос не попадёт
    # в session.clear() и audit-лог — CSRFProtect проверяет токен формы,
    # но без login_required любой POST с валидным CSRF (утёкшим или из SOP-бреши)
    # мог разлогинить пользователя без его ведома.
    @app.route("/logout", methods=["POST"])
    @login_required
    def logout():
        log_audit(session.get("username", "—"), _get_client_ip(), True, "выход")
        session.clear()
        return redirect(url_for("login"))
