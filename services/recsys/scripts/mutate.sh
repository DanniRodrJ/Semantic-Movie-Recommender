#!/bin/sh
# Mutation testing with mutmut, inside the recsys image (Linux: mutmut forks per mutant).
#
# Runs on a throwaway copy: the project is mounted read-only at /src, so mutmut's
# mutants/ folder never lands in the repository. Mutants run one at a time
# (--max-children 1) because the integration tests share Redis database 15 and the
# development database; in parallel they clear each other's data and report mutants as
# killed that were not.
#
# Called by scripts/mutate.ps1 with MUTATE and TESTS (space-separated paths, relative
# to services/recsys), optionally ONLY (mutant name patterns), and the Postgres
# variables of services/.env.
set -eu
: "${MUTATE:?MUTATE is required}" "${TESTS:?TESTS is required}"
export DATABASE_URL="postgres://${POSTGRES_USER}:${POSTGRES_PASSWORD}@postgres:5432/${POSTGRES_DB}"
export REDIS_URL="redis://redis:6379/0"
export UV_COMPILE_BYTECODE=0  # the image sets it; here it only adds noise on every `uv run`

mkdir -p /work
cd /src
tar --exclude=.venv --exclude=__pycache__ --exclude=.pytest_cache --exclude=mutants -cf - . \
    | tar -xf - -C /work
cd /work

toml_list() { for item in "$@"; do printf '"%s", ' "$item"; done; }
# shellcheck disable=SC2086  # word splitting of MUTATE and TESTS is intended
cat >> pyproject.toml <<EOF

[tool.mutmut]
source_paths = ["src/"]
only_mutate = [$(toml_list $MUTATE)]
pytest_add_cli_args_test_selection = [$(toml_list $TESTS)]
EOF

uv sync --frozen --quiet
start=$(date +%s)
# shellcheck disable=SC2086  # ONLY holds mutant name patterns, split on purpose
uv run mutmut run --max-children 1 ${ONLY:-} > /tmp/mutmut-run.log 2>&1 || {
    echo "mutmut run failed:"; tail -20 /tmp/mutmut-run.log; exit 1;
}
echo "mutation run took $(( $(date +%s) - start )) s"

uv run mutmut results --all true > /tmp/mutmut-results.txt || true  # non-zero when some survive
for status in killed survived "no tests" timeout suspicious; do
    printf '%-10s %s\n' "$status" "$(grep -c ": ${status}\$" /tmp/mutmut-results.txt || true)"
done
for mutant in $(grep -E ": (survived|no tests)\$" /tmp/mutmut-results.txt | sed -E 's/^ *//; s/: .*//'); do
    echo
    uv run mutmut show "$mutant" 2>/dev/null | grep -vE "^Bytecode compiled"
done
