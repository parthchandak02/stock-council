#!/usr/bin/env bash
# Local test copy of both sites on copies of the live data (ports 8398 India, 8399 US).
#   scripts/devcopy.sh start    copy the live databases, start both sites, print the data folder
#   scripts/devcopy.sh stop     stop both sites and delete the copy
#   scripts/devcopy.sh restart  stop, then start on a fresh copy
# One fixed folder, so cleanup never needs a computed path.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=/tmp/sc-devcopy

stop() {
  for p in 8398 8399; do
    pid=$(ss -ltnp | grep ":$p " | grep -o 'pid=[0-9]*' | cut -d= -f2 | head -1 || true)
    [ -n "$pid" ] && kill "$pid" || true
  done
  rm -rf /tmp/sc-devcopy
}

start() {
  mkdir -p "$DIR"
  sqlite3 /srv/stock-council/data/stock-council.db ".backup $DIR/stock-council.db"
  sqlite3 /srv/stock-council/data/us.db ".backup $DIR/us.db"
  cp /srv/stock-council/data/*.pkl "$DIR/" 2>/dev/null || true
  SC_DATA_DIR=$DIR SC_US_UPSTREAM=http://127.0.0.1:8399 nohup uv run uvicorn stock_council.web.app:app --port 8398 >"$DIR/in.log" 2>&1 &
  SC_DATA_DIR=$DIR SC_MARKET=us nohup uv run uvicorn stock_council.web.app:app --port 8399 >"$DIR/us.log" 2>&1 &
  for _ in $(seq 1 60); do
    curl -s -o /dev/null localhost:8398/ && curl -s -o /dev/null localhost:8399/ && { echo "up: $DIR"; return; }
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
