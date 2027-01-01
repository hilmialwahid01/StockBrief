from __future__ import annotations

import argparse
import html
import json
import os
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from broker_feed import WIB

DEFAULT_LEDGER_PATH = "data/paper_trades.json"
DEFAULT_MAX_HOLD_BULLISH = 10
DEFAULT_MAX_HOLD_GORENGAN = 5
DEFAULT_ENTRY_EXPIRY_DAYS = 3
DEFAULT_FEE_ROUNDTRIP_PCT = 0.40

ACTIONABLE_VERDICTS = ("BUY_WATCH", "WAIT_PULLBACK", "SPECULATIVE_WATCH")
ACTIVE_STATUSES = ("PENDING_ENTRY", "OPEN")
CLOSED_FILLED_STATUSES = ("WIN_TP2", "WIN_TP1", "LOSS_SL", "TIMEOUT")
CLOSED_STATUSES = ("WIN_TP2", "WIN_TP1", "LOSS_SL", "TIMEOUT", "EXPIRED_NO_FILL")


def _env_int(name: str, default: int) -> int:
    val = os.environ.get(name, "").strip()
    if not val:
        return default
    try:
        return max(1, int(val))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    val = os.environ.get(name, "").strip()
    if not val:
        return default
    try:
        return max(0.0, float(val))
    except ValueError:
        return default


def empty_ledger() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": None,
        "pass_signals_count": 0,
        "pass_keys": [],
        "trades": [],
    }


def load_ledger(path: str = DEFAULT_LEDGER_PATH) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return empty_ledger()
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return empty_ledger()
    out = empty_ledger()
    out.update(data)
    if not isinstance(out.get("trades"), list):
        out["trades"] = []
    if not isinstance(out.get("pass_keys"), list):
        out["pass_keys"] = []
    if not isinstance(out.get("pass_signals_count"), int):
        out["pass_signals_count"] = len(out["pass_keys"])
    return out


def save_ledger(ledger: dict[str, Any], path: str = DEFAULT_LEDGER_PATH) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ledger["updated_at"] = datetime.now(WIB).isoformat(timespec="seconds")
    payload = json.dumps(ledger, indent=2, ensure_ascii=False) + "\n"

    fd, tmp_name = tempfile.mkstemp(dir=str(p.parent), prefix=".paper_trades_", suffix=".tmp")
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


def record_signals(
    ledger: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    signal_date: str,
    created_at: str,
    engine: str,
    max_hold_bullish: int | None = None,
    max_hold_gorengan: int | None = None,
    entry_expiry_days: int | None = None,
) -> list[dict[str, Any]]:
    hold_bull = _env_int("PAPER_MAX_HOLD_BULLISH", DEFAULT_MAX_HOLD_BULLISH) if max_hold_bullish is None else max(1, int(max_hold_bullish))
    hold_gor = _env_int("PAPER_MAX_HOLD_GORENGAN", DEFAULT_MAX_HOLD_GORENGAN) if max_hold_gorengan is None else max(1, int(max_hold_gorengan))
    expiry_base = _env_int("PAPER_ENTRY_EXPIRY_DAYS", DEFAULT_ENTRY_EXPIRY_DAYS) if entry_expiry_days is None else max(1, int(entry_expiry_days))

    existing_ids = {t.get("id") for t in ledger.get("trades", [])}
    pass_keys = set(ledger.get("pass_keys", []))
    added: list[dict[str, Any]] = []

    for item in items:
        vis = item.get("vision") or {}
        if not vis:
            continue
        verdict = str(vis.get("verdict", "")).upper().strip()
        code = str(item.get("code", "")).upper().strip()
        if not code:
            continue

        if verdict == "PASS":
            pkey = f"{signal_date}_{code}"
            if pkey not in pass_keys:
                pass_keys.add(pkey)
                ledger.setdefault("pass_keys", []).append(pkey)
                ledger["pass_signals_count"] = int(ledger.get("pass_signals_count", 0)) + 1
            continue

        if verdict not in ACTIONABLE_VERDICTS:
            continue

        try:
            entry = float(vis.get("entry_price") or 0)
            sl = float(vis.get("stop_loss") or 0)
            tp1 = float(vis.get("tp1") or 0)
            tp2 = float(vis.get("tp2") or 0)
        except (TypeError, ValueError):
            continue

        if not (entry > 0 and sl > 0 and sl < entry and tp1 > entry and tp2 > tp1):
            continue

        group = str(item.get("bias", "BULLISH")).upper().strip()
        trade_id = f"{signal_date}_{code}_{group}"
        if trade_id in existing_ids:
            continue

        ref_date = str(item.get("last_date") or "").strip()
        bs = item.get("broker_summary") or None
        last_close = item.get("chart_close") if item.get("chart_close") is not None else item.get("close")

        trade = {
            "id": trade_id,
            "signal_date": signal_date,
            "created_at": created_at,
            "reference_bar_date": ref_date,
            "ticker": str(item.get("ticker") or f"{code}.JK"),
            "code": code,
            "group": group,
            "gorengan_phase": item.get("gorengan_phase"),
            "verdict": verdict,
            "conviction": int(vis.get("conviction") or 5),
            "engine": engine,
            "plan_adjusted": bool(vis.get("plan_adjusted")),
            "entry_price": entry,
            "stop_loss": sl,
            "tp1": tp1,
            "tp2": tp2,
            "rr1": vis.get("rr1"),
            "rr2": vis.get("rr2"),
            "max_hold_days": hold_gor if group == "GORENGAN" else hold_bull,
            "entry_expiry_days": expiry_base if verdict == "WAIT_PULLBACK" else min(2, expiry_base),
            "broker_accdist": bs.get("accdist_status") if bs else None,
            "broker_top3_ratio_pct": bs.get("top3_ratio_pct") if bs else None,
            "broker_foreign_net_b": bs.get("foreign_net_b") if bs else None,
            "broker_retail_warning": bool(bs.get("retail_absorption_warning")) if bs else None,
            "broker_provider": bs.get("provider") if bs else None,
            "status": "PENDING_ENTRY",
            "last_evaluated_date": ref_date,
            "pending_bars_seen": 0,
            "trading_days_held": 0,
            "tp1_hit": False,
            "tp1_hit_date": None,
            "fill_price": None,
            "entry_date": None,
            "exit_price": None,
            "exit_date": None,
            "exit_reason": None,
            "gross_pnl_pct": None,
            "net_pnl_pct": None,
            "r_multiple": None,
            "mfe_price": None,
            "mae_price": None,
            "mfe_pct": None,
            "mae_pct": None,
            "last_close": float(last_close) if last_close is not None else None,
            "unrealized_pnl_pct": None,
        }
        ledger.setdefault("trades", []).append(trade)
        existing_ids.add(trade_id)
        added.append(trade)

    return added


