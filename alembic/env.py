"""Alembic environment configuration for BBS Bot SQLite database."""

import logging
import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

config = context.config

# fileConfig only for CLI runs: in-process (bot startup) it replaces the root handlers
# with alembic.ini's WARN console handler and silences bot.log.
if config.config_file_name is not None and not logging.getLogger().handlers:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

db_url = os.getenv("BBS_DB_URL")
if not db_url:
    # In-process runs honor a redirected utils.database.DB_PATH. The CLI does not import
    # it: config.py raises unless bss.env is in the cwd, which would break other-cwd runs.
    _database = sys.modules.get("utils.database")
    if _database is not None:
        _db_path = Path(_database.DB_PATH).resolve()
    else:
        _db_path = Path(__file__).resolve().parent.parent / "data" / "bbs.db"
    db_url = f"sqlite:///{_db_path}"
config.set_main_option("sqlalchemy.url", db_url)

target_metadata = None


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
