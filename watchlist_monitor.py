from __future__ import annotations

import argparse
import html
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import requests

from broker_feed import BEI_HOLIDAYS_2027, WIB
from paper_tracker import ACTIVE_STATUSES, DEFAULT_LEDGER_PATH, load_ledger

DEFAULT_WATCHLIST_PATH = "data/watchlist.json"
TV_SCAN_URL = "https://scanner.tradingview.com/indonesia/scan"
TV_WATCHLIST_COLUMNS = [
    "name", "close", "open", "high", "low", "change", "volume",
    "relative_volume_10d_calc", "VWAP", "EMA20", "EMA50",
    "RSI", "Stoch.K", "Stoch.D", "ATR", "time",
]
DEFAULT_NEAR_THRESHOLD_PCT = 2.0
SKIP_BEI_HOLIDAYS_ON_CRON = True
SESSION_LABELS = {
    "midday": "MIDDAY CHECK (12:15 WIB)",
    "preclose": "PRE-CLOSE CHECK (15:35 WIB)",
}

_SEVERITY_RANK = {
    "CRITICAL": 4,
    "ACTION": 3,
    "WATCH": 2,
    "INFO": 1,
    "NONE": 0,
}
_ACTIONABLE_SEVERITIES = {"CRITICAL", "ACTION", "WATCH"}
_TRUTHY_VALUES = {"1", "true", "yes", "on"}
_FALSY_VALUES = {"0", "false", "no", "off"}


def _esc(val: Any) -> str:
    return html.escape(str(val))


def _fmt_rp(val: float | int | None) -> str:
    return "n/a" if val is None else f"Rp {val:,.0f}"


def _opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    text = str(val).strip()
    if not text or text.lower() in {"nan", "null", "none", "-", "n/a"}:
        return None
    text = text.replace(",", "")
    try:
        out = float(text)
    except ValueError:
        return None
    if out != out or out <= 0:
        return None
    return out


def _opt_int(val: Any) -> int | None:
    fval = _opt_float(val)
    if fval is None:
        return None
    ival = int(round(fval))
    return ival if ival > 0 else None


def _parse_bool_env(val: str | None, default: bool) -> bool:
    if val is None:
        return default
    norm = val.strip().lower()
    if norm in _TRUTHY_VALUES:
        return True
    if norm in _FALSY_VALUES:
        return False
    return default


def empty_watchlist() -> dict[str, Any]:
    return {
        "version": 1,
        "include_active_paper_trades": True,
        "alert_only": False,
        "near_threshold_pct": DEFAULT_NEAR_THRESHOLD_PCT,
        "items": [],
    }


def normalize_code(raw: str) -> str:
    code = str(raw or "").strip().upper()
    if ":" in code:
        code = code.split(":", 1)[1]
    if code.endswith(".JK"):
        code = code[:-3]
    return code.strip()


def normalize_watchlist_item(raw: dict[str, Any], *, source: str = "manual") -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    code = normalize_code(raw.get("code") or raw.get("ticker") or "")
    if not code or not re.match(r"^[A-Z0-9]{2,6}$", code):
        return None

    role = str(raw.get("role") or "WATCH").strip().upper()
    if role not in ("HOLD", "WATCH"):
        role = "WATCH"

    avg_price = _opt_float(raw.get("avg_price"))
    entry_price = _opt_float(raw.get("entry_price"))
    stop_loss = _opt_float(raw.get("stop_loss") if raw.get("stop_loss") is not None else raw.get("sl"))
    tp1 = _opt_float(raw.get("tp1"))
    tp2 = _opt_float(raw.get("tp2"))
    lots = _opt_int(raw.get("lots"))

    if role == "HOLD" and avg_price is None and entry_price is not None:
        avg_price = entry_price
    if role == "WATCH" and entry_price is None and avg_price is not None:
        entry_price = avg_price

    notes = str(raw.get("notes") or "").strip()
    item_source = str(raw.get("source") or source).strip()
    ref_bar_date = str(raw.get("reference_bar_date") or "").strip() or None

    return {
        "code": code,
        "ticker": f"{code}.JK",
        "role": role,
        "avg_price": avg_price,
        "entry_price": entry_price,
        "stop_loss": stop_loss,
        "tp1": tp1,
        "tp2": tp2,
        "lots": lots,
        "notes": notes,
        "source": item_source,
        "reference_bar_date": ref_bar_date,
    }


def load_watchlist(path: str = DEFAULT_WATCHLIST_PATH) -> dict[str, Any]:
    p = Path(path)
    base = empty_watchlist()
    if not p.exists():
        return base
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return base
    base.update(data)
    if not isinstance(base.get("items"), list):
        base["items"] = []
    base["include_active_paper_trades"] = bool(base.get("include_active_paper_trades", True))
    base["alert_only"] = bool(base.get("alert_only", False))
    try:
        nt = float(base.get("near_threshold_pct", DEFAULT_NEAR_THRESHOLD_PCT))
        base["near_threshold_pct"] = max(0.1, nt)
    except (TypeError, ValueError):
        base["near_threshold_pct"] = DEFAULT_NEAR_THRESHOLD_PCT
    return base


