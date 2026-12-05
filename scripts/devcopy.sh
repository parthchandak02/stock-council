#!/usr/bin/env bash
# Local test copy of both sites on copies of the live data, on free ports picked at start.
#   scripts/devcopy.sh start    copy the live databases, start both sites, print their addresses
#   scripts/devcopy.sh stop     stop the sites this script started and delete the copy
#   scripts/devcopy.sh restart  stop, then start on a fresh copy
# One fixed folder (/tmp/sc-devcopy); ports and process ids are kept in it, so stop touches nothing else.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=/tmp/sc-devcopy

stop() {
  if [ -f /tmp/sc-devcopy/pids ]; then
    while read -r pid; do kill -- -"$pid" 2>/dev/null || true; done < /tmp/sc-devcopy/pids
  fi
  rm -rf /tmp/sc-devcopy
}

start() {
  mkdir -p "$DIR"
  sqlite3 /srv/stock-council/data/stock-council.db ".backup $DIR/stock-council.db"
  sqlite3 /srv/stock-council/data/us.db ".backup $DIR/us.db"
  cp /srv/stock-council/data/*.pkl "$DIR/" 2>/dev/null || true
  free() { python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'; }
  PIN=$(free); PUS=$(free)
  SC_DATA_DIR=$DIR SC_US_UPSTREAM=http://127.0.0.1:$PUS setsid nohup uv run uvicorn stock_council.web.app:app --port "$PIN" >"$DIR/in.log" 2>&1 &
  echo $! > "$DIR/pids"
  SC_DATA_DIR=$DIR SC_MARKET=us setsid nohup uv run uvicorn stock_council.web.app:app --port "$PUS" >"$DIR/us.log" 2>&1 &
  echo $! >> "$DIR/pids"
  echo "$PIN" > "$DIR/port"
  for _ in $(seq 1 60); do
    curl -s -o /dev/null "localhost:$PIN/" && curl -s -o /dev/null "localhost:$PUS/" && { echo "up: http://127.0.0.1:$PIN (data $DIR)"; return; }
    sleep 1
  done
  echo "sites did not start; see $DIR/*.log"; exit 1
}

case "${1:-}" in
  start) start ;;
  stop) stop; echo stopped ;;
  restart) stop; start ;;
  *) echo "usage: $0 start|stop|restart"; exit 2 ;;
esac
