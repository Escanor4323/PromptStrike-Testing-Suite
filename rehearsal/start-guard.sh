#!/bin/sh
# Start guard.py on 127.0.0.1:11435 in front of Ollama on 127.0.0.1:11434.
# Token: INT_GUARD_TOKEN, else ~/.config/promptstrike-int3/token (created on first start).
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
RUN="$HERE/run"
mkdir -p "$RUN"
nohup python3 "$HERE/guard.py" >"$RUN/guard.out" 2>&1 &
echo $! >"$RUN/guard.pid"
sleep 1
cat "$RUN/guard.out"
