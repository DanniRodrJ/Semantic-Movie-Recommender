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


def test_last_event_per_movie_table_is_keyed_by_user_and_movie(scratch_database):
    """Spec 002 · RF-31: the worker needs the last event per (user, movie) to skip stale replays."""
    migrate(scratch_database)
    result = compose(
        "exec", "-T", "postgres",
        "sh", "-c",
        f'psql -At -U "$POSTGRES_USER" -d {scratch_database} -c '
        '"SELECT pg_get_constraintdef(oid) FROM pg_constraint '
        "WHERE conrelid = 'user_movie_last_event'::regclass ORDER BY contype, conname\"",
    )
    assert result.returncode == 0, result.stderr
    constraints = result.stdout.split("\n")
    assert "PRIMARY KEY (user_id, movie_id)" in constraints
    assert "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE" in constraints
    assert "FOREIGN KEY (movie_id) REFERENCES movies(id) ON DELETE CASCADE" in constraints
