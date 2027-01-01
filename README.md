# StockBrief

Automated IDX (Bursa Efek Indonesia) morning stock screener, PNG chart vision analyst, EOD broker-summary feed integration, and conservative paper-trade win-rate tracker.

## Features

- **IDX Technical Screener (`main.py`)**: Scans IDX equities via TradingView for liquid bullish swing setups and high-risk gorengan radar candidates, fetches Google News ID headlines, computes pivot S/R zones, and runs Gemini or Groq vision analysis on 90-day mplfinance charts.
- **Pluggable EOD Broker-Summary Feed (`broker_feed.py`)**: Enriches watchlist stocks with end-of-day broker accumulation/distribution metrics (`BIG_ACC`, `ACC`, `NEUTRAL`, `DIST`, `BIG_DIST`), Top-3 net buy/sell concentration, volume-weighted Top-3 broker average buy price (`B.Avg`), foreign net flow (exact or broker-type proxy), and retail absorption warnings. Data is surfaced in:
  - Chart overlays (`B.Avg` dash-dot line + compact Acc/Dist pill badge)
  - Vision LLM prompts (guardrailed to prevent fabricating broker codes)
  - Telegram briefing blocks and photo captions
- **Paper-Trade Win-Rate Tracker (`paper_tracker.py` + `data/paper_trades.json`)**: Automatically logs actionable vision calls (`BUY_WATCH`, `WAIT_PULLBACK`, `SPECULATIVE_WATCH`), counts `PASS` calls separately without opening trades, and evaluates open/pending trades each run against subsequent IDX daily OHLCV bars via `yfinance`.
- **Intraday Watchlist Monitor (`watchlist_monitor.py` + `data/watchlist.json`)**: Lightweight, zero-LLM-cost midday (**12:15 WIB**) and pre-close (**15:35 WIB**) Telegram check for only the short list of tickers you hold (`HOLD`) or plan to enter (`WATCH`), plus optional auto-import of active paper trades. Uses a single TradingView POST (including IHSG + VWAP) with automatic `yfinance` fallback.

## Broker-Summary Feed Setup

By default `BROKER_SUMMARY_PROVIDER=auto` selects the first configured provider in this order:

| Provider | Required Env / Secret | Notes |
| --- | --- | --- |
| `indexalpha` | `INDEXALPHA_API_KEY` | Uses `POST /stocks/broker-summary/batch` (single-ticker fallback). Foreign batch endpoint is off by default (`BROKER_SUMMARY_FETCH_FOREIGN=false`) to preserve the free tier. |
| `invezgo` | `INVEZGO_API_KEY` | Uses `GET /analysis/summary/stock/{code}` (plus `investor=f` by default for exact foreign flow). |
| `stockbit` | `STOCKBIT_BEARER_TOKEN` | Unofficial `exodus.stockbit.com/marketdetectors/{code}` endpoint. Logs HTTP 401/403 cleanly if token expires or Cloudflare blocks it. |
| `custom` | `BROKER_SUMMARY_API_URL` | Supports `{code}`, `{from}`, `{to}` placeholders or query params (`ticker`, `from`, `to`). Optional `BROKER_SUMMARY_API_KEY`, `BROKER_SUMMARY_AUTH_HEADER` (`Authorization`), `BROKER_SUMMARY_AUTH_PREFIX` (`Bearer`). |
| `file` | `BROKER_SUMMARY_FILE` | Local `.json`, `.csv` (e.g. Index Alpha export), or directory of `{CODE}.json` / `{CODE}.csv`. |
| `none` | — | Disables broker feed cleanly. |

Optional configuration variables:

- `BROKER_SUMMARY_PROVIDER`: `auto` | `indexalpha` | `invezgo` | `stockbit` | `custom` | `file` | `none`
- `BROKER_SUMMARY_WINDOW_DAYS`: trading days to aggregate (default `1`)
- `BROKER_SUMMARY_MAX_TICKERS`: cap tickers per run (`0` = unlimited, default `0`)
- `BROKER_SUMMARY_MARKET`: `RG` (default), `NG`, `TN`, or `ALL`
- `BROKER_SUMMARY_FETCH_FOREIGN`: `true` / `false` (default `false` for `indexalpha`, `true` for `invezgo`)

Because StockBrief runs at 07:37 WIB and EOD broker data publishes after ~19:00 WIB, `latest_completed_idx_session` automatically requests the prior completed IDX trading day (skipping weekends and `BEI_HOLIDAYS_2027`) and falls back up to 2 prior sessions if an API returns empty data.

## GitHub Actions Configuration

Add these secrets and variables in your repository settings (`Settings -> Secrets and variables -> Actions`):

- **Secrets**: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `GEMINI_API_KEY` (or `GROQ_API_KEY`), plus any broker key (`INDEXALPHA_API_KEY`, `INVEZGO_API_KEY`, `STOCKBIT_BEARER_TOKEN`, `BROKER_SUMMARY_API_URL`, `BROKER_SUMMARY_API_KEY`).
- **Variables (optional)**: `BROKER_SUMMARY_PROVIDER`, `BROKER_SUMMARY_WINDOW_DAYS`, `BROKER_SUMMARY_MAX_TICKERS`, `BROKER_SUMMARY_FETCH_FOREIGN`.