def fetch_ohlcv_bars(ticker: str, start_date: str) -> list[dict[str, Any]]:
    import yfinance as yf

    df = yf.download(
        ticker,
        start=start_date,
        interval="1d",
        auto_adjust=False,
        multi_level_index=False,
        progress=False,
    )
    if df is None or df.empty:
        return []
    if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
        df = df.copy()
        df.columns = [c[0] for c in df.columns]
    df = df.dropna(subset=["Open", "High", "Low", "Close"]).copy()
    if df.empty:
        return []
    bars: list[dict[str, Any]] = []
    for idx, row in df.iterrows():
        d_str = str(idx.date()) if hasattr(idx, "date") else str(idx)[:10]
        bars.append({
            "date": d_str,
            "open": float(row["Open"]),
            "high": float(row["High"]),
            "low": float(row["Low"]),
            "close": float(row["Close"]),
        })
    bars.sort(key=lambda b: b["date"])
    return bars


def _finalize_trade(
    trade: dict[str, Any],
    status: str,
    exit_price: float,
    exit_date: str,
    reason: str,
    fee_roundtrip_pct: float,
) -> None:
    fill_price = float(trade["fill_price"])
    sl = float(trade["stop_loss"])
    gross_pnl = (exit_price - fill_price) / fill_price * 100.0
    net_pnl = gross_pnl - fee_roundtrip_pct
    risk_per_share = fill_price - sl
    r_mult = (
        ((exit_price - fill_price) - (fill_price * fee_roundtrip_pct / 100.0)) / risk_per_share
        if risk_per_share > 0
        else None
    )

    trade["status"] = status
    trade["exit_price"] = round(exit_price, 2)
    trade["exit_date"] = exit_date
    trade["exit_reason"] = reason
    trade["gross_pnl_pct"] = round(gross_pnl, 2)
    trade["net_pnl_pct"] = round(net_pnl, 2)
    trade["r_multiple"] = round(r_mult, 2) if r_mult is not None else None
    if trade.get("mfe_price") is not None:
        trade["mfe_pct"] = round((float(trade["mfe_price"]) - fill_price) / fill_price * 100.0, 2)
    if trade.get("mae_price") is not None:
        trade["mae_pct"] = round((float(trade["mae_price"]) - fill_price) / fill_price * 100.0, 2)
    trade["unrealized_pnl_pct"] = None


def _update_open_marks(trade: dict[str, Any]) -> None:
    fill_price = trade.get("fill_price")
    last_close = trade.get("last_close")
    if fill_price is None or float(fill_price) <= 0:
        return
    fp = float(fill_price)
    if trade.get("mfe_price") is not None:
        trade["mfe_pct"] = round((float(trade["mfe_price"]) - fp) / fp * 100.0, 2)
    if trade.get("mae_price") is not None:
        trade["mae_pct"] = round((float(trade["mae_price"]) - fp) / fp * 100.0, 2)
    if last_close is not None:
        mark_px = (0.5 * float(trade["tp1"]) + 0.5 * float(last_close)) if trade.get("tp1_hit") else float(last_close)
        trade["unrealized_pnl_pct"] = round((mark_px - fp) / fp * 100.0, 2)


