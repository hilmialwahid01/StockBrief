import json
import os
import time
from datetime import datetime, timedelta, timezone

import matplotlib
matplotlib.use("Agg")
import mplfinance as mpf
import pandas as pd
import requests
import yfinance as yf

# ---- Screening Settings (tune freely) ----
MIN_PRICE = 100                     # Skip stocks below Rp 100
MIN_VALUE_TRADED = 5_000_000_000    # Min Rp 5B daily value (close * volume)
MIN_MARKET_CAP = 500_000_000_000    # Skip if reported market cap < Rp 500B
TOP_N_PER_SIDE = 5                  # Finalists sent to yfinance + Groq per side

TV_SCAN_URL = "https://scanner.tradingview.com/indonesia/scan"
TV_COLUMNS = [
    "name",
    "close",
    "change",
    "volume",
    "average_volume_30d_calc",
    "relative_volume_10d_calc",
    "market_cap_basic",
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


def scan_all_idx() -> tuple[list[dict], dict]:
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

    candidates = []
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

        val_traded = close * volume
        mcap = vals.get("market_cap_basic")
        if close < MIN_PRICE or val_traded < MIN_VALUE_TRADED:
            continue
        if mcap is not None and mcap < MIN_MARKET_CAP:
            continue

        change_pct = float(vals.get("change") or 0.0)
        rel_vol = vals.get("relative_volume_10d_calc")
        rel_vol_f = float(rel_vol) if rel_vol is not None else 1.0

        score = 0
        reasons = []

        # 1. Trend (EMA20 / EMA50)
        if close > ema20 > ema50:
            score += 2
            reasons.append("Uptrend (Close > EMA20 > EMA50)")
        elif close < ema20 < ema50:
            score -= 2
            reasons.append("Downtrend (Close < EMA20 < EMA50)")

        # 2. MACD
        if macd > signal:
            score += 1
            reasons.append("MACD > Signal")
        elif macd < signal:
            score -= 1
            reasons.append("MACD < Signal")

        # 3. RSI(14)
        if 45 <= rsi <= 68:
            score += 1
            reasons.append("RSI healthy (45-68)")
        elif rsi > 72:
            reasons.append("RSI overbought (>72)")
        elif rsi < 30:
            reasons.append("RSI oversold (<30)")

        # 4. Stochastic (14, 3, 3) crossover & zone
        sk = vals.get("Stoch.K")
        sd = vals.get("Stoch.D")
        sk_prev = vals.get("Stoch.K[1]")
        sd_prev = vals.get("Stoch.D[1]")
        stoch_state = "n/a"

        if None not in (sk, sd, sk_prev, sd_prev):
            if sk_prev <= sd_prev and sk > sd:
                if sk_prev < 30:
                    score += 2
                    stoch_state = "BULL_CROSS_OVERSOLD"
                    reasons.append(f"Stoch bullish cross from oversold (K {sk:.1f} > D {sd:.1f})")
                elif sk < 80:
                    score += 1
                    stoch_state = "BULL_CROSS"
                    reasons.append(f"Stoch bullish cross (K {sk:.1f} > D {sd:.1f})")
                else:
                    stoch_state = "BULL_CROSS_OB_ZONE"
            elif sk_prev >= sd_prev and sk < sd:
                if sk_prev > 70:
                    score -= 2
                    stoch_state = "BEAR_CROSS_OVERBOUGHT"
                    reasons.append(f"Stoch bearish cross from overbought (K {sk:.1f} < D {sd:.1f})")
                elif sk > 20:
                    score -= 1
                    stoch_state = "BEAR_CROSS"
                    reasons.append(f"Stoch bearish cross (K {sk:.1f} < D {sd:.1f})")
                else:
                    stoch_state = "BEAR_CROSS_OS_ZONE"
            else:
                stoch_state = "K_ABOVE_D" if sk > sd else "K_BELOW_D"

            if sk >= 80:
                reasons.append(f"Stoch overbought ({sk:.1f})")
            elif sk <= 20:
                reasons.append(f"Stoch oversold ({sk:.1f})")

        # 5. Volume spike
        if rel_vol_f >= 1.5:
            if change_pct > 0:
                score += 1
                reasons.append(f"High-vol buying ({rel_vol_f:.2f}x)")
            elif change_pct < 0:
                score -= 1
                reasons.append(f"High-vol selling ({rel_vol_f:.2f}x)")

        # 6. ADX(14) regime (context, not added to score)
        adx = vals.get("ADX")
        di_plus = vals.get("ADX+DI")
        di_minus = vals.get("ADX-DI")
        regime = "n/a"
        if None not in (adx, di_plus, di_minus):
            if adx >= 25:
                regime = "Strong Uptrend" if di_plus > di_minus else "Strong Downtrend"
            elif adx < 20:
                regime = "Sideways / Range"
            else:
                regime = "Developing Trend"

        # 7. Bollinger Bands %B position & ATR(14) volatility %
        bb_upper = vals.get("BB.upper")
        bb_lower = vals.get("BB.lower")
        bb_pct_b = None
        if None not in (bb_upper, bb_lower) and bb_upper > bb_lower:
            bb_pct_b = round(float((close - bb_lower) / (bb_upper - bb_lower)), 2)

        atr = vals.get("ATR")
        atr_pct = round(float((atr / close) * 100), 2) if atr is not None and close > 0 else None

        if score >= 3:
            bias = "BULLISH"
            bullish_cnt += 1
        elif score <= -3:
            bias = "BEARISH"
            bearish_cnt += 1
        else:
            bias = "NEUTRAL"
            neutral_cnt += 1

        candidates.append({
            "ticker": f"{code}.JK",
            "close": round(float(close), 2),
            "change_pct": round(change_pct, 2),
            "value_traded_b": round(val_traded / 1e9, 2),
            "ema20": round(float(ema20), 2),
            "ema50": round(float(ema50), 2),
            "rsi14": round(float(rsi), 1),
            "macd": round(float(macd), 2),
            "macd_signal": round(float(signal), 2),
            "stoch_k": round(float(sk), 1) if sk is not None else None,
            "stoch_d": round(float(sd), 1) if sd is not None else None,
            "stoch_state": stoch_state,
            "adx": round(float(adx), 1) if adx is not None else None,
            "regime": regime,
            "bb_upper": round(float(bb_upper), 2) if bb_upper is not None else None,
            "bb_lower": round(float(bb_lower), 2) if bb_lower is not None else None,
            "bb_pct_b": bb_pct_b,
            "atr_14": round(float(atr), 2) if atr is not None else None,
            "atr_pct": atr_pct,
            "rel_vol_10d": round(rel_vol_f, 2),
            "score": score,
            "bias": bias,
            "signals": reasons,
        })

    breadth = {
        "total_idx_equities_seen": total_equities,
        "passed_liquidity_filter": len(candidates),
        "bullish_count": bullish_cnt,
        "neutral_count": neutral_cnt,
        "bearish_count": bearish_cnt,
        "filters": (
            f"Price >= Rp {MIN_PRICE}, "
            f"Daily Value >= Rp {MIN_VALUE_TRADED // 1_000_000_000}B, "
            f"MCap >= Rp {MIN_MARKET_CAP // 1_000_000_000}B"
        ),
    }
    return candidates, breadth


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

        # Compute Stochastic (14, 3, 3) on full history before slicing 90 bars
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

        plot_kwargs = dict(
            type="candle",
            mav=(20, 50),
            volume=True,
            style="yahoo",
            title=f"{ticker} (90D Daily · EMA20/50 · Stoch 14,3,3)",
            savefig=dict(fname=path, dpi=140, bbox_inches="tight"),
        )
        if tail["STOCH_K"].notna().sum() >= 10 and tail["STOCH_D"].notna().sum() >= 10:
            stoch_plots = [
                mpf.make_addplot(
                    tail["STOCH_K"],
                    panel=2,
                    color="tab:blue",
                    width=1.1,
                    ylabel="Stoch",
                    ylim=(0, 100),
                    secondary_y=False,
                ),
                mpf.make_addplot(
                    tail["STOCH_D"],
                    panel=2,
                    color="tab:orange",
                    width=1.1,
                    secondary_y=False,
                ),
                mpf.make_addplot(
                    pd.Series(80, index=tail.index),
                    panel=2,
                    color="tab:red",
                    linestyle="--",
                    width=0.7,
                    secondary_y=False,
                ),
                mpf.make_addplot(
                    pd.Series(20, index=tail.index),
                    panel=2,
                    color="tab:green",
                    linestyle="--",
                    width=0.7,
                    secondary_y=False,
                ),
            ]
            plot_kwargs["addplot"] = stoch_plots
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
                    "max_completion_tokens": 2000,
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
    candidates, breadth = scan_all_idx()
    print(f"Breadth: {breadth}", flush=True)

    if not candidates:
        tg_send_message("Morning Stock Brief: No IDX stocks passed the scan filters today.")
        return

    bullish = sorted(
        [c for c in candidates if c["bias"] == "BULLISH"],
        key=lambda x: (x["score"], x["rel_vol_10d"], x["value_traded_b"]),
        reverse=True,
    )[:TOP_N_PER_SIDE]

    bearish = sorted(
        [c for c in candidates if c["bias"] == "BEARISH"],
        key=lambda x: (x["score"], -x["rel_vol_10d"], -x["value_traded_b"]),
    )[:TOP_N_PER_SIDE]

    shortlist = []
    chart_paths = {}
    for item in bullish + bearish:
        enriched, path = enrich_and_chart(item)
        shortlist.append(enriched)
        if path:
            chart_paths[enriched["ticker"]] = path
        time.sleep(0.5)

    today_wib = datetime.now(WIB).strftime("%d %b %Y, %H:%M WIB")
    payload = {
        "market_breadth": breadth,
        "top_bullish": [s for s in shortlist if s["bias"] == "BULLISH"],
        "top_bearish": [s for s in shortlist if s["bias"] == "BEARISH"],
    }

    prompt = f"""
You are a disciplined technical analyst preparing a full-market IDX morning briefing ({today_wib}).
Use ONLY the exact numbers in the JSON below. Do NOT invent prices, news, or levels.

Write a concise plain-text briefing (NO Markdown characters like *, **, or #) with:
1. Full IDX Market Breadth (total equities seen, passed liquidity filter, Bullish / Neutral / Bearish counts, and filter rules)
2. Top Bullish Setups — for each ticker cite Close, Change %, Value Traded Rp B, EMA20/50, RSI14, Stoch K/D & state, ADX & regime, BB %B, ATR %, Rel Vol 10d, 20d Support/Resistance if present, and an invalidation level (note Stoch overbought >=80 or Sideways/Range regime risks)
3. Top Bearish Setups — same fields; state clearly if none
4. One-line disclaimer that this is an automated screening watchlist, not financial advice.

Data:
{json.dumps(payload, indent=2)}
"""
    brief = generate_brief(prompt)
    print("Sending Telegram briefing...", flush=True)
    tg_send_message(brief)

    for item in shortlist:
        t = item["ticker"]
        if t in chart_paths:
            sup = item.get("support_20d", "n/a")
            res = item.get("resistance_20d", "n/a")
            sk = item.get("stoch_k")
            sd = item.get("stoch_d")
            stoch_str = f"{sk}/{sd}" if sk is not None and sd is not None else "n/a"
            adx_str = item.get("adx") if item.get("adx") is not None else "n/a"
            caption = (
                f"{t} | {item['bias']} (Score {item['score']:+d}) | {item['regime']}\n"
                f"Close: {item['close']} ({item['change_pct']:+.2f}%) | Val: Rp {item['value_traded_b']}B\n"
                f"RSI: {item['rsi14']} | Stoch K/D: {stoch_str} | ADX: {adx_str} | RelVol: {item['rel_vol_10d']}x\n"
                f"Sup: {sup} | Res: {res} | ATR: {item.get('atr_pct', 'n/a')}%"
            )
            tg_send_photo(chart_paths[t], caption)


if __name__ == "__main__":
    main()
