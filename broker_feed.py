from __future__ import annotations

import csv
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

import requests

WIB = timezone(timedelta(hours=7))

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

ACCDIST_LABELS = {
    "BIG_ACC": "Big Acc",
    "ACC": "Accumulation",
    "NEUTRAL": "Neutral",
    "DIST": "Distribution",
    "BIG_DIST": "Big Dist",
}

IDX_BROKERS: dict[str, dict[str, str]] = {
    # Foreign institutional / JV brokers
    "AK": {"name": "UBS Sekuritas Indonesia", "type": "foreign"},
    "BK": {"name": "J.P. Morgan Sekuritas Indonesia", "type": "foreign"},
    "ZP": {"name": "Maybank Sekuritas Indonesia", "type": "foreign"},
    "YU": {"name": "CGS International Sekuritas Indonesia", "type": "foreign"},
    "RX": {"name": "Macquarie Sekuritas Indonesia", "type": "foreign"},
    "KZ": {"name": "CLSA Sekuritas Indonesia", "type": "foreign"},
    "CG": {"name": "Citigroup Sekuritas Indonesia", "type": "foreign"},
    "CS": {"name": "Credit Suisse Sekuritas Indonesia", "type": "foreign"},
    "DB": {"name": "Deutsche Sekuritas Indonesia", "type": "foreign"},
    "DP": {"name": "DBS Vickers Sekuritas Indonesia", "type": "foreign"},
    "GW": {"name": "HSBC Sekuritas Indonesia", "type": "foreign"},
    "ML": {"name": "BofA Securities Indonesia", "type": "foreign"},
    "MS": {"name": "Morgan Stanley Sekuritas Indonesia", "type": "foreign"},
    "AI": {"name": "UOB Kay Hian Sekuritas", "type": "foreign"},
    "BB": {"name": "Verdhana Sekuritas Indonesia", "type": "foreign"},
    "AG": {"name": "Kiwoom Sekuritas Indonesia", "type": "foreign"},
    "DR": {"name": "RHB Sekuritas Indonesia", "type": "foreign"},
    "BQ": {"name": "Korea Investment and Sekuritas Indonesia", "type": "foreign"},
    "CP": {"name": "KB Valbury Sekuritas", "type": "foreign"},
    "KK": {"name": "Phillip Sekuritas Indonesia", "type": "foreign"},
    "XA": {"name": "NH Korindo Sekuritas Indonesia", "type": "foreign"},
    "AH": {"name": "Shinhan Sekuritas Indonesia", "type": "foreign"},
    "HD": {"name": "KAF Sekuritas Indonesia", "type": "foreign"},
    "FS": {"name": "Yuanta Sekuritas Indonesia", "type": "foreign"},
    "TP": {"name": "OCBC Sekuritas Indonesia", "type": "foreign"},
    # Major retail brokers
    "XL": {"name": "Stockbit Sekuritas Digital", "type": "retail"},
    "XC": {"name": "Ajaib Sekuritas Asia", "type": "retail"},
    "YP": {"name": "Mirae Asset Sekuritas Indonesia", "type": "retail"},
    "PD": {"name": "Indo Premier Sekuritas", "type": "retail"},
    # State-owned (BUMN) brokers
    "CC": {"name": "Mandiri Sekuritas", "type": "bumn"},
    "NI": {"name": "BNI Sekuritas", "type": "bumn"},
    "OD": {"name": "BRI Danareksa Sekuritas", "type": "bumn"},
    "DX": {"name": "Bahana Sekuritas", "type": "bumn"},
    # Local brokers
    "SQ": {"name": "BCA Sekuritas", "type": "local"},
    "LG": {"name": "Trimegah Sekuritas Indonesia", "type": "local"},
    "MG": {"name": "Semesta Indovest Sekuritas", "type": "local"},
    "HP": {"name": "Henan Putihrai Sekuritas", "type": "local"},
    "AZ": {"name": "Sucor Sekuritas", "type": "local"},
    "GR": {"name": "Panin Sekuritas", "type": "local"},
    "EP": {"name": "MNC Sekuritas", "type": "local"},
    "IF": {"name": "Samuel Sekuritas Indonesia", "type": "local"},
    "DH": {"name": "Sinarmas Sekuritas", "type": "local"},
    "KI": {"name": "Ciptadana Sekuritas Asia", "type": "local"},
    "YJ": {"name": "Lotus Andalan Sekuritas", "type": "local"},
    "SS": {"name": "Supra Sekuritas Indonesia", "type": "local"},
    "RF": {"name": "Buana Capital Sekuritas", "type": "local"},
    "FZ": {"name": "Waterfront Sekuritas Indonesia", "type": "local"},
    "AO": {"name": "Erdikha Elit Sekuritas", "type": "local"},
    "YB": {"name": "Jasa Utama Capital Sekuritas", "type": "local"},
    "IN": {"name": "Investindo Nusantara Sekuritas", "type": "local"},
    "BR": {"name": "Trust Sekuritas", "type": "local"},
    "AT": {"name": "Phintraco Sekuritas", "type": "local"},
    "CD": {"name": "Mega Capital Sekuritas", "type": "local"},
    "SH": {"name": "Artha Sekuritas Indonesia", "type": "local"},
    "LS": {"name": "Reliance Sekuritas Indonesia", "type": "local"},
    "MU": {"name": "Minna Padi Investama Sekuritas", "type": "local"},
    "IU": {"name": "Indo Capital Sekuritas", "type": "local"},
    "RO": {"name": "NISP Sekuritas", "type": "local"},
    "II": {"name": "Danatama Makmur Sekuritas", "type": "local"},
    "PO": {"name": "Pilarmas Investindo Sekuritas", "type": "local"},
    "TS": {"name": "Dwidana Sakti Sekuritas", "type": "local"},
    "ES": {"name": "Ekokapital Sekuritas", "type": "local"},
    "RB": {"name": "Ina Sekuritas Indonesia", "type": "local"},
    "EL": {"name": "Evergreen Sekuritas Indonesia", "type": "local"},
    "PG": {"name": "Panca Global Sekuritas", "type": "local"},
    "PP": {"name": "Aldiracita Sekuritas Indonesia", "type": "local"},
    "ZR": {"name": "Bumiputera Sekuritas", "type": "local"},
    "GA": {"name": "BNC Sekuritas Indonesia", "type": "local"},
    "MI": {"name": "Victoria Sekuritas Indonesia", "type": "local"},
    "SA": {"name": "Bosowa Sekuritas", "type": "local"},
    "DU": {"name": "KAF/Jasa Utama Sekuritas", "type": "local"},
    "AR": {"name": "Binaartha Sekuritas", "type": "local"},
    "AF": {"name": "Harita Kencana Sekuritas", "type": "local"},
    "OK": {"name": "Net Sekuritas", "type": "local"},
    "RG": {"name": "Profindo Sekuritas Indonesia", "type": "local"},
    "QA": {"name": "Tuntun Sekuritas Indonesia", "type": "local"},
    "BS": {"name": "Equity Sekuritas Indonesia", "type": "local"},
    "PI": {"name": "Magenta Kapital Sekuritas", "type": "local"},
    "SF": {"name": "Surya Fajar Sekuritas", "type": "local"},
    "PF": {"name": "Danasakti Sekuritas Indonesia", "type": "local"},
    "RS": {"name": "Yulie Sekuritas Indonesia", "type": "local"},
    "GI": {"name": "Webull Sekuritas Indonesia", "type": "local"},
    "BF": {"name": "Inti Fikasa Sekuritas", "type": "local"},
    "TF": {"name": "Universal Broker Indonesia Sekuritas", "type": "local"},
    "IC": {"name": "Integrity Capital Sekuritas", "type": "local"},
    "IT": {"name": "Inti Teladan Sekuritas", "type": "local"},
    "AD": {"name": "OSO Sekuritas Indonesia", "type": "local"},
    "YO": {"name": "Amantara Sekuritas Indonesia", "type": "local"},
    "DD": {"name": "Makindo Sekuritas", "type": "local"},
    "FO": {"name": "Forte Global Sekuritas", "type": "local"},
}

