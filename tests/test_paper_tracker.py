import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import paper_tracker as pt


def _make_item(
    code="BBCA",
    bias="BULLISH",
    verdict="BUY_WATCH",
    conviction=8,
    entry=1000,
    sl=950,
    tp1=1100,
    tp2=1200,
    last_date="2027-01-04",
    accdist=None,
):
    item = {
        "ticker": f"{code}.JK",
        "code": code,
        "bias": bias,
        "close": entry,
        "chart_close": entry,
        "last_date": last_date,
        "vision": {
            "verdict": verdict,
            "conviction": conviction,
            "entry_price": entry,
            "stop_loss": sl,
            "tp1": tp1,
            "tp2": tp2,
            "rr1": round((tp1 - entry) / (entry - sl), 2) if entry > sl else None,
            "rr2": round((tp2 - entry) / (entry - sl), 2) if entry > sl else None,
            "plan_adjusted": False,
        },
    }
    if accdist:
        item["broker_summary"] = {
            "accdist_status": accdist,
            "top3_ratio_pct": 12.5,
            "foreign_net_b": 10.0,
            "retail_absorption_warning": False,
            "provider": "indexalpha",
        }
    return item


class TestPaperTracker(unittest.TestCase):
    def test_record_signals_dedup_pass_and_validation(self):
        ledger = pt.empty_ledger()
        items = [
            _make_item("BBCA", accdist="BIG_ACC"),
            _make_item("BBCA", accdist="BIG_ACC"),  # duplicate same day/group
            _make_item("BBRI", verdict="PASS", entry=0, sl=0, tp1=0, tp2=0),
            _make_item("BBRI", verdict="PASS", entry=0, sl=0, tp1=0, tp2=0),  # duplicate PASS
            _make_item("TLKM", entry=1000, sl=1010, tp1=1100, tp2=1200),  # invalid SL >= entry
        ]
        added = pt.record_signals(ledger, items, signal_date="2027-01-05", created_at="2027-01-05T07:37:00+07:00", engine="gemini")
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["broker_accdist"], "BIG_ACC")
        self.assertEqual(ledger["pass_signals_count"], 1)
        self.assertEqual(len(ledger["trades"]), 1)

    def test_win_tp2_blended_pnl_and_r_multiple(self):
        ledger = pt.empty_ledger()
        trade = pt.record_signals(ledger, [_make_item(entry=1000, sl=950, tp1=1100, tp2=1200)], signal_date="2027-01-05", created_at="2027-01-05T07:37:00+07:00", engine="gemini")[0]
        bars = [
            # Anti-lookahead: bar <= reference_bar_date (2027-01-04) must be ignored
            {"date": "2027-01-04", "open": 900, "high": 910, "low": 800, "close": 850},
            {"date": "2027-01-05", "open": 1005, "high": 1040, "low": 995, "close": 1030},   # fills at 1000
            {"date": "2027-01-06", "open": 1030, "high": 1110, "low": 1020, "close": 1090},  # hits TP1
            {"date": "2027-01-07", "open": 1095, "high": 1220, "low": 1085, "close": 1205},  # hits TP2
        ]
        evs = pt.evaluate_trade_against_bars(trade, bars, fee_roundtrip_pct=0.40)
        self.assertEqual([e["event"] for e in evs], ["FILLED", "TP1_HIT", "CLOSED_WIN_TP2"])
        self.assertEqual(trade["status"], "WIN_TP2")
        self.assertEqual(trade["fill_price"], 1000.0)
        self.assertEqual(trade["exit_price"], 1150.0)  # 0.5*1100 + 0.5*1200
        self.assertAlmostEqual(trade["gross_pnl_pct"], 15.0, places=2)
        self.assertAlmostEqual(trade["net_pnl_pct"], 14.6, places=2)
        self.assertAlmostEqual(trade["r_multiple"], 2.92, places=2)  # (150 - 4) / 50
        self.assertAlmostEqual(trade["mfe_pct"], 22.0, places=2)
        self.assertAlmostEqual(trade["mae_pct"], -0.5, places=2)

        # Idempotent re-evaluation
        self.assertEqual(pt.evaluate_trade_against_bars(trade, bars, fee_roundtrip_pct=0.40), [])

    def test_win_tp1_then_bep_stop(self):
        ledger = pt.empty_ledger()
        trade = pt.record_signals(ledger, [_make_item(entry=1000, sl=950, tp1=1100, tp2=1200)], signal_date="2027-01-05", created_at="t", engine="groq")[0]
        bars = [
            {"date": "2027-01-05", "open": 1000, "high": 1110, "low": 990, "close": 1080},  # fills & TP1 hit
            {"date": "2027-01-06", "open": 1070, "high": 1080, "low": 995, "close": 1000},  # BEP stop at 1000
        ]
        pt.evaluate_trade_against_bars(trade, bars, fee_roundtrip_pct=0.40)
        self.assertEqual(trade["status"], "WIN_TP1")
        self.assertEqual(trade["exit_price"], 1050.0)  # 0.5*1100 + 0.5*1000
        self.assertAlmostEqual(trade["net_pnl_pct"], 4.6, places=2)

    def test_loss_sl_normal_and_gap_down_and_same_bar_ambiguity(self):
        # Gap down exits at Open, not SL
        l1 = pt.empty_ledger()
        t1 = pt.record_signals(l1, [_make_item(entry=1000, sl=950, tp1=1100, tp2=1200)], signal_date="2027-01-05", created_at="t", engine="gemini")[0]
        pt.evaluate_trade_against_bars(t1, [
            {"date": "2027-01-05", "open": 1000, "high": 1010, "low": 995, "close": 1005},
            {"date": "2027-01-06", "open": 920, "high": 940, "low": 910, "close": 930},
        ], fee_roundtrip_pct=0.40)
        self.assertEqual(t1["status"], "LOSS_SL")
        self.assertEqual(t1["exit_price"], 920.0)
        self.assertAlmostEqual(t1["net_pnl_pct"], -8.4, places=2)

        # Same-bar TP + SL resolves conservatively to LOSS_SL
        l2 = pt.empty_ledger()
        t2 = pt.record_signals(l2, [_make_item(entry=1000, sl=950, tp1=1100, tp2=1200)], signal_date="2027-01-05", created_at="t", engine="gemini")[0]
        pt.evaluate_trade_against_bars(t2, [
            {"date": "2027-01-05", "open": 1000, "high": 1250, "low": 940, "close": 1150},
        ], fee_roundtrip_pct=0.40)
        self.assertEqual(t2["status"], "LOSS_SL")
        self.assertEqual(t2["exit_price"], 950.0)

    def test_pending_gap_below_sl_and_expiry(self):
        l1 = pt.empty_ledger()
        t1 = pt.record_signals(l1, [_make_item(entry=1000, sl=950, tp1=1100, tp2=1200)], signal_date="2027-01-05", created_at="t", engine="gemini")[0]
        pt.evaluate_trade_against_bars(t1, [
            {"date": "2027-01-05", "open": 940, "high": 1020, "low": 930, "close": 1010},
        ])
        self.assertEqual(t1["status"], "EXPIRED_NO_FILL")
        self.assertIn("below stop loss", t1["exit_reason"])

        l2 = pt.empty_ledger()
        t2 = pt.record_signals(l2, [_make_item(verdict="WAIT_PULLBACK", entry=1000, sl=950, tp1=1100, tp2=1200)], signal_date="2027-01-05", created_at="t", engine="gemini", entry_expiry_days=3)[0]
        pt.evaluate_trade_against_bars(t2, [
            {"date": "2027-01-05", "open": 1050, "high": 1080, "low": 1020, "close": 1060},
            {"date": "2027-01-06", "open": 1060, "high": 1090, "low": 1030, "close": 1070},
            {"date": "2027-01-07", "open": 1070, "high": 1095, "low": 1040, "close": 1080},
        ])
        self.assertEqual(t2["status"], "EXPIRED_NO_FILL")

    def test_timeout_outcomes_and_tp1_locked_timeout(self):
        l1 = pt.empty_ledger()
        t1 = pt.record_signals(l1, [_make_item(bias="GORENGAN", entry=1000, sl=950, tp1=1100, tp2=1200)], signal_date="2027-01-05", created_at="t", engine="gemini", max_hold_gorengan=2)[0]
        pt.evaluate_trade_against_bars(t1, [
            {"date": "2027-01-05", "open": 1000, "high": 1040, "low": 990, "close": 1030},
            {"date": "2027-01-06", "open": 1030, "high": 1050, "low": 1010, "close": 1045},
        ], fee_roundtrip_pct=0.40)
        self.assertEqual(t1["status"], "TIMEOUT")
        self.assertAlmostEqual(t1["net_pnl_pct"], 4.1, places=2)

        l2 = pt.empty_ledger()
        t2 = pt.record_signals(l2, [_make_item(bias="GORENGAN", entry=1000, sl=950, tp1=1100, tp2=1200)], signal_date="2027-01-05", created_at="t", engine="gemini", max_hold_gorengan=2)[0]
        pt.evaluate_trade_against_bars(t2, [
            {"date": "2027-01-05", "open": 1000, "high": 1110, "low": 990, "close": 1080},
            {"date": "2027-01-06", "open": 1080, "high": 1120, "low": 1060, "close": 1070},
        ], fee_roundtrip_pct=0.40)
        self.assertEqual(t2["status"], "WIN_TP1")
        self.assertEqual(t2["exit_price"], 1085.0)  # 0.5*1100 + 0.5*1070

    def test_stats_segmentation_persistence_and_cli(self):
        ledger = pt.empty_ledger()
        items = [
            _make_item("BBCA", bias="BULLISH", verdict="BUY_WATCH", conviction=9, entry=1000, sl=950, tp1=1100, tp2=1200, accdist="BIG_ACC"),
            _make_item("BRMS", bias="GORENGAN", verdict="SPECULATIVE_WATCH", conviction=6, entry=1000, sl=950, tp1=1100, tp2=1200, accdist="BIG_DIST"),
            _make_item("TLKM", bias="BULLISH", verdict="WAIT_PULLBACK", conviction=7, entry=1000, sl=950, tp1=1100, tp2=1200),
        ]
        pt.record_signals(ledger, items, signal_date="2027-01-05", created_at="t", engine="gemini")

        def fake_bars(ticker, start_date):
            if ticker == "BBCA.JK":
                return [
                    {"date": "2027-01-05", "open": 1000, "high": 1220, "low": 990, "close": 1200},
                ]
            if ticker == "BRMS.JK":
                return [
                    {"date": "2027-01-05", "open": 1000, "high": 1020, "low": 940, "close": 945},
                ]
            return []

        events = pt.evaluate_open_trades(ledger, bar_fetcher=fake_bars, fee_roundtrip_pct=0.40)
        self.assertEqual(len(events["newly_closed"]), 2)

        stats = pt.compute_tracker_stats(ledger)
        ov = stats["overall"]
        self.assertEqual(ov["closed_filled"], 2)
        self.assertEqual(ov["wins"], 1)
        self.assertEqual(ov["losses"], 1)
        self.assertAlmostEqual(ov["win_rate_pct"], 50.0, places=1)
        self.assertAlmostEqual(ov["tp1_hit_rate_pct"], 50.0, places=1)
        self.assertAlmostEqual(ov["tp2_hit_rate_pct"], 50.0, places=1)
        self.assertIsNotNone(ov["profit_factor"])
        self.assertEqual(stats["by_group"]["BULLISH"]["win_rate_pct"], 100.0)
        self.assertEqual(stats["by_group"]["GORENGAN"]["win_rate_pct"], 0.0)
        self.assertEqual(stats["by_broker_accdist"]["ACC"]["win_rate_pct"], 100.0)
        self.assertEqual(stats["by_broker_accdist"]["DIST"]["win_rate_pct"], 0.0)
        self.assertEqual(stats["by_conviction"]["high_8_10"]["win_rate_pct"], 100.0)
        self.assertEqual(stats["by_conviction"]["mid_5_7"]["win_rate_pct"], 0.0)

        with tempfile.TemporaryDirectory() as tmp:
            lpath = str(Path(tmp) / "ledger.json")
            pt.save_ledger(ledger, lpath)
            loaded = pt.load_ledger(lpath)
            self.assertEqual(len(loaded["trades"]), 3)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = pt.main(["report", "--ledger", lpath, "--format", "text"])
            self.assertEqual(rc, 0)
            self.assertIn("Win rate: 50.0%", buf.getvalue())

            buf_h = io.StringIO()
            with redirect_stdout(buf_h):
                rc_h = pt.main(["history", "--ledger", lpath, "--status", "CLOSED"])
            self.assertEqual(rc_h, 0)
            self.assertIn("WIN_TP2", buf_h.getvalue())

            buf_u = io.StringIO()
            with patch.object(pt, "fetch_ohlcv_bars", side_effect=fake_bars), redirect_stdout(buf_u):
                rc_u = pt.main(["update", "--ledger", lpath])
            self.assertEqual(rc_u, 0)
            self.assertIn("Evaluated 1 active calls", buf_u.getvalue())


if __name__ == "__main__":
    unittest.main()
