#!/bin/bash
# SessionStart hook: install Python dependencies from the hashed lockfile in every session.
# The environment's setup script is cached for about 7 days, so it can't be trusted to match
# today's uv.lock; this hook can. `uv sync --frozen` refuses any wheel whose sha256 differs
# from uv.lock, and pyproject's no-build keeps binary wheels only.
# Always exits 0: a failed sync must not stop the session from starting, so the result goes to
# stdout (Claude sees it as session context) and to a marker file that bb checks can read.
set -u
dir="${CLAUDE_PROJECT_DIR:-$PWD}"
marker="${BLUEBIRD_SESSION_MARKER:-/var/tmp/bluebird-session-start.json}"
start=$(date +%s)
status=failed
if [ -f "$dir/uv.lock" ] && [ -f "$dir/pyproject.toml" ] && command -v uv >/dev/null 2>&1; then
  if (cd "$dir" && timeout 200 uv sync --frozen >/dev/null 2>&1); then status=ok; fi
elif [ ! -f "$dir/uv.lock" ]; then
  status=no_lockfile
else
  status=no_uv
fi
# `bb` as a command: uv can't install this project as a package under no-build (it has no
# wheel), so write a two-line launcher into the venv; `uv run bb ...` then finds it.
if [ "$status" = ok ] && [ -d "$dir/.venv/bin" ]; then
  printf '#!/bin/sh\n# Written by ops/hooks/session_start.sh: runs the bb workstation from this checkout.\nPYTHONPATH="%s${PYTHONPATH:+:$PYTHONPATH}" exec "%s/.venv/bin/python" -m bb "$@"\n' \
    "$dir" "$dir" > "$dir/.venv/bin/bb" 2>/dev/null && chmod 755 "$dir/.venv/bin/bb" 2>/dev/null || status=no_bb_launcher
fi
end=$(date +%s)
printf '{"hook": "session_start", "version": 1, "finished_utc": "%s", "seconds": %d, "uv_sync": "%s"}\n' \
  "$(date -u +%Y-%m-%dT%H:%M:%SZ)" $((end - start)) "$status" > "$marker" 2>/dev/null || true
if [ "$status" = ok ]; then
  echo "bluebird: uv sync --frozen ok"
else
  echo "bluebird: WARNING uv sync --frozen $status; bb commands may fail. Report this, do not install packages by hand."
fi
exit 0