def save_watchlist(config: dict[str, Any], path: str = DEFAULT_WATCHLIST_PATH) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(p.parent), prefix=".watchlist_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            tmp_file.write(payload)
        os.replace(tmp_name, p)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def parse_ticker_specs(spec_str: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    tokens = re.split(r"[,\n;]+", str(spec_str or ""))
    for token in tokens:
        tok = token.strip()
        if not tok:
            continue
        if tok.upper().startswith("IDX:"):
            tok = tok[4:].strip()
        parts = [p.strip() for p in tok.split(":")]
        code = normalize_code(parts[0])
        if not code or code in seen:
            continue
        role = "WATCH"
        p1 = p2 = p3 = p4 = None
        if len(parts) >= 2 and parts[1]:
            cand_role = parts[1].upper()
            if cand_role in ("HOLD", "WATCH"):
                role = cand_role
                if len(parts) >= 3:
                    p1 = _opt_float(parts[2])
                if len(parts) >= 4:
                    p2 = _opt_float(parts[3])
                if len(parts) >= 5:
                    p3 = _opt_float(parts[4])
                if len(parts) >= 6:
                    p4 = _opt_float(parts[5])
            else:
                # Allow compact CODE:PRICE:SL:TP1:TP2 shorthand as WATCH
                p1 = _opt_float(parts[1])
                if len(parts) >= 3:
                    p2 = _opt_float(parts[2])
                if len(parts) >= 4:
                    p3 = _opt_float(parts[3])
                if len(parts) >= 5:
                    p4 = _opt_float(parts[4])

        raw = {
            "code": code,
            "role": role,
            "avg_price": p1 if role == "HOLD" else None,
            "entry_price": p1 if role == "WATCH" else None,
            "stop_loss": p2,
            "tp1": p3,
            "tp2": p4,
        }
        norm = normalize_watchlist_item(raw, source="override")
        if norm:
            seen.add(code)
            items.append(norm)
    return items


def resolve_watchlist_items(
    watchlist_path: str = DEFAULT_WATCHLIST_PATH,
    *,
    ledger_path: str = DEFAULT_LEDGER_PATH,
    ticker_specs: str | None = None,
    include_paper_override: bool | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    config = load_watchlist(watchlist_path)
    effective_specs = os.environ.get("WATCHLIST_TICKERS", "").strip() if ticker_specs is None else ticker_specs.strip()
    if effective_specs:
        return parse_ticker_specs(effective_specs), config

    manual_items: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for raw in config.get("items", []):
        norm = normalize_watchlist_item(raw, source="manual")
        if norm and norm["code"] not in seen_codes:
            seen_codes.add(norm["code"])
            manual_items.append(norm)

    include_paper = (
        bool(config.get("include_active_paper_trades", True))
        if include_paper_override is None
        else bool(include_paper_override)
    )
    paper_items: list[dict[str, Any]] = []
    if include_paper:
        ledger = load_ledger(ledger_path)
        for trade in ledger.get("trades", []):
            status = trade.get("status")
            if status not in ACTIVE_STATUSES:
                continue
            code = normalize_code(trade.get("code") or trade.get("ticker") or "")
            if not code or code in seen_codes:
                continue
            if status == "OPEN":
                role = "HOLD"
                avg_px = trade.get("fill_price") or trade.get("entry_price")
                entry_px = None
            else:
                role = "WATCH"
                avg_px = None
                entry_px = trade.get("entry_price")
            note_bits = ["paper"]
            if trade.get("verdict"):
                note_bits.append(str(trade["verdict"]))
            if trade.get("conviction") is not None:
                note_bits.append(f"{trade['conviction']}/10")
            norm = normalize_watchlist_item(
                {
                    "code": code,
                    "role": role,
                    "avg_price": avg_px,
                    "entry_price": entry_px,
                    "stop_loss": trade.get("stop_loss"),
                    "tp1": trade.get("tp1"),
                    "tp2": trade.get("tp2"),
                    "notes": " · ".join(note_bits),
                    "reference_bar_date": trade.get("reference_bar_date") or None,
                },
                source="paper_trade",
            )
            if norm:
                seen_codes.add(code)
                paper_items.append(norm)

    manual_hold = [x for x in manual_items if x["role"] == "HOLD"]
    manual_watch = [x for x in manual_items if x["role"] == "WATCH"]
    paper_hold = [x for x in paper_items if x["role"] == "HOLD"]
    paper_watch = [x for x in paper_items if x["role"] == "WATCH"]
    return manual_hold + manual_watch + paper_hold + paper_watch, config


def _safe_num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _tv_time_to_wib_date(ts_val: Any) -> str | None:
    num = _safe_num(ts_val)
    if num is None or num <= 0:
        return None
    try:
        return datetime.fromtimestamp(num, tz=WIB).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def fetch_tv_quotes(
    codes: list[str],
    *,
    include_ihsg: bool = True,
    session: requests.Session | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any] | None]:
    clean_codes = []
    seen = set()
    for c in codes:
        nc = normalize_code(c)
        if nc and nc not in seen:
            seen.add(nc)
            clean_codes.append(nc)

    tickers = (["IDX:COMPOSITE"] if include_ihsg else []) + [f"IDX:{c}" for c in clean_codes]
    if not tickers:
        return {}, None

    http = requests if session is None else session
    try:
        resp = http.post(
            TV_SCAN_URL,
            json={"symbols": {"tickers": tickers}, "columns": TV_WATCHLIST_COLUMNS},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20,
        )
        if not getattr(resp, "ok", resp.status_code < 400):
            print(f"Watchlist TradingView fetch HTTP {resp.status_code}", flush=True)
            return {}, None
        rows = resp.json().get("data", [])
    except Exception as exc:
        print(f"Watchlist TradingView fetch failed: {exc}", flush=True)
        return {}, None

    quotes: dict[str, dict[str, Any]] = {}
    ihsg: dict[str, Any] | None = None

    for row in rows:
        raw_sym = str(row.get("s") or "")
        vals = dict(zip(TV_WATCHLIST_COLUMNS, row.get("d") or []))
        code = normalize_code(vals.get("name") or raw_sym)
        close = _safe_num(vals.get("close"))
        change_pct = _safe_num(vals.get("change"))
        bar_date = _tv_time_to_wib_date(vals.get("time"))

        if raw_sym.upper() == "IDX:COMPOSITE" or code == "COMPOSITE":
            if close is not None:
                ihsg = {
                    "close": round(close, 2),
                    "change_pct": round(change_pct, 2) if change_pct is not None else 0.0,
                    "bar_date": bar_date,
                }
            continue

        if close is None:
            continue
        volume = _safe_num(vals.get("volume")) or 0.0
        atr = _safe_num(vals.get("ATR"))
        atr_pct = round(atr / close * 100.0, 2) if atr is not None and close > 0 else None
        open_p = _safe_num(vals.get("open"))
        high_p = _safe_num(vals.get("high"))
        low_p = _safe_num(vals.get("low"))

        quotes[code] = {
            "code": code,
            "ticker": f"{code}.JK",
            "close": round(close, 2),
            "open": round(open_p, 2) if open_p is not None else round(close, 2),
            "high": round(high_p, 2) if high_p is not None else round(close, 2),
            "low": round(low_p, 2) if low_p is not None else round(close, 2),
            "change_pct": round(change_pct, 2) if change_pct is not None else 0.0,
            "volume": volume,
            "val_b": round((close * volume) / 1e9, 2),
            "rel_vol_10d": round(_safe_num(vals.get("relative_volume_10d_calc")), 2)
            if _safe_num(vals.get("relative_volume_10d_calc")) is not None
            else None,
            "vwap": round(_safe_num(vals.get("VWAP")), 2) if _safe_num(vals.get("VWAP")) is not None else None,
            "ema20": round(_safe_num(vals.get("EMA20")), 2) if _safe_num(vals.get("EMA20")) is not None else None,
            "ema50": round(_safe_num(vals.get("EMA50")), 2) if _safe_num(vals.get("EMA50")) is not None else None,
            "rsi14": round(_safe_num(vals.get("RSI")), 1) if _safe_num(vals.get("RSI")) is not None else None,
            "stoch_k": round(_safe_num(vals.get("Stoch.K")), 1) if _safe_num(vals.get("Stoch.K")) is not None else None,
            "stoch_d": round(_safe_num(vals.get("Stoch.D")), 1) if _safe_num(vals.get("Stoch.D")) is not None else None,
            "atr_pct": atr_pct,
            "bar_date": bar_date,
            "quote_source": "tradingview",
        }

    return quotes, ihsg


def fetch_yf_quote(code: str) -> dict[str, Any] | None:
    import yfinance as yf

    nc = normalize_code(code)
    try:
        df = yf.download(
            f"{nc}.JK",
            period="5d",
            interval="1d",
            auto_adjust=False,
            multi_level_index=False,
            progress=False,
        )
        if df is None or df.empty:
            return None
        if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
            df = df.copy()
            df.columns = [c[0] for c in df.columns]
        df = df.dropna(subset=["Open", "High", "Low", "Close"]).copy()
        if df.empty:
            return None

        last = df.iloc[-1]
        bar_date = str(df.index[-1].date()) if hasattr(df.index[-1], "date") else str(df.index[-1])[:10]
        close = float(last["Close"])
        open_p = float(last["Open"])
        high_p = float(last["High"])
        low_p = float(last["Low"])
        volume = float(last["Volume"]) if "Volume" in df.columns and last["Volume"] == last["Volume"] else 0.0
        if len(df) >= 2:
            prev_close = float(df.iloc[-2]["Close"])
            change_pct = ((close - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
        else:
            change_pct = ((close - open_p) / open_p * 100.0) if open_p > 0 else 0.0

        return {
            "code": nc,
            "ticker": f"{nc}.JK",
            "close": round(close, 2),
            "open": round(open_p, 2),
            "high": round(high_p, 2),
            "low": round(low_p, 2),
            "change_pct": round(change_pct, 2),
            "volume": volume,
            "val_b": round((close * volume) / 1e9, 2),
            "rel_vol_10d": None,
            "vwap": None,
            "ema20": None,
            "ema50": None,
            "rsi14": None,
            "stoch_k": None,
            "stoch_d": None,
            "atr_pct": None,
            "bar_date": bar_date,
            "quote_source": "yfinance",
        }
    except Exception as exc:
        print(f"Watchlist yfinance fallback failed for {nc}: {exc}", flush=True)
        return None


def fetch_watchlist_quotes(
    codes: list[str],
    *,
    tv_fetcher: Callable[..., tuple[dict[str, dict[str, Any]], dict[str, Any] | None]] | None = None,
    yf_fetcher: Callable[[str], dict[str, Any] | None] | None = None,
    session: requests.Session | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any] | None]:
    clean_codes = []
    seen = set()
    for c in codes:
        nc = normalize_code(c)
        if nc and nc not in seen:
            seen.add(nc)
            clean_codes.append(nc)

    if tv_fetcher is None:
        quotes, ihsg = fetch_tv_quotes(clean_codes, include_ihsg=True, session=session)
    else:
        quotes, ihsg = tv_fetcher(clean_codes)

    result = dict(quotes)
    fallback = fetch_yf_quote if yf_fetcher is None else yf_fetcher
    for code in clean_codes:
        if code not in result:
            yf_q = fallback(code)
            if yf_q:
                result[code] = yf_q
    return result, ihsg


def detect_session_kind(now_wib: datetime, explicit: str = "auto") -> str:
    mode = str(explicit or "auto").strip().lower()
    if mode in ("midday", "preclose"):
        return mode
    ts = now_wib.astimezone(WIB) if now_wib.tzinfo is not None else now_wib.replace(tzinfo=WIB)
    return "midday" if ts.hour < 14 else "preclose"


def evaluate_watchlist_item(
    item: dict[str, Any],
    quote: dict[str, Any] | None,
    *,
    session_kind: str = "midday",
    near_threshold_pct: float = DEFAULT_NEAR_THRESHOLD_PCT,
    current_date: str | None = None,
) -> dict[str, Any]:
    if not quote or quote.get("close") is None:
        return {
            "item": item,
            "quote": quote,
            "missing_quote": True,
            "bar_date": None,
            "awaiting_new_session": False,
            "stale_bar": False,
            "alerts": [],
            "highest_severity": "NONE",
            "has_actionable_alert": False,
            "close_note": None,
        }

    price = float(quote["close"])
    day_high = float(quote.get("high") if quote.get("high") is not None else price)
    day_low = float(quote.get("low") if quote.get("low") is not None else price)
    change_pct = float(quote.get("change_pct") or 0.0)
    vwap = quote.get("vwap")
    ema20 = quote.get("ema20")
    bar_date = quote.get("bar_date")
    ref_date = item.get("reference_bar_date")
    awaiting_new_session = bool(ref_date and bar_date and bar_date <= ref_date)
    stale_bar = bool(current_date and bar_date and bar_date < current_date)
    allow_intraday_wick = not stale_bar

    vwap_delta_pct = round((price - float(vwap)) / float(vwap) * 100.0, 2) if vwap and float(vwap) > 0 else None
    ema20_delta_pct = round((price - float(ema20)) / float(ema20) * 100.0, 2) if ema20 and float(ema20) > 0 else None
    intraday_pos_pct = (
        round((price - day_low) / (day_high - day_low) * 100.0, 1)
        if day_high > day_low
        else None
    )

    alerts: list[tuple[str, str, str]] = []
    role = item.get("role", "WATCH")
    avg_price = item.get("avg_price")
    entry_price = item.get("entry_price")
    sl = item.get("stop_loss")
    tp1 = item.get("tp1")
    tp2 = item.get("tp2")
    lots = item.get("lots")

    pnl_pct = None
    pnl_rp = None
    sl_buffer_pct = None
    to_tp1_pct = None
    to_tp2_pct = None
    vs_entry_pct = None
    close_note = None

    if role == "HOLD":
        if avg_price and float(avg_price) > 0:
            ap = float(avg_price)
            pnl_pct = round((price - ap) / ap * 100.0, 2)
            if lots and int(lots) > 0:
                pnl_rp = int(round((price - ap) * int(lots) * 100))
        if sl and float(sl) > 0:
            sl_buffer_pct = round((price - float(sl)) / float(sl) * 100.0, 2)
        if tp1 and float(tp1) > 0 and price > 0:
            to_tp1_pct = round((float(tp1) - price) / price * 100.0, 2)
        if tp2 and float(tp2) > 0 and price > 0:
            to_tp2_pct = round((float(tp2) - price) / price * 100.0, 2)
    else:
        if entry_price and float(entry_price) > 0:
            ep = float(entry_price)
            vs_entry_pct = round((price - ep) / ep * 100.0, 2)

    if not awaiting_new_session:
        if change_pct <= -6.5:
            alerts.append(("CRITICAL", "ARB RISK", f"Down {change_pct:+.1f}% — watch ARB lock"))
        elif change_pct >= 18.0:
            alerts.append(("INFO", "ARA WATCH", f"Up {change_pct:+.1f}% — near ARA"))

        if role == "HOLD":
            if sl and float(sl) > 0:
                sl_f = float(sl)
                if price <= sl_f:
                    alerts.append(("CRITICAL", "CL BREACHED", f"Price {_fmt_rp(price)} <= CL {_fmt_rp(sl_f)}"))
                elif allow_intraday_wick and day_low <= sl_f:
                    alerts.append(("ACTION", "CL TESTED", f"Low {_fmt_rp(day_low)} touched CL {_fmt_rp(sl_f)}"))
                elif sl_buffer_pct is not None and 0 < sl_buffer_pct <= near_threshold_pct:
                    alerts.append(("WATCH", "NEAR CL", f"{sl_buffer_pct:.1f}% above CL"))

            if tp2 and float(tp2) > 0 and (price >= float(tp2) or (allow_intraday_wick and day_high >= float(tp2))):
                alerts.append(("ACTION", "TP2 HIT", f"Hit TP2 {_fmt_rp(tp2)} — lock/trail profit"))
            elif tp1 and float(tp1) > 0 and (price >= float(tp1) or (allow_intraday_wick and day_high >= float(tp1))):
                alerts.append(("ACTION", "TP1 HIT", f"Hit TP1 {_fmt_rp(tp1)} — partial TP / move CL to BEP"))
            elif tp1 and to_tp1_pct is not None and 0 < to_tp1_pct <= near_threshold_pct:
                alerts.append(("WATCH", "NEAR TP1", f"{to_tp1_pct:.1f}% to TP1"))

            if session_kind == "preclose" and not stale_bar and vwap is not None and intraday_pos_pct is not None:
                if price < float(vwap) and intraday_pos_pct <= 25.0 and change_pct <= -1.5:
                    close_note = "weak_close"
                elif price >= float(vwap) and intraday_pos_pct >= 75.0 and change_pct > 0.0:
                    close_note = "strong_close"
        else:  # WATCH
            if sl and float(sl) > 0 and price <= float(sl):
                alerts.append(("CRITICAL", "SETUP BROKEN", f"Price {_fmt_rp(price)} <= CL {_fmt_rp(sl)} — skip entry"))
            elif entry_price and float(entry_price) > 0 and price <= float(entry_price):
                if allow_intraday_wick and sl and float(sl) > 0 and day_low <= float(sl):
                    alerts.append(("ACTION", "IN BUY ZONE", f"Price {_fmt_rp(price)} <= Entry {_fmt_rp(entry_price)} (low {_fmt_rp(day_low)} pierced CL)"))
                else:
                    alerts.append(("ACTION", "IN BUY ZONE", f"Price {_fmt_rp(price)} <= Entry {_fmt_rp(entry_price)}"))
            elif allow_intraday_wick and sl and float(sl) > 0 and day_low <= float(sl) < price:
                alerts.append(("WATCH", "CL TESTED", f"Low {_fmt_rp(day_low)} dipped below CL {_fmt_rp(sl)}, recovered to {_fmt_rp(price)}"))
            elif allow_intraday_wick and entry_price and float(entry_price) > 0 and day_low <= float(entry_price) < price:
                alerts.append(("ACTION", "TOUCHED ENTRY", f"Low {_fmt_rp(day_low)} dipped to Entry {_fmt_rp(entry_price)}"))
            elif entry_price and vs_entry_pct is not None and 0 < vs_entry_pct <= near_threshold_pct:
                alerts.append(("WATCH", "NEAR ENTRY", f"{vs_entry_pct:.1f}% above Entry"))
            elif (tp1 and float(tp1) > 0 and price >= float(tp1)) or (vs_entry_pct is not None and vs_entry_pct >= 5.0):
                if vs_entry_pct is not None:
                    alerts.append(("INFO", "EXTENDED", f"{vs_entry_pct:+.1f}% above Entry — avoid chasing"))
                else:
                    alerts.append(("INFO", "EXTENDED", f"At/above TP1 {_fmt_rp(tp1)} — avoid chasing"))

    highest = max((a[0] for a in alerts), key=lambda s: _SEVERITY_RANK.get(s, 0), default="NONE")
    return {
        "item": item,
        "quote": quote,
        "missing_quote": False,
        "bar_date": bar_date,
        "awaiting_new_session": awaiting_new_session,
        "stale_bar": stale_bar,
        "price": price,
        "day_high": day_high,
        "day_low": day_low,
        "change_pct": change_pct,
        "vwap_delta_pct": vwap_delta_pct,
        "ema20_delta_pct": ema20_delta_pct,
        "intraday_pos_pct": intraday_pos_pct,
        "pnl_pct": pnl_pct,
        "pnl_rp": pnl_rp,
        "sl_buffer_pct": sl_buffer_pct,
        "to_tp1_pct": to_tp1_pct,
        "to_tp2_pct": to_tp2_pct,
        "vs_entry_pct": vs_entry_pct,
        "close_note": close_note,
        "alerts": alerts,
        "highest_severity": highest,
        "has_actionable_alert": highest in _ACTIONABLE_SEVERITIES,
    }


def _sort_key(ev: dict[str, Any]) -> tuple[int, str]:
    return (-_SEVERITY_RANK.get(ev.get("highest_severity", "NONE"), 0), ev["item"]["code"])


def _format_card(ev: dict[str, Any]) -> str:
    item = ev["item"]
    code = item["code"]
    src_tag = " [paper]" if item.get("source") == "paper_trade" else ""
    if ev.get("missing_quote"):
        return f"<b>{_esc(code)}</b>{src_tag} • <i>quote unavailable</i>"

    q = ev["quote"]
    role = item["role"]
    headline_bits = [f"<b>{_esc(code)}</b>{src_tag} • <b>{_fmt_rp(ev['price'])}</b> ({ev['change_pct']:+.2f}%)"]
    if role == "HOLD" and ev.get("pnl_pct") is not None:
        pnl_txt = f"PnL <b>{ev['pnl_pct']:+.2f}%</b>"
        if ev.get("pnl_rp") is not None:
            pnl_txt += f" ({ev['pnl_rp']:+,} Rp)"
        headline_bits.append(pnl_txt)
    elif role == "WATCH" and ev.get("vs_entry_pct") is not None:
        headline_bits.append(f"vs Buy <b>{ev['vs_entry_pct']:+.1f}%</b>")

    lines = ["  •  ".join(headline_bits)]

    stat_bits = [f"H/L {_fmt_rp(ev['day_high'])}/{_fmt_rp(ev['day_low'])}"]
    if ev.get("vwap_delta_pct") is not None:
        stat_bits.append(f"VWAP {ev['vwap_delta_pct']:+.1f}%")
    if q.get("rel_vol_10d") is not None:
        stat_bits.append(f"RVol {q['rel_vol_10d']:.2f}x")
    if q.get("rsi14") is not None:
        stat_bits.append(f"RSI {q['rsi14']:.0f}")
    if q.get("quote_source") == "yfinance":
        stat_bits.append("src:yf")
    lines.append("• " + " | ".join(stat_bits))

    lvl_bits = []
    if role == "HOLD" and item.get("avg_price"):
        lvl_bits.append(f"Avg {_fmt_rp(item['avg_price'])}")
    elif role == "WATCH" and item.get("entry_price"):
        lvl_bits.append(f"Buy {_fmt_rp(item['entry_price'])}")
    if item.get("stop_loss"):
        lvl_bits.append(f"CL {_fmt_rp(item['stop_loss'])}")
    if item.get("tp1"):
        lvl_bits.append(f"TP1 {_fmt_rp(item['tp1'])}")
    if item.get("tp2"):
        lvl_bits.append(f"TP2 {_fmt_rp(item['tp2'])}")
    if lvl_bits:
        lines.append("• Levels: " + " | ".join(lvl_bits))

    if ev.get("awaiting_new_session"):
        lines.append(f"• Status: Awaiting next session (last bar {_esc(ev.get('bar_date') or 'n/a')})")
    else:
        alerts = ev.get("alerts") or []
        if alerts:
            top_sev, top_tag, top_msg = sorted(alerts, key=lambda a: _SEVERITY_RANK.get(a[0], 0), reverse=True)[0]
            lines.append(f"• <b>{top_tag}</b> ({top_sev}): {_esc(top_msg)}")
        else:
            lines.append("• Status: On track (no trigger)")

    if ev.get("close_note") == "weak_close":
        lines.append("• <i>Pre-close: Weak close below VWAP near day low</i>")
    elif ev.get("close_note") == "strong_close":
        lines.append("• <i>Pre-close: Strong close above VWAP near day high</i>")

    if item.get("notes"):
        lines.append(f"• <i>Note: {_esc(item['notes'])}</i>")

    return "\n".join(lines)


def build_watchlist_blocks(
    evals: list[dict[str, Any]],
    *,
    now_wib: datetime,
    session_kind: str,
    ihsg: dict[str, Any] | None = None,
) -> list[str]:
    ts = now_wib.astimezone(WIB) if now_wib.tzinfo is not None else now_wib.replace(tzinfo=WIB)
    session_lbl = SESSION_LABELS.get(session_kind, "INTRADAY CHECK")

    holds = sorted([e for e in evals if e["item"]["role"] == "HOLD"], key=_sort_key)
    watches = sorted([e for e in evals if e["item"]["role"] == "WATCH"], key=_sort_key)
    alert_items = sorted([e for e in evals if e.get("has_actionable_alert")], key=_sort_key)
    missing = [e["item"]["code"] for e in evals if e.get("missing_quote")]

    bar_dates = [str(e.get("bar_date")) for e in evals if e.get("bar_date")]
    if ihsg and ihsg.get("bar_date"):
        bar_dates.append(str(ihsg["bar_date"]))
    latest_bar_date = max(bar_dates) if bar_dates else None
    time_line = ts.strftime("%d %b %Y, %H:%M WIB")
    if latest_bar_date and latest_bar_date < ts.strftime("%Y-%m-%d"):
        time_line += f"  •  Data: {latest_bar_date} (market closed)"

    head_lines = [
        f"<b>IDX WATCHLIST MONITOR • {_esc(session_lbl)}</b>",
        f"<i>{_esc(time_line)}</i>",
    ]
    summary_bits = []
    if ihsg and ihsg.get("close") is not None:
        summary_bits.append(f"IHSG <b>{ihsg['close']:,.2f}</b> ({ihsg.get('change_pct', 0.0):+.2f}%)")
    summary_bits.append(f"Hold: {len(holds)} | Watch: {len(watches)} | Alerts: <b>{len(alert_items)}</b>")
    head_lines.append("  •  ".join(summary_bits))

    blocks = ["\n".join(head_lines)]

    if alert_items:
        a_lines = ["━━━━━━━━━━━━━━", "<b>PRIORITY ALERTS</b>"]
        for ev in alert_items:
            top_sev, top_tag, top_msg = sorted(
                [a for a in ev["alerts"] if a[0] in _ACTIONABLE_SEVERITIES],
                key=lambda a: _SEVERITY_RANK.get(a[0], 0),
                reverse=True,
            )[0]
            a_lines.append(f"• <b>{_esc(ev['item']['code'])}</b> [{top_tag} / {top_sev}]: {_esc(top_msg)}")
        blocks.append("\n".join(a_lines))

    if holds:
        h_lines = ["━━━━━━━━━━━━━━", "<b>HOLDINGS (HOLD)</b>"]
        h_lines.extend(_format_card(e) for e in holds)
        blocks.append("\n\n".join([h_lines[0] + "\n" + h_lines[1]] + h_lines[2:]))

    if watches:
        w_lines = ["━━━━━━━━━━━━━━", "<b>ENTRY WATCHLIST (WATCH)</b>"]
        w_lines.extend(_format_card(e) for e in watches)
        blocks.append("\n\n".join([w_lines[0] + "\n" + w_lines[1]] + w_lines[2:]))

    if missing:
        blocks.append(f"<i>Missing quotes: {_esc(', '.join(missing))}</i>")

    return blocks


def tg_send_blocks(blocks: list[str]) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks: list[str] = []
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
                "chat_id": chat_id,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            },
            timeout=30,
        )
        if not resp.ok:
            raise RuntimeError(f"Telegram sendMessage HTTP {resp.status_code}: {resp.text[:300]}")


