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

# BEI 2027 weekday holiday dates (Peng-00169/BEI.POP/09-2026)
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
    "name",
    "close",
    "change",
    "volume",
    "average_volume_30d_calc",
    "relative_volume_10d_calc",
    "market_cap_basic",
    "price_earnings_ttm",
    "Perf.W",
    "Perf.1M",
    "EMA20",
    "EMA50",
    "RSI",
    "MACD.macd",
    "MACD.signal",
    "Stoch.K",
    "Stoch.D",
    "Stoch.K[1]",
    "Stoch.D[1]",
    "ADX",
    "ADX+DI",
    "ADX-DI",
    "BB.upper",
    "BB.lower",
    "ATR",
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
    # Strip trailing " (Publisher)" so publisher names don't trigger matches
    body = re.sub(r"\s*\([^)]*\)\s*$", "", headline)
    # Case-sensitive whole-word match prevents "Fire" matching "FIRE.JK"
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
            hi = highs[i]
            lo = lows[i]
            if all(hi > highs[j] for j in range(i - window, i)) and all(
                hi >= highs[j] for j in range(i + 1, i + window + 1)
            ):
                pivots.append(float(hi))
            if all(lo < lows[j] for j in range(i - window, i)) and all(
                lo <= lows[j] for j in range(i + 1, i + window + 1)
            ):
                pivots.append(float(lo))

    # Cluster nearby pivot touches into structural S/R zones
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

    # Round to IDX tick and merge any duplicates after rounding
    merged: dict[int, int] = {}
    for g in groups:
        zp = round_idx_tick(sum(g) / len(g))
        if zp > 0:
            merged[zp] = merged.get(zp, 0) + len(g)

    zones = [{"price": p, "touches": t} for p, t in merged.items()]

    # Split relative to close (>=1% away so S1/R1 aren't on top of the current candle)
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
                bullish_cnt += 1
            elif score <= -3:
                bias = "BEARISH"
                bearish_cnt += 1
            else:
                bias = "NEUTRAL"
                neutral_cnt += 1
            regular_candidates.append(dict(base_entry, bias=bias))

        if (
            close >= GOR_MIN_PRICE
            and val_traded >= GOR_MIN_VALUE
            and (mcap_f is None or mcap_f < GOR_MAX_MCAP)
        ):
            turnover_pct = (val_traded / mcap_f * 100) if mcap_f else None
            g_score = 0
            g_flags = []

            if rel_vol_f >= 2.5:
                g_score += 2
                g_flags.append(f"Vol spike {rel_vol_f:.1f}x")
            elif rel_vol_f >= 1.8:
                g_score += 1
                g_flags.append(f"Elevated vol {rel_vol_f:.1f}x")

            if turnover_pct is not None:
                if turnover_pct >= 1.0:
                    g_score += 2
                    g_flags.append(f"High turnover {turnover_pct:.2f}% mcap")
                elif turnover_pct >= 0.5:
                    g_score += 1
                    g_flags.append(f"Turnover {turnover_pct:.2f}% mcap")

            if abs(change_pct) >= 10:
                g_score += 2
                g_flags.append(f"Extreme move {change_pct:+.1f}%")
            elif abs(change_pct) >= 5:
                g_score += 1
                g_flags.append(f"Sharp move {change_pct:+.1f}%")

            if perf_w >= 15:
                g_score += 1
                g_flags.append(f"Weekly surge {perf_w:+.1f}%")

            if mcap_f is not None and mcap_f < 500_000_000_000:
                g_score += 2
                g_flags.append(f"Micro-cap Rp {mcap_f / 1e9:.0f}B")
            elif mcap_f is not None and mcap_f < 1_000_000_000_000:
                g_score += 1
                g_flags.append(f"Small-cap Rp {mcap_f / 1e9:.0f}B")

            if atr_pct is not None and atr_pct >= 5.0:
                g_score += 1
                g_flags.append(f"High ATR {atr_pct:.1f}%")

            if pe_r is None or pe_r < 0 or pe_r > 50:
                g_flags.append("Rich/no P/E")

            if g_score >= 4 and (rel_vol_f >= 1.8 or abs(change_pct) >= 5 or (turnover_pct or 0) >= 0.5):
                if change_pct <= -4 and rel_vol_f >= 1.8:
                    phase = "DUMP_WARNING"
                elif change_pct >= 15 or perf_w >= 25 or rsi >= 78:
                    phase = "HIGH_CHASE_UMA_RISK"
                elif change_pct >= 2 and rsi < 72:
                    phase = "EARLY_SPIKE"
                else:
                    phase = "ACTIVE_WATCH"

                gorengan_candidates.append(
                    dict(
                        base_entry,
                        bias="GORENGAN",
                        gorengan_score=g_score,
                        gorengan_phase=phase,
                        turnover_pct_mcap=round(turnover_pct, 2) if turnover_pct is not None else None,
                        g_flags=g_flags,
                    )
                )

    bullish = sorted(
        [c for c in regular_candidates if c["bias"] == "BULLISH"],
        key=lambda x: (x["score"], x["rel_vol_10d"], x["val_b"]),
        reverse=True,
    )[:TOP_BULLISH]

    bearish_summary = [
        {"ticker": c["ticker"], "close": c["close"], "chg": c["change_pct"], "score": c["score"]}
        for c in sorted(
            [c for c in regular_candidates if c["bias"] == "BEARISH"],
            key=lambda x: (x["score"], -x["rel_vol_10d"]),
        )[:3]
    ]

    breadth = {
        "total_idx_equities_seen": total_equities,
        "regular_passed_filter": len(regular_candidates),
        "bullish_count": bullish_cnt,
        "neutral_count": neutral_cnt,
        "bearish_count": bearish_cnt,
        "gorengan_flagged_count": len(gorengan_candidates),
        "top_bearish_text_only": bearish_summary,
    }
    return bullish, gorengan_candidates, bearish_summary, breadth


