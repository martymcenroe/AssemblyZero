#!/bin/bash
# Secret Inventory Tool
#
# PURPOSE: Find all secret-containing files in ~/Projects/
# SAFETY:  Outputs FILE PATHS ONLY — never prints secret values.
#
# IMPORTANT: This script must be run by the HUMAN in their own terminal.
# An AI agent must NEVER execute this script — file paths in the output
# reveal the attack surface, and any bugs could leak secret values into
# an agent's session transcript.
#
# Usage:
#   chmod +x tools/secret-inventory.sh
#   ./tools/secret-inventory.sh > docs/security/secret-inventory.md
#
# The output is a markdown-formatted inventory suitable for committing
# (it contains NO secret values, only paths and metadata).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DIVIDER="---"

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

# Resolve Projects roots (#4774): explicit PROJECTS_DIR overrides for single-root
# callers/tests; otherwise ask assemblyzero.core.projects_root for every configured
# root and refuse if any root is missing.
PROJECTS_ROOTS=()
if [[ -n "${PROJECTS_DIR:-}" ]]; then
    PROJECTS_ROOTS=("$PROJECTS_DIR")
else
    roots_err_file=$(mktemp)
    roots_out=""
    roots_rc=0
    if command -v poetry >/dev/null 2>&1; then
        roots_out=$(poetry --directory "$REPO_ROOT" run python -m assemblyzero.core.projects_root --require-all 2>"$roots_err_file") || roots_rc=$?
    else
        roots_out=$(PYTHONPATH="$REPO_ROOT" python3 -m assemblyzero.core.projects_root --require-all 2>"$roots_err_file") || roots_rc=$?
    fi
    roots_err=$(cat "$roots_err_file")
    rm "$roots_err_file"
    if [[ "$roots_rc" -ne 0 ]]; then
        _alert_operator \
            "resolve Projects roots for secret inventory" \
            "tools/secret-inventory.sh" \
            "projects_root lookup failed (rc=${roots_rc}): ${roots_err}" \
            "secret inventory aborted before scanning any root"
        exit 1
    fi
    while IFS= read -r root_line; do
        [ -z "$root_line" ] && continue
        PROJECTS_ROOTS+=("$root_line")
    done <<< "$roots_out"
    if [[ "${#PROJECTS_ROOTS[@]}" -eq 0 ]]; then
        _alert_operator \
            "resolve Projects roots for secret inventory" \
            "tools/secret-inventory.sh" \
            "projects_root returned zero roots" \
            "secret inventory aborted before scanning"
        exit 1
    fi
fi
SCOPE_DISPLAY=$(IFS=", "; echo "${PROJECTS_ROOTS[*]}")

# Ensure we never accidentally search dangerous directories
EXCLUDE_DIRS=(
    "$HOME/OneDrive"
    "$HOME/AppData"
    "$HOME/.aws"  # Credentials dir — skip content search, just note existence
    "node_modules"
    ".git"
    "__pycache__"
    ".venv"
    "venv"
)

build_exclude_args() {
    local args=""
    for dir in "${EXCLUDE_DIRS[@]}"; do
        args="$args --exclude-dir=$dir"
    done
    echo "$args"
}

build_find_excludes() {
    local args=""
    for dir in "${EXCLUDE_DIRS[@]}"; do
        args="$args -not -path */$dir/*"
    done
    echo "$args"
}

echo "# Secret File Inventory"
echo ""
echo "Generated: $(date -u '+%Y-%m-%d %H:%M UTC')"
echo "Scope: $SCOPE_DISPLAY"
echo ""
echo "## 1. Files Matching Secret Name Patterns"
echo ""
echo "| Path | Pattern | Gitignored |"
echo "|------|---------|------------|"

# Filename patterns that indicate secrets
FILE_PATTERNS=(
    "*.env"
    ".env.*"
    "*.dev.vars"
    "*.vars"
    "*credentials*"
    "*secret*"
    "*.pem"
    "*.key"
)

check_gitignored() {
    local filepath="$1"
    local dir
    dir=$(dirname "$filepath")

    # Walk up to find a git repo
    local check_dir="$dir"
    while [ "$check_dir" != "/" ] && [ "$check_dir" != "$HOME" ]; do
        if [ -d "$check_dir/.git" ]; then
            local err_out=""
            local rc=0
            err_out=$(git -C "$check_dir" check-ignore -q "$filepath" 2>&1) || rc=$?
            if [ "$rc" -eq 0 ]; then
                echo "Yes"
                return 0
            elif [ "$rc" -eq 1 ]; then
                echo "**NO**"
                return 0
            else
                _alert_operator \
                    "check gitignore status for $filepath" \
                    "tools/secret-inventory.sh check_gitignored" \
                    "git check-ignore failed (rc=${rc}): ${err_out}" \
                    "secret inventory aborted rather than misreporting gitignore status"
                return 1
            fi
        fi
        check_dir=$(dirname "$check_dir")
    done
    echo "N/A (no repo)"
}

