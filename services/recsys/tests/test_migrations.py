"""Spec 001 · T4: the migrations reproduce the development schema exactly (D-07).

Creates an empty database next to the development one, applies every migration with
the same dbmate service the project uses, and compares ``pg_dump --schema-only`` of both.
A column added by hand to the development database makes this test fail.

Needs Docker and the compose stack running; skipped otherwise.
"""

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from urllib.parse import urlsplit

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


def schema(database: str) -> str:
    result = compose(
        "exec", "-T", "postgres",
        "sh", "-c", f'pg_dump --schema-only --no-owner --no-privileges -U "$POSTGRES_USER" -d {database}',
    )
    assert result.returncode == 0, result.stderr
    lines = [
        line
        for line in result.stdout.splitlines()
        # Comments, session settings and pg_dump's random restrict token are not schema.
        if line.strip() and not line.startswith(("--", "SET ", "SELECT pg_catalog.set_config", "\\restrict", "\\unrestrict"))
    ]
    return "\n".join(lines)


@pytest.fixture
def scratch_database():
    if shutil.which("docker") is None or compose("ps", "--status", "running", "-q", "postgres").stdout.strip() == "":
        pytest.skip("docker compose stack is not running")
    name = f"schema_test_{uuid.uuid4().hex[:8]}"
    created = psql(f"CREATE DATABASE {name}", "postgres")
    assert created.returncode == 0, created.stderr
    try:
        yield name
    finally:
        psql(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)", "postgres")


def test_migrations_reproduce_the_development_schema(scratch_database):
    dev = urlsplit(get_settings().database_url)
    # Same credentials, but the container-internal host and the scratch database.
    # Passed through the environment so the password never appears in a command line.
    url = f"postgres://{dev.username}:{dev.password}@postgres:5432/{scratch_database}?sslmode=disable"

    migrated = compose("run", "--rm", "-e", "DATABASE_URL", "migrate", "up", env={"DATABASE_URL": url})
    assert migrated.returncode == 0, re.sub(r"://[^@]+@", "://***@", migrated.stderr)

    assert schema(scratch_database) == schema(dev.path.lstrip("/"))
