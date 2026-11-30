# Mutation testing with mutmut in a throwaway container (see scripts/mutate.sh).
#
# Needs the compose stack up (postgres, redis) and the recsys image built.
# Paths are relative to services/recsys:
#
#   .\scripts\mutate.ps1 -Mutate src/recsys/retry.py -Tests tests/test_retry.py
#
# Only the three Postgres variables of services/.env reach the container; no API key or
# token does.
param(
    [Parameter(Mandatory)] [string[]] $Mutate,
    [Parameter(Mandatory)] [string[]] $Tests
)
$ErrorActionPreference = "Stop"
$recsys = Split-Path $PSScriptRoot -Parent
$envFile = Join-Path (Split-Path $recsys -Parent) ".env"

$postgres = @{}
foreach ($line in Get-Content $envFile) {
    if ($line -match '^(POSTGRES_USER|POSTGRES_PASSWORD|POSTGRES_DB)=(.*)$') {
        $postgres[$Matches[1]] = $Matches[2]
    }
}
foreach ($name in "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB") {
    if (-not $postgres.ContainsKey($name)) { throw "$name is missing from services/.env" }
    Set-Item -Path "Env:$name" -Value $postgres[$name]  # passed by name, never on the command line
}

docker run --rm --user root --network movie-recommender_default `
    -e POSTGRES_USER -e POSTGRES_PASSWORD -e POSTGRES_DB `
    -e "MUTATE=$($Mutate -join ' ')" -e "TESTS=$($Tests -join ' ')" `
    -v "${recsys}:/src:ro" `
    --entrypoint sh movie-recommender/recsys:local /src/scripts/mutate.sh
