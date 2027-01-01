import json
import os
from datetime import datetime, timedelta, timezone

import matplotlib
matplotlib.use("Agg")
import mplfinance as mpf
import pandas as pd
import requests
import yfinance as yf

WATCHLIST = ["BBCA.JK", "BBRI.JK", "BMRI.JK", "TLKM.JK", "ASII.JK"]
GROQ_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]

TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
WIB = timezone(timedelta(hours=7))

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
                    "temperature": 0.5,
                    "reasoning_effort": "medium",
                    "include_reasoning": False,
                    "max_completion_tokens": 1800,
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

def compute_indicators(df: pd.DataFrame) -> dict:
    close = df["Close"]
    volume = df["Volume"]

    df["EMA20"] = close.ewm(span=20, adjust=False).mean()
    df["EMA50"] = close.ewm(span=50, adjust=False).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, 1e-10)
    df["RSI14"] = 100 - (100 / (1 + rs))

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()
    df["MACD_HIST"] = macd - signal

    last = df.iloc[-1]
    prev = df.iloc[-2]
    avg_vol20 = volume.rolling(20).mean().iloc[-1]
    vol_ratio = float(last["Volume"] / avg_vol20) if avg_vol20 > 0 else 1.0
    support20 = float(df["Low"].tail(20).min())
    resistance20 = float(df["High"].tail(20).max())

    score = 0
    reasons = []
    if last["Close"] > last["EMA20"] > last["EMA50"]:
        score += 2
        reasons.append("Uptrend (Close > EMA20 > EMA50)")
    elif last["Close"] < last["EMA20"] < last["EMA50"]:
        score -= 2
        reasons.append("Downtrend (Close < EMA20 < EMA50)")

    if last["MACD_HIST"] > 0 and last["MACD_HIST"] > prev["MACD_HIST"]:
        score += 1
        reasons.append("MACD momentum rising")
    elif last["MACD_HIST"] < 0 and last["MACD_HIST"] < prev["MACD_HIST"]:
        score -= 1
        reasons.append("MACD momentum weakening")

    if 45 <= last["RSI14"] <= 68:
        score += 1
        reasons.append("RSI in healthy momentum zone")
    elif last["RSI14"] > 72:
        reasons.append("RSI overbought (>72)")
    elif last["RSI14"] < 30:
        reasons.append("RSI oversold (<30)")

    if vol_ratio >= 1.3:
        reasons.append(f"Volume spike ({vol_ratio:.2f}x 20d avg)")

    bias = "BULLISH" if score >= 2 else "BEARISH" if score <= -2 else "NEUTRAL"

    return {
        "last_date": str(df.index[-1].date()),
        "close": round(float(last["Close"]), 2),
        "change_pct": round(float((last["Close"] / prev["Close"] - 1) * 100), 2),
        "ema20": round(float(last["EMA20"]), 2),
        "ema50": round(float(last["EMA50"]), 2),
        "rsi14": round(float(last["RSI14"]), 1),
        "macd_hist": round(float(last["MACD_HIST"]), 4),
        "vol_ratio_20d": round(vol_ratio, 2),
        "support_20d": round(support20, 2),
        "resistance_20d": round(resistance20, 2),
        "score": score,
        "bias": bias,
        "signals": reasons,
    }


def save_chart(ticker: str, df: pd.DataFrame) -> str:
    os.makedirs("charts", exist_ok=True)
    path = f"charts/{ticker.replace('.', '_')}.png"
    mpf.plot(
        df.tail(90),
        type="candle",
        mav=(20, 50),
        volume=True,
        style="yahoo",
        title=f"{ticker} (90D Daily · EMA20/50)",
        savefig=dict(fname=path, dpi=140, bbox_inches="tight"),
    )
    return path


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
    results = []
    chart_paths = {}

    for ticker in WATCHLIST:
        df = yf.download(
            ticker,
            period="1y",
            interval="1d",
            auto_adjust=True,
            multi_level_index=False,
            progress=False,
        )
        if df.empty or len(df) < 60:
            print(f"Skipping {ticker}: insufficient data")
            continue

        df = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
        metrics = compute_indicators(df)
        metrics["ticker"] = ticker
        results.append(metrics)

        if metrics["bias"] in ("BULLISH", "BEARISH"):
            chart_paths[ticker] = save_chart(ticker, df)

    if not results:
        tg_send_message("Morning Stock Brief: No valid market data retrieved today.")
        return

    results.sort(key=lambda x: x["score"], reverse=True)
    today_wib = datetime.now(WIB).strftime("%d %b %Y, %H:%M WIB")

    prompt = f"""
You are a disciplined technical analyst preparing a morning watchlist briefing ({today_wib}).
Use ONLY the exact indicator values provided in the JSON below—do NOT invent prices, news, or levels.

Write a concise plain-text briefing (no Markdown symbols like ** or ##) with:
1. Quick Market Pulse (how many tickers are Bullish / Neutral / Bearish)
2. Top Bullish Watchlist & Top Bearish Watchlist (cite Close, EMA20/50, RSI14, Vol Ratio, Support/Resistance, and an invalidation level)
3. One-line disclaimer that this is an automated screening watchlist, not financial advice.

Data:
{json.dumps(results, indent=2)}
"""
    print(f"Fetched {len(results)} tickers.", flush=True)
    brief = generate_brief(prompt)
    print("Sending Telegram briefing...", flush=True)
    tg_send_message(brief)

    for item in results:
        t = item["ticker"]
        if t in chart_paths:
            caption = (
                f"{t} | {item['bias']} (Score {item['score']:+d})\n"
                f"Close: {item['close']} ({item['change_pct']:+.2f}%) | RSI: {item['rsi14']}\n"
                f"Sup: {item['support_20d']} | Res: {item['resistance_20d']} | Vol: {item['vol_ratio_20d']}x"
            )
            tg_send_photo(chart_paths[t], caption)


if __name__ == "__main__":
    main()
