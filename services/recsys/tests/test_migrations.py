"""Spec 001 · T4: the migrations reproduce the development schema exactly (D-07).

Migrates an empty database with the same dbmate service the project uses and compares
``pg_dump --schema-only`` with the development database. A column added by hand to the
development database makes this test fail.
"""

from urllib.parse import urlsplit

from conftest import compose, migrate

from recsys.config import get_settings

NOT_SCHEMA = ("--", "SET ", "SELECT pg_catalog.set_config", "\\restrict", "\\unrestrict")


def schema(database: str) -> str:
    result = compose(
        "exec", "-T", "postgres",
        "sh", "-c",
        f'pg_dump --schema-only --no-owner --no-privileges -U "$POSTGRES_USER" -d {database}',
    )
    assert result.returncode == 0, result.stderr
    # Comments, session settings and pg_dump's random restrict token are not schema.
    lines = [
        line for line in result.stdout.splitlines() if line.strip() and not line.startswith(NOT_SCHEMA)
    ]
    return "\n".join(lines)


def test_migrations_reproduce_the_development_schema(scratch_database):
    migrate(scratch_database)
    development = urlsplit(get_settings().database_url).path.lstrip("/")
    assert schema(scratch_database) == schema(development)
