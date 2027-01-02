import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import paper_tracker as pt
import watchlist_monitor as wm


def _tv_row(symbol, vals):
    return {"s": symbol, "d": vals}


def _quote(
    code="BBCA",
    close=6000.0,
    open_p=5975.0,
    high=6050.0,
    low=5950.0,
    chg=1.0,
    vwap=6000.0,
    ema20=5900.0,
    rsi=55.0,
    rel_vol=1.2,
    src="tradingview",
):
    return {
        "code": code,
        "ticker": f"{code}.JK",
        "close": close,
        "open": open_p,
        "high": high,
        "low": low,
        "change_pct": chg,
        "volume": 100_000_000.0,
        "val_b": 60.0,
        "rel_vol_10d": rel_vol,
        "vwap": vwap,
        "ema20": ema20,
        "ema50": 5800.0,
        "rsi14": rsi,
        "stoch_k": 50.0,
        "stoch_d": 48.0,
        "atr_pct": 2.0,
        "quote_source": src,
    }


class TestWatchlistConfig(unittest.TestCase):
    def test_detect_session_kind(self):
        self.assertEqual(wm.detect_session_kind(datetime(2027, 1, 4, 12, 15, tzinfo=wm.WIB)), "midday")
        self.assertEqual(wm.detect_session_kind(datetime(2027, 1, 4, 15, 35, tzinfo=wm.WIB)), "preclose")
        self.assertEqual(wm.detect_session_kind(datetime(2027, 1, 4, 12, 15, tzinfo=wm.WIB), "preclose"), "preclose")
        self.assertEqual(wm.detect_session_kind(datetime(2027, 1, 4, 15, 35, tzinfo=wm.WIB), "midday"), "midday")

    def test_parse_ticker_specs(self):
        specs = wm.parse_ticker_specs("BBCA, IDX:BBRI:HOLD:3000:2850:3200:3400; tlkm.jk:WATCH:3100:2950:3300")
        self.assertEqual(len(specs), 3)
        self.assertEqual(specs[0]["code"], "BBCA")
        self.assertEqual(specs[0]["role"], "WATCH")
        self.assertIsNone(specs[0]["entry_price"])

        self.assertEqual(specs[1]["code"], "BBRI")
        self.assertEqual(specs[1]["role"], "HOLD")
        self.assertEqual(specs[1]["avg_price"], 3000.0)
        self.assertEqual(specs[1]["stop_loss"], 2850.0)
        self.assertEqual(specs[1]["tp1"], 3200.0)
        self.assertEqual(specs[1]["tp2"], 3400.0)

        self.assertEqual(specs[2]["code"], "TLKM")
        self.assertEqual(specs[2]["role"], "WATCH")
        self.assertEqual(specs[2]["entry_price"], 3100.0)
        self.assertEqual(specs[2]["stop_loss"], 2950.0)
        self.assertEqual(specs[2]["tp1"], 3300.0)
        self.assertIsNone(specs[2]["tp2"])

    def test_resolve_watchlist_merges_paper_with_manual_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            wpath = str(Path(tmp) / "watchlist.json")
            lpath = str(Path(tmp) / "paper_trades.json")

            wm.save_watchlist(
                {
                    "version": 1,
                    "include_active_paper_trades": True,
                    "alert_only": False,
                    "near_threshold_pct": 2.0,
                    "items": [
                        {"code": "BBCA", "role": "HOLD", "avg_price": 6100, "stop_loss": 5900, "tp1": 6400, "lots": 5},
                    ],
                },
                wpath,
            )

            ledger = pt.empty_ledger()
            ledger["trades"] = [
                # Same code as manual -> manual must win
                {"id": "1", "code": "BBCA", "ticker": "BBCA.JK", "status": "OPEN", "entry_price": 5500, "fill_price": 5500, "stop_loss": 5300, "tp1": 5800, "tp2": 6000, "verdict": "BUY_WATCH", "conviction": 8},
                # Active OPEN -> HOLD
                {"id": "2", "code": "BBRI", "ticker": "BBRI.JK", "status": "OPEN", "entry_price": 3000, "fill_price": 2980, "stop_loss": 2850, "tp1": 3200, "tp2": 3400, "verdict": "BUY_WATCH", "conviction": 7},
                # Active PENDING_ENTRY -> WATCH
                {"id": "3", "code": "ASII", "ticker": "ASII.JK", "status": "PENDING_ENTRY", "entry_price": 5000, "fill_price": None, "stop_loss": 4800, "tp1": 5300, "tp2": 5600, "verdict": "WAIT_PULLBACK", "conviction": 6},
                # Closed -> ignored
                {"id": "4", "code": "UNVR", "ticker": "UNVR.JK", "status": "WIN_TP2", "entry_price": 2000, "stop_loss": 1900, "tp1": 2100, "tp2": 2200},
            ]
            pt.save_ledger(ledger, lpath)

            items, _ = wm.resolve_watchlist_items(wpath, ledger_path=lpath)
            by_code = {it["code"]: it for it in items}
            self.assertEqual(set(by_code.keys()), {"BBCA", "BBRI", "ASII"})
            self.assertEqual(by_code["BBCA"]["source"], "manual")
            self.assertEqual(by_code["BBCA"]["avg_price"], 6100.0)
            self.assertEqual(by_code["BBRI"]["role"], "HOLD")
            self.assertEqual(by_code["BBRI"]["avg_price"], 2980.0)
            self.assertEqual(by_code["ASII"]["role"], "WATCH")
            self.assertEqual(by_code["ASII"]["entry_price"], 5000.0)

            no_paper, _ = wm.resolve_watchlist_items(wpath, ledger_path=lpath, include_paper_override=False)
            self.assertEqual([it["code"] for it in no_paper], ["BBCA"])

            override, _ = wm.resolve_watchlist_items(wpath, ledger_path=lpath, ticker_specs="TLKM:WATCH:3000")
            self.assertEqual([it["code"] for it in override], ["TLKM"])


