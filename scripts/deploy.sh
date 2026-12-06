#!/usr/bin/env bash
# Deploy stock-council: checks on a copy of the live data first; any failure stops the deploy.
#   1. page sweep: every run, stock and Screener page renders, India and US
#   2. UX check (design-principles skill): phone + desktop, dark + light, clipping, tap sizes, flows
#   3. push, pull on the server, restart both sites, check them live
set -euo pipefail
cd "$(dirname "$0")/.."
TMP=$(mktemp -d /tmp/sc-deploy.XXXX)
# Test sites run on free ports picked now, and only the servers started here are stopped (4 Dec 2026: another
# project's dev server held 8399, the checks hit it, and the old cleanup stopped whatever held the ports).
free_port() { python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'; }
PIN=$(free_port); PUS=$(free_port)
PIDS=()
stop() { for pid in "${PIDS[@]:-}"; do [ -n "$pid" ] && kill -- -"$pid" 2>/dev/null || true; done; rm -rf "$TMP"; }
trap stop EXIT INT TERM HUP
find /tmp -maxdepth 1 -name "sc-deploy.*" -mmin +60 -exec rm -rf {} + 2>/dev/null || true   # copies left by a killed run
echo "copying data..."
sqlite3 /srv/stock-council/data/stock-council.db ".backup $TMP/stock-council.db"
sqlite3 /srv/stock-council/data/us.db ".backup $TMP/us.db"
cp /srv/stock-council/data/*.pkl "$TMP/" 2>/dev/null || true
SC_DATA_DIR=$TMP SC_US_UPSTREAM=http://127.0.0.1:$PUS setsid nohup uv run uvicorn stock_council.web.app:app --port "$PIN" >"$TMP/in.log" 2>&1 &
PIDS+=($!)
SC_DATA_DIR=$TMP SC_MARKET=us setsid nohup uv run uvicorn stock_council.web.app:app --port "$PUS" >"$TMP/us.log" 2>&1 &
PIDS+=($!)
for _ in $(seq 1 60); do
  curl -s -o /dev/null http://127.0.0.1:$PIN/ && curl -s -o /dev/null http://127.0.0.1:$PUS/ && break; sleep 1
done
curl -s -o /dev/null --max-time 120 http://127.0.0.1:$PIN/screener; curl -s -o /dev/null --max-time 120 http://127.0.0.1:$PUS/screener
node ~/.claude/skills/design-principles/scripts/ux-check.mjs --config ux-check.json --base http://127.0.0.1:$PIN
# the page sweep runs after the screenshots: it leaves the Screener on other screens, which would show up as
# changes against the live pictures
SC_DATA_DIR=$TMP uv run python scripts/page_sweep.py
SC_DATA_DIR=$TMP SC_MARKET=us uv run python scripts/page_sweep.py
# Pages that look different from what is live must be looked at by a person before they ship
# (28 Nov 2026: the Settings switch was stretched into a blob and every size check still passed).
if [ -d cook/stills/ux/changes ] && [ "${SC_REVIEWED:-}" != 1 ]; then
  echo "STOPPED: these pages look different from the live site. Open cook/stills/ux/changes/ (old left, new right),"
  echo "check every one, then run again with SC_REVIEWED=1."
  exit 1
fi
git push -q origin main
(cd /srv/stock-council && git pull -q --ff-only && uv sync -q)   # uv sync: new dependencies (pyhood, 6 Dec 2026)
# A check or screen started from the site runs inside the site: let it finish first (up to 6 min).
# The site also carries on any that a restart cuts off, so this only saves waiting.
for _ in $(seq 1 36); do
  busy=$(for d in stock-council us; do sqlite3 -readonly /srv/stock-council/data/$d.db "SELECT count(*) FROM runs WHERE status='running' AND kind IN ('on_demand','custom','manual') AND replace(substr(started,1,19),'T',' ') > datetime('now','-20 minutes')" 2>/dev/null || echo 0; done | awk '{s+=$1} END {print s+0}')
  [ "${busy:-0}" = 0 ] && break
  echo "waiting for $busy check(s) started from the site to finish..."; sleep 10
done
sudo systemctl restart stock-council-web stock-council-us-web
sleep 25
for u in / /screener /us/ /us/screener /settings; do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 120 "http://127.0.0.1:8306$u"); echo "live $u $code"
  [ "$code" = 200 ] || { echo "LIVE CHECK FAILED: $u"; exit 1; }
done
mkdir -p cook/stills/live && cp cook/stills/ux/*.png cook/stills/live/   # the new baseline: what is live now
echo "deployed $(git rev-parse --short HEAD)"
