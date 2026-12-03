#!/bin/bash
# Auth Preflight — retry claude auth status before spawning a new session.
#
# Why: ~/.claude/.credentials.json has no file lock. When one session refreshes
# the OAuth token, a newly spawned session can read partial/stale JSON and show
# a transient "claude.ai connector needs auth" error.
#
# This script retries auth status with exponential backoff (2s, 4s, 6s),
# then drops into an interactive login shell with CLAUDECODE unset.
#
# Called from /handoff Step 6 spawn command.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
RETRY_SLEEP_BASE="${AZ_AUTH_RETRY_SLEEP_BASE:-2}"

_alert_operator() {
    local what="$1"
    local where="$2"
    local cause="$3"
    local consequence="$4"
    local alert_rc=0
    echo "ERROR: ${where}: ${cause}" >&2
    if [[ -n "${AZ_ALERT_CMD:-}" ]]; then
        "$AZ_ALERT_CMD" --what "$what" --where "$where" --cause "$cause" --consequence "$consequence" || alert_rc=$?
    elif [[ -f "$REPO_ROOT/tools/emit_alert.py" ]] && command -v poetry >/dev/null 2>&1; then
        poetry --directory "$REPO_ROOT" run python "$REPO_ROOT/tools/emit_alert.py" \
            --what "$what" --where "$where" --cause "$cause" --consequence "$consequence" || alert_rc=$?
    fi
    if [[ "$alert_rc" -ne 0 ]]; then
        echo "ERROR: ${where}: failed to deliver operator alert (rc=${alert_rc})" >&2
    fi
}

auth_ok=false
last_err=""
for i in 1 2 3; do
    if out=$(claude auth status 2>&1); then
        auth_ok=true
        break
    else
        rc=$?
        last_err="rc=${rc}: ${out}"
        echo "ERROR: Auth check attempt $i failed ($last_err); retrying in $((i * RETRY_SLEEP_BASE))s..." >&2
        if (( RETRY_SLEEP_BASE > 0 )); then
            sleep $((i * RETRY_SLEEP_BASE))
        fi
    fi
done

if ! $auth_ok; then
    _alert_operator \
        "verify claude auth status before launching shell" \
        "tools/auth-preflight.sh" \
        "claude auth status failed all 3 attempts ($last_err)" \
        "refusing to exec login shell; exiting 1"
    exit 1
fi

unset CLAUDECODE
exec bash -l
