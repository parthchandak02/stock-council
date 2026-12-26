# stock-council

A daily Indian stock screen with a council of AI analysts.

Every evening after the market closes it:

1. **Screens** every NSE and BSE company for volume shocks: 1-week average volume above 6× the 1-year average, then market cap > ₹500 Cr, P/E < 40, ROE > 12%, debt/equity < 1 (Screener.in definitions, rebuilt from free official data).
2. **Builds a fact sheet** for each hit from official sources: NSE/BSE daily files (price, volume, delivery %), NSE shareholding and pledge filings, and company financials. Cash-flow quality, working-capital days, holdings trend, pledge, technicals and ratios are computed, not guessed.
3. **Asks a council** of seven AI models (via OpenRouter) to judge the same fact sheet plus one shared news search, then counts the votes: Buy / Hold / Sell, how many agree, average score.
4. **Emails** a short table and keeps every call so accuracy can be measured later.

The **Ideas** page does the same for any idea: type a sector, a theme ("cybersecurity ETF"), a company or a sentence, for India, the US or both. It lists the matching stocks and ETFs with their numbers and which screens each stock passes; tick up to 10 to ask the council.

Not investment advice.

## Run it

```bash
uv sync
uv run stock-council update        # first run downloads ~1 year of NSE/BSE files
uv run stock-council screen        # today's list
uv run stock-council sheet HITECH  # one fact sheet
```

Secrets come only from the environment (`OPENROUTER_API_KEY`, Cloudflare email settings); see `src/stock_council/mailer.py`.

## Robinhood orders (US site)

US stock and company pages have an "Order on Robinhood" panel: choose buy or sell, limit or market, shares and price, then **Preview order**. Preview only reads from Robinhood (quote, buying power, what you hold) and lists anything that blocks the order. To place it you type the order back (`BUY 10 AAPL`).

- **Dry run is the default.** Placing then only logs the order on the page. Nothing goes to Robinhood until Settings → Robinhood → Live orders is switched on, which needs the order PIN. Each live order also asks for the PIN.
- **Daily limit** (default $1,000) on the dollar value of live orders placed from the site in one New York day.
- Five wrong PINs switch live orders off and lock them. To unlock: `stock-council robinhood unlock`. Other commands: `robinhood status`, `robinhood dry` (live off), `robinhood logout`.
- Log in from Settings. Your password goes to Robinhood only and isn't stored, and Robinhood asks you to tap Approve in its app. The site keeps its own login at `DATA_DIR/robinhood/session.json` (0600) and renews it every day.
- Robinhood has no official stock-trading API. This uses [pyhood](https://pypi.org/project/pyhood/), which talks to the API the Robinhood website uses, so it can break if Robinhood changes that API.