def prepare_chart_data(item: dict) -> tuple[dict, pd.DataFrame | None]:
    ticker = item["ticker"]
    print(f"Fetching chart data for {ticker}...", flush=True)
    try:
        df = yf.download(
            ticker,
            period="1y",
            interval="1d",
            auto_adjust=True,
            multi_level_index=False,
            progress=False,
        )
        if df is None or df.empty or len(df) < 55:
            return item, None
        df = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
        if len(df) < 30:
            return item, None

        close = df["Close"]
        sma20 = close.rolling(20).mean()
        std20 = close.rolling(20).std()
        df["BB_UP"] = sma20 + 2 * std20
        df["BB_LOW"] = sma20 - 2 * std20

        low14 = df["Low"].rolling(14).min()
        high14 = df["High"].rolling(14).max()
        raw_k = 100 * (close - low14) / (high14 - low14).replace(0, float("nan"))
        df["STOCH_K"] = raw_k.rolling(3).mean()
        df["STOCH_D"] = df["STOCH_K"].rolling(3).mean()

        delta = close.diff()
        gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
        rs = gain / loss.replace(0, 1e-10)
        df["RSI14"] = 100 - (100 / (1 + rs))

        chart_close = float(df["Close"].iloc[-1])
        item["last_date"] = str(df.index[-1].date())
        item["chart_close"] = round(chart_close, 2)
        sr = compute_sr_levels(df, chart_close, window=SR_PIVOT_WINDOW)
        item.update(sr)
        return item, df
    except Exception as e:
        print(f"Data fetch skipped for {ticker}: {e}", flush=True)
        return item, None


def spread_label_ys(
    levels: list[tuple[str, float, str]],
    y_lo: float,
    y_hi: float,
    gap_frac: float = 0.068,
) -> list[tuple[str, float, float, str]]:
    y_span = max(y_hi - y_lo, 1e-6)
    min_gap = y_span * gap_frac
    ordered = sorted(levels, key=lambda x: x[1])
    placed = []
    for lbl, true_y, col in ordered:
        ty = true_y
        if placed and ty - placed[-1][2] < min_gap:
            ty = placed[-1][2] + min_gap
        placed.append([lbl, true_y, ty, col])

    top_cap = y_hi - y_span * 0.035
    bot_cap = y_lo + y_span * 0.035
    if placed and placed[-1][2] > top_cap:
        shift = placed[-1][2] - top_cap
        for p in placed:
            p[2] -= shift
    if placed and placed[0][2] < bot_cap:
        shift = bot_cap - placed[0][2]
        for p in placed:
            p[2] += shift
    return [(p[0], p[1], p[2], p[3]) for p in placed]


