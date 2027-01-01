import html
import json
import os
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import matplotlib
matplotlib.use("Agg")
import mplfinance as mpf
import pandas as pd
import requests
import yfinance as yf

# ---- Main Bullish Scanner Settings ----
MIN_PRICE = 100                     # Skip stocks below Rp 100
MIN_VALUE_TRADED = 5_000_000_000    # Min Rp 5B daily value (close * volume)
MIN_MARKET_CAP = 500_000_000_000    # Min Rp 500B market cap
TOP_BULLISH = 5                     # Max bullish charts sent

# ---- Gorengan Radar Settings (high-risk speculative small/mid-cap proxy) ----
GOR_MIN_PRICE = 15                  # Matches IDX Rp15+ 35%/7% price tier
GOR_MIN_VALUE = 1_000_000_000       # Min Rp 1B daily value so it's actually tradable
GOR_MAX_MCAP = 5_000_000_000_000    # Below Rp 5T (small / second / third liners)
TOP_GORENGAN = 3                    # Max gorengan charts sent

# ---- News Settings ----
MARKET_NEWS_LIMIT = 5
TICKER_NEWS_LIMIT = 2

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

GROQ_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
WIB = timezone(timedelta(hours=7))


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

        # ---- Shared Technical Scoring ----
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

        # ---- Branch A: Regular Liquid Screener ----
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
            entry = dict(base_entry, bias=bias)
            regular_candidates.append(entry)

        # ---- Branch B: Gorengan / Speculative Unusual-Activity Proxy ----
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

            # Must show genuine unusual activity (volume OR move) to qualify
            if g_score >= 4 and (rel_vol_f >= 1.8 or abs(change_pct) >= 5 or (turnover_pct or 0) >= 0.5):
                if change_pct <= -4 and rel_vol_f >= 1.8:
                    phase = "DUMP_WARNING"
                elif change_pct >= 15 or perf_w >= 25 or rsi >= 78:
                    phase = "HIGH_CHASE_UMA_RISK"
                elif change_pct >= 2 and rsi < 72:
                    phase = "EARLY_SPIKE"
                else:
                    phase = "ACTIVE_WATCH"

                g_entry = dict(
                    base_entry,
                    bias="GORENGAN",
                    gorengan_score=g_score,
                    gorengan_phase=phase,
                    turnover_pct_mcap=round(turnover_pct, 2) if turnover_pct is not None else None,
                    g_flags=g_flags,
                )
                gorengan_candidates.append(g_entry)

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
        "regular_filters": f"Price>=Rp{MIN_PRICE}, Val>=Rp{MIN_VALUE_TRADED//1_000_000_000}B, MCap>=Rp{MIN_MARKET_CAP//1_000_000_000}B",
        "gorengan_filters": f"Price>=Rp{GOR_MIN_PRICE}, Val>=Rp{GOR_MIN_VALUE//1_000_000_000}B, MCap<Rp{GOR_MAX_MCAP//1_000_000_000_000}T",
    }
    return bullish, gorengan_candidates, bearish_summary, breadth


def enrich_and_chart(item: dict) -> tuple[dict, str | None]:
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

        low14 = df["Low"].rolling(14).min()
        high14 = df["High"].rolling(14).max()
        raw_k = 100 * (df["Close"] - low14) / (high14 - low14).replace(0, float("nan"))
        df["STOCH_K"] = raw_k.rolling(3).mean()
        df["STOCH_D"] = df["STOCH_K"].rolling(3).mean()

        item["last_date"] = str(df.index[-1].date())
        item["support_20d"] = round(float(df["Low"].tail(20).min()), 2)
        item["resistance_20d"] = round(float(df["High"].tail(20).max()), 2)

        tail = df.tail(90)
        os.makedirs("charts", exist_ok=True)
        path = f"charts/{ticker.replace('.', '_')}.png"
        tag = "GORENGAN" if item.get("bias") == "GORENGAN" else "BULLISH"

        plot_kwargs = dict(
            type="candle",
            mav=(20, 50),
            volume=True,
            style="yahoo",
            title=f"[{tag}] {ticker} (90D · EMA20/50 · Stoch 14,3,3)",
            savefig=dict(fname=path, dpi=140, bbox_inches="tight"),
        )
        if tail["STOCH_K"].notna().sum() >= 10 and tail["STOCH_D"].notna().sum() >= 10:
            plot_kwargs["addplot"] = [
                mpf.make_addplot(tail["STOCH_K"], panel=2, color="tab:blue", width=1.1, ylabel="Stoch", ylim=(0, 100), secondary_y=False),
                mpf.make_addplot(tail["STOCH_D"], panel=2, color="tab:orange", width=1.1, secondary_y=False),
                mpf.make_addplot(pd.Series(80, index=tail.index), panel=2, color="tab:red", linestyle="--", width=0.7, secondary_y=False),
                mpf.make_addplot(pd.Series(20, index=tail.index), panel=2, color="tab:green", linestyle="--", width=0.7, secondary_y=False),
            ]
            plot_kwargs["panel_ratios"] = (6, 2, 2.2)

        mpf.plot(tail, **plot_kwargs)
        return item, path
    except Exception as e:
        print(f"Chart skipped for {ticker}: {e}", flush=True)
        return item, None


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


