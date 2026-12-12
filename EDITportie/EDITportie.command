#!/bin/zsh
set -eu
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
cd -- "$(dirname -- "$0")"
if curl -fsS --max-time 2 http://127.0.0.1:8613/health >/dev/null 2>&1; then
  open http://127.0.0.1:8613/
else
  exec python3 server.py --open
fi
