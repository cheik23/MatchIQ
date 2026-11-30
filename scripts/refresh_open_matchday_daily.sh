#!/usr/bin/env bash
# Daily personal/non-commercial refresh of the current seven-league dataset.
# Safe properties: dedicated staging DB, single-instance lock, venv Python,
# append-only log, no writes to backend/matchiq.sqlite3.
set -Eeuo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${REPO_ROOT}/.venv/bin/python"
SEASON_CODE="${MATCHIQ_OPEN_MATCHDAY_SEASON:-2627}"
STATE_DIR="${XDG_STATE_HOME:-${HOME}/.local/state}/matchiq"
LOG_FILE="${STATE_DIR}/open-matchday-daily.log"
LOCK_FILE="${STATE_DIR}/open-matchday-daily.lock"

mkdir -p "${STATE_DIR}"
exec >>"${LOG_FILE}" 2>&1

printf '\n===== Open-Matchday refresh started: %s UTC (season %s) =====\n'   "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "${SEASON_CODE}"

on_error() {
  local status="$?"
  printf '===== Open-Matchday refresh FAILED (exit %s): %s UTC =====\n'     "${status}" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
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

cd "${REPO_ROOT}"
"${PYTHON}" scripts/collect_top_seven_leagues.py \
  --season "${SEASON_CODE}" \
  --all-seven \
  --acknowledge-noncommercial-terms

printf '===== Open-Matchday refresh finished: %s UTC =====\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
