import importlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd


def _sample_ohlcv_df(rows=90, base=1000.0):
    dates = pd.bdate_range("2026-08-01", periods=rows)
    close = np.linspace(base * 0.9, base, rows)
    df = pd.DataFrame({
        "Open": close * 0.995,
        "High": close * 1.015,
        "Low": close * 0.985,
        "Close": close,
        "Volume": np.full(rows, 1_000_000.0),
    }, index=dates)
    sma20 = df["Close"].rolling(20).mean()
    std20 = df["Close"].rolling(20).std()
    df["BB_UP"] = sma20 + 2 * std20
    df["BB_LOW"] = sma20 - 2 * std20
    low14 = df["Low"].rolling(14).min()
    high14 = df["High"].rolling(14).max()
    raw_k = 100 * (df["Close"] - low14) / (high14 - low14).replace(0, float("nan"))
    df["STOCH_K"] = raw_k.rolling(3).mean()
    df["STOCH_D"] = df["STOCH_K"].rolling(3).mean()
    df["RSI14"] = 58.0
    return df


def _sample_item(bias="BULLISH", with_broker=True):
    item = {
        "ticker": "BBCA.JK",
        "code": "BBCA",
        "bias": bias,
        "gorengan_phase": "EARLY_SPIKE" if bias == "GORENGAN" else None,
        "close": 1000.0,
        "chart_close": 1000.0,
        "change_pct": 2.5,
        "perf_w_pct": 6.0,
        "val_b": 25.4,
        "mcap_b": 1500.0,
        "pe_ttm": 15.2,
        "ema20": 980.0,
        "ema50": 950.0,
        "rsi14": 58.0,
        "stoch_k": 62.0,
        "stoch_d": 55.0,
        "stoch_state": "BULL_CROSS",
        "adx": 28.0,
        "regime": "Strong Uptrend",
        "bb_pct_b": 0.72,
        "atr_pct": 2.5,
        "rel_vol_10d": 1.8,
        "score": 5,
        "nearest_supports": [{"price": 960, "touches": 3}],
        "nearest_resistances": [{"price": 1060, "touches": 2}],
        "support_20d": 940.0,
        "resistance_20d": 1060.0,
        "support_90d": 880.0,
        "resistance_90d": 1120.0,
        "news": ["BBCA & OJK rilis laporan <Q4> terbaru untuk investor"],
        "vision": {
            "verdict": "BUY_WATCH",
            "conviction": 8,
            "candle_pattern": "Bullish breakout bar",
            "png_read": "Price reclaimed EMA20 with rising volume near S1.",
            "catalyst_risk": "No UMA flags reported.",
            "entry_price": 1000,
            "stop_loss": 950,
            "tp1": 1060,
            "tp2": 1120,
            "risk_pct": -5.0,
            "tp1_pct": 6.0,
            "tp2_pct": 12.0,
            "rr1": 1.2,
            "rr2": 2.4,
            "plan_adjusted": False,
        },
    }
    if with_broker:
        item["broker_summary"] = {
            "code": "BBCA",
            "provider": "indexalpha",
            "from_date": "2027-01-04",
            "to_date": "2027-01-04",
            "market": "RG",
            "accdist_status": "BIG_ACC",
            "accdist_label": "Big Acc",
            "top3_ratio_pct": 18.4,
            "top3_buy_avg": 990.0,
            "close_vs_top3_avg_pct": 1.01,
            "foreign_net_b": 35.3,
            "foreign_flow_source": "exact",
            "retail_absorption_warning": False,
            "top_buyers": [{"code": "AK", "type": "foreign", "net_b": 24.1, "avg": 990.0}],
            "top_sellers": [{"code": "XL", "type": "retail", "net_b": -14.0, "avg": 995.0}],
        }
    return item