def render_chart_png(
    df: pd.DataFrame,
    item: dict,
    out_path: str,
    plan: dict | None = None,
) -> str | None:
    ticker = item["ticker"]
    sup20 = float(item["support_20d"])
    res20 = float(item["resistance_20d"])
    sups = item.get("nearest_supports") or []
    ress = item.get("nearest_resistances") or []
    tail = df.tail(90)
    os.makedirs("charts", exist_ok=True)
    tag = "GORENGAN" if item.get("bias") == "GORENGAN" else "BULLISH"

    addplots = []
    panel_ratios = [5.6, 1.5]
    next_panel = 2

    if tail["BB_UP"].notna().all() and tail["BB_LOW"].notna().all():
        addplots.extend([
            mpf.make_addplot(tail["BB_UP"], panel=0, color="gray", linestyle=":", width=0.8),
            mpf.make_addplot(tail["BB_LOW"], panel=0, color="gray", linestyle=":", width=0.8),
        ])

    if tail["STOCH_K"].notna().sum() >= 10 and tail["STOCH_D"].notna().sum() >= 10:
        p = next_panel
        next_panel += 1
        panel_ratios.append(1.8)
        addplots.extend([
            mpf.make_addplot(tail["STOCH_K"], panel=p, color="tab:blue", width=1.1, ylabel="Stoch", ylim=(0, 100), secondary_y=False),
            mpf.make_addplot(tail["STOCH_D"], panel=p, color="tab:orange", width=1.1, secondary_y=False),
            mpf.make_addplot(pd.Series(80, index=tail.index), panel=p, color="tab:red", linestyle="--", width=0.7, secondary_y=False),
            mpf.make_addplot(pd.Series(20, index=tail.index), panel=p, color="tab:green", linestyle="--", width=0.7, secondary_y=False),
        ])

    if tail["RSI14"].notna().sum() >= 10:
        p = next_panel
        next_panel += 1
        panel_ratios.append(1.6)
        addplots.extend([
            mpf.make_addplot(tail["RSI14"], panel=p, color="tab:purple", width=1.1, ylabel="RSI", ylim=(0, 100), secondary_y=False),
            mpf.make_addplot(pd.Series(70, index=tail.index), panel=p, color="tab:red", linestyle="--", width=0.7, secondary_y=False),
            mpf.make_addplot(pd.Series(30, index=tail.index), panel=p, color="tab:green", linestyle="--", width=0.7, secondary_y=False),
        ])

    plot_kwargs = dict(
        type="candle",
        mav=(20, 50),
        volume=True,
        style="yahoo",
        figsize=(12, 8.2),
        title="",
        returnfig=True,
    )
    if tail["BB_UP"].notna().all() and tail["BB_LOW"].notna().all():
        plot_kwargs["fill_between"] = dict(
            y1=tail["BB_LOW"].values,
            y2=tail["BB_UP"].values,
            color="gray",
            alpha=0.10,
        )
    if addplots:
        plot_kwargs["addplot"] = addplots
        plot_kwargs["panel_ratios"] = tuple(panel_ratios)

    fig = None
    try:
        fig, axlist = mpf.plot(tail, **plot_kwargs)
        ax_price = axlist[0]
        x0, x1 = ax_price.get_xlim()
        y0, y1 = ax_price.get_ylim()
        last_x = len(tail) - 1

        title_str = f"[{tag}] {ticker}  •  90D Daily (EMA20/50 · BB · Pivot S/R · Stoch · RSI)"
        banner_str = ""
        banner_bg = "#f1f5f9"
        banner_fg = "#1e293b"
        banner_edge = "#cbd5e1"

        has_plan = bool(
            plan
            and plan.get("verdict") != "PASS"
            and plan.get("entry_price")
            and plan.get("stop_loss")
            and plan.get("tp1")
            and plan.get("tp2")
        )

        # Determine vertical bounds first
        if has_plan:
            entry = int(plan["entry_price"])
            cl = int(plan["stop_loss"])
            tp1 = int(plan["tp1"])
            tp2 = int(plan["tp2"])
            y_lo = min(y0, cl)
            y_hi = max(y1, tp2)
            pad = max((y_hi - y_lo) * 0.09, 1.0)
        else:
            y_lo = min(y0, sup20)
            y_hi = max(y1, res20)
            # Gently include nearby S1/R1 if close to 90D range (within 15%)
            y_span_base = max(y_hi - y_lo, 1.0)
            if sups and y_lo - sups[0]["price"] <= y_span_base * 0.15:
                y_lo = min(y_lo, sups[0]["price"])
            if ress and ress[0]["price"] - y_hi <= y_span_base * 0.15:
                y_hi = max(y_hi, ress[0]["price"])
            pad = max((y_hi - y_lo) * 0.08, 1.0)

        y_lo -= pad
        y_hi += pad
        ax_price.set_ylim(y_lo, y_hi)

        # Plot real pivot S/R zones visible inside [y_lo, y_hi]
        visible_sr: list[tuple[str, float, str]] = []
        for i, z in enumerate(sups):
            zp = float(z["price"])
            if y_lo <= zp <= y_hi:
                ax_price.axhline(zp, color="#2e7d32", linestyle=":", linewidth=0.95, alpha=0.68, zorder=1)
                visible_sr.append((f"S{i+1} {z['price']:,} ({z['touches']}x)", zp, "#2e7d32"))
        for i, z in enumerate(ress):
            zp = float(z["price"])
            if y_lo <= zp <= y_hi:
                ax_price.axhline(zp, color="#c62828", linestyle=":", linewidth=0.95, alpha=0.68, zorder=1)
                visible_sr.append((f"R{i+1} {z['price']:,} ({z['touches']}x)", zp, "#c62828"))

        # Fallback faint 20D S/R if no pivot zones fall inside chart window
        if not visible_sr:
            ax_price.axhline(sup20, color="#2e7d32", linestyle=":", linewidth=0.85, alpha=0.55, zorder=1)
            ax_price.axhline(res20, color="#c62828", linestyle=":", linewidth=0.85, alpha=0.55, zorder=1)

        if has_plan:
            v_lbl = VERDICT_LABELS.get(plan["verdict"], plan["verdict"])

            # Expand right margin for Risk/Reward box + BUY/CL/TP1/TP2 tags
            box_start = last_x + 0.3
            box_end = last_x + 26.5
            ax_price.set_xlim(x0, box_end + 0.8)

            # Place muted pivot S/R tags on LEFT edge so they never clash with plan pills
            if visible_sr:
                for lbl, true_y, text_y, col in spread_label_ys(visible_sr, y_lo, y_hi, gap_frac=0.048):
                    ax_price.text(
                        x0 + 0.8,
                        text_y,
                        lbl,
                        ha="left",
                        va="center",
                        fontsize=6.5,
                        fontweight="bold",
                        color=col,
                        bbox=dict(boxstyle="round,pad=0.18", facecolor="white", edgecolor=col, linewidth=0.6, alpha=0.82),
                        zorder=3,
                    )

            ax_price.fill_between([box_start, box_end], cl, entry, color="#ef4444", alpha=0.14, zorder=1)
            ax_price.fill_between([box_start, box_end], entry, tp2, color="#22c55e", alpha=0.12, zorder=1)
            ax_price.fill_between([box_start, box_end], entry, tp1, color="#22c55e", alpha=0.09, zorder=1)
            ax_price.axvline(box_start, color="#64748b", linestyle=":", linewidth=0.8, alpha=0.6, zorder=2)

            ax_price.axhline(tp2, color="#15803d", linestyle="-", linewidth=1.4, alpha=0.9, zorder=4)
            ax_price.axhline(tp1, color="#16a34a", linestyle="--", linewidth=1.25, alpha=0.9, zorder=4)
            ax_price.axhline(entry, color="#1d4ed8", linestyle="-", linewidth=1.45, alpha=0.95, zorder=4)
            ax_price.axhline(cl, color="#dc2626", linestyle="--", linewidth=1.35, alpha=0.9, zorder=4)

            levels = [
                (f"TP2  {tp2:,} ({plan['tp2_pct']:+.1f}%)", float(tp2), "#15803d"),
                (f"TP1  {tp1:,} ({plan['tp1_pct']:+.1f}%)", float(tp1), "#16a34a"),
                (f"BUY  {entry:,}", float(entry), "#1d4ed8"),
                (f"CL   {cl:,} ({plan['risk_pct']:+.1f}%)", float(cl), "#dc2626"),
            ]
            for lbl, true_y, text_y, col in spread_label_ys(levels, y_lo, y_hi):
                if abs(text_y - true_y) > (y_hi - y_lo) * 0.008:
                    ax_price.plot(
                        [box_start + 0.1, box_start + 1.5],
                        [true_y, text_y],
                        color=col,
                        linewidth=0.85,
                        zorder=5,
                    )
                ax_price.text(
                    box_start + 1.6,
                    text_y,
                    lbl,
                    ha="left",
                    va="center",
                    fontsize=7.6,
                    fontweight="bold",
                    color="white",
                    bbox=dict(boxstyle="round,pad=0.25", facecolor=col, edgecolor="none", alpha=0.95),
                    zorder=6,
                )

            rr_note = f"R:R {plan['rr1']:.2f}x / {plan['rr2']:.2f}x"
            adj_tag = "  [auto-adj]" if plan.get("plan_adjusted") else ""
            banner_str = (
                f"PLAN [{v_lbl} {plan['conviction']}/10]  |  "
                f"BUY: {fmt_rp(entry)}  •  CL: {fmt_rp(cl)} ({plan['risk_pct']:+.1f}%)  •  "
                f"TP1: {fmt_rp(tp1)} ({plan['tp1_pct']:+.1f}%)  •  "
                f"TP2: {fmt_rp(tp2)} ({plan['tp2_pct']:+.1f}%)  •  {rr_note}{adj_tag}"
            )
            if plan["verdict"] == "SPECULATIVE_WATCH":
                banner_bg, banner_fg, banner_edge = "#fef3c7", "#92400e", "#f59e0b"
            else:
                banner_bg, banner_fg, banner_edge = "#dcfce7", "#14532d", "#22c55e"
        else:
            # Pass 1 (raw chart for AI vision) or PASS chart: label S/R zones cleanly on right margin
            if visible_sr:
                ax_price.set_xlim(x0, last_x + 17.5)
                for lbl, true_y, text_y, col in spread_label_ys(visible_sr, y_lo, y_hi, gap_frac=0.052):
                    if abs(text_y - true_y) > (y_hi - y_lo) * 0.008:
                        ax_price.plot(
                            [last_x + 0.3, last_x + 1.2],
                            [true_y, text_y],
                            color=col,
                            linewidth=0.75,
                            alpha=0.8,
                            zorder=4,
                        )
                    ax_price.text(
                        last_x + 1.4,
                        text_y,
                        lbl,
                        ha="left",
                        va="center",
                        fontsize=7.0,
                        fontweight="bold",
                        color="white",
                        bbox=dict(boxstyle="round,pad=0.22", facecolor=col, edgecolor="none", alpha=0.90),
                        zorder=5,
                    )

            if plan and plan.get("verdict") == "PASS":
                ax_price.text(
                    0.015,
                    0.93,
                    f"PASS ({plan['conviction']}/10) • NO TRADE",
                    transform=ax_price.transAxes,
                    ha="left",
                    va="top",
                    fontsize=9,
                    fontweight="bold",
                    color="#991b1b",
                    bbox=dict(boxstyle="round,pad=0.35", facecolor="#fee2e2", edgecolor="#ef4444", linewidth=1.0, alpha=0.95),
                    zorder=6,
                )
                ref_s = fmt_rp(sups[0]["price"]) if sups else fmt_rp(sup20)
                ref_r = fmt_rp(ress[0]["price"]) if ress else fmt_rp(res20)
                banner_str = (
                    f"VERDICT: PASS ({plan['conviction']}/10) — NO TRADE PLAN  |  "
                    f"Ref S1: {ref_s}  •  Ref R1: {ref_r}"
                )
                banner_bg, banner_fg, banner_edge = "#fee2e2", "#991b1b", "#ef4444"

        top_y = ax_price.get_position().y1
        fig.text(
            0.5,
            top_y + (0.056 if banner_str else 0.020),
            title_str,
            ha="center",
            va="bottom",
            fontsize=11.5,
            fontweight="bold",
            color="#0f172a",
        )
        if banner_str:
            fig.text(
                0.5,
                top_y + 0.012,
                banner_str,
                ha="center",
                va="bottom",
                fontsize=8.2,
                fontweight="bold",
                color=banner_fg,
                bbox=dict(boxstyle="round,pad=0.38", facecolor=banner_bg, edgecolor=banner_edge, linewidth=0.9),
            )

        fig.savefig(out_path, dpi=135, bbox_inches="tight", pad_inches=0.22, facecolor="white")
        return out_path
    except Exception as e:
        print(f"Chart render skipped for {ticker}: {e}", flush=True)
        return None
    finally:
        if fig is not None:
            plt.close(fig)


