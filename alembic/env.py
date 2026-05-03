"""
env.py — Alembic environment для РАДАР.

Поддерживает два бэкенда через radar.config:
  DATABASE_URL=postgresql://...  → PostgreSQL
  DATABASE_URL= (пусто)          → SQLite (radar/config.py::DB_FILE)

Миграции запускаются:
  а) CLI:  alembic upgrade head
  б) Код:  radar.database.init_schema()  → alembic.command.upgrade()
"""

import os
import sys
from logging.config import fileConfig

from alembic import context

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from radar import config as cfg  # noqa: E402

target_metadata = None


def _get_url() -> str:
    if cfg.DATABASE_URL.startswith("postgresql"):
        return cfg.DATABASE_URL
    return "sqlite:///" + cfg.DB_FILE


def run_migrations_offline() -> None:
    url = _get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    from sqlalchemy import engine_from_config, pool

    url = _get_url()
    connectable = engine_from_config(
        {"sqlalchemy.url": url},
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        is_sqlite = url.startswith("sqlite")
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=is_sqlite,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