class TestMainIntegration(unittest.TestCase):
    def test_import_main_without_telegram_env(self):
        env_clean = {k: v for k, v in os.environ.items() if k not in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")}
        with patch.dict(os.environ, env_clean, clear=True):
            import main as m
            m = importlib.reload(m)
            self.assertEqual(m.TELEGRAM_TOKEN, "")
            self.assertEqual(m.TELEGRAM_CHAT_ID, "")

    def test_build_vision_prompt_with_and_without_broker(self):
        import main as m

        p_with = m.build_vision_prompt(_sample_item(with_broker=True), "05 Jan 2027, 07:37 WIB", has_search=False)
        self.assertIn("broker_summary", p_with)
        self.assertIn("BIG_ACC", p_with)
        self.assertIn("Do NOT fabricate broker codes", p_with)

        p_without = m.build_vision_prompt(_sample_item(with_broker=False), "05 Jan 2027, 07:37 WIB", has_search=False)
        self.assertNotIn('"broker_summary"', p_without)
        self.assertIn("do NOT invent news, broker flow, or UMA status", p_without)

    def test_render_chart_png_with_broker_overlay(self):
        import main as m

        df = _sample_ohlcv_df()
        with tempfile.TemporaryDirectory() as tmp:
            # With plan
            item_plan = _sample_item(with_broker=True)
            out1 = str(Path(tmp) / "plan.png")
            self.assertEqual(m.render_chart_png(df, item_plan, out1, plan=item_plan["vision"]), out1)
            self.assertTrue(Path(out1).exists() and Path(out1).stat().st_size > 1000)

            # Without plan
            out2 = str(Path(tmp) / "raw.png")
            self.assertEqual(m.render_chart_png(df, item_plan, out2, plan=None), out2)
            self.assertTrue(Path(out2).exists() and Path(out2).stat().st_size > 1000)

            # PASS verdict
            item_pass = _sample_item(with_broker=True)
            item_pass["broker_summary"]["accdist_status"] = "BIG_DIST"
            item_pass["broker_summary"]["accdist_label"] = "Big Dist"
            pass_plan = {"verdict": "PASS", "conviction": 3}
            out3 = str(Path(tmp) / "pass.png")
            self.assertEqual(m.render_chart_png(df, item_pass, out3, plan=pass_plan), out3)
            self.assertTrue(Path(out3).exists() and Path(out3).stat().st_size > 1000)

    def test_build_brief_blocks_and_photo_caption_limit(self):
        import main as m
        import paper_tracker as pt

        bull = [_sample_item("BULLISH", with_broker=True)]
        gor = [_sample_item("GORENGAN", with_broker=True)]
        gor[0]["code"] = "ABCD"
        gor[0]["ticker"] = "ABCD.JK"
        breadth = {
            "total_idx_equities_seen": 900,
            "regular_passed_filter": 200,
            "bullish_count": 20,
            "neutral_count": 150,
            "bearish_count": 30,
            "gorengan_flagged_count": 5,
            "top_bearish_text_only": [{"ticker": "ZZZZ.JK", "chg": -4.2}],
        }
        broker_meta = {
            "provider": "indexalpha",
            "from_date": "2027-01-04",
            "to_date": "2027-01-04",
            "requested_count": 2,
            "fetched_count": 2,
        }
        ledger = pt.empty_ledger()
        pt.record_signals(ledger, bull, signal_date="2027-01-05", created_at="t", engine="gemini")
        stats = pt.compute_tracker_stats(ledger)
        events = {"newly_filled": [{"ticker": "BBCA.JK", "price": 1000}], "newly_tp1": [], "newly_closed": []}

        blocks = m.build_brief_blocks(
            "05 Jan 2027, 07:37 WIB",
            breadth,
            ["IHSG & BEI <update>"],
            bull,
            gor,
            [],
            [],
            "Breadth healthy.",
            broker_meta=broker_meta,
            tracker_stats=stats,
            tracker_events=events,
        )
        joined = "\n\n".join(blocks)
        self.assertIn("Broker Feed (indexalpha", joined)
        self.assertIn("EOD broker summary", joined)
        self.assertIn("PAPER-TRADE TRACKER", joined)
        self.assertIn("Today's Paper Updates:", joined)
        self.assertIn("<b>Broker:</b> Big Acc", joined)
        self.assertIn("&lt;Q4&gt;", joined)

        # Worst-case long caption must stay <= 1024 chars with intact HTML tags
        long_item = _sample_item("BULLISH", with_broker=True)
        long_item["news"] = ["A & B <C> " * 60]
        long_item["vision"]["png_read"] = "Long read & detail <x> " * 40
        long_item["vision"]["candle_pattern"] = "Very long pattern name " * 10
        cap = m.build_photo_caption(long_item)
        self.assertLessEqual(len(cap), 1024)
        self.assertEqual(cap.count("<b>"), cap.count("</b>"))
        self.assertEqual(cap.count("<i>"), cap.count("</i>"))


if __name__ == "__main__":
    unittest.main()