class TestWatchlistQuotesAndAlerts(unittest.TestCase):
    def test_fetch_tv_quotes_and_yfinance_fallback(self):
        fake_session = MagicMock()
        resp = MagicMock()
        resp.ok = True
        resp.status_code = 200
        resp.json.return_value = {
            "data": [
                _tv_row("IDX:COMPOSITE", ["COMPOSITE", 5151.49, 5120, 5160, 5110, 0.60, 0, None, None, None, None, None, None, None, None, 1798596000]),
                _tv_row("IDX:BBCA", ["BBCA", 6050, 5975, 6050, 5975, 1.25, 100_000_000, 1.24, 6025, 5895, 5817, 57.9, 86.3, 77.8, 152.2, 1798596000]),
            ]
        }
        fake_session.post.return_value = resp

        fallback_mock = MagicMock(return_value=_quote("BBRI", close=3060.0, src="yfinance"))
        quotes, ihsg = wm.fetch_watchlist_quotes(
            ["BBCA", "BBRI"],
            yf_fetcher=fallback_mock,
            session=fake_session,
        )
        fake_session.post.assert_called_once()
        self.assertEqual(ihsg, {"close": 5151.49, "change_pct": 0.6, "bar_date": "2026-12-30"})
        self.assertEqual(quotes["BBCA"]["quote_source"], "tradingview")
        self.assertEqual(quotes["BBCA"]["vwap"], 6025.0)
        self.assertEqual(quotes["BBCA"]["bar_date"], "2026-12-30")
        self.assertEqual(quotes["BBRI"]["quote_source"], "yfinance")
        fallback_mock.assert_called_once_with("BBRI")

        # When TradingView errors out completely, both fall back cleanly
        bad_session = MagicMock()
        bad_session.post.side_effect = RuntimeError("timeout")
        fb2 = MagicMock(side_effect=lambda c: _quote(c, src="yfinance"))
        quotes2, ihsg2 = wm.fetch_watchlist_quotes(["BBCA", "BBRI"], yf_fetcher=fb2, session=bad_session)
        self.assertIsNone(ihsg2)
        self.assertEqual(set(quotes2.keys()), {"BBCA", "BBRI"})

    def test_evaluate_hold_alerts_pnl_and_preclose_notes(self):
        # CL breached + PnL with lots
        it_cl = wm.normalize_watchlist_item({"code": "BBCA", "role": "HOLD", "avg_price": 6000, "stop_loss": 5800, "tp1": 6400, "tp2": 6800, "lots": 10})
        ev_cl = wm.evaluate_watchlist_item(it_cl, _quote("BBCA", close=5750, high=5900, low=5725, chg=-4.0))
        self.assertEqual(ev_cl["highest_severity"], "CRITICAL")
        self.assertIn("CL BREACHED", [a[1] for a in ev_cl["alerts"]])
        self.assertAlmostEqual(ev_cl["pnl_pct"], -4.17, places=2)
        self.assertEqual(ev_cl["pnl_rp"], -250_000)

        # CL tested intraday
        ev_test = wm.evaluate_watchlist_item(it_cl, _quote("BBCA", close=5900, high=5950, low=5790, chg=-1.0))
        self.assertIn("CL TESTED", [a[1] for a in ev_test["alerts"]])

        # Near CL
        ev_near_cl = wm.evaluate_watchlist_item(it_cl, _quote("BBCA", close=5880, high=5950, low=5850, chg=-1.0))
        self.assertIn("NEAR CL", [a[1] for a in ev_near_cl["alerts"]])

        # TP1 hit, TP2 hit, near TP1
        ev_tp1 = wm.evaluate_watchlist_item(it_cl, _quote("BBCA", close=6350, high=6425, low=6200, chg=3.0))
        self.assertIn("TP1 HIT", [a[1] for a in ev_tp1["alerts"]])
        ev_tp2 = wm.evaluate_watchlist_item(it_cl, _quote("BBCA", close=6850, high=6900, low=6500, chg=7.0))
        self.assertIn("TP2 HIT", [a[1] for a in ev_tp2["alerts"]])
        ev_near_tp1 = wm.evaluate_watchlist_item(it_cl, _quote("BBCA", close=6300, high=6325, low=6200, chg=2.0))
        self.assertIn("NEAR TP1", [a[1] for a in ev_near_tp1["alerts"]])

        # ARB risk
        ev_arb = wm.evaluate_watchlist_item(it_cl, _quote("BBCA", close=5900, high=6200, low=5900, chg=-6.8))
        self.assertIn("ARB RISK", [a[1] for a in ev_arb["alerts"]])

        # Pre-close weak & strong notes
        ev_weak = wm.evaluate_watchlist_item(
            it_cl, _quote("BBCA", close=5910, high=6050, low=5900, chg=-2.0, vwap=5980), session_kind="preclose"
        )
        self.assertEqual(ev_weak["close_note"], "weak_close")
        ev_strong = wm.evaluate_watchlist_item(
            it_cl, _quote("BBCA", close=6190, high=6200, low=6000, chg=2.5, vwap=6100), session_kind="preclose"
        )
        self.assertEqual(ev_strong["close_note"], "strong_close")

    def test_evaluate_watch_alerts_and_missing_quote(self):
        it_w = wm.normalize_watchlist_item({"code": "BBRI", "role": "WATCH", "entry_price": 3000, "stop_loss": 2850, "tp1": 3300})

        # Current price <= CL -> CRITICAL SETUP BROKEN
        ev_brk = wm.evaluate_watchlist_item(it_w, _quote("BBRI", close=2840, high=2950, low=2820, chg=-3.0))
        self.assertEqual(ev_brk["highest_severity"], "CRITICAL")
        self.assertIn("SETUP BROKEN", [a[1] for a in ev_brk["alerts"]])

        # Intraday dip below CL followed by recovery above Entry -> WATCH CL TESTED (not SETUP BROKEN)
        ev_tested = wm.evaluate_watchlist_item(it_w, _quote("BBRI", close=3040, high=3060, low=2840, chg=0.5))
        self.assertEqual(ev_tested["highest_severity"], "WATCH")
        self.assertIn("CL TESTED", [a[1] for a in ev_tested["alerts"]])
        self.assertNotIn("SETUP BROKEN", [a[1] for a in ev_tested["alerts"]])

        ev_buy = wm.evaluate_watchlist_item(it_w, _quote("BBRI", close=2980, high=3050, low=2970, chg=-1.0))
        self.assertIn("IN BUY ZONE", [a[1] for a in ev_buy["alerts"]])

        ev_touch = wm.evaluate_watchlist_item(it_w, _quote("BBRI", close=3040, high=3060, low=2990, chg=0.5))
        self.assertIn("TOUCHED ENTRY", [a[1] for a in ev_touch["alerts"]])

        ev_near = wm.evaluate_watchlist_item(it_w, _quote("BBRI", close=3050, high=3080, low=3020, chg=0.8))
        self.assertIn("NEAR ENTRY", [a[1] for a in ev_near["alerts"]])

        ev_ext = wm.evaluate_watchlist_item(it_w, _quote("BBRI", close=3200, high=3220, low=3100, chg=4.0))
        self.assertEqual([a[1] for a in ev_ext["alerts"]], ["EXTENDED"])
        self.assertFalse(ev_ext["has_actionable_alert"])

        ev_miss = wm.evaluate_watchlist_item(it_w, None)
        self.assertTrue(ev_miss["missing_quote"])
        self.assertEqual(ev_miss["highest_severity"], "NONE")

    def test_stale_signal_bar_suppresses_false_alerts(self):
        jsmr = wm.normalize_watchlist_item(
            {
                "code": "JSMR",
                "role": "WATCH",
                "entry_price": 2820,
                "stop_loss": 2780,
                "tp1": 2990,
                "tp2": 3140,
                "reference_bar_date": "2026-12-30",
            },
            source="paper_trade",
        )
        stale_q = _quote("JSMR", close=2850, high=2860, low=2710, chg=4.01, vwap=2808)
        stale_q["bar_date"] = "2026-12-30"

        ev_stale = wm.evaluate_watchlist_item(jsmr, stale_q, session_kind="midday", current_date="2027-01-02")
        self.assertTrue(ev_stale["awaiting_new_session"])
        self.assertTrue(ev_stale["stale_bar"])
        self.assertEqual(ev_stale["alerts"], [])
        self.assertFalse(ev_stale["has_actionable_alert"])

        blocks = wm.build_watchlist_blocks(
            [ev_stale],
            now_wib=datetime(2027, 1, 2, 7, 3, tzinfo=wm.WIB),
            session_kind="midday",
            ihsg={"close": 5151.49, "change_pct": 0.60, "bar_date": "2026-12-30"},
        )
        joined = "\n\n".join(blocks)
        self.assertIn("Data: 2026-12-30 (market closed)", joined)
        self.assertIn("Awaiting next session (last bar 2026-12-30)", joined)
        self.assertNotIn("SETUP BROKEN", joined)
        self.assertNotIn("PRIORITY ALERTS", joined)

        # Once a genuinely new session bar arrives, alerts fire normally
        fresh_q = _quote("JSMR", close=2850, high=2860, low=2710, chg=0.0, vwap=2808)
        fresh_q["bar_date"] = "2027-01-04"
        ev_fresh = wm.evaluate_watchlist_item(jsmr, fresh_q, session_kind="midday", current_date="2027-01-04")
        self.assertFalse(ev_fresh["awaiting_new_session"])
        self.assertFalse(ev_fresh["stale_bar"])
        self.assertIn("CL TESTED", [a[1] for a in ev_fresh["alerts"]])
        self.assertTrue(ev_fresh["has_actionable_alert"])

    def test_build_watchlist_blocks_escapes_html(self):
        it_h = wm.normalize_watchlist_item({"code": "BBCA", "role": "HOLD", "avg_price": 6000, "stop_loss": 5800, "tp1": 6400, "notes": "Cut if <S1> & red"})
        it_w = wm.normalize_watchlist_item({"code": "BBRI", "role": "WATCH", "entry_price": 3000, "stop_loss": 2850, "tp1": 3300})
        evals = [
            wm.evaluate_watchlist_item(it_h, _quote("BBCA", close=5750, high=5900, low=5725, chg=-4.0), session_kind="midday"),
            wm.evaluate_watchlist_item(it_w, _quote("BBRI", close=3120, high=3150, low=3090, chg=1.0), session_kind="midday"),
        ]
        blocks = wm.build_watchlist_blocks(
            evals,
            now_wib=datetime(2027, 1, 4, 12, 15, tzinfo=wm.WIB),
            session_kind="midday",
            ihsg={"close": 5151.49, "change_pct": 0.60},
        )
        text = "\n\n".join(blocks)
        self.assertIn("MIDDAY CHECK (12:15 WIB)", text)
        self.assertIn("IHSG <b>5,151.49</b> (+0.60%)", text)
        self.assertIn("PRIORITY ALERTS", text)
        self.assertIn("HOLDINGS (HOLD)", text)
        self.assertIn("ENTRY WATCHLIST (WATCH)", text)
        self.assertIn("&lt;S1&gt; &amp; red", text)