_PROVIDER_OFF_VALUES = {"none", "off", "disabled", "false", "0"}
_VALID_PROVIDERS = {"indexalpha", "invezgo", "stockbit", "custom", "file"}
_TRUTHY_VALUES = {"1", "true", "yes", "on"}
_FALSY_VALUES = {"0", "false", "no", "off"}

_FIELD_ALIASES = {
    "code": ("code", "broker", "broker_code", "Broker", "netbs_broker_code"),
    "name": ("name", "broker_name", "Broker Name"),
    "buy_value": ("buy_value", "Buy Value", "buy_val", "bval", "bvalv"),
    "sell_value": ("sell_value", "Sell Value", "sell_val", "sval", "svalv"),
    "buy_volume": ("buy_volume", "Buy Volume", "buy_vol", "bvol", "blotv", "blot"),
    "sell_volume": ("sell_volume", "Sell Volume", "sell_vol", "svol", "slotv", "slot"),
    "buy_freq": ("buy_freq", "Buy Frequency", "bfreq"),
    "sell_freq": ("sell_freq", "Sell Frequency", "sfreq"),
    "buy_avg": ("buy_avg", "Buy Avg Price", "bavg", "netbs_buy_avg_price"),
    "sell_avg": ("sell_avg", "Sell Avg Price", "savg", "netbs_sell_avg_price"),
    "net_value": ("net_value", "net_val", "Net Value"),
}


def get_broker_info(code: str) -> dict[str, str]:
    norm = str(code or "").strip().upper()
    info = IDX_BROKERS.get(norm)
    if info:
        return {"name": info["name"], "type": info["type"]}
    return {"name": norm, "type": "local"}


def is_idx_trading_day(d: date, holidays: set[str] | frozenset[str] = BEI_HOLIDAYS_2027) -> bool:
    return d.weekday() < 5 and d.isoformat() not in holidays


def prev_idx_trading_day(d: date, holidays: set[str] | frozenset[str] = BEI_HOLIDAYS_2027) -> date:
    cur = d
    while not is_idx_trading_day(cur, holidays):
        cur -= timedelta(days=1)
    return cur


def latest_completed_idx_session(
    now_wib: datetime,
    holidays: set[str] | frozenset[str] = BEI_HOLIDAYS_2027,
    eod_ready_hour_wib: int = 19,
) -> date:
    ts = now_wib.astimezone(WIB) if now_wib.tzinfo is not None else now_wib.replace(tzinfo=WIB)
    today = ts.date()
    if is_idx_trading_day(today, holidays) and ts.hour >= eod_ready_hour_wib:
        return today
    return prev_idx_trading_day(today - timedelta(days=1), holidays)


def shift_idx_trading_days(
    end_date: date,
    window_days: int,
    holidays: set[str] | frozenset[str] = BEI_HOLIDAYS_2027,
) -> date:
    if window_days <= 1:
        return end_date
    cur = end_date
    remaining = window_days - 1
    while remaining > 0:
        cur -= timedelta(days=1)
        if is_idx_trading_day(cur, holidays):
            remaining -= 1
    return cur


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        if val != val:  # NaN check
            return default
        return float(val)
    text = str(val).strip()
    if not text or text.lower() in {"nan", "null", "none", "-", "n/a"}:
        return default
    text = text.replace(",", "")
    try:
        out = float(text)
        return default if out != out else out
    except ValueError:
        return default


def _to_int(val: Any, default: int = 0) -> int:
    return int(round(_to_float(val, float(default))))


def _pick_field(raw: Mapping[str, Any], key: str) -> Any:
    for alias in _FIELD_ALIASES[key]:
        if alias in raw and raw[alias] is not None and str(raw[alias]).strip() != "":
            return raw[alias]
    return None


def _parse_bool_env(val: str | None, default: bool) -> bool:
    if val is None:
        return default
    norm = val.strip().lower()
    if not norm:
        return default
    if norm in _TRUTHY_VALUES:
        return True
    if norm in _FALSY_VALUES:
        return False
    return default


def _parse_int_env(val: str | None, default: int, minimum: int = 0) -> int:
    if val is None or not str(val).strip():
        return default
    try:
        return max(minimum, int(str(val).strip()))
    except ValueError:
        return default


