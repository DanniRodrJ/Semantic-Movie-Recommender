"""Shared helpers for tests that need the docker compose stack.

``migrated_db`` gives a scratch database migrated with the project's own dbmate service,
so integration tests never touch the development data. Skipped when the stack is down.
"""

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

from recsys.config import get_settings

SERVICES_DIR = Path(__file__).resolve().parents[2]


def compose(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=SERVICES_DIR,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
        check=False,  # callers assert on the return code with a useful message
    )


def psql(sql: str, database: str) -> subprocess.CompletedProcess:
    return compose(
        "exec", "-T", "postgres",
        "sh", "-c", f'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d {database} -c "{sql}"',
    )


def hide_password(text: str) -> str:
    return re.sub(r"://[^@\s]+@", "://***@", text)


def stack_running() -> bool:
    if shutil.which("docker") is None:
        return False
    return compose("ps", "--status", "running", "-q", "postgres").stdout.strip() != ""


def create_scratch_database() -> str:
    name = f"scratch_{uuid.uuid4().hex[:8]}"
    created = psql(f"CREATE DATABASE {name}", "postgres")
    assert created.returncode == 0, created.stderr
    return name


def drop_database(name: str) -> None:
    psql(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)", "postgres")


def migrate(database: str) -> None:
    dev = urlsplit(get_settings().database_url)
    # Container-internal host; passed through the environment so the password never
    # appears on a command line.
    url = f"postgres://{dev.username}:{dev.password}@postgres:5432/{database}?sslmode=disable"
    result = compose("run", "--rm", "-e", "DATABASE_URL", "migrate", "up", env={"DATABASE_URL": url})
    assert result.returncode == 0, hide_password(result.stderr)


def local_dsn(database: str) -> str:
    """DSN of ``database`` reachable from the host, same credentials as development."""
    dev = urlsplit(get_settings().database_url)
    return urlunsplit(dev._replace(path=f"/{database}"))


@pytest.fixture
def scratch_database():
    if not stack_running():
        pytest.skip("docker compose stack is not running")
    name = create_scratch_database()
    try:
        yield name
    finally:
        drop_database(name)


@pytest.fixture(scope="session")
def migrated_db():
    """DSN of a scratch database with every migration applied (one per test session)."""
    if not stack_running():
        pytest.skip("docker compose stack is not running")
    name = create_scratch_database()
    try:
        migrate(name)
        yield local_dsn(name)
    finally:
        drop_database(name)