def esc(val) -> str:
    return html.escape(str(val))


def clip(text: str, max_len: int = 110) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= max_len else text[: max_len - 1].rstrip() + "…"


def fmt_rp(val) -> str:
    return "n/a" if val is None else f"Rp {val:,.0f}"


def fmt_num(val, dec: int = 0) -> str:
    return "n/a" if val is None else f"{val:,.{dec}f}"


def generate_analyst_notes(payload: dict, today_wib: str) -> dict:
    api_key = os.environ["GROQ_API_KEY"]
    compact_data = {
        "breadth": {
            "total": payload["market_breadth"]["total_idx_equities_seen"],
            "bullish": payload["market_breadth"]["bullish_count"],
            "neutral": payload["market_breadth"]["neutral_count"],
            "bearish": payload["market_breadth"]["bearish_count"],
        },
        "idx_headlines": payload["idx_headlines"],
        "bullish": [
            {
                "t": s["ticker"],
                "chg": s["change_pct"],
                "rsi": s["rsi14"],
                "stoch": s["stoch_state"],
                "adx": s["adx"],
                "regime": s["regime"],
                "bb_b": s["bb_pct_b"],
                "rel_vol": s["rel_vol_10d"],
                "sup": s.get("support_20d"),
                "res": s.get("resistance_20d"),
                "news": s.get("news", [])[:1],
            }
            for s in payload["top_bullish"]
        ],
        "gorengan": [
            {
                "t": s["ticker"],
                "phase": s["gorengan_phase"],
                "chg": s["change_pct"],
                "w_chg": s["perf_w_pct"],
                "turnover": s.get("turnover_pct_mcap"),
                "rel_vol": s["rel_vol_10d"],
                "rsi": s["rsi14"],
                "news": s.get("news", [])[:1],
            }
            for s in payload["gorengan_radar"]
        ],
    }

    prompt_text = f"""
You are a concise IDX technical analyst ({today_wib}).
Using ONLY the JSON below, return ONLY valid JSON (no Markdown fences, no extra prose):
{{
  "market_note": "1-2 short plain sentences summarizing breadth and IDX mood.",
  "notes": {{
    "TICKER.JK": "1 short sentence (max 18 words) on the setup, risk (overbought/sideways/no news), or caution."
  }}
}}
Include every ticker from bullish and gorengan. Do NOT invent prices, broker flow, or news.

Data:
{json.dumps(compact_data, separators=(",", ":"))}
"""

    for model_id in GROQ_MODELS:
        try:
            print(f"Calling Groq ({model_id})...", flush=True)
            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model_id,
                    "messages": [{"role": "user", "content": prompt_text}],
                    "temperature": 0.3,
                    "reasoning_effort": "low",
                    "include_reasoning": False,
                    "max_completion_tokens": 1200,
                },
                timeout=45,
            )
            if not resp.ok:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
            raw = (resp.json()["choices"][0]["message"].get("content") or "").strip()
            start, end = raw.find("{"), raw.rfind("}")
            if start == -1 or end == -1:
                raise ValueError("Model did not return JSON")
            parsed = json.loads(raw[start : end + 1])
            if isinstance(parsed, dict) and isinstance(parsed.get("notes"), dict):
                return {
                    "market_note": str(parsed.get("market_note") or "").strip(),
                    "notes": {str(k): str(v).strip() for k, v in parsed["notes"].items()},
                }
        except Exception as e:
            print(f"{model_id} failed: {e}", flush=True)

    return {"market_note": "", "notes": {}}


