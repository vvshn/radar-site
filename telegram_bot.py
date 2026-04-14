"""
telegram_bot.py — двусторонний Telegram-бот.

Команды:
  /status  — текущее состояние
  /health  — индекс здоровья
  /events  — последние события
  /reset   — сброс детектора (только авторизованный chat)
  /help    — справка

Конфигурация (через переменные окружения):
  TELEGRAM_BOT_TOKEN — токен, выданный @BotFather
  TELEGRAM_CHAT_ID   — id чата, которому разрешены команды и алерты
"""

import logging
import os
import re
import threading
import time
from typing import Callable, Dict, Optional


_MD2_SPECIAL = r'_*[]()~`>#+-=|{}.!\\'
_MD2_RE = re.compile('([' + re.escape(_MD2_SPECIAL) + '])')


def md2_escape(text) -> str:
    """Экранирование для Telegram MarkdownV2."""
    return _MD2_RE.sub(r'\\\1', str(text))

logger = logging.getLogger(__name__)

try:
    import requests as _requests
    _REQUESTS_AVAILABLE = True
except ImportError:
    _REQUESTS_AVAILABLE = False


ENV_TOKEN   = "TELEGRAM_BOT_TOKEN"
ENV_CHAT_ID = "TELEGRAM_CHAT_ID"


class TelegramBot:
    COMMANDS: Dict[str, str] = {
        "/status": "Текущие показания датчиков",
        "/health": "Индекс здоровья и прогноз отказа",
        "/events": "Последние события",
        "/reset":  "Сбросить детектор аномалий",
        "/help":   "Список команд",
    }

    def __init__(self, token: str, allowed_chat_id: Optional[str] = None):
        if not token:
            raise ValueError("TelegramBot: пустой token")
        self._token          = token
        # Если chat_id не задан — бот только отвечает на /help
        self.allowed_chat_id = str(allowed_chat_id) if allowed_chat_id else None
        self._base_url       = f"https://api.telegram.org/bot{token}"
        self._offset:  int   = 0
        self._running: bool  = False
        self._stop_event     = threading.Event()
        self._thread:  Optional[threading.Thread] = None

        self._on_status:  Optional[Callable[[], str]] = None
        self._on_health:  Optional[Callable[[], str]] = None
        self._on_events:  Optional[Callable[[], str]] = None
        self._on_reset:   Optional[Callable[[], str]] = None

    @staticmethod
    def _mask_token(token: str) -> str:
        """Маскирует токен, оставляя только первые 4 и последние 4 символа."""
        if len(token) <= 10:
            return "***"
        return f"{token[:4]}...{token[-4:]}"

    def __repr__(self) -> str:
        return f"TelegramBot(token='{self._mask_token(self._token)}', chat_id={self.allowed_chat_id})"

    def __str__(self) -> str:
        return self.__repr__()

    @classmethod
    def from_env(cls) -> Optional["TelegramBot"]:
        """Создаёт бота из переменных окружения TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID."""
        token   = os.getenv(ENV_TOKEN, "").strip()
        chat_id = os.getenv(ENV_CHAT_ID, "").strip()
        if not token:
            logger.info("%s не задан — Telegram-бот отключён", ENV_TOKEN)
            return None
        if not chat_id:
            logger.warning("%s не задан — бот будет ограничен (только /help)", ENV_CHAT_ID)
        return cls(token=token, allowed_chat_id=chat_id or None)

    def register(
        self,
        status:  Optional[Callable[[], str]] = None,
        health:  Optional[Callable[[], str]] = None,
        events:  Optional[Callable[[], str]] = None,
        reset:   Optional[Callable[[], str]] = None,
    ) -> None:
        if status: self._on_status = status
        if health: self._on_health = health
        if events: self._on_events = events
        if reset:  self._on_reset  = reset

    def start(self) -> None:
        if not _REQUESTS_AVAILABLE:
            logger.warning("Telegram: requests не установлен")
            return
        if self._running:
            return
        self._running = True
        self._stop_event.clear()
        self._thread  = threading.Thread(target=self._poll_loop, daemon=True, name="TelegramBot")
        self._thread.start()
        logger.info("Telegram бот запущен")

    def stop(self, timeout: float = 5.0) -> None:
        self._running = False
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def send_alert(self, text: str, chat_id: Optional[str] = None) -> bool:
        target = chat_id or self.allowed_chat_id
        if not target:
            logger.debug("Telegram: некуда слать алерт (chat_id не задан)")
            return False
        return self._send(target, f"🚨 *АЛЕРТ*\n\n{text}", parse_mode="MarkdownV2")

    def _safe_error(self, exc: Exception) -> str:
        """Возвращает сообщение об ошибке с замаскированным токеном."""
        return str(exc).replace(self._token, self._mask_token(self._token))

    def _send(self, chat_id: str, text: str, parse_mode: str = "MarkdownV2") -> bool:
        if not _REQUESTS_AVAILABLE:
            return False
        try:
            r = _requests.post(
                f"{self._base_url}/sendMessage",
                json={"chat_id": chat_id, "text": text, "parse_mode": parse_mode},
                timeout=10,
            )
            return r.ok
        except _requests.RequestException as exc:
            logger.warning("Telegram send error: %s", self._safe_error(exc))
            return False

    def _poll_loop(self) -> None:
        while self._running:
            try:
                updates = self._get_updates()
                for update in updates:
                    self._handle_update(update)
            except _requests.RequestException as exc:
                logger.warning("Telegram poll error: %s", self._safe_error(exc))
                self._stop_event.wait(5)
            except Exception as exc:
                logger.error("Telegram unexpected error: %s", self._safe_error(exc))
                self._stop_event.wait(5)

    def _get_updates(self) -> list:
        try:
            r = _requests.get(
                f"{self._base_url}/getUpdates",
                params={"offset": self._offset, "timeout": 10, "limit": 10},
                timeout=15,
            )
            if not r.ok:
                return []
            data = r.json()
            updates = data.get("result", [])
            if updates:
                self._offset = updates[-1]["update_id"] + 1
            return updates
        except _requests.RequestException:
            return []

    def _handle_update(self, update: dict) -> None:
        msg = update.get("message") or update.get("edited_message")
        if not msg:
            return
        chat_id = str(msg["chat"]["id"])
        text    = msg.get("text", "").strip()

        if self.allowed_chat_id and chat_id != self.allowed_chat_id:
            self._send(chat_id, "⛔ Доступ запрещён.")
            return
        if not self.allowed_chat_id:
            cmd = text.split()[0].lower() if text else ""
            if cmd not in ("/help", "/start"):
                self._send(chat_id, f"⛔ {ENV_CHAT_ID} не настроен. Доступны только /help")
                return

        response = self._route(text)
        if response:
            self._send(chat_id, response)

    def _route(self, text: str) -> Optional[str]:
        cmd = text.split()[0].lower() if text else ""

        if cmd in ("/help", "/start"):
            lines = ["*Система мониторинга РАДАР*", ""]
            for command, desc in self.COMMANDS.items():
                lines.append(f"`{md2_escape(command)}` — {md2_escape(desc)}")
            return "\n".join(lines)
        if cmd == "/status":
            return self._on_status() if self._on_status else md2_escape("⚠️ Нет данных")
        if cmd == "/health":
            return self._on_health() if self._on_health else md2_escape("⚠️ Нет данных")
        if cmd == "/events":
            return self._on_events() if self._on_events else md2_escape("⚠️ Нет событий")
        if cmd == "/reset":
            return self._on_reset() if self._on_reset else md2_escape("⚠️ Функция недоступна")
        return md2_escape(f"❓ Неизвестная команда: {text}\nНапишите /help")