def _normalize_ticker_code(ticker: str) -> str:
    code = str(ticker or "").strip().upper()
    if code.endswith(".JK"):
        code = code[:-3]
    if ":" in code:
        code = code.split(":", 1)[1]
    return code


def normalize_broker_row(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    raw_code = _pick_field(raw, "code")
    if raw_code is None:
        return None
    code = str(raw_code).strip().upper()
    if len(code) != 2 or not code.isalnum():
        return None

    buy_value = _to_float(_pick_field(raw, "buy_value"))
    sell_value = _to_float(_pick_field(raw, "sell_value"))
    buy_volume = _to_int(_pick_field(raw, "buy_volume"))
    sell_volume = _to_int(_pick_field(raw, "sell_volume"))
    buy_freq = _to_int(_pick_field(raw, "buy_freq"))
    sell_freq = _to_int(_pick_field(raw, "sell_freq"))
    buy_avg = _to_float(_pick_field(raw, "buy_avg"))
    sell_avg = _to_float(_pick_field(raw, "sell_avg"))

    raw_net = _pick_field(raw, "net_value")
    if raw_net is None:
        net_value = buy_value - sell_value
    else:
        net_value = _to_float(raw_net)
        if net_value == 0.0 and buy_value != sell_value:
            net_value = buy_value - sell_value

    if buy_value == 0.0 and sell_value == 0.0 and net_value == 0.0:
        return None

    info = get_broker_info(code)
    raw_name = _pick_field(raw, "name")
    name = str(raw_name).strip() if raw_name else info["name"]

    return {
        "code": code,
        "name": name,
        "type": info["type"],
        "buy_value": buy_value,
        "sell_value": sell_value,
        "net_value": net_value,
        "buy_volume": buy_volume,
        "sell_volume": sell_volume,
        "buy_freq": buy_freq,
        "sell_freq": sell_freq,
        "buy_avg": buy_avg,
        "sell_avg": sell_avg,
    }


def _merge_broker_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    for row in rows:
        norm = normalize_broker_row(row)
        if not norm:
            continue
        code = norm["code"]
        if code not in buckets:
            buckets[code] = {
                "code": code,
                "name": norm["name"],
                "type": norm["type"],
                "buy_value": norm["buy_value"],
                "sell_value": norm["sell_value"],
                "net_value": norm["net_value"],
                "buy_volume": norm["buy_volume"],
                "sell_volume": norm["sell_volume"],
                "buy_freq": norm["buy_freq"],
                "sell_freq": norm["sell_freq"],
                "_bavg_num": 0.0,
                "_bavg_den": 0.0,
                "_bavg_val_num": 0.0,
                "_bavg_val_den": 0.0,
                "_savg_num": 0.0,
                "_savg_den": 0.0,
                "_savg_val_num": 0.0,
                "_savg_val_den": 0.0,
                "_bavg_fallback": 0.0,
                "_savg_fallback": 0.0,
            }
            b = buckets[code]
        else:
            b = buckets[code]
            b["buy_value"] += norm["buy_value"]
            b["sell_value"] += norm["sell_value"]
            b["net_value"] += norm["net_value"]
            b["buy_volume"] += norm["buy_volume"]
            b["sell_volume"] += norm["sell_volume"]
            b["buy_freq"] += norm["buy_freq"]
            b["sell_freq"] += norm["sell_freq"]

        if norm["buy_avg"] > 0:
            b["_bavg_fallback"] = norm["buy_avg"]
            if norm["buy_volume"] > 0:
                b["_bavg_num"] += norm["buy_avg"] * norm["buy_volume"]
                b["_bavg_den"] += norm["buy_volume"]
            if norm["buy_value"] > 0:
                b["_bavg_val_num"] += norm["buy_avg"] * norm["buy_value"]
                b["_bavg_val_den"] += norm["buy_value"]

        if norm["sell_avg"] > 0:
            b["_savg_fallback"] = norm["sell_avg"]
            if norm["sell_volume"] > 0:
                b["_savg_num"] += norm["sell_avg"] * norm["sell_volume"]
                b["_savg_den"] += norm["sell_volume"]
            if norm["sell_value"] > 0:
                b["_savg_val_num"] += norm["sell_avg"] * norm["sell_value"]
                b["_savg_val_den"] += norm["sell_value"]

    merged: list[dict[str, Any]] = []
    for b in buckets.values():
        if b["_bavg_den"] > 0:
            buy_avg = b["_bavg_num"] / b["_bavg_den"]
        elif b["_bavg_val_den"] > 0:
            buy_avg = b["_bavg_val_num"] / b["_bavg_val_den"]
        else:
            buy_avg = b["_bavg_fallback"]

        if b["_savg_den"] > 0:
            sell_avg = b["_savg_num"] / b["_savg_den"]
        elif b["_savg_val_den"] > 0:
            sell_avg = b["_savg_val_num"] / b["_savg_val_den"]
        else:
            sell_avg = b["_savg_fallback"]

        merged.append({
            "code": b["code"],
            "name": b["name"],
            "type": b["type"],
            "buy_value": b["buy_value"],
            "sell_value": b["sell_value"],
            "net_value": b["net_value"],
            "buy_volume": b["buy_volume"],
            "sell_volume": b["sell_volume"],
            "buy_freq": b["buy_freq"],
            "sell_freq": b["sell_freq"],
            "buy_avg": round(buy_avg, 2) if buy_avg > 0 else 0.0,
            "sell_avg": round(sell_avg, 2) if sell_avg > 0 else 0.0,
        })
    return merged


def _calc_close_delta(close_price: float | None, avg_price: float | None) -> float | None:
    if close_price is None or avg_price is None:
        return None
    if close_price <= 0 or avg_price <= 0:
        return None
    return round((close_price - avg_price) / avg_price * 100.0, 2)


def analyze_broker_summary(
    code: str,
    rows: list[dict[str, Any]],
    *,
    provider: str,
    from_date: str,
    to_date: str,
    market: str = "RG",
    close_price: float | None = None,
    exact_foreign: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    merged = _merge_broker_rows(rows)
    if not merged:
        return None

    net_buyers = sorted([r for r in merged if r["net_value"] > 0], key=lambda r: r["net_value"], reverse=True)
    net_sellers = sorted([r for r in merged if r["net_value"] < 0], key=lambda r: r["net_value"])

    total_buy_value = sum(r["buy_value"] for r in merged)
    total_sell_value = sum(r["sell_value"] for r in merged)
    total_value = max(total_buy_value, total_sell_value)
    if total_value <= 0:
        total_value = sum(abs(r["net_value"]) for r in merged) / 2.0

    def _top_k_net(k: int) -> float:
        return sum(r["net_value"] for r in net_buyers[:k]) - sum(abs(r["net_value"]) for r in net_sellers[:k])

    top1_net = _top_k_net(1)
    top3_net = _top_k_net(3)
    top5_net = _top_k_net(5)

    top3_ratio_pct = round(top3_net / total_value * 100.0, 2) if total_value > 0 else 0.0
    top5_ratio_pct = round(top5_net / total_value * 100.0, 2) if total_value > 0 else 0.0

    total_net_pos = sum(r["net_value"] for r in net_buyers)
    total_net_neg = sum(abs(r["net_value"]) for r in net_sellers)

    buyer_conc = (
        round(sum(r["net_value"] for r in net_buyers[:3]) / total_net_pos * 100.0, 1)
        if total_net_pos > 0
        else 0.0
    )
    seller_conc = (
        round(sum(abs(r["net_value"]) for r in net_sellers[:3]) / total_net_neg * 100.0, 1)
        if total_net_neg > 0
        else 0.0
    )

    if top3_ratio_pct >= 15.0 or (top3_ratio_pct >= 10.0 and buyer_conc >= 60.0):
        accdist_status = "BIG_ACC"
    elif top3_ratio_pct >= 5.0:
        accdist_status = "ACC"
    elif top3_ratio_pct <= -15.0 or (top3_ratio_pct <= -10.0 and seller_conc >= 60.0):
        accdist_status = "BIG_DIST"
    elif top3_ratio_pct <= -5.0:
        accdist_status = "DIST"
    else:
        accdist_status = "NEUTRAL"

    weighted_num = sum(r["buy_avg"] * r["net_value"] for r in net_buyers[:3] if r["buy_avg"] > 0)
    weighted_den = sum(r["net_value"] for r in net_buyers[:3] if r["buy_avg"] > 0)
    top3_buy_avg = round(weighted_num / weighted_den, 2) if weighted_den > 0 else None
    close_vs_avg = _calc_close_delta(close_price, top3_buy_avg)

    retail_net = sum(r["net_value"] for r in merged if r["type"] == "retail")
    retail_buy_share_pct = (
        round(sum(r["net_value"] for r in net_buyers if r["type"] == "retail") / total_net_pos * 100.0, 1)
        if total_net_pos > 0
        else 0.0
    )
    retail_absorption_warning = bool(
        accdist_status in ("DIST", "BIG_DIST")
        and retail_net > 0
        and retail_buy_share_pct >= 35.0
    )

    if exact_foreign and exact_foreign.get("net_foreign") is not None:
        foreign_net = _to_float(exact_foreign["net_foreign"])
        foreign_flow_source = "exact"
    else:
        foreign_net = sum(r["net_value"] for r in merged if r["type"] == "foreign")
        foreign_flow_source = "broker_proxy"

    top_buyers = [
        {
            "code": r["code"],
            "type": r["type"],
            "net_b": round(r["net_value"] / 1e9, 2),
            "avg": round(r["buy_avg"], 2) if r["buy_avg"] > 0 else None,
        }
        for r in net_buyers[:3]
    ]
    top_sellers = [
        {
            "code": r["code"],
            "type": r["type"],
            "net_b": round(r["net_value"] / 1e9, 2),
            "avg": round(r["sell_avg"], 2) if r["sell_avg"] > 0 else None,
        }
        for r in net_sellers[:3]
    ]

    return {
        "code": _normalize_ticker_code(code),
        "provider": provider,
        "from_date": from_date,
        "to_date": to_date,
        "market": market,
        "accdist_status": accdist_status,
        "accdist_label": ACCDIST_LABELS[accdist_status],
        "top1_net_b": round(top1_net / 1e9, 2),
        "top3_net_b": round(top3_net / 1e9, 2),
        "top5_net_b": round(top5_net / 1e9, 2),
        "top3_ratio_pct": top3_ratio_pct,
        "top5_ratio_pct": top5_ratio_pct,
        "buyer_concentration_pct": buyer_conc,
        "seller_concentration_pct": seller_conc,
        "top3_buy_avg": top3_buy_avg,
        "close_vs_top3_avg_pct": close_vs_avg,
        "foreign_net_b": round(foreign_net / 1e9, 2),
        "foreign_flow_source": foreign_flow_source,
        "retail_net_b": round(retail_net / 1e9, 2),
        "retail_buy_share_pct": retail_buy_share_pct,
        "retail_absorption_warning": retail_absorption_warning,
        "total_value_b": round(total_value / 1e9, 2),
        "buyer_count": len(net_buyers),
        "seller_count": len(net_sellers),
        "top_buyers": top_buyers,
        "top_sellers": top_sellers,
    }


def update_broker_close_delta(
    summary: dict[str, Any] | None,
    close_price: float | None,
) -> dict[str, Any] | None:
    if not summary:
        return summary
    summary["close_vs_top3_avg_pct"] = _calc_close_delta(close_price, summary.get("top3_buy_avg"))
    return summary


def format_broker_brief_line(summary: dict[str, Any] | None) -> str:
    if not summary:
        return ""
    lbl = summary.get("accdist_label") or ACCDIST_LABELS.get(summary.get("accdist_status", ""), "Neutral")
    parts = [f"{lbl} ({summary.get('top3_ratio_pct', 0.0):+.1f}%)"]

    buyers = summary.get("top_buyers") or []
    if buyers:
        b_txt = ", ".join(f"{b['code']} {b['net_b']:+.1f}B" for b in buyers[:2])
        parts.append(f"Buy: {b_txt}")

    sellers = summary.get("top_sellers") or []
    if sellers:
        s_txt = ", ".join(f"{s['code']} {s['net_b']:+.1f}B" for s in sellers[:2])
        parts.append(f"Sell: {s_txt}")

    b_avg = summary.get("top3_buy_avg")
    if b_avg is not None and b_avg > 0:
        delta = summary.get("close_vs_top3_avg_pct")
        d_txt = f" ({delta:+.1f}%)" if delta is not None else ""
        parts.append(f"Top3 Avg Rp {b_avg:,.0f}{d_txt}")

    fgn_b = summary.get("foreign_net_b")
    if fgn_b is not None:
        prefix = "Fgn~" if summary.get("foreign_flow_source") == "broker_proxy" else "Fgn"
        parts.append(f"{prefix} {fgn_b:+.1f}B")

    line = " | ".join(parts)
    if summary.get("retail_absorption_warning"):
        line += " [Retail absorption risk!]"
    return line


def format_broker_compact_badge(summary: dict[str, Any] | None) -> str:
    if not summary:
        return ""
    lbl = summary.get("accdist_label") or ACCDIST_LABELS.get(summary.get("accdist_status", ""), "Neutral")
    parts = [f"{lbl} ({summary.get('top3_ratio_pct', 0.0):+.1f}%)"]

    buyers = summary.get("top_buyers") or []
    if buyers:
        parts.append("Buy " + ",".join(b["code"] for b in buyers[:2]))

    sellers = summary.get("top_sellers") or []
    if sellers:
        parts.append("Sell " + ",".join(s["code"] for s in sellers[:2]))

    b_avg = summary.get("top3_buy_avg")
    if b_avg is not None and b_avg > 0:
        parts.append(f"Avg {b_avg:,.0f}")

    fgn_b = summary.get("foreign_net_b")
    if fgn_b is not None:
        prefix = "Fgn~" if summary.get("foreign_flow_source") == "broker_proxy" else "Fgn"
        parts.append(f"{prefix} {fgn_b:+.1f}B")

    badge = " • ".join(parts)
    if len(badge) > 95:
        badge = badge[:94].rstrip() + "…"
    return badge


def resolve_broker_provider(env: Mapping[str, str] | None = None) -> str:
    cfg = os.environ if env is None else env
    explicit = str(cfg.get("BROKER_SUMMARY_PROVIDER", "auto") or "auto").strip().lower()
    if explicit in _PROVIDER_OFF_VALUES:
        return "none"
    if explicit in _VALID_PROVIDERS:
        return explicit
    if explicit != "auto":
        print(f"Broker feed: unknown BROKER_SUMMARY_PROVIDER='{explicit}', falling back to auto.", flush=True)

    if str(cfg.get("INDEXALPHA_API_KEY", "") or "").strip():
        return "indexalpha"
    if str(cfg.get("INVEZGO_API_KEY", "") or "").strip():
        return "invezgo"
    if str(cfg.get("STOCKBIT_BEARER_TOKEN", "") or "").strip():
        return "stockbit"
    if str(cfg.get("BROKER_SUMMARY_API_URL", "") or "").strip():
        return "custom"
    if str(cfg.get("BROKER_SUMMARY_FILE", "") or "").strip():
        return "file"
    return "none"


def _fetch_indexalpha(
    codes: list[str],
    from_date: str,
    to_date: str,
    market: str,
    env: Mapping[str, str],
    http: Any,
    errors: list[str],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    api_key = str(env.get("INDEXALPHA_API_KEY", "") or "").strip()
    base_url = str(env.get("INDEXALPHA_BASE_URL", "https://api.indexalpha.id") or "https://api.indexalpha.id").rstrip("/")
    if not api_key:
        errors.append("indexalpha: missing INDEXALPHA_API_KEY")
        return {}, {}

    headers = {"Authorization": f"Bearer {api_key}", "accept": "application/json"}
    rows_by_code: dict[str, list[dict[str, Any]]] = {}
    foreign_by_code: dict[str, dict[str, Any]] = {}

    def _fetch_single(ticker_code: str) -> list[dict[str, Any]]:
        try:
            r = http.get(
                f"{base_url}/stocks/broker-summary",
                params={
                    "ticker": ticker_code,
                    "from": from_date,
                    "to": to_date,
                    "investor": "all",
                    "market": market,
                },
                headers=headers,
                timeout=25,
            )
            if not getattr(r, "ok", r.status_code < 400):
                errors.append(f"indexalpha {ticker_code}: HTTP {r.status_code}")
                return []
            payload = r.json()
            if isinstance(payload, dict):
                if payload.get("success") is False:
                    errors.append(f"indexalpha {ticker_code}: {payload.get('error')}")
                    return []
                data = payload.get("data")
                return data if isinstance(data, list) else []
            return payload if isinstance(payload, list) else []
        except Exception as exc:
            errors.append(f"indexalpha {ticker_code}: {exc}")
            return []

    if len(codes) == 1:
        rows = _fetch_single(codes[0])
        if rows:
            rows_by_code[codes[0]] = rows
    else:
        batch_ok = False
        try:
            resp = http.post(
                f"{base_url}/stocks/broker-summary/batch",
                json={
                    "tickers": codes,
                    "from": from_date,
                    "to": to_date,
                    "investor": "all",
                    "market": market,
                },
                headers=headers,
                timeout=30,
            )
            if getattr(resp, "ok", resp.status_code < 400):
                payload = resp.json()
                if isinstance(payload, dict) and payload.get("success") is not False and isinstance(payload.get("data"), dict):
                    batch_ok = True
                    for k, v in payload["data"].items():
                        nc = _normalize_ticker_code(k)
                        if isinstance(v, list) and v:
                            rows_by_code[nc] = v
                else:
                    errors.append(f"indexalpha batch: {payload.get('error') if isinstance(payload, dict) else 'unexpected payload'}")
            else:
                errors.append(f"indexalpha batch: HTTP {resp.status_code}")
        except Exception as exc:
            errors.append(f"indexalpha batch: {exc}")

        if not batch_ok:
            for ticker_code in codes:
                rows = _fetch_single(ticker_code)
                if rows:
                    rows_by_code[ticker_code] = rows

    # Default False on Index Alpha to protect the 5 req/day free tier.
    if rows_by_code and _parse_bool_env(env.get("BROKER_SUMMARY_FETCH_FOREIGN"), default=False):
        try:
            resp = http.post(
                f"{base_url}/foreign-flow/batch",
                json={"tickers": codes, "from": from_date, "to": to_date, "market": market},
                headers=headers,
                timeout=25,
            )
            if getattr(resp, "ok", resp.status_code < 400):
                payload = resp.json()
                data = payload.get("data") if isinstance(payload, dict) else None
                if isinstance(data, dict):
                    for k, v in data.items():
                        if isinstance(v, dict) and v.get("net_foreign") is not None:
                            foreign_by_code[_normalize_ticker_code(k)] = v
            else:
                errors.append(f"indexalpha foreign batch: HTTP {resp.status_code}")
        except Exception as exc:
            errors.append(f"indexalpha foreign batch: {exc}")

    return rows_by_code, foreign_by_code


def _extract_invezgo_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        return payload["data"]
    return []


def _fetch_invezgo(
    codes: list[str],
    from_date: str,
    to_date: str,
    market: str,
    env: Mapping[str, str],
    http: Any,
    errors: list[str],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    api_key = str(env.get("INVEZGO_API_KEY", "") or "").strip()
    base_url = str(env.get("INVEZGO_BASE_URL", "https://api.invezgo.com") or "https://api.invezgo.com").rstrip("/")
    if not api_key:
        errors.append("invezgo: missing INVEZGO_API_KEY")
        return {}, {}

    headers = {"Authorization": f"Bearer {api_key}", "accept": "application/json"}
    fetch_foreign = _parse_bool_env(env.get("BROKER_SUMMARY_FETCH_FOREIGN"), default=True)
    rows_by_code: dict[str, list[dict[str, Any]]] = {}
    foreign_by_code: dict[str, dict[str, Any]] = {}

    for ticker_code in codes:
        try:
            resp = http.get(
                f"{base_url}/analysis/summary/stock/{ticker_code}",
                params={"from": from_date, "to": to_date, "investor": "all", "market": market},
                headers=headers,
                timeout=25,
            )
            if not getattr(resp, "ok", resp.status_code < 400):
                errors.append(f"invezgo {ticker_code}: HTTP {resp.status_code}")
                continue
            rows = _extract_invezgo_rows(resp.json())
            if rows:
                rows_by_code[ticker_code] = rows
        except Exception as exc:
            errors.append(f"invezgo {ticker_code}: {exc}")
            continue

        if fetch_foreign and ticker_code in rows_by_code:
            try:
                f_resp = http.get(
                    f"{base_url}/analysis/summary/stock/{ticker_code}",
                    params={"from": from_date, "to": to_date, "investor": "f", "market": market},
                    headers=headers,
                    timeout=25,
                )
                if getattr(f_resp, "ok", f_resp.status_code < 400):
                    f_rows = _extract_invezgo_rows(f_resp.json())
                    if f_rows:
                        f_buy = sum(_to_float(r.get("buy_value")) for r in f_rows)
                        f_sell = sum(_to_float(r.get("sell_value")) for r in f_rows)
                        f_net = sum(
                            _to_float(r.get("net_value"))
                            if r.get("net_value") is not None
                            else _to_float(r.get("buy_value")) - _to_float(r.get("sell_value"))
                            for r in f_rows
                        )
                        foreign_by_code[ticker_code] = {
                            "foreign_buy": f_buy,
                            "foreign_sell": f_sell,
                            "net_foreign": f_net,
                        }
                else:
                    errors.append(f"invezgo foreign {ticker_code}: HTTP {f_resp.status_code}")
            except Exception as exc:
                errors.append(f"invezgo foreign {ticker_code}: {exc}")

    return rows_by_code, foreign_by_code


def _fetch_stockbit(
    codes: list[str],
    from_date: str,
    to_date: str,
    market: str,
    env: Mapping[str, str],
    http: Any,
    errors: list[str],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    token = str(env.get("STOCKBIT_BEARER_TOKEN", "") or "").strip()
    base_url = str(env.get("STOCKBIT_BASE_URL", "https://exodus.stockbit.com") or "https://exodus.stockbit.com").rstrip("/")
    if not token:
        errors.append("stockbit: missing STOCKBIT_BEARER_TOKEN")
        return {}, {}

    board_map = {
        "RG": "MARKET_BOARD_REGULER",
        "NG": "MARKET_BOARD_NEGO",
        "TN": "MARKET_BOARD_TUNAI",
        "ALL": "MARKET_BOARD_ALL",
    }
    market_board = board_map.get(market.upper(), "MARKET_BOARD_REGULER")
    headers = {
        "Authorization": f"Bearer {token}",
        "accept": "application/json",
        "User-Agent": "Mozilla/5.0",
    }
    rows_by_code: dict[str, list[dict[str, Any]]] = {}

    for ticker_code in codes:
        try:
            resp = http.get(
                f"{base_url}/marketdetectors/{ticker_code}",
                params={
                    "from": from_date,
                    "to": to_date,
                    "transaction_type": "TRANSACTION_TYPE_NET",
                    "market_board": market_board,
                    "investor_type": "INVESTOR_TYPE_ALL",
                    "limit": "25",
                },
                headers=headers,
                timeout=25,
            )
            if resp.status_code in (401, 403):
                msg = f"stockbit {ticker_code}: HTTP {resp.status_code} (token expired or Cloudflare blocked)"
                print(msg, flush=True)
                errors.append(msg)
                continue
            if not getattr(resp, "ok", resp.status_code < 400):
                errors.append(f"stockbit {ticker_code}: HTTP {resp.status_code}")
                continue
            payload = resp.json()
            data = payload.get("data") if isinstance(payload, dict) else {}
            bs = data.get("broker_summary") if isinstance(data, dict) else {}
            if not isinstance(bs, dict):
                continue

            combined: list[dict[str, Any]] = []
            for entry in bs.get("brokers_buy") or []:
                if not isinstance(entry, dict):
                    continue
                bcode = entry.get("netbs_broker_code") or entry.get("code") or entry.get("broker_code")
                bval = _to_float(entry.get("bval", entry.get("bvalv", entry.get("buy_value"))))
                bvol = _to_int(entry.get("blotv", entry.get("blot", entry.get("buy_volume"))))
                bavg = _to_float(entry.get("netbs_buy_avg_price", entry.get("buy_avg")))
                combined.append({
                    "code": bcode,
                    "buy_value": bval,
                    "sell_value": 0.0,
                    "buy_volume": bvol,
                    "sell_volume": 0,
                    "buy_avg": bavg,
                    "sell_avg": 0.0,
                    "net_value": bval,
                })
            for entry in bs.get("brokers_sell") or []:
                if not isinstance(entry, dict):
                    continue
                scode = entry.get("netbs_broker_code") or entry.get("code") or entry.get("broker_code")
                sval = abs(_to_float(entry.get("sval", entry.get("svalv", entry.get("sell_value")))))
                svol = abs(_to_int(entry.get("slotv", entry.get("slot", entry.get("sell_volume")))))
                savg = _to_float(entry.get("netbs_sell_avg_price", entry.get("sell_avg")))
                combined.append({
                    "code": scode,
                    "buy_value": 0.0,
                    "sell_value": sval,
                    "buy_volume": 0,
                    "sell_volume": svol,
                    "buy_avg": 0.0,
                    "sell_avg": savg,
                    "net_value": -sval,
                })
            if combined:
                rows_by_code[ticker_code] = combined
        except Exception as exc:
            errors.append(f"stockbit {ticker_code}: {exc}")

    return rows_by_code, {}


def _extract_custom_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            return payload["data"]
        if isinstance(payload.get("brokers"), list):
            return payload["brokers"]
    return []


def _extract_batch_dict(payload: Any) -> dict[str, list[dict[str, Any]]] | None:
    candidate = payload
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        candidate = payload["data"]
    if not isinstance(candidate, dict):
        return None
    skip_keys = {"data", "brokers", "success", "error", "meta"}
    matched: dict[str, list[dict[str, Any]]] = {}
    for k, v in candidate.items():
        if k in skip_keys:
            continue
        if isinstance(v, list):
            matched[_normalize_ticker_code(k)] = v
    return matched if matched else None


def _fetch_custom(
    codes: list[str],
    from_date: str,
    to_date: str,
    market: str,
    env: Mapping[str, str],
    http: Any,
    errors: list[str],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    url_tpl = str(env.get("BROKER_SUMMARY_API_URL", "") or "").strip()
    if not url_tpl:
        errors.append("custom: missing BROKER_SUMMARY_API_URL")
        return {}, {}

    api_key = str(env.get("BROKER_SUMMARY_API_KEY", "") or "").strip()
    auth_header = str(env.get("BROKER_SUMMARY_AUTH_HEADER", "Authorization") or "Authorization").strip()
    auth_prefix = str(env.get("BROKER_SUMMARY_AUTH_PREFIX", "Bearer") or "Bearer").strip()
    headers = {"accept": "application/json"}
    if api_key:
        headers[auth_header] = f"{auth_prefix} {api_key}".strip() if auth_prefix else api_key

    rows_by_code: dict[str, list[dict[str, Any]]] = {}
    has_code_placeholder = "{code}" in url_tpl

    if not has_code_placeholder and len(codes) > 1:
        try:
            url = url_tpl.format(**{"from": from_date, "to": to_date}) if ("{from}" in url_tpl or "{to}" in url_tpl) else url_tpl
            params = {} if ("{from}" in url_tpl or "{to}" in url_tpl) else {"from": from_date, "to": to_date, "market": market}
            resp = http.get(url, params=params, headers=headers, timeout=25)
            if getattr(resp, "ok", resp.status_code < 400):
                batch = _extract_batch_dict(resp.json())
                if batch is not None:
                    for c in codes:
                        if batch.get(c):
                            rows_by_code[c] = batch[c]
                    return rows_by_code, {}
            else:
                errors.append(f"custom batch: HTTP {resp.status_code}")
        except Exception as exc:
            errors.append(f"custom batch: {exc}")

    for ticker_code in codes:
        try:
            if has_code_placeholder or "{from}" in url_tpl or "{to}" in url_tpl:
                url = url_tpl.format(**{"code": ticker_code, "from": from_date, "to": to_date})
                params = None if has_code_placeholder else {"ticker": ticker_code, "market": market}
            else:
                url = url_tpl
                params = {"ticker": ticker_code, "from": from_date, "to": to_date, "market": market}
            resp = http.get(url, params=params, headers=headers, timeout=25)
            if not getattr(resp, "ok", resp.status_code < 400):
                errors.append(f"custom {ticker_code}: HTTP {resp.status_code}")
                continue
            payload = resp.json()
            batch = _extract_batch_dict(payload)
            if batch is not None and ticker_code in batch:
                if batch[ticker_code]:
                    rows_by_code[ticker_code] = batch[ticker_code]
            else:
                rows = _extract_custom_rows(payload)
                if rows:
                    rows_by_code[ticker_code] = rows
        except Exception as exc:
            errors.append(f"custom {ticker_code}: {exc}")

    return rows_by_code, {}


def _read_csv_rows(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _fetch_file(
    codes: list[str],
    env: Mapping[str, str],
    errors: list[str],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    raw_path = str(env.get("BROKER_SUMMARY_FILE", "") or "").strip()
    if not raw_path:
        errors.append("file: missing BROKER_SUMMARY_FILE")
        return {}, {}
    path = Path(raw_path)
    if not path.exists():
        errors.append(f"file: path not found: {raw_path}")
        return {}, {}

    rows_by_code: dict[str, list[dict[str, Any]]] = {}
    wanted = set(codes)

    try:
        if path.is_dir():
            for ticker_code in codes:
                json_file = path / f"{ticker_code}.json"
                csv_file = path / f"{ticker_code}.csv"
                if json_file.exists():
                    payload = json.loads(json_file.read_text(encoding="utf-8"))
                    rows = _extract_custom_rows(payload)
                    if not rows:
                        batch = _extract_batch_dict(payload)
                        if batch and batch.get(ticker_code):
                            rows = batch[ticker_code]
                    if rows:
                        rows_by_code[ticker_code] = rows
                elif csv_file.exists():
                    rows = _read_csv_rows(csv_file)
                    if rows:
                        rows_by_code[ticker_code] = rows
        elif path.suffix.lower() == ".json":
            payload = json.loads(path.read_text(encoding="utf-8"))
            batch = _extract_batch_dict(payload)
            if batch is not None:
                for c in codes:
                    if batch.get(c):
                        rows_by_code[c] = batch[c]
            else:
                rows = _extract_custom_rows(payload)
                grouped: dict[str, list[dict[str, Any]]] = {}
                for row in rows:
                    t_raw = row.get("ticker") or row.get("Ticker") or row.get("symbol") or row.get("stock")
                    if t_raw:
                        tc = _normalize_ticker_code(t_raw)
                        if tc in wanted:
                            grouped.setdefault(tc, []).append(row)
                if grouped:
                    rows_by_code.update(grouped)
                elif rows and len(codes) == 1:
                    rows_by_code[codes[0]] = rows
        elif path.suffix.lower() == ".csv":
            csv_rows = _read_csv_rows(path)
            grouped = {}
            for row in csv_rows:
                t_raw = row.get("Ticker") or row.get("ticker") or row.get("Symbol") or row.get("symbol") or row.get("stock")
                if t_raw:
                    tc = _normalize_ticker_code(t_raw)
                    if tc in wanted:
                        grouped.setdefault(tc, []).append(row)
            if grouped:
                rows_by_code.update(grouped)
            elif csv_rows and len(codes) == 1:
                rows_by_code[codes[0]] = csv_rows
        else:
            errors.append(f"file: unsupported extension '{path.suffix}'")
    except Exception as exc:
        errors.append(f"file: {exc}")

    return rows_by_code, {}


def _run_provider(
    chosen_provider: str,
    codes: list[str],
    from_date: str,
    to_date: str,
    market: str,
    env: Mapping[str, str],
    http: Any,
    errors: list[str],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    if chosen_provider == "indexalpha":
        return _fetch_indexalpha(codes, from_date, to_date, market, env, http, errors)
    if chosen_provider == "invezgo":
        return _fetch_invezgo(codes, from_date, to_date, market, env, http, errors)
    if chosen_provider == "stockbit":
        return _fetch_stockbit(codes, from_date, to_date, market, env, http, errors)
    if chosen_provider == "custom":
        return _fetch_custom(codes, from_date, to_date, market, env, http, errors)
    if chosen_provider == "file":
        return _fetch_file(codes, env, errors)
    return {}, {}


def fetch_broker_summaries(
    codes: list[str],
    *,
    now_wib: datetime | None = None,
    target_date: str | None = None,
    window_days: int | None = None,
    max_tickers: int | None = None,
    provider: str | None = None,
    env: Mapping[str, str] | None = None,
    session: requests.Session | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    cfg = os.environ if env is None else env
    chosen = (provider or resolve_broker_provider(cfg)).strip().lower()
    if chosen in _PROVIDER_OFF_VALUES:
        chosen = "none"

    win_days = (
        max(1, int(window_days))
        if window_days is not None
        else _parse_int_env(cfg.get("BROKER_SUMMARY_WINDOW_DAYS"), default=1, minimum=1)
    )
    cap = (
        max(0, int(max_tickers))
        if max_tickers is not None
        else _parse_int_env(cfg.get("BROKER_SUMMARY_MAX_TICKERS"), default=0, minimum=0)
    )
    market = str(cfg.get("BROKER_SUMMARY_MARKET", "RG") or "RG").strip().upper()

    deduped_codes: list[str] = []
    seen: set[str] = set()
    for raw_c in codes:
        c = _normalize_ticker_code(raw_c)
        if c and c not in seen:
            seen.add(c)
            deduped_codes.append(c)

    if cap > 0:
        deduped_codes = deduped_codes[:cap]

    end_d = date.fromisoformat(target_date) if target_date else latest_completed_idx_session(now_wib or datetime.now(WIB))
    start_d = shift_idx_trading_days(end_d, win_days)

    meta: dict[str, Any] = {
        "provider": chosen,
        "from_date": start_d.isoformat(),
        "to_date": end_d.isoformat(),
        "market": market,
        "window_days": win_days,
        "requested_count": len(deduped_codes),
        "fetched_count": 0,
        "fallback_used": False,
        "errors": [],
    }

    if chosen == "none" or not deduped_codes:
        return {}, meta

    http = session if session is not None else requests
    errors: list[str] = []
    rows_by_code, foreign_by_code = _run_provider(
        chosen, deduped_codes, start_d.isoformat(), end_d.isoformat(), market, cfg, http, errors
    )

    # Retry up to 2 prior trading days if an API provider returns nothing for end_d.
    if not rows_by_code and chosen not in ("file", "none"):
        cur_end = end_d
        for _ in range(2):
            cur_end = prev_idx_trading_day(cur_end - timedelta(days=1))
            cur_start = shift_idx_trading_days(cur_end, win_days)
            retry_errors: list[str] = []
            r_rows, r_foreign = _run_provider(
                chosen, deduped_codes, cur_start.isoformat(), cur_end.isoformat(), market, cfg, http, retry_errors
            )
            errors.extend(retry_errors)
            if r_rows:
                rows_by_code = r_rows
                foreign_by_code = r_foreign
                start_d, end_d = cur_start, cur_end
                meta["from_date"] = start_d.isoformat()
                meta["to_date"] = end_d.isoformat()
                meta["fallback_used"] = True
                break

    summaries: dict[str, dict[str, Any]] = {}
    for c in deduped_codes:
        raw_rows = rows_by_code.get(c)
        if not raw_rows:
            continue
        analyzed = analyze_broker_summary(
            c,
            raw_rows,
            provider=chosen,
            from_date=start_d.isoformat(),
            to_date=end_d.isoformat(),
            market=market,
            exact_foreign=foreign_by_code.get(c),
        )
        if analyzed:
            summaries[c] = analyzed

    meta["fetched_count"] = len(summaries)
    meta["errors"] = errors
    if errors:
        print(f"Broker feed [{chosen}] warnings ({len(errors)}): {'; '.join(errors[:3])}", flush=True)
    return summaries, meta