def evaluate_trade_against_bars(
    trade: dict[str, Any],
    bars: list[dict[str, Any]],
    *,
    fee_roundtrip_pct: float = DEFAULT_FEE_ROUNDTRIP_PCT,
) -> list[dict[str, Any]]:
    if trade.get("status") not in ACTIVE_STATUSES:
        return []

    cutoff = str(trade.get("last_evaluated_date") or trade.get("reference_bar_date") or "")
    new_bars = sorted(
        [b for b in bars if str(b.get("date", "")) > cutoff],
        key=lambda b: str(b["date"]),
    )
    if not new_bars:
        return []

    entry = float(trade["entry_price"])
    sl = float(trade["stop_loss"])
    tp1 = float(trade["tp1"])
    tp2 = float(trade["tp2"])
    max_hold = int(trade["max_hold_days"])
    expiry_days = int(trade["entry_expiry_days"])

    events: list[dict[str, Any]] = []

    for bar in new_bars:
        bar_date = str(bar["date"])
        open_p = float(bar["open"])
        high_p = float(bar["high"])
        low_p = float(bar["low"])
        close_p = float(bar["close"])

        trade["last_evaluated_date"] = bar_date
        trade["last_close"] = round(close_p, 2)

        if trade["status"] == "PENDING_ENTRY":
            trade["pending_bars_seen"] = int(trade.get("pending_bars_seen", 0)) + 1

            # Gap below SL before fill invalidates the trade plan without filling.
            if open_p <= sl:
                trade["status"] = "EXPIRED_NO_FILL"
                trade["exit_date"] = bar_date
                trade["exit_reason"] = "Opened below stop loss before fill"
                events.append({"event": "EXPIRED_NO_FILL", "id": trade["id"], "ticker": trade["ticker"], "date": bar_date})
                break

            if low_p <= entry:
                fill_price = min(entry, open_p)
                trade["status"] = "OPEN"
                trade["entry_date"] = bar_date
                trade["fill_price"] = round(fill_price, 2)
                trade["trading_days_held"] = 1
                trade["mfe_price"] = high_p
                trade["mae_price"] = low_p
                events.append({
                    "event": "FILLED",
                    "id": trade["id"],
                    "ticker": trade["ticker"],
                    "date": bar_date,
                    "price": trade["fill_price"],
                })

                # Conservative same-bar exit ordering on fill day: SL before TP.
                if low_p <= sl:
                    _finalize_trade(trade, "LOSS_SL", sl, bar_date, "Stop loss hit on entry bar", fee_roundtrip_pct)
                    events.append({
                        "event": "CLOSED_LOSS_SL",
                        "id": trade["id"],
                        "ticker": trade["ticker"],
                        "date": bar_date,
                        "status": trade["status"],
                        "net_pnl_pct": trade["net_pnl_pct"],
                    })
                    break
                if high_p >= tp2:
                    trade["tp1_hit"] = True
                    trade["tp1_hit_date"] = bar_date
                    exit_px = 0.5 * tp1 + 0.5 * tp2
                    _finalize_trade(trade, "WIN_TP2", exit_px, bar_date, "TP1 & TP2 hit on entry bar", fee_roundtrip_pct)
                    events.append({
                        "event": "CLOSED_WIN_TP2",
                        "id": trade["id"],
                        "ticker": trade["ticker"],
                        "date": bar_date,
                        "status": trade["status"],
                        "net_pnl_pct": trade["net_pnl_pct"],
                    })
                    break
                if high_p >= tp1:
                    trade["tp1_hit"] = True
                    trade["tp1_hit_date"] = bar_date
                    events.append({
                        "event": "TP1_HIT",
                        "id": trade["id"],
                        "ticker": trade["ticker"],
                        "date": bar_date,
                        "price": tp1,
                    })
                    if trade["trading_days_held"] >= max_hold:
                        exit_px = 0.5 * tp1 + 0.5 * close_p
                        est_net = (exit_px - fill_price) / fill_price * 100.0 - fee_roundtrip_pct
                        final_status = "WIN_TP1" if est_net > 0 else "TIMEOUT"
                        _finalize_trade(
                            trade, final_status, exit_px, bar_date,
                            f"TP1 locked; remaining 50% closed at {max_hold}d timeout",
                            fee_roundtrip_pct,
                        )
                        events.append({
                            "event": f"CLOSED_{final_status}",
                            "id": trade["id"],
                            "ticker": trade["ticker"],
                            "date": bar_date,
                            "status": trade["status"],
                            "net_pnl_pct": trade["net_pnl_pct"],
                        })
                        break
                elif trade["trading_days_held"] >= max_hold:
                    _finalize_trade(trade, "TIMEOUT", close_p, bar_date, f"Max hold ({max_hold}d) reached", fee_roundtrip_pct)
                    events.append({
                        "event": "CLOSED_TIMEOUT",
                        "id": trade["id"],
                        "ticker": trade["ticker"],
                        "date": bar_date,
                        "status": trade["status"],
                        "net_pnl_pct": trade["net_pnl_pct"],
                    })
                    break
            elif trade["pending_bars_seen"] >= expiry_days:
                trade["status"] = "EXPIRED_NO_FILL"
                trade["exit_date"] = bar_date
                trade["exit_reason"] = f"No fill in {trade['pending_bars_seen']} sessions"
                events.append({"event": "EXPIRED_NO_FILL", "id": trade["id"], "ticker": trade["ticker"], "date": bar_date})
                break

        elif trade["status"] == "OPEN":
            fill_price = float(trade["fill_price"])
            trade["trading_days_held"] = int(trade.get("trading_days_held", 0)) + 1
            trade["mfe_price"] = max(float(trade.get("mfe_price") or high_p), high_p)
            trade["mae_price"] = min(float(trade.get("mae_price") or low_p), low_p)

            if not trade.get("tp1_hit"):
                # Conservative: SL checked before TP on ambiguous same-bar touches.
                if low_p <= sl:
                    exit_px = min(open_p, sl)
                    reason = "Gapped below stop loss" if open_p < sl else "Stop loss hit"
                    _finalize_trade(trade, "LOSS_SL", exit_px, bar_date, reason, fee_roundtrip_pct)
                    events.append({
                        "event": "CLOSED_LOSS_SL",
                        "id": trade["id"],
                        "ticker": trade["ticker"],
                        "date": bar_date,
                        "status": trade["status"],
                        "net_pnl_pct": trade["net_pnl_pct"],
                    })
                    break
                if high_p >= tp2:
                    trade["tp1_hit"] = True
                    trade["tp1_hit_date"] = bar_date
                    exit_px = 0.5 * tp1 + 0.5 * tp2
                    _finalize_trade(trade, "WIN_TP2", exit_px, bar_date, "TP1 & TP2 hit", fee_roundtrip_pct)
                    events.append({
                        "event": "CLOSED_WIN_TP2",
                        "id": trade["id"],
                        "ticker": trade["ticker"],
                        "date": bar_date,
                        "status": trade["status"],
                        "net_pnl_pct": trade["net_pnl_pct"],
                    })
                    break
                if high_p >= tp1:
                    trade["tp1_hit"] = True
                    trade["tp1_hit_date"] = bar_date
                    events.append({
                        "event": "TP1_HIT",
                        "id": trade["id"],
                        "ticker": trade["ticker"],
                        "date": bar_date,
                        "price": tp1,
                    })
                    if trade["trading_days_held"] >= max_hold:
                        exit_px = 0.5 * tp1 + 0.5 * close_p
                        est_net = (exit_px - fill_price) / fill_price * 100.0 - fee_roundtrip_pct
                        final_status = "WIN_TP1" if est_net > 0 else "TIMEOUT"
                        _finalize_trade(
                            trade, final_status, exit_px, bar_date,
                            f"TP1 locked; remaining 50% closed at {max_hold}d timeout",
                            fee_roundtrip_pct,
                        )
                        events.append({
                            "event": f"CLOSED_{final_status}",
                            "id": trade["id"],
                            "ticker": trade["ticker"],
                            "date": bar_date,
                            "status": trade["status"],
                            "net_pnl_pct": trade["net_pnl_pct"],
                        })
                        break
                elif trade["trading_days_held"] >= max_hold:
                    _finalize_trade(trade, "TIMEOUT", close_p, bar_date, f"Max hold ({max_hold}d) reached", fee_roundtrip_pct)
                    events.append({
                        "event": "CLOSED_TIMEOUT",
                        "id": trade["id"],
                        "ticker": trade["ticker"],
                        "date": bar_date,
                        "status": trade["status"],
                        "net_pnl_pct": trade["net_pnl_pct"],
                    })
                    break
            else:
                # TP1 already locked; remaining 50% has a breakeven stop at fill_price.
                if low_p <= fill_price:
                    rem_exit = min(open_p, fill_price)
                    exit_px = 0.5 * tp1 + 0.5 * rem_exit
                    est_net = (exit_px - fill_price) / fill_price * 100.0 - fee_roundtrip_pct
                    final_status = "WIN_TP1" if est_net > 0 else "TIMEOUT"
                    _finalize_trade(
                        trade, final_status, exit_px, bar_date,
                        "TP1 locked; remaining 50% stopped at BEP",
                        fee_roundtrip_pct,
                    )
                    events.append({
                        "event": f"CLOSED_{final_status}",
                        "id": trade["id"],
                        "ticker": trade["ticker"],
                        "date": bar_date,
                        "status": trade["status"],
                        "net_pnl_pct": trade["net_pnl_pct"],
                    })
                    break
                if high_p >= tp2:
                    exit_px = 0.5 * tp1 + 0.5 * tp2
                    _finalize_trade(trade, "WIN_TP2", exit_px, bar_date, "TP1 & TP2 hit", fee_roundtrip_pct)
                    events.append({
                        "event": "CLOSED_WIN_TP2",
                        "id": trade["id"],
                        "ticker": trade["ticker"],
                        "date": bar_date,
                        "status": trade["status"],
                        "net_pnl_pct": trade["net_pnl_pct"],
                    })
                    break
                if trade["trading_days_held"] >= max_hold:
                    exit_px = 0.5 * tp1 + 0.5 * close_p
                    est_net = (exit_px - fill_price) / fill_price * 100.0 - fee_roundtrip_pct
                    final_status = "WIN_TP1" if est_net > 0 else "TIMEOUT"
                    _finalize_trade(
                        trade, final_status, exit_px, bar_date,
                        f"TP1 locked; remaining 50% closed at {max_hold}d timeout",
                        fee_roundtrip_pct,
                    )
                    events.append({
                        "event": f"CLOSED_{final_status}",
                        "id": trade["id"],
                        "ticker": trade["ticker"],
                        "date": bar_date,
                        "status": trade["status"],
                        "net_pnl_pct": trade["net_pnl_pct"],
                    })
                    break

    if trade["status"] == "OPEN":
        _update_open_marks(trade)

    return events


