#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

LOCK_FILE="/tmp/update_publications.lock"
LOG_FILE="$HOME/.local/log/update_publications.log"
mkdir -p "$(dirname "$LOG_FILE")"

# Prevent concurrent runs.
if [ -f "$LOCK_FILE" ]; then
    echo "Another update is already running (lock: $LOCK_FILE). Aborting."
    exit 1
fi
trap 'rm -f "$LOCK_FILE"' EXIT
touch "$LOCK_FILE"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" | tee -a "$LOG_FILE"; }

# Python and its dependencies are managed by uv from pyproject.toml/uv.lock,
# so this works on any machine with uv installed. Look in uv's usual install
# locations too, in case PATH is minimal (e.g. when run from cron/launchd).
if ! command -v uv >/dev/null 2>&1; then
    for d in "$HOME/.local/bin" "$HOME/.cargo/bin" /opt/homebrew/bin /usr/local/bin; do
        if [ -x "$d/uv" ]; then PATH="$d:$PATH"; break; fi
    done
fi
if ! command -v uv >/dev/null 2>&1; then
    log "ERROR: uv not found. Install it with 'brew install uv' or"
    log "       'curl -LsSf https://astral.sh/uv/install.sh | sh', then re-run."
    exit 1
fi
# The repo lives in iCloud Drive; the .nosync suffix keeps the venv out of sync.
export UV_PROJECT_ENVIRONMENT="${UV_PROJECT_ENVIRONMENT:-.venv.nosync}"
# --locked: fail rather than silently drift from uv.lock.
py() { uv run --locked python "$@"; }

log "==> Pulling latest changes..."
if ! git pull; then
    log "ERROR: git pull failed (merge conflict or network issue). Aborting."
    exit 1
fi

# Check for unresolved merge state.
if [ -f .git/MERGE_HEAD ]; then
    log "ERROR: Merge conflict detected. Resolve manually, then re-run."
    exit 1
fi

log ""
log "==> Updating publications from Semantic Scholar..."
# If one source fails, still commit the other's update, but exit with an error.
FAILED=""
finish() {
    log ""
    if [ -n "$FAILED" ]; then
        log "ERROR: not updated:$FAILED. See the messages above."
        exit 1
    fi
    log "Done."
    exit 0
}
if ! py update_publications.py; then
    FAILED="$FAILED [Semantic Scholar]"
    log "WARNING: Semantic Scholar update failed; continuing with Google Scholar."
fi

log ""
log "==> Updating publications from Google Scholar..."
if ! py update_publications.py --source scholar; then
    FAILED="$FAILED [Google Scholar]"
    log "WARNING: Google Scholar update failed; continuing with the other changes."
fi

if git diff --quiet media/; then
    log ""
    log "No changes detected — nothing to commit."
    finish
fi

log ""
log "==> Committing and pushing..."
git add media/publications.json media/citation_history.json \
       media/publications_scholar.json media/citation_history_scholar.json
git commit -m "citations update"

if ! git push; then
    log "ERROR: git push failed. You may need to pull and resolve conflicts."
    exit 1
fi

finish