def run_monitor(
    *,
    session_kind: str = "auto",
    watchlist_path: str = DEFAULT_WATCHLIST_PATH,
    ledger_path: str = DEFAULT_LEDGER_PATH,
    ticker_specs: str | None = None,
    alert_only: bool | None = None,
    include_paper: bool | None = None,
    dry_run: bool = False,
    now_wib: datetime | None = None,
    tv_fetcher: Callable[..., tuple[dict[str, dict[str, Any]], dict[str, Any] | None]] | None = None,
    yf_fetcher: Callable[[str], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    now = now_wib or datetime.now(WIB)
    ts = now.astimezone(WIB) if now.tzinfo is not None else now.replace(tzinfo=WIB)
    resolved_session = detect_session_kind(ts, session_kind)

    if (
        SKIP_BEI_HOLIDAYS_ON_CRON
        and os.environ.get("GITHUB_EVENT_NAME") == "schedule"
        and ts.strftime("%Y-%m-%d") in BEI_HOLIDAYS_2027
    ):
        print(f"Skipping scheduled watchlist monitor: {ts.date()} is a BEI holiday.", flush=True)
        return {
            "sent": False,
            "skipped_reason": "bei_holiday",
            "item_count": 0,
            "alert_count": 0,
            "session_kind": resolved_session,
            "blocks": [],
            "evaluations": [],
        }

    items, config = resolve_watchlist_items(
        watchlist_path,
        ledger_path=ledger_path,
        ticker_specs=ticker_specs,
        include_paper_override=include_paper,
    )
    if not items:
        msg = "Watchlist monitor: no tickers configured (empty watchlist and no active paper trades)."
        print(msg, flush=True)
        return {
            "sent": False,
            "skipped_reason": "empty_watchlist",
            "item_count": 0,
            "alert_count": 0,
            "session_kind": resolved_session,
            "blocks": [],
            "evaluations": [],
        }

    effective_alert_only = (
        alert_only
        if alert_only is not None
        else _parse_bool_env(os.environ.get("WATCHLIST_ALERT_ONLY"), bool(config.get("alert_only", False)))
    )
    near_pct = float(config.get("near_threshold_pct", DEFAULT_NEAR_THRESHOLD_PCT))

    quotes, ihsg = fetch_watchlist_quotes(
        [it["code"] for it in items],
        tv_fetcher=tv_fetcher,
        yf_fetcher=yf_fetcher,
    )
    evals = [
        evaluate_watchlist_item(
            it,
            quotes.get(it["code"]),
            session_kind=resolved_session,
            near_threshold_pct=near_pct,
            current_date=ts.strftime("%Y-%m-%d"),
        )
        for it in items
    ]
    alert_count = sum(1 for e in evals if e.get("has_actionable_alert"))
    blocks = build_watchlist_blocks(evals, now_wib=ts, session_kind=resolved_session, ihsg=ihsg)

    if effective_alert_only and alert_count == 0:
        print(
            f"Watchlist monitor ({resolved_session}): {len(evals)} tickers checked, 0 actionable alerts (alert_only=True).",
            flush=True,
        )
        return {
            "sent": False,
            "skipped_reason": "no_alerts",
            "item_count": len(evals),
            "alert_count": 0,
            "session_kind": resolved_session,
            "blocks": blocks,
            "evaluations": evals,
        }

    if dry_run:
        print("\n\n".join(blocks))
        return {
            "sent": False,
            "skipped_reason": "dry_run",
            "item_count": len(evals),
            "alert_count": alert_count,
            "session_kind": resolved_session,
            "blocks": blocks,
            "evaluations": evals,
        }

    tg_send_blocks(blocks)
    return {
        "sent": True,
        "skipped_reason": None,
        "item_count": len(evals),
        "alert_count": alert_count,
        "session_kind": resolved_session,
        "blocks": blocks,
        "evaluations": evals,
    }


def _cmd_list(args: argparse.Namespace) -> int:
    items, config = resolve_watchlist_items(
        args.watchlist,
        ledger_path=args.ledger,
        include_paper_override=False if args.no_paper else None,
    )
    if not items:
        print(f"No watchlist tickers found in {args.watchlist} (include_paper={config.get('include_active_paper_trades', True) and not args.no_paper}).")
        return 0
    print(f"{'CODE':<6} {'ROLE':<6} {'SOURCE':<12} {'AVG/BUY':>9} {'CL':>9} {'TP1':>9} {'TP2':>9} {'LOTS':>6}  NOTES")
    print("-" * 82)
    for it in items:
        anchor = it["avg_price"] if it["role"] == "HOLD" else it["entry_price"]
        fmt = lambda v: f"{v:,.0f}" if v is not None else "-"
        lots_s = str(it["lots"]) if it.get("lots") else "-"
        print(
            f"{it['code']:<6} {it['role']:<6} {it['source']:<12} "
            f"{fmt(anchor):>9} {fmt(it['stop_loss']):>9} {fmt(it['tp1']):>9} {fmt(it['tp2']):>9} {lots_s:>6}  {it.get('notes', '')}"
        )
    return 0


def _cmd_add(args: argparse.Namespace) -> int:
    config = load_watchlist(args.watchlist)
    code = normalize_code(args.code)
    new_item = normalize_watchlist_item(
        {
            "code": code,
            "role": args.role,
            "avg_price": args.avg,
            "entry_price": args.entry,
            "stop_loss": args.sl,
            "tp1": args.tp1,
            "tp2": args.tp2,
            "lots": args.lots,
            "notes": args.notes or "",
        },
        source="manual",
    )
    if not new_item:
        print(f"Invalid ticker code: {args.code}")
        return 1
    existing = [it for it in config.get("items", []) if normalize_code(it.get("code") or it.get("ticker") or "") != code]
    existing.append(new_item)
    config["items"] = existing
    save_watchlist(config, args.watchlist)
    print(f"Saved {code} ({new_item['role']}) to {args.watchlist}")
    return 0


def _cmd_remove(args: argparse.Namespace) -> int:
    config = load_watchlist(args.watchlist)
    code = normalize_code(args.code)
    before = config.get("items", [])
    after = [it for it in before if normalize_code(it.get("code") or it.get("ticker") or "") != code]
    if len(after) == len(before):
        print(f"{code} not found in {args.watchlist}")
        return 1
    config["items"] = after
    save_watchlist(config, args.watchlist)
    print(f"Removed {code} from {args.watchlist}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="StockBrief lightweight 12:15/15:35 WIB watchlist monitor")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Fetch intraday quotes and emit watchlist monitor update")
    p_run.add_argument("--session", choices=("auto", "midday", "preclose"), default="auto")
    p_run.add_argument("--watchlist", default=os.environ.get("WATCHLIST_PATH", DEFAULT_WATCHLIST_PATH))
    p_run.add_argument("--ledger", default=os.environ.get("PAPER_TRADES_PATH", DEFAULT_LEDGER_PATH))
    p_run.add_argument("--tickers", default=None, help="Override watchlist specs (e.g. BBCA:HOLD:9200:8900:9600)")
    p_run.add_argument("--alert-only", action="store_true", help="Only send Telegram message when an alert triggers")
    p_run.add_argument("--no-paper", action="store_true", help="Do not auto-include active paper trades")
    p_run.add_argument("--dry-run", action="store_true", help="Print message blocks instead of sending to Telegram")

    p_list = sub.add_parser("list", help="Show resolved watchlist items")
    p_list.add_argument("--watchlist", default=os.environ.get("WATCHLIST_PATH", DEFAULT_WATCHLIST_PATH))
    p_list.add_argument("--ledger", default=os.environ.get("PAPER_TRADES_PATH", DEFAULT_LEDGER_PATH))
    p_list.add_argument("--no-paper", action="store_true")

    p_add = sub.add_parser("add", help="Add or update a ticker in watchlist.json")
    p_add.add_argument("code")
    p_add.add_argument("--role", choices=("HOLD", "WATCH"), default="WATCH")
    p_add.add_argument("--avg", type=float, default=None)
    p_add.add_argument("--entry", type=float, default=None)
    p_add.add_argument("--sl", type=float, default=None)
    p_add.add_argument("--tp1", type=float, default=None)
    p_add.add_argument("--tp2", type=float, default=None)
    p_add.add_argument("--lots", type=int, default=None)
    p_add.add_argument("--notes", default="")
    p_add.add_argument("--watchlist", default=os.environ.get("WATCHLIST_PATH", DEFAULT_WATCHLIST_PATH))

    p_rm = sub.add_parser("remove", help="Remove a ticker from watchlist.json")
    p_rm.add_argument("code")
    p_rm.add_argument("--watchlist", default=os.environ.get("WATCHLIST_PATH", DEFAULT_WATCHLIST_PATH))

    args = parser.parse_args(argv)
    if args.command == "run":
        run_monitor(
            session_kind=args.session,
            watchlist_path=args.watchlist,
            ledger_path=args.ledger,
            ticker_specs=args.tickers,
            alert_only=True if args.alert_only else None,
            include_paper=False if args.no_paper else None,
            dry_run=args.dry_run,
        )
        return 0
    if args.command == "list":
        return _cmd_list(args)
    if args.command == "add":
        return _cmd_add(args)
    if args.command == "remove":
        return _cmd_remove(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
