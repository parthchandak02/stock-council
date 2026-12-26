# Refreshing company numbers after a change to the formulas

The nightly job refreshes the 600 oldest companies per market, so a formula change reaches everyone in about a
week by itself. To fix chosen companies the same day, deploy first, then follow these steps.

Run them when no evening job is due: US 17:30 New York, India 20:15 Kolkata (each can take 2 hours).
Never run the two markets at once: Yahoo refuses a server that asks too fast.

    B=/srv/backups/stock-council; D=/srv/stock-council/data; DAY=$(date +%F)
    AS="sudo -u apps env SC_DATA_DIR=$D XDG_CACHE_HOME=/var/cache/stock-council"
    BIN=/srv/stock-council/.venv/bin/stock-council

## 1. Back up both databases (about 1.3 GB; the nightly backup leaves company numbers out)

    for d in us stock-council; do
      sudo -u apps sqlite3 $D/$d.db ".backup $B/before-refresh-$d-$DAY.db"
      sudo -u apps sqlite3 $B/before-refresh-$d-$DAY.db "PRAGMA integrity_check"      # must say ok
    done

## 2. List the companies: yearly accounts too old, or fewer than four quarters

    OLD=$(date -d '18 months ago' +%F)
    Q="SELECT u.symbol FROM universe u JOIN cache c ON c.key='fund:'||u.yahoo WHERE u.error IS NULL AND (
       json_extract(c.value,'\$.annual[0].fy_end')<'$OLD' OR (SELECT count(*) FROM json_each(c.value,'\$.quarters') q
       WHERE q.key<4 AND json_extract(q.value,'\$.net_profit') IS NOT NULL)<4)"
    for d in us stock-council; do sqlite3 "file:$D/$d.db?mode=ro" "$Q" > /tmp/refresh-$d.txt; done
    echo HCLTECH >> /tmp/refresh-stock-council.txt      # Dec 2026 only: its currency fix
    chmod 644 /tmp/refresh-*.txt; wc -l /tmp/refresh-*.txt

## 3. Try ten first, then the rest

    head -10 /tmp/refresh-us.txt > /tmp/ten.txt; chmod 644 /tmp/ten.txt
    $AS SC_MARKET=us $BIN universe --only /tmp/ten.txt          # stop here if several fail: Yahoo is refusing us
    $AS SC_MARKET=us $BIN universe --only /tmp/refresh-us.txt
    $AS $BIN universe --only /tmp/refresh-stock-council.txt

A company whose fetch fails keeps the numbers it had ("kept" in the output). Rerunning is safe.

## 4. Undo

Puts back company numbers only; runs, settings and orders made since stay as they are. Per database:

    sudo -u apps sqlite3 $D/us.db "ATTACH '$B/before-refresh-us-$DAY.db' AS b; BEGIN IMMEDIATE;
      DELETE FROM universe; INSERT INTO universe SELECT * FROM b.universe;
      DELETE FROM cache WHERE key LIKE 'fund:%' OR key LIKE 'secfin2:%';
      INSERT INTO cache SELECT * FROM b.cache WHERE key LIKE 'fund:%'; COMMIT;"

Then `git revert` the formula commits and deploy, or the nightly job brings the new numbers back.
Delete the two backup files after a week.