def build_brief_blocks(
    today_wib: str,
    breadth: dict,
    market_news: list[str],
    bullish: list[dict],
    gorengan: list[dict],
    dumps: list[dict],
    ai: dict,
) -> list[str]:
    notes = ai.get("notes", {})
    blocks = []

    # 1. Header
    blocks.append(f"<b>IDX MORNING BRIEF</b>\n<i>{esc(today_wib)}</i>")

    # 2. Market Breadth
    b_lines = [
        "━━━━━━━━━━━━━━",
        "<b>MARKET BREADTH</b>",
        f"• Scanned: {breadth['total_idx_equities_seen']}  |  Liquid: {breadth['regular_passed_filter']}",
        (
            f"• Bullish: <b>{breadth['bullish_count']}</b>  |  "
            f"Neutral: {breadth['neutral_count']}  |  "
            f"Bearish: {breadth['bearish_count']}"
        ),
        f"• Gorengan flagged: {breadth['gorengan_flagged_count']}",
    ]
    bearish_list = breadth.get("top_bearish_text_only", [])
    if bearish_list:
        weak = ", ".join(f"{b['ticker']} ({b['chg']:+.1f}%)" for b in bearish_list)
        b_lines.append(f"• Weakest (skip): {esc(weak)}")
    if ai.get("market_note"):
        b_lines.append(f"\n<b>Take:</b> {esc(clip(ai['market_note'], 260))}")
    blocks.append("\n".join(b_lines))

    # 3. IDX Headlines
    if market_news:
        n_lines = ["<b>IDX HEADLINES</b>"]
        for h in market_news:
            n_lines.append(f"• {esc(clip(h, 120))}")
        blocks.append("\n".join(n_lines))

    # 4. Top Bullish Watchlist
    blocks.append("━━━━━━━━━━━━━━\n<b>TOP BULLISH WATCHLIST</b>")
    if not bullish:
        blocks.append("No liquid bullish setups passed today's filter.")
    for idx, item in enumerate(bullish, 1):
        t = item["ticker"]
        stoch_k = fmt_num(item.get("stoch_k"), 0)
        stoch_d = fmt_num(item.get("stoch_d"), 0)
        stoch_lbl = STOCH_LABELS.get(item.get("stoch_state", "n/a"), "n/a")
        sup = fmt_rp(item.get("support_20d"))
        res = fmt_rp(item.get("resistance_20d"))
        news_str = clip(item["news"][0], 105) if item.get("news") else "No ticker-specific headline"

        lines = [
            f"<b>{idx}. {esc(t)}</b>  •  <b>{fmt_rp(item['close'])}</b> ({item['change_pct']:+.2f}%)",
            f"• Flow: Val {fmt_num(item['val_b'], 2)}B  •  RelVol {fmt_num(item['rel_vol_10d'], 2)}x",
            f"• Trend: EMA20 {fmt_num(item['ema20'], 0)}  •  EMA50 {fmt_num(item['ema50'], 0)}",
            f"• Momentum: RSI {fmt_num(item['rsi14'], 1)}  •  Stoch {stoch_k}/{stoch_d} ({esc(stoch_lbl)})",
            (
                f"• Regime: {esc(item['regime'])} (ADX {fmt_num(item.get('adx'), 1)})  •  "
                f"BB %B {fmt_num(item.get('bb_pct_b'), 2)}  •  ATR {fmt_num(item.get('atr_pct'), 2)}%"
            ),
            f"• Levels: Sup {sup}  •  Res {res}",
            f"• Invalidation: Close below {sup}",
            f"• News: {esc(news_str)}",
        ]
        if notes.get(t):
            lines.append(f"• Note: <i>{esc(clip(notes[t], 160))}</i>")
        blocks.append("\n".join(lines))

    # 5. Gorengan Radar
    blocks.append(
        "━━━━━━━━━━━━━━\n"
        "<b>GORENGAN RADAR (HIGH RISK)</b>\n"
        "<i>Unusual-activity proxy only — no broker flow, bandarmologi, or live UMA data.</i>"
    )
    if not gorengan:
        blocks.append("No active gorengan candidates passed today.")
    for idx, item in enumerate(gorengan, 1):
        t = item["ticker"]
        phase = PHASE_LABELS.get(item.get("gorengan_phase", ""), item.get("gorengan_phase", ""))
        stoch_k = fmt_num(item.get("stoch_k"), 0)
        stoch_d = fmt_num(item.get("stoch_d"), 0)
        sup = fmt_rp(item.get("support_20d"))
        res = fmt_rp(item.get("resistance_20d"))
        news_str = (
            clip(item["news"][0], 105)
            if item.get("news")
            else "No clear news — higher pump/UMA risk"
        )

        lines = [
            f"<b>{idx}. {esc(t)}</b>  •  {esc(phase)}  •  <b>{fmt_rp(item['close'])}</b> ({item['change_pct']:+.2f}%)",
            (
                f"• Size: MCap {fmt_num(item.get('mcap_b'), 0)}B  •  "
                f"Val {fmt_num(item['val_b'], 2)}B ({fmt_num(item.get('turnover_pct_mcap'), 2)}%)"
            ),
            (
                f"• Move: 1W {item['perf_w_pct']:+.1f}%  •  "
                f"RelVol {fmt_num(item['rel_vol_10d'], 2)}x  •  P/E {fmt_num(item.get('pe_ttm'), 1)}"
            ),
            (
                f"• Signals: RSI {fmt_num(item['rsi14'], 1)}  •  "
                f"Stoch {stoch_k}/{stoch_d}  •  ATR {fmt_num(item.get('atr_pct'), 2)}%"
            ),
            f"• Levels: Sup {sup}  •  Res {res}",
            f"• Risk: Tight stop below {sup} (watch ARA/ARB)",
            f"• News: {esc(news_str)}",
        ]
        if notes.get(t):
            lines.append(f"• Note: <i>{esc(clip(notes[t], 160))}</i>")
        blocks.append("\n".join(lines))

    if dumps:
        d_text = ", ".join(f"{d['ticker']} ({d['chg']:+.1f}%, {d['rel_vol']:.1f}x)" for d in dumps)
        blocks.append(f"<b>Dump Warnings:</b> {esc(d_text)}")

    # 6. Footer
    blocks.append("━━━━━━━━━━━━━━\n<i>Automated screening watchlist — not financial advice.</i>")
    return blocks


