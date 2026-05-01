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

import getpass
import json
import os
import secrets
import sys

from radar.password import hash_password
from radar.config import USERS_FILE, MIN_PASSWORD_LEN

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
    # Атомарная запись: tmp + fsync + replace. При сбое питона в середине
    # записи users.json не повредится — os.replace атомарен на POSIX.
    # Паттерн идентичен radar/auth.py::_save_users().
    tmp_path = USERS_FILE + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(users, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, USERS_FILE)
    try:
        os.chmod(USERS_FILE, 0o600)
    except OSError:
        pass
    print(f"[users] Сохранено в {USERS_FILE}")


def _generate_password() -> str:
    """Генерирует криптографически стойкий случайный пароль."""
    return secrets.token_urlsafe(16)


def create_default_users() -> None:
    """Создаёт пользователей по умолчанию со случайными паролями."""
    if os.path.exists(USERS_FILE):
        print("[users] Файл users.json уже существует. Пропускаю.")
        return

    default_accounts = [
        ("admin",    "admin",    "Администратор"),
        ("engineer", "engineer", "Инженер"),
        ("operator", "operator", "Оператор"),
    ]

    passwords = {}
    users = {}
    for username, role, name in default_accounts:
        pwd = _generate_password()
        passwords[username] = pwd
        users[username] = {
            "password": hash_password(pwd),
            "role":     role,
            "name":     name,
            "must_change_password": True,
        }

    save_users(users)

    # Сохраняем пароли во временный файл с ограниченными правами.
    # Файл предназначен для однократного прочтения администратором.
    credentials_file = os.path.join(os.path.dirname(USERS_FILE), ".initial_credentials")
    with open(credentials_file, "w", encoding="utf-8") as f:
        f.write("# Начальные пароли системы РАДАР\n")
        f.write("# УДАЛИТЕ ЭТОТ ФАЙЛ после первого входа!\n\n")
        for username, role, name in default_accounts:
            f.write(f"{username} / {passwords[username]} / {name}\n")
    try:
        os.chmod(credentials_file, 0o600)
    except OSError:
        pass

    print("\n[users] Созданы пользователи по умолчанию (со случайными паролями).")
    print(f"[users] Пароли записаны в: {credentials_file}")
    print("[users] УДАЛИТЕ этот файл после первого входа!")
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