def build_vision_prompt(item: dict, today_wib: str, has_search: bool) -> str:
    is_gor = item.get("bias") == "GORENGAN"
    compact = {
        "ticker": item["ticker"],
        "group": item["bias"],
        "phase": item.get("gorengan_phase"),
        "close": item["close"],
        "chart_close": item.get("chart_close"),
        "chg_pct": item["change_pct"],
        "val_b": item["val_b"],
        "mcap_b": item.get("mcap_b"),
        "rel_vol_10d": item["rel_vol_10d"],
        "ema20": item["ema20"],
        "ema50": item["ema50"],
        "rsi14": item["rsi14"],
        "stoch_k": item.get("stoch_k"),
        "stoch_d": item.get("stoch_d"),
        "adx": item.get("adx"),
        "regime": item["regime"],
        "bb_pct_b": item.get("bb_pct_b"),
        "atr_pct": item.get("atr_pct"),
        "nearest_supports": item.get("nearest_supports", []),
        "nearest_resistances": item.get("nearest_resistances", []),
        "sup_20d": item.get("support_20d"),
        "res_20d": item.get("resistance_20d"),
        "sup_90d": item.get("support_90d"),
        "res_90d": item.get("resistance_90d"),
        "news": item.get("news", [])[:2],
    }
    search_instr = (
        f"Use Google Search to check BEI disclosures, UMA, suspensions, rights issues, "
        f"dividends, or major news for {item['code']} in the last 14 days."
        if has_search
        else "Use ONLY the headlines in the JSON below; do NOT invent news, broker flow, or UMA status."
    )
    sr_rules = (
        "Anchor your trading plan strictly to the nearby pivot S/R zones in the JSON (and plotted as dotted S1/S2/S3 & R1/R2/R3 lines on the PNG):\n"
        "- entry_price (BUY): near close/chart_close or pullback to nearest_supports[0] / EMA20.\n"
        "- stop_loss (CL): 1-2 ticks BELOW nearest_supports[0] (or a tighter visible base on the PNG); avoid setting CL arbitrarily far below.\n"
        "- tp1: 1-2 ticks BELOW nearest_resistances[0] (if nearest_resistances[0] is <3% above entry, use nearest_resistances[1]).\n"
        "- tp2: 1-2 ticks BELOW the next higher resistance zone (nearest_resistances[1]/[2], res_90d, or measured move if breaking out into open air).\n"
        "- Strictly enforce TP2 > TP1 > entry_price > stop_loss > 0."
    )
    role_rules = (
        "This is a GORENGAN / speculative small-cap chart. Inspect visually for: "
        "tight base breakout vs. vertical climax spike, long upper rejection wicks (distribution), "
        "Bollinger Band overshoot, and volume exhaustion. "
        "Use verdict SPECULATIVE_WATCH if constructive momentum, or PASS if climax/distribution/downtrend trap.\n"
        f"{sr_rules}"
        if is_gor
        else "This is a liquid BULLISH swing candidate. Inspect visually for: "
        "clean uptrend & higher lows, EMA20/50 respect, upper rejection wicks at R1/R2, "
        "BB %B stretch, volume confirmation, and Stoch/RSI panel alignment. "
        "Use BUY_WATCH (clean breakout/pullback), WAIT_PULLBACK (overextended but healthy), or PASS (sloppy/fakeout/rejection).\n"
        f"{sr_rules}"
    )
    return (
        f"You are a strict IDX technical analyst ({today_wib}).\n"
        f"Analyze the attached 90-day PNG chart for {item['ticker']} "
        "(candles, EMA20 blue, EMA50 orange, dotted BB20, dotted green S1-S3 / red R1-R3 pivot zones, "
        "Volume, Stochastic 14,3,3, RSI 14).\n"
        f"{role_rules}\n"
        f"{search_instr}\n\n"
        "Return ONLY valid JSON with these exact keys (no markdown fences):\n"
        '{"verdict":"BUY_WATCH|WAIT_PULLBACK|SPECULATIVE_WATCH|PASS",'
        '"conviction":1,'
        '"candle_pattern":"3-6 words naming what you see on the PNG",'
        '"png_read":"1 concise sentence (max 22 words) describing visual price action, wicks, S/R anchors, and panels",'
        '"catalyst_risk":"1 short sentence on news/catalyst or red-flag/no-news risk",'
        '"entry_price":0,"stop_loss":0,"tp1":0,"tp2":0}\n'
        "Set entry_price, stop_loss, tp1, tp2 to 0 ONLY if verdict is PASS. Never invent broker flow."
        "\n\n"
        f"Metrics: {json.dumps(compact, separators=(',', ':'))}"
    )