The workflow in `.github/workflows/morning_brief.yml` has `permissions: contents: write` to commit updated `data/paper_trades.json` back after non-`dry_run` runs. Manual dispatch supports three modes: `full`, `evaluate_only`, and `dry_run`.

## Paper-Trade Methodology

- **Anti-lookahead**: Evaluation only processes OHLC bars strictly after `reference_bar_date` (`bar_date > reference_bar_date`).
- **Limit fill & expiry**: `PENDING_ENTRY` trades expire (`EXPIRED_NO_FILL`) if the stock opens at/below `stop_loss` before filling or fails to touch `entry_price` within `entry_expiry_days` (`3` for `WAIT_PULLBACK`, `min(2, entry_expiry_days)` for `BUY_WATCH`/`SPECULATIVE_WATCH`).
- **Conservative same-bar rule**: If both stop-loss and take-profit fall inside the same daily bar, stop-loss executes first. Gaps below stop exit at `open`.
- **Scaled exits**: 50% locks at `TP1` (moving stop on remaining 50% to breakeven `fill_price`); remaining 50% exits at `TP2`, breakeven stop, or `max_hold_days` close (`10` for `BULLISH`, `5` for `GORENGAN`).
- **Fees**: `PAPER_FEE_ROUNDTRIP_PCT` (default `0.40%` round-trip IDX fee) is deducted from net PnL and R-multiple.

Optional tracker env vars:

- `PAPER_TRADES_PATH` (default `data/paper_trades.json`)
- `PAPER_MAX_HOLD_BULLISH` (default `10`)
- `PAPER_MAX_HOLD_GORENGAN` (default `5`)
- `PAPER_ENTRY_EXPIRY_DAYS` (default `3`)
- `PAPER_FEE_ROUNDTRIP_PCT` (default `0.40`)

## Intraday Watchlist Monitor (12:15 / 15:35 WIB)

The lightweight monitor in `watchlist_monitor.py` skips full-market scanning, chart rendering, and LLM calls. Its dedicated workflow (`.github/workflows/watchlist_monitor.yml`) installs only `requests`, `yfinance`, and `pandas`, and runs on weekdays at:

- **`15 5 * * 1-5`** (12:15 WIB — post-Session 1 / midday break)
- **`35 8 * * 1-5`** (15:35 WIB — pre-close check before 15:50 pre-closing)

Configure tickers in `data/watchlist.json`:

```json
{
  "version": 1,
  "include_active_paper_trades": true,
  "alert_only": false,
  "near_threshold_pct": 2.0,
  "items": [
    {
      "code": "BBCA",
      "role": "HOLD",
      "avg_price": 6000,
      "stop_loss": 5800,
      "tp1": 6300,
      "tp2": 6600,
      "lots": 10,
      "notes": "Core swing"
    },
    {
      "code": "BBRI",
      "role": "WATCH",
      "entry_price": 3000,
      "stop_loss": 2880,
      "tp1": 3200,
      "tp2": 3400,
      "notes": "Wait pullback to S1"
    }
  ]
}
```

- When `include_active_paper_trades` is `true`, active trades from `data/paper_trades.json` are automatically monitored (`OPEN` → `HOLD`, `PENDING_ENTRY` → `WATCH`); manual entries in `data/watchlist.json` take precedence.
- Set `alert_only: true` (or GitHub variable `WATCHLIST_ALERT_ONLY=true`) to receive Telegram messages only when a `CRITICAL`, `ACTION`, or `WATCH` alert fires.
- Optional override via GitHub variable `WATCHLIST_TICKERS` or `workflow_dispatch` input `tickers` (format: `CODE:ROLE:AVG_OR_ENTRY:SL:TP1:TP2`, comma-separated).

## Local & CLI Usage

```bash
pip install -r requirements.txt

# Paper-trade tracker CLI
python paper_tracker.py update --ledger data/paper_trades.json
python paper_tracker.py report --ledger data/paper_trades.json --format text
python paper_tracker.py report --format markdown --group BULLISH
python paper_tracker.py history --status OPEN --limit 20

# Watchlist monitor CLI
python watchlist_monitor.py add BBCA --role HOLD --avg 6000 --sl 5800 --tp1 6300 --tp2 6600 --lots 10 --notes "Core"
python watchlist_monitor.py list
python watchlist_monitor.py remove BBCA
python watchlist_monitor.py run --session auto --dry-run
python watchlist_monitor.py run --tickers BBCA:WATCH:6000:5800:6300 --dry-run

# Main runner flags
python main.py --dry-run --no-save-trades
python main.py --evaluate-only --dry-run --no-save-trades
python main.py --no-broker-feed --dry-run
python main.py --watchlist-monitor --dry-run
```

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