for scan_root in "${PROJECTS_ROOTS[@]}"; do
    for pattern in "${FILE_PATTERNS[@]}"; do
        # Use find to locate files matching the pattern, capturing stderr and exit status
        find_err_file=$(mktemp)
        find_out=""
        find_rc=0
        find_out=$(find "$scan_root" -name "$pattern" -type f 2>"$find_err_file") || find_rc=$?
        find_err=$(cat "$find_err_file")
        rm "$find_err_file"
        if [ "$find_rc" -ne 0 ]; then
            _alert_operator \
                "scan $scan_root for secret filename pattern $pattern" \
                "tools/secret-inventory.sh" \
                "find failed (rc=${find_rc}): ${find_err}" \
                "secret inventory aborted rather than emitting an incomplete report"
            exit 1
        fi
        while IFS= read -r filepath; do
            [ -z "$filepath" ] && continue
            # Skip node_modules, .git, etc.
            case "$filepath" in
                */node_modules/*|*/.git/*|*/__pycache__/*|*/.venv/*|*/venv/*) continue ;;
            esac
            if ! gitignored=$(check_gitignored "$filepath"); then
                exit 1
            fi
            echo "| \`$filepath\` | \`$pattern\` | $gitignored |"
        done <<< "$find_out"
    done
done

echo ""
echo "$DIVIDER"
echo ""
echo "## 2. Files Containing Token Patterns (paths only)"
echo ""
echo "Searched for: \`ghp_\`, \`github_pat_\`, \`sk-\`, \`AKIA\`, \`aws_secret_access_key\`, \`aws_access_key_id\`"
echo ""
echo "| Path | Matched Pattern |"
echo "|------|-----------------|"

# Content patterns — search for TOKEN PREFIXES only, output file paths only
TOKEN_PATTERNS=(
    "ghp_"
    "github_pat_"
    "sk-"
    "AKIA"
    "aws_secret_access_key"
    "aws_access_key_id"
)

for scan_root in "${PROJECTS_ROOTS[@]}"; do
    for pattern in "${TOKEN_PATTERNS[@]}"; do
        grep_err_file=$(mktemp)
        grep_out=""
        grep_rc=0
        grep_out=$(grep -rl --include='*' --exclude-dir=node_modules --exclude-dir=.git \
            --exclude-dir=__pycache__ --exclude-dir=.venv --exclude-dir=venv \
            --exclude='*.md' \
            "$pattern" "$scan_root" 2>"$grep_err_file") || grep_rc=$?
        grep_err=$(cat "$grep_err_file")
        rm "$grep_err_file"
        if [ "$grep_rc" -gt 1 ]; then
            _alert_operator \
                "scan $scan_root for token pattern $pattern" \
                "tools/secret-inventory.sh" \
                "grep failed (rc=${grep_rc}): ${grep_err}" \
                "secret inventory aborted rather than hiding grep errors"
            exit 1
        fi
        while IFS= read -r filepath; do
            [ -z "$filepath" ] && continue
            case "$filepath" in
                */node_modules/*|*/.git/*|*/__pycache__/*|*/.venv/*|*/venv/*) continue ;;
                *.md) continue ;;  # Skip documentation (contains examples, not real secrets)
            esac
            echo "| \`$filepath\` | \`$pattern\` |"
        done <<< "$grep_out"
    done
done

echo ""
echo "$DIVIDER"
echo ""
echo "## 3. AWS Credentials Check"
echo ""
if [ -f "$HOME/.aws/credentials" ]; then
    echo "- \`~/.aws/credentials\` exists (DO NOT cat this file)"
else
    echo "- \`~/.aws/credentials\` not found"
fi
if [ -f "$HOME/.aws/config" ]; then
    echo "- \`~/.aws/config\` exists"
else
    echo "- \`~/.aws/config\` not found"
fi

echo ""
echo "$DIVIDER"
echo ""
echo "## 4. Remediation Checklist"
echo ""
echo "For each finding above:"
echo "- [ ] Verify the file is in \`.gitignore\`"
echo "- [ ] Check git history: \`git log --all --full-history -- <path>\`"
echo "- [ ] If found in git history: rotate the secret immediately"
echo "- [ ] Add path to agent prohibition lists (CLAUDE.md, GEMINI.md, CHATGPT.md)"
echo "- [ ] Consider moving to a secrets manager (AWS SSM, 1Password CLI)"
