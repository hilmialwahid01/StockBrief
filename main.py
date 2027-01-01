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


def generate_brief(prompt_text: str) -> str:
    api_key = os.environ["GROQ_API_KEY"]
    last_err = None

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
                    "temperature": 0.4,
                    "reasoning_effort": "low",
                    "include_reasoning": False,
                    "max_completion_tokens": 2200,
                },
                timeout=45,
            )
            if not resp.ok:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
            content = (resp.json()["choices"][0]["message"].get("content") or "").strip()
            if content:
                return content
            last_err = ValueError(f"{model_id} returned empty content")
        except Exception as e:
            print(f"{model_id} failed: {e}", flush=True)
            last_err = e

    raise RuntimeError(f"All Groq models failed: {last_err}")


def tg_send_message(text: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    for i in range(0, len(text), 4000):
        resp = requests.post(
            url,
            data={"chat_id": TELEGRAM_CHAT_ID, "text": text[i : i + 4000]},
            timeout=30,
        )
        resp.raise_for_status()


def tg_send_photo(photo_path: str, caption: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    with open(photo_path, "rb") as img:
        resp = requests.post(
            url,
            data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption[:1000]},
            files={"photo": img},
            timeout=30,
        )
        resp.raise_for_status()


def main() -> None:
    bullish, gorengan_all, _, breadth = scan_all_idx()
    print(f"Breadth: {breadth}", flush=True)

    if not bullish and not gorengan_all:
        tg_send_message("Morning Stock Brief: No IDX setups passed today's filters.")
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

    # Fetch IDX market headlines first
    print("Fetching IDX news headlines...", flush=True)
    market_news = fetch_google_news_id(
        'IHSG OR "Bursa Efek Indonesia" OR "BEI" when:2d',
        limit=MARKET_NEWS_LIMIT,
    )

    # Enrich & render charts ONLY for Bullish + active Gorengan (NO bearish charts)
    chart_targets = bullish + gorengan_active
    enriched_bullish = []
    enriched_gorengan = []
    chart_paths = {}

    for item in chart_targets:
        enriched, path = enrich_and_chart(item)
        headlines = fetch_google_news_id(
            f'"{item["code"]}" (saham OR emiten OR BEI OR IHSG) when:7d',
            limit=TICKER_NEWS_LIMIT,
        )
        enriched["news"] = headlines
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

    prompt = f"""
You are a disciplined technical analyst preparing an IDX morning briefing ({today_wib}).
Use ONLY the exact numbers and news headlines in the JSON below. Do NOT invent prices, news, broker flow, or UMA status.

Write a concise plain-text briefing (NO Markdown characters like *, **, or #) with:
1. Market Breadth & IDX Headlines (summarize breadth counts, mention top 3 bearish tickers in 1 line without recommending trades, and list the IDX headlines cleanly)
2. Top Bullish Watchlist (for each ticker: Close, Change %, Val Rp B, EMA20/50, RSI14, Stoch K/D & state, ADX & regime, BB %B, ATR %, Rel Vol 10d, 20d Support/Resistance, invalidation level, and news catalyst or "No recent headline")
3. Gorengan Radar — HIGH RISK SPECULATIVE (clearly note this is a technical unusual-activity proxy, NOT broker summary/bandarmologi/live UMA data. For each ticker: Phase, Close, Change %, Weekly %, Val Rp B, MCap Rp B, Turnover % MCap, P/E, Stoch K/D, RSI14, ATR %, flags, Support/Resistance, hard stop-loss idea, and news catalyst or "No clear news — higher pump/UMA risk". Also list dump warnings in 1 line if present.)
4. One-line disclaimer: automated screening watchlist, not financial advice.

Data:
{json.dumps(payload, separators=(",", ":"))}
"""
    brief = generate_brief(prompt)
    print("Sending Telegram briefing...", flush=True)
    tg_send_message(brief)

    # Send charts ONLY for Bullish + active Gorengan
    for item in enriched_bullish + enriched_gorengan:
        t = item["ticker"]
        if t not in chart_paths:
            continue
        sup = item.get("support_20d", "n/a")
        res = item.get("resistance_20d", "n/a")
        sk = item.get("stoch_k")
        sd = item.get("stoch_d")
        stoch_str = f"{sk}/{sd}" if sk is not None and sd is not None else "n/a"
        headline_line = item["news"][0] if item.get("news") else "No recent headline"

        if item["bias"] == "BULLISH":
            caption = (
                f"BULLISH | {t} (Score {item['score']:+d}) | {item['regime']}\n"
                f"Close: {item['close']} ({item['change_pct']:+.2f}%) | Val: Rp {item['val_b']}B\n"
                f"RSI: {item['rsi14']} | Stoch: {stoch_str} | ADX: {item.get('adx', 'n/a')} | RelVol: {item['rel_vol_10d']}x\n"
                f"Sup: {sup} | Res: {res} | ATR: {item.get('atr_pct', 'n/a')}%\n"
                f"News: {headline_line}"
            )
        else:
            caption = (
                f"GORENGAN [{item['gorengan_phase']}] | {t} (G-Score {item['gorengan_score']})\n"
                f"Close: {item['close']} ({item['change_pct']:+.2f}% | W: {item['perf_w_pct']:+.1f}%) | MCap: Rp {item.get('mcap_b', 'n/a')}B\n"
                f"Val: Rp {item['val_b']}B | Turnover: {item.get('turnover_pct_mcap', 'n/a')}% | RelVol: {item['rel_vol_10d']}x | P/E: {item.get('pe_ttm', 'n/a')}\n"
                f"RSI: {item['rsi14']} | Stoch: {stoch_str} | Sup: {sup} | Res: {res}\n"
                f"News: {headline_line}"
            )
        tg_send_photo(chart_paths[t], caption)


if __name__ == "__main__":
    main()
