#!/bin/sh
# Stop only what the start scripts started (pid files in run/). Nothing else.
HERE=$(cd "$(dirname "$0")" && pwd)
RUN="$HERE/run"
for name in guard llamacpp ollama; do
  pidfile="$RUN/$name.pid"
  [ -f "$pidfile" ] || continue
  pid=$(cat "$pidfile")
  if kill "$pid" 2>/dev/null; then echo "stopped $name (pid $pid)"; else echo "$name was not running"; fi
  rm -f "$pidfile"
done