def evaluate_open_trades(
    ledger: dict[str, Any],
    *,
    bar_fetcher: Callable[[str, str], list[dict[str, Any]]] | None = None,
    fee_roundtrip_pct: float | None = None,
) -> dict[str, Any]:
    fee = (
        _env_float("PAPER_FEE_ROUNDTRIP_PCT", DEFAULT_FEE_ROUNDTRIP_PCT)
        if fee_roundtrip_pct is None
        else max(0.0, float(fee_roundtrip_pct))
    )
    fetcher = fetch_ohlcv_bars if bar_fetcher is None else bar_fetcher

    active = [t for t in ledger.get("trades", []) if t.get("status") in ACTIVE_STATUSES]
    summary: dict[str, Any] = {
        "evaluated_count": len(active),
        "newly_filled": [],
        "newly_tp1": [],
        "newly_closed": [],
        "errors": [],
    }
    if not active:
        return summary

    by_ticker: dict[str, list[dict[str, Any]]] = {}
    for trade in active:
        by_ticker.setdefault(trade["ticker"], []).append(trade)

    for ticker, trades in by_ticker.items():
        date_candidates = [
            str(t.get("last_evaluated_date") or t.get("reference_bar_date") or t.get("signal_date") or "")
            for t in trades
        ]
        earliest = min(d for d in date_candidates if d) if any(date_candidates) else date.today().isoformat()
        try:
            start_dt = date.fromisoformat(earliest) - timedelta(days=2)
            start_str = start_dt.isoformat()
        except ValueError:
            start_str = earliest

        try:
            bars = fetcher(ticker, start_str)
        except Exception as exc:
            summary["errors"].append(f"{ticker}: {exc}")
            print(f"Paper tracker bar fetch skipped for {ticker}: {exc}", flush=True)
            continue

        for trade in trades:
            evs = evaluate_trade_against_bars(trade, bars, fee_roundtrip_pct=fee)
            for ev in evs:
                kind = ev["event"]
                if kind == "FILLED":
                    summary["newly_filled"].append(ev)
                elif kind == "TP1_HIT":
                    summary["newly_tp1"].append(ev)
                elif kind.startswith("CLOSED_") or kind == "EXPIRED_NO_FILL":
                    summary["newly_closed"].append(ev)

    return summary


