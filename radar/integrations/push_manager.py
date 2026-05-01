"""
push_manager.py — Web Push уведомления (VAPID).
Использует database.py для хранения подписок.
"""

import base64
import json
import logging
import os
import threading
import time
from typing import Optional, List
from urllib.parse import urlparse

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization

try:
    from pywebpush import webpush, WebPushException
    _WEBPUSH_OK = True
except ImportError:
    _WEBPUSH_OK = False

from radar import config as cfg
from radar.database import get_db, q, upsert_sub

logger = logging.getLogger(__name__)

VAPID_FILE = os.path.join(cfg.PROJECT_DIR, ".vapid_keys.json")


def _resolve_vapid_subject() -> str:
    """Возвращает валидный VAPID subject.

    Push-сервисы (FCM, Mozilla autopush, Apple) требуют, чтобы sub был либо
    mailto:<email>, либо https://<url>. Невалидное значение (как прежний
    mailto:radar@localhost — не маршрутизируемый домен) приводит к 400 и
    тихо сломанным уведомлениям в production.

    При пустом env используем placeholder и пишем WARNING, чтобы оператор
    увидел в логах, что контакт нужно настроить. При невалидном префиксе
    падаем — лучше не стартовать, чем работать с гарантированно отклоняемыми
    запросами.
    """
    raw = os.getenv("VAPID_SUBJECT", "").strip()
    if not raw:
        logger.warning(
            "VAPID_SUBJECT не задан, используется placeholder "
            "'mailto:admin@example.com'. Для production укажите реальный "
            "mailto: или https://-контакт в .env."
        )
        return "mailto:admin@example.com"
    if not (raw.startswith("mailto:") or raw.startswith("https://")):
        raise RuntimeError(
            f"VAPID_SUBJECT={raw!r}: ожидается 'mailto:...' или 'https://...'."
        )
    return raw


VAPID_CLAIMS = {"sub": _resolve_vapid_subject()}

_keys_cache: Optional[dict] = None
_lock = threading.Lock()


# ── VAPID-ключи ─────────────────────────────────────────────────────────────
def _generate_vapid_keys() -> dict:
    private_key = ec.generate_private_key(ec.SECP256R1())
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_bytes = private_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    public_b64 = base64.urlsafe_b64encode(public_bytes).rstrip(b"=").decode()
    return {"private_pem": private_pem, "public_key": public_b64}


def get_vapid_keys() -> dict:
    global _keys_cache
    if _keys_cache is not None:
        return _keys_cache
    with _lock:
        if _keys_cache is not None:
            return _keys_cache
        if os.path.exists(VAPID_FILE):
            with open(VAPID_FILE, "r") as f:
                _keys_cache = json.load(f)
        else:
            _keys_cache = _generate_vapid_keys()
            with open(VAPID_FILE, "w") as f:
                json.dump(_keys_cache, f, indent=2)
            try:
                os.chmod(VAPID_FILE, 0o600)
            except OSError:
                pass
            logger.info("[push] VAPID-ключи сгенерированы")
    return _keys_cache


def get_public_key() -> str:
    return get_vapid_keys()["public_key"]


# ── Подписки ─────────────────────────────────────────────────────────────────
# Домены известных push-сервисов. Валидация endpoint защищает от того, чтобы
# клиент зарегистрировал произвольный URL и превратил сервер в SSRF-шлюз при
# будущих расширениях логики отправки.
_ALLOWED_PUSH_HOSTS = (
    "push.services.mozilla.com",
    "updates.push.services.mozilla.com",
    "fcm.googleapis.com",
    "android.googleapis.com",
    "push.apple.com",
    "web.push.apple.com",
    "notify.windows.com",
)

# p256dh — uncompressed P-256 public key (65 байт → ~88 base64url),
# auth — 16 байт → ~24 base64url. Верхняя граница с запасом; нижняя — чтобы
# отсекать очевидно невалидные значения до похода в БД.
_MAX_KEY_LEN = 256
_MIN_P256DH_LEN = 80
_MIN_AUTH_LEN = 16


def _is_valid_push_endpoint(endpoint: str) -> bool:
    if not isinstance(endpoint, str) or len(endpoint) > 2048:
        return False
    try:
        p = urlparse(endpoint)
    except ValueError:
        return False
    if p.scheme != "https" or not p.hostname:
        return False
    host = p.hostname.lower()
    return any(host == a or host.endswith("." + a) for a in _ALLOWED_PUSH_HOSTS)


def save_subscription(subscription: dict, username: str = "") -> bool:
    if not isinstance(subscription, dict):
        return False
    keys = subscription.get("keys")
    if not isinstance(keys, dict):
        return False
    endpoint = subscription.get("endpoint", "")
    p256dh = keys.get("p256dh", "")
    auth = keys.get("auth", "")
    if not endpoint or not isinstance(p256dh, str) or not isinstance(auth, str):
        return False
    if not _is_valid_push_endpoint(endpoint):
        logger.warning("[push] Отклонён endpoint вне белого списка")
        return False
    if not (_MIN_P256DH_LEN <= len(p256dh) <= _MAX_KEY_LEN):
        return False
    if not (_MIN_AUTH_LEN <= len(auth) <= _MAX_KEY_LEN):
        return False
    try:
        with get_db() as cur:
            cur.execute(
                upsert_sub(),
                (endpoint, p256dh, auth, username, time.time()),
            )
        logger.info("[push] Подписка сохранена: %s", username or "anonymous")
        return True
    except Exception:
        logger.exception("[push] Ошибка сохранения подписки")
        return False


def remove_subscription(endpoint: str) -> None:
    try:
        with get_db() as cur:
            cur.execute(q("DELETE FROM push_subscriptions WHERE endpoint=%s"), (endpoint,))
    except Exception:
        logger.exception("[push] Ошибка удаления подписки")


def get_all_subscriptions() -> List[dict]:
    try:
        with get_db() as cur:
            cur.execute(q("SELECT endpoint, p256dh, auth FROM push_subscriptions"))
            rows = cur.fetchall()
        return [
            {"endpoint": r["endpoint"], "keys": {"p256dh": r["p256dh"], "auth": r["auth"]}}
            for r in rows
        ]
    except Exception:
        return []


# ── Отправка ─────────────────────────────────────────────────────────────────
def send_push_to_all(title: str, body: str, tag: str = "radar-alert") -> int:
    if not _WEBPUSH_OK:
        logger.warning("[push] pywebpush не установлен")
        return 0
    keys = get_vapid_keys()
    subscriptions = get_all_subscriptions()
    if not subscriptions:
        return 0
    payload = json.dumps({"title": title, "body": body, "tag": tag, "url": "/"})
    sent = 0
    dead = []
    for sub in subscriptions:
        try:
            webpush(
                subscription_info=sub, data=payload,
                vapid_private_key=keys["private_pem"],
                vapid_claims=VAPID_CLAIMS, timeout=10,
            )
            sent += 1
        except WebPushException as e:
            if e.response and e.response.status_code in (404, 410):
                dead.append(sub["endpoint"])
            else:
                # exc_info оставляем WARNING-уровнем: цикл может выдать много
                # однотипных ошибок (сетевой blip на пуш-сервис), спамить
                # ERROR traceback'ами на hot-path не хочется.
                logger.warning("[push] Ошибка отправки", exc_info=True)
        except Exception:
            logger.warning("[push] Ошибка", exc_info=True)
    for ep in dead:
        remove_subscription(ep)
    if sent > 0:
        logger.info("[push] Отправлено %d/%d", sent, len(subscriptions))
    return sent