def tg_send_blocks(blocks: list[str]) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    chunks = []
    current = ""
    for block in blocks:
        if not block:
            continue
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= 3800:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = block
    if current:
        chunks.append(current)

    for chunk in chunks:
        resp = requests.post(
            url,
            data={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            },
            timeout=30,
        )
        if not resp.ok:
            raise RuntimeError(f"Telegram sendMessage HTTP {resp.status_code}: {resp.text[:300]}")


def tg_send_photo(photo_path: str, caption_html: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    with open(photo_path, "rb") as img:
        resp = requests.post(
            url,
            data={
                "chat_id": TELEGRAM_CHAT_ID,
                "caption": caption_html,
                "parse_mode": "HTML",
            },
            files={"photo": img},
            timeout=30,
        )
        if not resp.ok:
            raise RuntimeError(f"Telegram sendPhoto HTTP {resp.status_code}: {resp.text[:300]}")


def main() -> None:
    bullish, gorengan_all, _, breadth = scan_all_idx()
    print(f"Breadth: {breadth}", flush=True)

    if not bullish and not gorengan_all:
        tg_send_blocks(["<b>IDX Morning Brief</b>\nNo IDX setups passed today's filters."])
        return

    bullish_tickers = {b["ticker"] for b in bullish}
    gorengan_active = sorted(
        [
            g
            for g in gorengan_all
            if g["ticker"] not in bullish_tickers and g["gorengan_phase"] != "DUMP_WARNING"
        ],
        key=lambda x: (
            x["gorengan_phase"] == "EARLY_SPIKE",
            x["gorengan_score"],
            x["rel_vol_10d"],
        ),
        reverse=True,
    )[:TOP_GORENGAN]

    gorengan_dumps = [
        {"ticker": g["ticker"], "chg": g["change_pct"], "rel_vol": g["rel_vol_10d"]}
        for g in sorted(
            [g for g in gorengan_all if g["gorengan_phase"] == "DUMP_WARNING"],
            key=lambda x: x["rel_vol_10d"],
            reverse=True,
        )[:3]
    ]

    print("Fetching IDX news headlines...", flush=True)
    market_news = fetch_google_news_id(
        'IHSG OR "Bursa Efek Indonesia" OR "BEI" when:2d',
        limit=MARKET_NEWS_LIMIT,
    )

    chart_targets = bullish + gorengan_active
    enriched_bullish = []
    enriched_gorengan = []
    chart_paths = {}

    for item in chart_targets:
        enriched, path = enrich_and_chart(item)
        raw_news = fetch_google_news_id(
            f'"{item["code"]}" (saham OR emiten OR BEI OR IHSG) when:7d',
            limit=4,
        )
        # Keep only headlines that explicitly mention the 4-letter ticker code
        enriched["news"] = [h for h in raw_news if item["code"] in h.upper()][:TICKER_NEWS_LIMIT]
        if path:
            chart_paths[enriched["ticker"]] = path
        if enriched["bias"] == "BULLISH":
            enriched_bullish.append(enriched)
        else:
            enriched_gorengan.append(enriched)
        time.sleep(0.5)

    today_wib = datetime.now(WIB).strftime("%d %b %Y, %H:%M WIB")
    payload = {
        "market_breadth": breadth,
        "idx_headlines": market_news,
        "top_bullish": enriched_bullish,
        "gorengan_radar": enriched_gorengan,
        "gorengan_dump_warnings": gorengan_dumps,
    }

    ai = generate_analyst_notes(payload, today_wib)
    blocks = build_brief_blocks(
        today_wib,
        breadth,
        market_news,
        enriched_bullish,
        enriched_gorengan,
        gorengan_dumps,
        ai,
    )
    print("Sending Telegram briefing...", flush=True)
    tg_send_blocks(blocks)

    for item in enriched_bullish + enriched_gorengan:
        t = item["ticker"]
        if t not in chart_paths:
            continue
        sup = fmt_rp(item.get("support_20d"))
        res = fmt_rp(item.get("resistance_20d"))
        stoch_str = f"{fmt_num(item.get('stoch_k'), 0)}/{fmt_num(item.get('stoch_d'), 0)}"
        headline_line = (
            clip(item["news"][0], 110) if item.get("news") else "No ticker-specific headline"
        )

        if item["bias"] == "BULLISH":
            caption = (
                f"<b>BULLISH • {esc(t)}</b> (Score {item['score']:+d})\n"
                f"Close: <b>{fmt_rp(item['close'])}</b> ({item['change_pct']:+.2f}%) | Val: Rp {fmt_num(item['val_b'], 2)}B\n"
                f"RSI: {fmt_num(item['rsi14'], 1)} | Stoch: {stoch_str} | ADX: {fmt_num(item.get('adx'), 1)} | RelVol: {fmt_num(item['rel_vol_10d'], 2)}x\n"
                f"Sup: {sup} | Res: {res} | ATR: {fmt_num(item.get('atr_pct'), 2)}%\n"
                f"<i>News: {esc(headline_line)}</i>"
            )
        else:
            phase = PHASE_LABELS.get(item.get("gorengan_phase", ""), item.get("gorengan_phase", ""))
            caption = (
                f"<b>GORENGAN • {esc(t)}</b> [{esc(phase)}]\n"
                f"Close: <b>{fmt_rp(item['close'])}</b> ({item['change_pct']:+.2f}% | 1W {item['perf_w_pct']:+.1f}%)\n"
                f"MCap: Rp {fmt_num(item.get('mcap_b'), 0)}B | Val: Rp {fmt_num(item['val_b'], 2)}B | RelVol: {fmt_num(item['rel_vol_10d'], 2)}x\n"
                f"RSI: {fmt_num(item['rsi14'], 1)} | Stoch: {stoch_str} | Sup: {sup} | Res: {res}\n"
                f"<i>News: {esc(headline_line)}</i>"
            )
        tg_send_photo(chart_paths[t], caption)


if __name__ == "__main__":
    main()