def _mean(vals: list[float]) -> float | None:
    return round(sum(vals) / len(vals), 2) if vals else None


def _summarize_subset(trades: list[dict[str, Any]]) -> dict[str, Any]:
    signals = len(trades)
    pending = sum(1 for t in trades if t.get("status") == "PENDING_ENTRY")
    open_cnt = sum(1 for t in trades if t.get("status") == "OPEN")
    expired = sum(1 for t in trades if t.get("status") == "EXPIRED_NO_FILL")
    closed_filled = [t for t in trades if t.get("status") in CLOSED_FILLED_STATUSES]
    closed_cnt = len(closed_filled)

    resolved_signals = signals - pending
    fill_rate = round((open_cnt + closed_cnt) / resolved_signals * 100.0, 1) if resolved_signals > 0 else None

    win_tp2 = sum(1 for t in closed_filled if t.get("status") == "WIN_TP2")
    win_tp1 = sum(1 for t in closed_filled if t.get("status") == "WIN_TP1")
    loss_sl = sum(1 for t in closed_filled if t.get("status") == "LOSS_SL")
    timeout_win = sum(1 for t in closed_filled if t.get("status") == "TIMEOUT" and (t.get("net_pnl_pct") or 0) > 0)
    timeout_loss = sum(1 for t in closed_filled if t.get("status") == "TIMEOUT" and (t.get("net_pnl_pct") or 0) <= 0)

    wins = win_tp2 + win_tp1 + timeout_win
    losses = loss_sl + timeout_loss

    win_rate = round(wins / closed_cnt * 100.0, 1) if closed_cnt > 0 else None
    tp1_hit_rate = round((win_tp2 + win_tp1) / closed_cnt * 100.0, 1) if closed_cnt > 0 else None
    tp2_hit_rate = round(win_tp2 / closed_cnt * 100.0, 1) if closed_cnt > 0 else None

    returns = [float(t["net_pnl_pct"]) for t in closed_filled if t.get("net_pnl_pct") is not None]
    win_returns = [r for r in returns if r > 0]
    loss_returns = [r for r in returns if r <= 0]
    r_mults = [float(t["r_multiple"]) for t in closed_filled if t.get("r_multiple") is not None]
    mfes = [float(t["mfe_pct"]) for t in closed_filled if t.get("mfe_pct") is not None]
    maes = [float(t["mae_pct"]) for t in closed_filled if t.get("mae_pct") is not None]

    gross_gain = sum(win_returns)
    gross_loss = abs(sum(loss_returns))
    if gross_loss > 0:
        profit_factor: float | None = round(gross_gain / gross_loss, 2)
    else:
        profit_factor = None

    return {
        "signals": signals,
        "pending": pending,
        "open": open_cnt,
        "expired_no_fill": expired,
        "closed_filled": closed_cnt,
        "fill_rate_pct": fill_rate,
        "win_tp2_count": win_tp2,
        "win_tp1_count": win_tp1,
        "loss_sl_count": loss_sl,
        "timeout_win_count": timeout_win,
        "timeout_loss_count": timeout_loss,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": win_rate,
        "tp1_hit_rate_pct": tp1_hit_rate,
        "tp2_hit_rate_pct": tp2_hit_rate,
        "avg_return_pct": _mean(returns),
        "avg_win_pct": _mean(win_returns),
        "avg_loss_pct": _mean(loss_returns),
        "expectancy_r": _mean(r_mults),
        "profit_factor": profit_factor,
        "cumulative_return_pct": round(sum(returns), 2) if returns else None,
        "avg_mfe_pct": _mean(mfes),
        "avg_mae_pct": _mean(maes),
    }


def _broker_bucket(trade: dict[str, Any]) -> str:
    status = trade.get("broker_accdist")
    if status in ("BIG_ACC", "ACC"):
        return "ACC"
    if status in ("DIST", "BIG_DIST"):
        return "DIST"
    if status == "NEUTRAL":
        return "NEUTRAL"
    return "NO_DATA"


