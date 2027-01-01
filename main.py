import base64
import html
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import mplfinance as mpf
import pandas as pd
import requests
import yfinance as yf

# ---- Main Bullish Scanner Settings ----
MIN_PRICE = 100                     # Skip stocks below Rp 100
MIN_VALUE_TRADED = 5_000_000_000    # Min Rp 5B daily value (close * volume)
MIN_MARKET_CAP = 500_000_000_000    # Min Rp 500B market cap
TOP_BULLISH = 5                     # Max bullish charts sent & PNG-analyzed

# ---- Gorengan Radar Settings (ALL kept) ----
GOR_MIN_PRICE = 15                  # Matches IDX Rp 15+ tier
GOR_MIN_VALUE = 1_000_000_000       # Min Rp 1B daily value
GOR_MAX_MCAP = 5_000_000_000_000    # Below Rp 5T (small / second / third liners)
TOP_GORENGAN = 3                    # Top active gorengan charted & PNG-analyzed

# ---- S/R Pivot & News Settings ----
SR_PIVOT_WINDOW = 3                 # Bars on each side to confirm a swing pivot
SR_LOOKBACK_BARS = 250              # ~1 trading year of daily bars
MARKET_NEWS_LIMIT = 5
TICKER_NEWS_LIMIT = 2
SKIP_BEI_HOLIDAYS_ON_CRON = True    # Manual "Run workflow" always runs

# BEI 2027 weekday holiday dates
BEI_HOLIDAYS_2027 = {
    "2027-01-01", "2027-01-05",
    "2027-02-05",
    "2027-03-08", "2027-03-09", "2027-03-10", "2027-03-11",
    "2027-03-12", "2027-03-15", "2027-03-25", "2027-03-26",
    "2027-05-06", "2027-05-17", "2027-05-18", "2027-05-19", "2027-05-20",
    "2027-06-01",
    "2027-08-17",
    "2027-12-24", "2027-12-31",
}

TV_SCAN_URL = "https://scanner.tradingview.com/indonesia/scan"
TV_COLUMNS = [
    "name", "close", "change", "volume", "average_volume_30d_calc",
    "relative_volume_10d_calc", "market_cap_basic", "price_earnings_ttm",
    "Perf.W", "Perf.1M", "EMA20", "EMA50", "RSI", "MACD.macd", "MACD.signal",
    "Stoch.K", "Stoch.D", "Stoch.K[1]", "Stoch.D[1]",
    "ADX", "ADX+DI", "ADX-DI", "BB.upper", "BB.lower", "ATR",
]

GROQ_TEXT_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
GROQ_VISION_MODEL = "qwen/qwen3.8-27b"
GROQ_VISION_SLEEP_SEC = 25
GEMINI_VISION_MODEL = "gemini-4-neon"

TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
USE_GEMINI = bool(GEMINI_API_KEY)
WIB = timezone(timedelta(hours=7))

STOCH_LABELS = {
    "BULL_CROSS_OS": "Bullish Cross (OS)",
    "BULL_CROSS": "Bullish Cross",
    "BULL_CROSS_OB": "Bullish Cross (OB)",
    "BEAR_CROSS_OB": "Bearish Cross (OB)",
    "BEAR_CROSS": "Bearish Cross",
    "BEAR_CROSS_OS": "Bearish Cross (OS)",
    "K>D": "K > D",
    "K<D": "K < D",
    "n/a": "n/a",
}

PHASE_LABELS = {
    "EARLY_SPIKE": "Early Spike",
    "ACTIVE_WATCH": "Active Watch",
    "HIGH_CHASE_UMA_RISK": "High Chase / UMA Risk",
    "DUMP_WARNING": "Dump Warning",
}

VERDICT_LABELS = {
    "BUY_WATCH": "BUY WATCH",
    "WAIT_PULLBACK": "WAIT PULLBACK",
    "SPECULATIVE_WATCH": "SPECULATIVE WATCH",
    "PASS": "PASS",
}

