#!/usr/bin/env bash
# Lance odds-watch et ouvre le navigateur.  ./run.sh   ou   ./run.sh --demo
cd "$(dirname "$0")" || exit 1
PORT=$(python3 -c "import json;print(json.load(open('config.json')).get('port',8765))")
( sleep 1.5; xdg-open "http://127.0.0.1:$PORT" >/dev/null 2>&1 ) &
exec python3 server.py "$@"