def _conviction_bucket(trade: dict[str, Any]) -> str:
    conv = int(trade.get("conviction") or 0)
    if conv >= 8:
        return "high_8_10"
    if conv >= 5:
        return "mid_5_7"
    return "low_1_4"


def compute_tracker_stats(ledger: dict[str, Any], *, recent_n: int = 20) -> dict[str, Any]:
    trades = list(ledger.get("trades", []))
    closed_sorted = sorted(
        [t for t in trades if t.get("status") in CLOSED_FILLED_STATUSES],
        key=lambda t: (str(t.get("exit_date") or ""), str(t.get("id") or "")),
    )
    recent_slice = closed_sorted[-recent_n:] if recent_n > 0 else []

    by_group = {
        "BULLISH": _summarize_subset([t for t in trades if t.get("group") == "BULLISH"]),
        "GORENGAN": _summarize_subset([t for t in trades if t.get("group") == "GORENGAN"]),
    }

    by_verdict: dict[str, dict[str, Any]] = {}
    for v in ACTIONABLE_VERDICTS:
        sub = [t for t in trades if t.get("verdict") == v]
        if sub:
            by_verdict[v] = _summarize_subset(sub)

    by_conviction = {
        "high_8_10": _summarize_subset([t for t in trades if _conviction_bucket(t) == "high_8_10"]),
        "mid_5_7": _summarize_subset([t for t in trades if _conviction_bucket(t) == "mid_5_7"]),
        "low_1_4": _summarize_subset([t for t in trades if _conviction_bucket(t) == "low_1_4"]),
    }

    by_broker_accdist = {
        bucket: _summarize_subset([t for t in trades if _broker_bucket(t) == bucket])
        for bucket in ("ACC", "NEUTRAL", "DIST", "NO_DATA")
    }

    engines = sorted({str(t.get("engine") or "unknown") for t in trades})
    by_engine = {eng: _summarize_subset([t for t in trades if str(t.get("engine") or "unknown") == eng]) for eng in engines}

    active_trades = [
        {
            "id": t["id"],
            "ticker": t["ticker"],
            "group": t["group"],
            "verdict": t["verdict"],
            "status": t["status"],
            "entry_price": t["entry_price"],
            "fill_price": t.get("fill_price"),
            "stop_loss": t["stop_loss"],
            "tp1": t["tp1"],
            "tp2": t["tp2"],
            "tp1_hit": bool(t.get("tp1_hit")),
            "trading_days_held": t.get("trading_days_held", 0),
            "unrealized_pnl_pct": t.get("unrealized_pnl_pct"),
            "broker_accdist": t.get("broker_accdist"),
        }
        for t in trades
        if t.get("status") in ACTIVE_STATUSES
    ]

    return {
        "overall": _summarize_subset(trades),
        "recent": _summarize_subset(recent_slice),
        "recent_n": recent_n,
        "pass_signals_count": int(ledger.get("pass_signals_count", 0)),
        "by_group": by_group,
        "by_verdict": by_verdict,
        "by_conviction": by_conviction,
        "by_broker_accdist": by_broker_accdist,
        "by_engine": by_engine,
        "active_trades": active_trades,
    }


def _fmt_opt_pct(val: float | None, signed: bool = False) -> str:
    if val is None:
        return "n/a"
    return f"{val:+.2f}%" if signed else f"{val:.1f}%"


def _fmt_opt_num(val: float | None, suffix: str = "", signed: bool = False) -> str:
    if val is None:
        return "n/a"
    return f"{val:+.2f}{suffix}" if signed else f"{val:.2f}{suffix}"