VISION_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {
            "type": "string",
            "enum": ["BUY_WATCH", "WAIT_PULLBACK", "SPECULATIVE_WATCH", "PASS"],
        },
        "conviction": {"type": "integer"},
        "candle_pattern": {"type": "string"},
        "png_read": {"type": "string"},
        "catalyst_risk": {"type": "string"},
        "entry_price": {"type": "number"},
        "stop_loss": {"type": "number"},
        "tp1": {"type": "number"},
        "tp2": {"type": "number"},
    },
    "required": [
        "verdict", "conviction", "candle_pattern", "png_read",
        "catalyst_risk", "entry_price", "stop_loss", "tp1", "tp2",
    ],
}


def esc(val) -> str:
    return html.escape(str(val))


def clip(text: str, max_len: int = 110) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= max_len else text[: max_len - 1].rstrip() + "…"


def fmt_rp(val) -> str:
    return "n/a" if val is None else f"Rp {val:,.0f}"


def fmt_num(val, dec: int = 0) -> str:
    return "n/a" if val is None else f"{val:,.{dec}f}"


def idx_tick(price: float) -> int:
    if price < 200:
        return 1
    if price < 500:
        return 2
    if price < 2000:
        return 5
    if price < 5000:
        return 10
    return 25


def round_idx_tick(price) -> int:
    try:
        p = float(price)
    except (TypeError, ValueError):
        return 0
    if p <= 0:
        return 0
    tick = idx_tick(p)
    return max(tick, int(round(p / tick) * tick))


def parse_json_obj(raw: str) -> dict:
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return {}
    try:
        obj = json.loads(raw[start : end + 1])
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        return {}


def is_ticker_mentioned(headline: str, code: str) -> bool:
    body = re.sub(r"\s*\([^)]*\)\s*$", "", headline)
    return bool(re.search(rf"\b{re.escape(code)}\b", body))


def format_zones_line(item: dict) -> str:
    sups = item.get("nearest_supports") or []
    ress = item.get("nearest_resistances") or []
    if sups or ress:
        s_txt = ", ".join(f"S{i+1} {fmt_rp(z['price'])} ({z['touches']}x)" for i, z in enumerate(sups[:2])) or "n/a"
        r_txt = ", ".join(f"R{i+1} {fmt_rp(z['price'])} ({z['touches']}x)" for i, z in enumerate(ress[:2])) or "n/a"
        return f"Zones: {s_txt}  •  {r_txt}"
    return f"Levels (20D): Sup {fmt_rp(item.get('support_20d'))}  •  Res {fmt_rp(item.get('resistance_20d'))}"


def compute_sr_levels(
    df: pd.DataFrame,
    close_price: float,
    window: int = SR_PIVOT_WINDOW,
) -> dict:
    hist = df.tail(SR_LOOKBACK_BARS).copy()
    highs = hist["High"].to_numpy(dtype=float)
    lows = hist["Low"].to_numpy(dtype=float)
    n = len(hist)

    pivots: list[float] = []
    if n >= 2 * window + 1:
        for i in range(window, n - window):
            hi, lo = highs[i], lows[i]
            if all(hi > highs[j] for j in range(i - window, i)) and all(
                hi >= highs[j] for j in range(i + 1, i + window + 1)
            ):
                pivots.append(float(hi))
            if all(lo < lows[j] for j in range(i - window, i)) and all(
                lo <= lows[j] for j in range(i + 1, i + window + 1)
            ):
                pivots.append(float(lo))

    groups: list[list[float]] = []
    for p in sorted(pivots):
        if p <= 0:
            continue
        if groups:
            avg = sum(groups[-1]) / len(groups[-1])
            tol = max(0.02, (idx_tick(p) * 1.5) / p)
            if abs(p - avg) / p <= tol:
                groups[-1].append(p)
                continue
        groups.append([p])

    merged: dict[int, int] = {}
    for g in groups:
        zp = round_idx_tick(sum(g) / len(g))
        if zp > 0:
            merged[zp] = merged.get(zp, 0) + len(g)

    zones = [{"price": p, "touches": t} for p, t in merged.items()]
    supports = sorted(
        [z for z in zones if z["price"] < close_price * 0.99],
        key=lambda z: close_price - z["price"],
    )[:3]
    resistances = sorted(
        [z for z in zones if z["price"] > close_price * 1.01],
        key=lambda z: z["price"] - close_price,
    )[:3]

    return {
        "nearest_supports": supports,
        "nearest_resistances": resistances,
        "support_20d": round(float(df["Low"].tail(20).min()), 2),
        "resistance_20d": round(float(df["High"].tail(20).max()), 2),
        "support_90d": round(float(df["Low"].tail(90).min()), 2),
        "resistance_90d": round(float(df["High"].tail(90).max()), 2),
    }


