#!/usr/bin/env bash
# Daily personal/non-commercial refresh of the current seven-league dataset.
# Dedicated staging DB, single-instance lock, venv Python, append-only log.
# No writes to backend/matchiq.sqlite3.
set -Eeuo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${REPO_ROOT}/.venv/bin/python"
SEASON_CODE="${MATCHIQ_OPEN_MATCHDAY_SEASON:-2627}"
STATE_DIR="${XDG_STATE_HOME:-${HOME}/.local/state}/matchiq"
LOG_FILE="${STATE_DIR}/open-matchday-daily.log"
LOCK_FILE="${STATE_DIR}/open-matchday-daily.lock"
SUMMARY_URL="https://raw.githubusercontent.com/oladeeayo/open-matchday/master/build_summary.json"

mkdir -p "${STATE_DIR}"
exec >>"${LOG_FILE}" 2>&1

printf '\n===== Open-Matchday refresh started: %s UTC (season %s) =====\n' \
  "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "${SEASON_CODE}"

on_error() {
  local status="$?"
  printf '===== Open-Matchday refresh FAILED (exit %s): %s UTC =====\n' \
    "${status}" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  exit "${status}"
}
trap on_error ERR

if [[ ! -x "${PYTHON}" ]]; then
  echo "ERROR: virtualenv Python not found: ${PYTHON}"
  exit 2
fi

if ! command -v flock >/dev/null 2>&1; then
  echo "ERROR: flock is required (package util-linux)."
  exit 2
fi

exec 9>"${LOCK_FILE}"
if ! flock -n 9; then
  echo "Another daily refresh is already running; exiting without overlap."
  exit 0
fi

# Avoid importing yesterday's files if the upstream daily build has not yet
# published today's snapshot. Exit code 10 means "not fresh yet", not failure.
set +e
"${PYTHON}" - "${SUMMARY_URL}" "${SEASON_CODE}" <<'PY'
import json
import sys
from datetime import datetime, timezone
from urllib.request import Request, urlopen

url, expected_season = sys.argv[1:3]
request = Request(url, headers={"User-Agent": "MatchIQ/4.0 daily freshness check"})
try:
    with urlopen(request, timeout=20) as response:
        summary = json.load(response)
except Exception as exc:
    print(f"Freshness check failed: {type(exc).__name__}: {exc}")
    sys.exit(1)

generated = summary.get("generated_utc")
published_season = str(summary.get("season", ""))
try:
    generated_at = datetime.fromisoformat(str(generated).replace("Z", "+00:00"))
except (TypeError, ValueError):
    print(f"Invalid generated_utc in upstream build summary: {generated!r}")
    sys.exit(1)

today = datetime.now(timezone.utc).date()
if published_season != expected_season:
    print(
        f"SKIP: upstream season is {published_season!r}, "
        f"requested season is {expected_season!r}."
    )
    sys.exit(10)
if generated_at.astimezone(timezone.utc).date() != today:
    print(
        f"SKIP: upstream has not published today's snapshot. "
        f"Latest build: {generated_at.isoformat()}."
    )
    sys.exit(10)

print(
    f"Upstream snapshot is current: season={published_season}, "
    f"generated_utc={generated_at.astimezone(timezone.utc).isoformat()}."
)
PY
freshness_status=$?
set -e

if [[ "${freshness_status}" -eq 10 ]]; then
  echo "No collection today; the upstream source is not fresh yet."
  exit 0
elif [[ "${freshness_status}" -ne 0 ]]; then
  echo "ERROR: could not verify the upstream snapshot; collection stopped."
  exit "${freshness_status}"
fi

cd "${REPO_ROOT}"
"${PYTHON}" scripts/collect_top_seven_leagues.py \
  --season "${SEASON_CODE}" \
  --all-seven \
  --acknowledge-noncommercial-terms

printf '===== Open-Matchday refresh finished: %s UTC =====\n' \
  "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