def format_tracker_telegram_block(stats: dict[str, Any], events: dict[str, Any] | None = None) -> str:
    ov = stats["overall"]
    lines = ["━━━━━━━━━━━━━━", "<b>PAPER-TRADE TRACKER</b>"]

    if ov["closed_filled"] == 0:
        lines.append(
            f"Tracking <b>{ov['open']}</b> active / <b>{ov['pending']}</b> pending paper calls — "
            "win-rate populates once calls resolve."
        )
        if ov["expired_no_fill"] > 0 or stats.get("pass_signals_count", 0) > 0:
            lines.append(
                f"• Expired: {ov['expired_no_fill']}  |  PASS skipped: {stats.get('pass_signals_count', 0)}"
            )
    else:
        lines.append(
            f"• Win Rate: <b>{_fmt_opt_pct(ov['win_rate_pct'])}</b> ({ov['wins']}W / {ov['losses']}L of {ov['closed_filled']} closed)"
        )
        lines.append(
            f"• Hit TP1: <b>{_fmt_opt_pct(ov['tp1_hit_rate_pct'])}</b>  |  "
            f"Hit TP2: <b>{_fmt_opt_pct(ov['tp2_hit_rate_pct'])}</b>  |  "
            f"Avg Net: <b>{_fmt_opt_pct(ov['avg_return_pct'], signed=True)}</b>"
        )
        lines.append(
            f"• Expectancy: <b>{_fmt_opt_num(ov['expectancy_r'], 'R', signed=True)}</b>  |  "
            f"PF: <b>{_fmt_opt_num(ov['profit_factor'])}</b>  |  "
            f"Cum: {_fmt_opt_pct(ov['cumulative_return_pct'], signed=True)}"
        )
        lines.append(
            f"• Active: {ov['open']}  |  Pending: {ov['pending']}  |  "
            f"Fill Rate: {_fmt_opt_pct(ov['fill_rate_pct'])}"
        )

        group_parts = []
        for g_key, g_lbl in (("BULLISH", "Bullish"), ("GORENGAN", "Gorengan")):
            g = stats["by_group"][g_key]
            if g["closed_filled"] > 0:
                group_parts.append(f"{g_lbl} {_fmt_opt_pct(g['win_rate_pct'])} ({g['closed_filled']})")
        if group_parts:
            lines.append("• Split: " + "  |  ".join(group_parts))

        broker_parts = []
        for b_key, b_lbl in (("ACC", "Acc"), ("DIST", "Dist")):
            b = stats["by_broker_accdist"][b_key]
            if b["closed_filled"] > 0:
                broker_parts.append(f"{b_lbl} {_fmt_opt_pct(b['win_rate_pct'])} ({b['closed_filled']})")
        if broker_parts:
            lines.append("• Broker WR: " + "  |  ".join(broker_parts))

    if events:
        updates: list[str] = []
        for ev in events.get("newly_closed", [])[:6]:
            t_lbl = html.escape(str(ev.get("ticker", "")))
            if ev.get("event") == "EXPIRED_NO_FILL":
                updates.append(f"  – {t_lbl}: EXPIRED (no fill)")
            else:
                st = html.escape(str(ev.get("status", "")))
                pnl = ev.get("net_pnl_pct")
                pnl_txt = f" ({pnl:+.2f}%)" if pnl is not None else ""
                updates.append(f"  – {t_lbl}: <b>{st}</b>{pnl_txt}")
        for ev in events.get("newly_tp1", [])[:4]:
            t_lbl = html.escape(str(ev.get("ticker", "")))
            updates.append(f"  – {t_lbl}: TP1 hit (50% locked, BEP active)")
        for ev in events.get("newly_filled", [])[:4]:
            t_lbl = html.escape(str(ev.get("ticker", "")))
            px = ev.get("price")
            px_txt = f" @ Rp {px:,.0f}" if px is not None else ""
            updates.append(f"  – {t_lbl}: FILLED{px_txt}")
        if updates:
            lines.append("<b>Today's Paper Updates:</b>")
            lines.extend(updates)

    return "\n".join(lines)


def format_tracker_cli_report(
    stats: dict[str, Any],
    ledger: dict[str, Any],
    *,
    group_filter: str | None = None,
) -> str:
    if group_filter:
        gf = group_filter.upper().strip()
        sub = _summarize_subset([t for t in ledger.get("trades", []) if t.get("group") == gf])
        title = f"StockBrief Paper-Trade Report [{gf}]"
    else:
        sub = stats["overall"]
        title = "StockBrief Paper-Trade Report [ALL]"

    lines = [
        title,
        "=" * len(title),
        f"Updated:          {ledger.get('updated_at') or 'never'}",
        f"Signals logged:   {sub['signals']} (PASS skipped: {stats.get('pass_signals_count', 0)})",
        f"Pending / Open:   {sub['pending']} / {sub['open']}",
        f"Expired no-fill:  {sub['expired_no_fill']}",
        f"Closed (filled):  {sub['closed_filled']}  |  Fill rate: {_fmt_opt_pct(sub['fill_rate_pct'])}",
        f"Win / Loss:       {sub['wins']}W / {sub['losses']}L  |  Win rate: {_fmt_opt_pct(sub['win_rate_pct'])}",
        f"TP2 / TP1 / SL:   {sub['win_tp2_count']} / {sub['win_tp1_count']} / {sub['loss_sl_count']}",
        f"Timeout W / L:    {sub['timeout_win_count']} / {sub['timeout_loss_count']}",
        f"TP1 / TP2 hit %:  {_fmt_opt_pct(sub['tp1_hit_rate_pct'])} / {_fmt_opt_pct(sub['tp2_hit_rate_pct'])}",
        f"Avg net return:   {_fmt_opt_pct(sub['avg_return_pct'], signed=True)} (Win {_fmt_opt_pct(sub['avg_win_pct'], signed=True)} / Loss {_fmt_opt_pct(sub['avg_loss_pct'], signed=True)})",
        f"Cumulative net:   {_fmt_opt_pct(sub['cumulative_return_pct'], signed=True)}",
        f"Expectancy (R):   {_fmt_opt_num(sub['expectancy_r'], 'R', signed=True)}",
        f"Profit factor:    {_fmt_opt_num(sub['profit_factor'])}",
        f"Avg MFE / MAE:    {_fmt_opt_pct(sub['avg_mfe_pct'], signed=True)} / {_fmt_opt_pct(sub['avg_mae_pct'], signed=True)}",
    ]

    if not group_filter:
        lines.append("\nBy Group:")
        for key in ("BULLISH", "GORENGAN"):
            g = stats["by_group"][key]
            lines.append(
                f"  {key:<10} closed={g['closed_filled']:<3} wr={_fmt_opt_pct(g['win_rate_pct']):<6} "
                f"avg={_fmt_opt_pct(g['avg_return_pct'], signed=True):<8} expR={_fmt_opt_num(g['expectancy_r'], 'R', signed=True)}"
            )
        lines.append("\nBy Broker Acc/Dist:")
        for key in ("ACC", "NEUTRAL", "DIST", "NO_DATA"):
            b = stats["by_broker_accdist"][key]
            lines.append(
                f"  {key:<10} closed={b['closed_filled']:<3} wr={_fmt_opt_pct(b['win_rate_pct']):<6} "
                f"avg={_fmt_opt_pct(b['avg_return_pct'], signed=True):<8}"
            )
        lines.append("\nBy Conviction:")
        for key in ("high_8_10", "mid_5_7", "low_1_4"):
            c = stats["by_conviction"][key]
            lines.append(
                f"  {key:<10} closed={c['closed_filled']:<3} wr={_fmt_opt_pct(c['win_rate_pct']):<6} "
                f"avg={_fmt_opt_pct(c['avg_return_pct'], signed=True):<8}"
            )
    return "\n".join(lines)


