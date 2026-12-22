#!/bin/bash
set -u
start=$(date +%s)
marker=/var/tmp/bluebird-setup.json

py=$(python3.13 --version 2>/dev/null | head -1 | tr -d "\"\\\\" || true); py=${py:-missing}
uvv=$(uv --version 2>/dev/null | head -1 | tr -d "\"\\\\" || true); uvv=${uvv:-missing}

# Warm the uv cache from the hashed lockfile if the repo is already cloned.
# uv checks every wheel's sha256 against uv.lock; pyproject sets no-build (binary wheels only).
# The SessionStart hook (level 1.3) runs `uv sync --frozen` in every session anyway.
lock=none
sync=skipped
for d in "$PWD" /home/user/bluebird "$HOME/bluebird"; do
  if [ -f "$d/uv.lock" ] && [ -f "$d/pyproject.toml" ]; then
    lock="$d/uv.lock"
    if (cd "$d" && timeout 180 uv sync --frozen >/dev/null 2>&1); then sync=ok; else sync=failed; fi
    break
  fi
done

end=$(date +%s)
cat > "$marker" <<EOF || true
{"script": "bluebird-context setup", "version": 1, "finished_utc": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "seconds": $((end - start)), "python": "$py", "uv": "$uvv", "lockfile": "$lock", "uv_sync": "$sync"}
EOF
exit 0
