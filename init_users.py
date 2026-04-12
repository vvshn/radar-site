"""
init_users.py — управление пользователями системы РАДАР.

Роли:
  admin    — полный доступ
  engineer — дашборд, отчёты, журнал
  operator — только дашборд

Использование:
  python init_users.py                    — создать по умолчанию
  python init_users.py add <user> <role>  — добавить
  python init_users.py list               — список
  python init_users.py delete <user>      — удалить
"""

import base64
import getpass
import hashlib
import json
import os
import sys

import bcrypt

from config import USERS_FILE, BCRYPT_ROUNDS, MIN_PASSWORD_LEN

ROLES = {
    "admin":    "Администратор — полный доступ",
    "engineer": "Инженер — дашборд и отчёты",
    "operator": "Оператор — только просмотр",
}


def load_users() -> dict:
    if not os.path.exists(USERS_FILE):
        return {}
    with open(USERS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_users(users: dict) -> None:
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(users, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(USERS_FILE, 0o600)
    except OSError:
        pass  # Windows не поддерживает chmod
    print(f"[users] Сохранено в {USERS_FILE}")


def _bcrypt_prehash(password: str) -> bytes:
    # bcrypt усекает пароль до 72 байт; SHA-256 + base64 устраняет это
    digest = hashlib.sha256(password.encode("utf-8")).digest()
    return base64.b64encode(digest)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_bcrypt_prehash(password), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode()


def create_default_users() -> None:
    """Создаёт пользователей по умолчанию."""
    if os.path.exists(USERS_FILE):
        print("[users] Файл users.json уже существует. Пропускаю.")
        return

    users = {
        "admin": {
            "password": hash_password("radar2026"),
            "role":     "admin",
            "name":     "Администратор",
            "must_change_password": True,   # FIX #18: принудительная смена
        },
        "engineer": {
            "password": hash_password("engineer123"),
            "role":     "engineer",
            "name":     "Инженер",
            "must_change_password": True,
        },
        "operator": {
            "password": hash_password("operator123"),
            "role":     "operator",
            "name":     "Оператор",
            "must_change_password": True,
        },
    }
    save_users(users)
    print("\n[users] Созданы пользователи по умолчанию:")
    print("  admin    / radar2026   / Администратор")
    print("  engineer / engineer123 / Инженер")
    print("  operator / operator123 / Оператор")
    print("\n⚠️  При первом входе система потребует сменить пароль!")


def add_user(username: str, role: str) -> None:
    if role not in ROLES:
        print(f"Ошибка: неверная роль '{role}'. Доступные: {', '.join(ROLES)}")
        sys.exit(1)

    users = load_users()
    if username in users:
        print(f"Пользователь '{username}' уже существует.")
        sys.exit(1)

    name = input(f"Полное имя для {username}: ").strip()

    # Интерактивный ввод с переспросом — раньше короткий пароль приводил
    # к sys.exit, теряя уже введённое имя.
    for _ in range(3):
        password = getpass.getpass(f"Пароль для {username}: ")
        confirm = getpass.getpass("Повторите пароль: ")
        if password != confirm:
            print("Пароли не совпадают, попробуйте ещё раз.")
            continue
        if len(password) < MIN_PASSWORD_LEN:
            print(f"Пароль должен быть не менее {MIN_PASSWORD_LEN} символов.")
            continue
        break
    else:
        print("Превышено число попыток.")
        sys.exit(1)

    users[username] = {
        "password": hash_password(password),
        "role":     role,
        "name":     name or username,
        "must_change_password": False,
    }
    save_users(users)
    print(f"✅ Пользователь '{username}' ({ROLES[role]}) добавлен.")


def list_users() -> None:
    users = load_users()
    if not users:
        print("Пользователей нет.")
        return
    print(f"\n{'Логин':<15} {'Имя':<20} {'Роль'}")
    print("-" * 55)
    for username, info in users.items():
        print(f"{username:<15} {info.get('name', ''):<20} {ROLES.get(info['role'], info['role'])}")


def delete_user(username: str) -> None:
    users = load_users()
    if username not in users:
        print(f"Пользователь '{username}' не найден.")
        sys.exit(1)
    confirm = input(f"Удалить '{username}'? (да/нет): ")
    if confirm.lower() == "да":
        del users[username]
        save_users(users)
        print(f"✅ Пользователь '{username}' удалён.")


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        create_default_users()
    elif args[0] == "add" and len(args) == 3:
        add_user(args[1], args[2])
    elif args[0] == "list":
        list_users()
    elif args[0] == "delete" and len(args) == 2:
        delete_user(args[1])
    else:
        print(__doc__)