def format_tracker_markdown_report(stats: dict[str, Any], ledger: dict[str, Any]) -> str:
    ov = stats["overall"]
    lines = [
        "### StockBrief Paper-Trade Scorecard",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Signals / Closed | {ov['signals']} / {ov['closed_filled']} |",
        f"| Active / Pending | {ov['open']} / {ov['pending']} |",
        f"| Win Rate | {_fmt_opt_pct(ov['win_rate_pct'])} ({ov['wins']}W / {ov['losses']}L) |",
        f"| TP1 / TP2 Hit Rate | {_fmt_opt_pct(ov['tp1_hit_rate_pct'])} / {_fmt_opt_pct(ov['tp2_hit_rate_pct'])} |",
        f"| Avg Net Return | {_fmt_opt_pct(ov['avg_return_pct'], signed=True)} |",
        f"| Expectancy (R) | {_fmt_opt_num(ov['expectancy_r'], 'R', signed=True)} |",
        f"| Profit Factor | {_fmt_opt_num(ov['profit_factor'])} |",
        f"| Fill Rate | {_fmt_opt_pct(ov['fill_rate_pct'])} |",
    ]
    return "\n".join(lines)


def format_tracker_history(
    ledger: dict[str, Any],
    *,
    status_filter: str = "ALL",
    limit: int = 20,
) -> str:
    sf = status_filter.upper().strip()
    trades = list(ledger.get("trades", []))
    if sf == "OPEN":
        trades = [t for t in trades if t.get("status") == "OPEN"]
    elif sf == "PENDING":
        trades = [t for t in trades if t.get("status") == "PENDING_ENTRY"]
    elif sf == "CLOSED":
        trades = [t for t in trades if t.get("status") in CLOSED_STATUSES]

    trades.sort(key=lambda t: (str(t.get("signal_date") or ""), str(t.get("id") or "")), reverse=True)
    trades = trades[: max(1, limit)]

    if not trades:
        return f"No paper trades found for status={sf}."

    lines = [f"{'ID':<28} {'STATUS':<16} {'ENTRY':>8} {'EXIT':>8} {'NET%':>8} {'R':>6} {'BROKER':<8}"]
    lines.append("-" * len(lines[0]))
    for t in trades:
        entry_s = f"{t['entry_price']:,.0f}"
        exit_s = f"{t['exit_price']:,.0f}" if t.get("exit_price") is not None else "-"
        net_s = f"{t['net_pnl_pct']:+.2f}%" if t.get("net_pnl_pct") is not None else "-"
        r_s = f"{t['r_multiple']:+.2f}R" if t.get("r_multiple") is not None else "-"
        brk_s = str(t.get("broker_accdist") or "-")
        lines.append(
            f"{t['id']:<28} {t['status']:<16} {entry_s:>8} {exit_s:>8} {net_s:>8} {r_s:>6} {brk_s:<8}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="StockBrief paper-trade win-rate tracker CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_upd = sub.add_parser("update", help="Evaluate open and pending paper trades against latest OHLCV bars")
    p_upd.add_argument("--ledger", default=os.environ.get("PAPER_TRADES_PATH", DEFAULT_LEDGER_PATH))

    p_rep = sub.add_parser("report", help="Print win-rate and accuracy report")
    p_rep.add_argument("--ledger", default=os.environ.get("PAPER_TRADES_PATH", DEFAULT_LEDGER_PATH))
    p_rep.add_argument("--format", choices=("text", "json", "markdown"), default="text")
    p_rep.add_argument("--group", choices=("BULLISH", "GORENGAN"), default=None)

    p_hist = sub.add_parser("history", help="List tracked paper trades")
    p_hist.add_argument("--ledger", default=os.environ.get("PAPER_TRADES_PATH", DEFAULT_LEDGER_PATH))
    p_hist.add_argument("--status", choices=("ALL", "OPEN", "PENDING", "CLOSED"), default="ALL")
    p_hist.add_argument("--limit", type=int, default=20)

    args = parser.parse_args(argv)
    ledger = load_ledger(args.ledger)

    if args.command == "update":
        events = evaluate_open_trades(ledger)
        save_ledger(ledger, args.ledger)
        print(
            f"Evaluated {events['evaluated_count']} active calls | "
            f"filled={len(events['newly_filled'])} | tp1={len(events['newly_tp1'])} | "
            f"closed={len(events['newly_closed'])} | errors={len(events['errors'])}"
        )
        stats = compute_tracker_stats(ledger)
        print()
        print(format_tracker_cli_report(stats, ledger))
        return 0

    if args.command == "report":
        stats = compute_tracker_stats(ledger)
        if args.format == "json":
            print(json.dumps(stats, indent=2))
        elif args.format == "markdown":
            print(format_tracker_markdown_report(stats, ledger))
        else:
            print(format_tracker_cli_report(stats, ledger, group_filter=args.group))
        return 0

    if args.command == "history":
        print(format_tracker_history(ledger, status_filter=args.status, limit=args.limit))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
