#!/bin/sh
# Start Ollama on 127.0.0.1:11434 and pull the rehearsal models from models.txt.
# Never installs anything by itself.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
RUN="$HERE/run"
mkdir -p "$RUN"

if ! command -v ollama >/dev/null 2>&1; then
  echo "ollama is not installed."
  echo "  macOS: brew install ollama"
  echo "  Linux: curl -fsSL https://ollama.com/install.sh | sh"
  exit 1
fi

if curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1; then
  echo "Ollama already answers on 127.0.0.1:11434; leaving it alone."
else
  OLLAMA_HOST=127.0.0.1:11434 nohup ollama serve >"$RUN/ollama.log" 2>&1 &
  echo $! >"$RUN/ollama.pid"
  i=0
  until curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -gt 30 ] && { echo "Ollama did not start; see $RUN/ollama.log"; exit 1; }
    sleep 1
  done
  echo "Ollama started (pid $(cat "$RUN/ollama.pid"))."
fi

grep '^ollama |' "$HERE/models.txt" | while IFS='|' read -r _ model _; do
  model=$(echo "$model" | tr -d ' ')
  echo "Pulling $model ..."
  ollama pull "$model"
done
echo "Ollama ready on http://127.0.0.1:11434"