def fetch_google_news_id(query: str, limit: int = 3) -> list[str]:
    url = (
        "https://news.google.com/rss/search?q="
        + quote(query, safe="")
        + "&hl=id&gl=ID&ceid=ID:id"
    )
    try:
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        items = []
        for node in root.iter("item"):
            raw_title = (node.findtext("title") or "").strip()
            source_el = node.find("source")
            publisher = source_el.text.strip() if source_el is not None and source_el.text else ""
            if publisher and raw_title.endswith(f" - {publisher}"):
                title = raw_title[: -(len(publisher) + 3)].strip()
            else:
                title = raw_title
            if not title:
                continue
            title = title[:120]
            items.append(f"{title} ({publisher})" if publisher else title)
            if len(items) >= limit:
                break
        return items
    except Exception as e:
        print(f"News fetch skipped for '{query}': {e}", flush=True)
        return []


def scan_all_idx() -> tuple[list[dict], list[dict], list[dict], dict]:
    payload = {
        "filter": [],
        "columns": TV_COLUMNS,
        "sort": {"sortBy": "volume", "sortOrder": "desc"},
        "range": [0, 1500],
    }
    print("Scanning full IDX market via TradingView...", flush=True)
    resp = requests.post(
        TV_SCAN_URL,
        json=payload,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=30,
    )
    resp.raise_for_status()
    rows = resp.json().get("data", [])

    regular_candidates = []
    gorengan_candidates = []
    bullish_cnt = neutral_cnt = bearish_cnt = 0
    total_equities = 0

    for row in rows:
        raw_sym = row.get("s", "")
        if not raw_sym.startswith("IDX:"):
            continue
        vals = dict(zip(TV_COLUMNS, row.get("d", [])))
        code = (vals.get("name") or raw_sym.split(":", 1)[1]).strip().upper()
        if len(code) != 4 or not code.isalpha():
            continue
        total_equities += 1

        close = vals.get("close")
        volume = vals.get("volume")
        ema20 = vals.get("EMA20")
        ema50 = vals.get("EMA50")
        rsi = vals.get("RSI")
        macd = vals.get("MACD.macd")
        signal = vals.get("MACD.signal")
        if None in (close, volume, ema20, ema50, rsi, macd, signal):
            continue

        val_traded = float(close * volume)
        change_pct = float(vals.get("change") or 0.0)
        rel_vol = vals.get("relative_volume_10d_calc")
        rel_vol_f = float(rel_vol) if rel_vol is not None else 1.0
        mcap = vals.get("market_cap_basic")
        mcap_f = float(mcap) if mcap is not None and mcap > 0 else None
        pe = vals.get("price_earnings_ttm")
        pe_r = round(float(pe), 1) if pe is not None else None
        perf_w = float(vals.get("Perf.W") or 0.0)
        perf_1m = float(vals.get("Perf.1M") or 0.0)

        sk = vals.get("Stoch.K")
        sd = vals.get("Stoch.D")
        sk_prev = vals.get("Stoch.K[1]")
        sd_prev = vals.get("Stoch.D[1]")
        adx = vals.get("ADX")
        di_plus = vals.get("ADX+DI")
        di_minus = vals.get("ADX-DI")
        bb_upper = vals.get("BB.upper")
        bb_lower = vals.get("BB.lower")
        atr = vals.get("ATR")
        atr_pct = round(float((atr / close) * 100), 2) if atr is not None and close > 0 else None
        bb_pct_b = (
            round(float((close - bb_lower) / (bb_upper - bb_lower)), 2)
            if None not in (bb_upper, bb_lower) and bb_upper > bb_lower
            else None
        )

        score = 0
        reasons = []
        if close > ema20 > ema50:
            score += 2
            reasons.append("Uptrend (Close>EMA20>EMA50)")
        elif close < ema20 < ema50:
            score -= 2
            reasons.append("Downtrend (Close<EMA20<EMA50)")

        if macd > signal:
            score += 1
            reasons.append("MACD>Signal")
        elif macd < signal:
            score -= 1
            reasons.append("MACD<Signal")

        if 45 <= rsi <= 68:
            score += 1
            reasons.append("RSI healthy")
        elif rsi > 72:
            reasons.append("RSI overbought (>72)")
        elif rsi < 30:
            reasons.append("RSI oversold (<30)")

        stoch_state = "n/a"
        if None not in (sk, sd, sk_prev, sd_prev):
            if sk_prev <= sd_prev and sk > sd:
                if sk_prev < 30:
                    score += 2
                    stoch_state = "BULL_CROSS_OS"
                    reasons.append(f"Stoch bull cross OS (K{sk:.0f}>D{sd:.0f})")
                elif sk < 80:
                    score += 1
                    stoch_state = "BULL_CROSS"
                    reasons.append(f"Stoch bull cross (K{sk:.0f}>D{sd:.0f})")
                else:
                    stoch_state = "BULL_CROSS_OB"
            elif sk_prev >= sd_prev and sk < sd:
                if sk_prev > 70:
                    score -= 2
                    stoch_state = "BEAR_CROSS_OB"
                    reasons.append(f"Stoch bear cross OB (K{sk:.0f}<D{sd:.0f})")
                elif sk > 20:
                    score -= 1
                    stoch_state = "BEAR_CROSS"
                    reasons.append(f"Stoch bear cross (K{sk:.0f}<D{sd:.0f})")
                else:
                    stoch_state = "BEAR_CROSS_OS"
            else:
                stoch_state = "K>D" if sk > sd else "K<D"
            if sk >= 80:
                reasons.append(f"Stoch OB ({sk:.0f})")
            elif sk <= 20:
                reasons.append(f"Stoch OS ({sk:.0f})")

        if rel_vol_f >= 1.5:
            if change_pct > 0:
                score += 1
                reasons.append(f"HighVol buy ({rel_vol_f:.1f}x)")
            elif change_pct < 0:
                score -= 1
                reasons.append(f"HighVol sell ({rel_vol_f:.1f}x)")

        regime = "n/a"
        if None not in (adx, di_plus, di_minus):
            if adx >= 25:
                regime = "Strong Uptrend" if di_plus > di_minus else "Strong Downtrend"
            elif adx < 20:
                regime = "Sideways/Range"
            else:
                regime = "Developing Trend"

        base_entry = {
            "ticker": f"{code}.JK",
            "code": code,
            "close": round(float(close), 2),
            "change_pct": round(change_pct, 2),
            "perf_w_pct": round(perf_w, 2),
            "perf_1m_pct": round(perf_1m, 2),
            "val_b": round(val_traded / 1e9, 2),
            "mcap_b": round(mcap_f / 1e9, 1) if mcap_f is not None else None,
            "pe_ttm": pe_r,
            "ema20": round(float(ema20), 2),
            "ema50": round(float(ema50), 2),
            "rsi14": round(float(rsi), 1),
            "stoch_k": round(float(sk), 1) if sk is not None else None,
            "stoch_d": round(float(sd), 1) if sd is not None else None,
            "stoch_state": stoch_state,
            "adx": round(float(adx), 1) if adx is not None else None,
            "regime": regime,
            "bb_pct_b": bb_pct_b,
            "atr_pct": atr_pct,
            "rel_vol_10d": round(rel_vol_f, 2),
            "score": score,
            "signals": reasons,
        }

        if (
            close >= MIN_PRICE
            and val_traded >= MIN_VALUE_TRADED
            and (mcap_f is None or mcap_f >= MIN_MARKET_CAP)
        ):
            if score >= 3:
                bias = "BULLISH"
                bullish_cnt +=
