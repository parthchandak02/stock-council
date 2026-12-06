import logging
logging.basicConfig(level=logging.INFO)
from stock_council import ownership, universe
conn = universe.db()
only = {r[0] for r in conn.execute("SELECT isin FROM universe WHERE error IS NULL")}
print(ownership.refresh_detail(only=only, pause=1.0), flush=True)
print("yearly filled", universe.fill_yearly_from_cache(), flush=True)
