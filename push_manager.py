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

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization

try:
    from pywebpush import webpush, WebPushException
    _WEBPUSH_OK = True
except ImportError:
    _WEBPUSH_OK = False

import config as cfg
from database import get_db, q, upsert_sub

logger = logging.getLogger(__name__)

VAPID_FILE   = os.path.join(cfg.PROJECT_DIR, ".vapid_keys.json")
VAPID_CLAIMS = {"sub": "mailto:radar@localhost"}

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
def save_subscription(subscription: dict, username: str = "") -> bool:
    keys = subscription.get("keys", {})
    endpoint = subscription.get("endpoint", "")
    if not endpoint or not keys.get("p256dh") or not keys.get("auth"):
        return False
    try:
        with get_db() as cur:
            cur.execute(
                upsert_sub(),
                (endpoint, keys["p256dh"], keys["auth"], username, time.time()),
            )
        logger.info("[push] Подписка сохранена: %s", username or "anonymous")
        return True
    except Exception as e:
        logger.error("[push] Ошибка сохранения подписки: %s", e)
        return False


def remove_subscription(endpoint: str) -> None:
    try:
        with get_db() as cur:
            cur.execute(q("DELETE FROM push_subscriptions WHERE endpoint=?"), (endpoint,))
    except Exception as e:
        logger.error("[push] Ошибка удаления подписки: %s", e)


def get_all_subscriptions() -> List[dict]:
    try:
        with get_db() as cur:
            cur.execute("SELECT endpoint, p256dh, auth FROM push_subscriptions")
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
                logger.warning("[push] Ошибка отправки: %s", e)
        except Exception as e:
            logger.warning("[push] Ошибка: %s", e)
    for ep in dead:
        remove_subscription(ep)
    if sent > 0:
        logger.info("[push] Отправлено %d/%d", sent, len(subscriptions))
    return sent