def create_bot_from_env() -> Optional["TelegramBot"]:
    """Обратная совместимость со старым API."""
    return TelegramBot.from_env()


def make_alert_callback(bot: "TelegramBot"):
    """Создаёт callback для MonitoringSystem, отправляющий алерты в Telegram."""
    from monitoring_system import MonitoringRecord

    def _cb(record: MonitoringRecord) -> None:
        r = record.report
        d = record.data
        vib  = d.get("vibration", 0)
        temp = d.get("temperature", 0)
        pres = d.get("pressure", 0)
        suct = d.get("suction_pressure", 0)
        curr = d.get("current", 0)
        pred = ""
        if r.prediction_hours is not None:
            pred = "\n⏳ До отказа: ~" + md2_escape(f"{r.prediction_hours:.1f}") + " ч"
        text = (
            f"*{md2_escape(r.alert_level.value)}*\n"
            f"Health: `{md2_escape(f'{r.health:.1f}')}`\n"
            f"Вибрация: `{md2_escape(f'{vib:.3f}')}` мм/с\n"
            f"Температура: `{md2_escape(f'{temp:.1f}')}` °C\n"
            f"Давл\\. нагнетания: `{md2_escape(f'{pres:.2f}')}` бар\n"
            f"Давл\\. всасывания: `{md2_escape(f'{suct:.2f}')}` бар\n"
            f"Ток: `{md2_escape(f'{curr:.2f}')}` А"
            f"{pred}"
        )
        bot.send_alert(text)

    return _cb
