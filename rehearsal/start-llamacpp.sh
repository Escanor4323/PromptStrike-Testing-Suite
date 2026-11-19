#!/bin/sh
# Start llama-server on 127.0.0.1:8081 (OpenAI-compatible /v1, with /metrics).
# With --download, fetch the GGUF named in models.txt into ~/.cache/promptstrike-int3/.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
RUN="$HERE/run"
CACHE="$HOME/.cache/promptstrike-int3"
mkdir -p "$RUN" "$CACHE"

if ! command -v llama-server >/dev/null 2>&1; then
  echo "llama-server is not installed."
  echo "  macOS: brew install llama.cpp"
  echo "  Linux: build from https://github.com/ggml-org/llama.cpp or use a release binary"
  exit 1
fi

field() { grep "^$1 *|" "$HERE/models.txt" | head -1 | cut -d'|' -f"$2" | tr -d ' '; }
GGUF=$(field gguf 2)
URL=$(field gguf_url 2)
WANT=$(field gguf_sha256 2)
FILE="$CACHE/$GGUF"

if [ "${1:-}" = "--download" ] && [ ! -f "$FILE" ]; then
  echo "Downloading $GGUF ..."
  curl -fL --retry 3 -o "$FILE.part" "$URL"
  mv "$FILE.part" "$FILE"
  GOT=$(shasum -a 256 "$FILE" | cut -d' ' -f1)
  if [ -z "$WANT" ]; then
    echo "sha256 $GOT (record it in models.txt as gguf_sha256)"
  elif [ "$GOT" != "$WANT" ]; then
    echo "Checksum mismatch for $FILE (got $GOT)"; rm -f "$FILE"; exit 1
  else
    echo "Checksum ok."
  fi
fi

if [ ! -f "$FILE" ]; then
  echo "Model file missing: $FILE (run: $0 --download)"
  exit 1
fi

nohup llama-server -m "$FILE" --host 127.0.0.1 --port 8081 --metrics >"$RUN/llamacpp.log" 2>&1 &
echo $! >"$RUN/llamacpp.pid"
i=0
until curl -fsS http://127.0.0.1:8081/health >/dev/null 2>&1; do
  i=$((i + 1))
  [ "$i" -gt 90 ] && { echo "llama-server did not become ready; see $RUN/llamacpp.log"; exit 1; }
  sleep 1
done
echo "llama-server ready on http://127.0.0.1:8081 (pid $(cat "$RUN/llamacpp.pid"))"