class TestWatchlistRunnerAndCli(unittest.TestCase):
    def test_empty_alert_only_holiday_and_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            wpath = str(Path(tmp) / "watchlist.json")
            lpath = str(Path(tmp) / "paper_trades.json")

            # Empty watchlist skips cleanly
            res_empty = wm.run_monitor(watchlist_path=wpath, ledger_path=lpath, dry_run=True)
            self.assertFalse(res_empty["sent"])
            self.assertEqual(res_empty["skipped_reason"], "empty_watchlist")

            # BEI holiday skipped on schedule
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
                res_hol = wm.run_monitor(
                    watchlist_path=wpath,
                    ledger_path=lpath,
                    ticker_specs="BBCA:HOLD:6000:5800:6300",
                    now_wib=datetime(2027, 1, 5, 12, 15, tzinfo=wm.WIB),
                )
            self.assertEqual(res_hol["skipped_reason"], "bei_holiday")

            # alert_only suppresses when no actionable alert, sends when alert fires
            with patch.object(wm, "tg_send_blocks") as mock_send:
                quiet = wm.run_monitor(
                    watchlist_path=wpath,
                    ledger_path=lpath,
                    ticker_specs="BBCA:HOLD:6000:5600:6600",
                    alert_only=True,
                    now_wib=datetime(2027, 1, 4, 12, 15, tzinfo=wm.WIB),
                    tv_fetcher=lambda codes: ({"BBCA": _quote("BBCA", close=6050, high=6100, low=6000, chg=0.5)}, None),
                )
                self.assertEqual(quiet["skipped_reason"], "no_alerts")
                mock_send.assert_not_called()

                loud = wm.run_monitor(
                    watchlist_path=wpath,
                    ledger_path=lpath,
                    ticker_specs="BBCA:HOLD:6000:5900:6600",
                    alert_only=True,
                    now_wib=datetime(2027, 1, 4, 12, 15, tzinfo=wm.WIB),
                    tv_fetcher=lambda codes: ({"BBCA": _quote("BBCA", close=5850, high=6000, low=5840, chg=-2.5)}, None),
                )
                self.assertTrue(loud["sent"])
                mock_send.assert_called_once()

            # CLI add / list / run --dry-run / remove
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(wm.main(["add", "BBCA", "--role", "HOLD", "--avg", "6000", "--sl", "5800", "--tp1", "6300", "--lots", "5", "--watchlist", wpath]), 0)
                self.assertEqual(wm.main(["list", "--watchlist", wpath, "--ledger", lpath]), 0)
                with patch.object(wm, "fetch_tv_quotes", return_value=({"BBCA": _quote("BBCA", close=6050)}, {"close": 5151.0, "change_pct": 0.5})):
                    self.assertEqual(wm.main(["run", "--watchlist", wpath, "--ledger", lpath, "--dry-run"]), 0)
                self.assertEqual(wm.main(["remove", "BBCA", "--watchlist", wpath]), 0)
            out = buf.getvalue()
            self.assertIn("Saved BBCA (HOLD)", out)
            self.assertIn("HOLDINGS (HOLD)", out)
            self.assertIn("Removed BBCA", out)

            # main.py --watchlist-monitor delegation
            import main as m
            with patch.object(wm, "run_monitor") as mock_rm:
                m.main(["--watchlist-monitor", "--session", "preclose", "--dry-run", "--watchlist", wpath, "--ledger", lpath])
                mock_rm.assert_called_once_with(
                    session_kind="preclose",
                    watchlist_path=wpath,
                    ledger_path=lpath,
                    ticker_specs=None,
                    alert_only=None,
                    include_paper=None,
                    dry_run=True,
                )


if __name__ == "__main__":
    unittest.main()
