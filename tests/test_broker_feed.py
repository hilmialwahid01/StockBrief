import csv
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import broker_feed as bf


def _fake_resp(status_code=200, payload=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 400
    resp.json.return_value = payload
    resp.text = json.dumps(payload) if payload is not None else ""
    return resp


class TestBrokerDates(unittest.TestCase):
    def test_0737_weekday_uses_prev_trading_day(self):
        # Wednesday Jan 6 2027 07:37 WIB; Jan 5 is a BEI holiday -> Jan 4 (Monday)
        dt = datetime(2027, 1, 6, 7, 37, tzinfo=bf.WIB)
        self.assertEqual(bf.latest_completed_idx_session(dt), date(2027, 1, 4))

    def test_1930_weekday_uses_same_day(self):
        dt = datetime(2027, 1, 6, 19, 30, tzinfo=bf.WIB)
        self.assertEqual(bf.latest_completed_idx_session(dt), date(2027, 1, 6))

    def test_monday_morning_rolls_back_to_thursday_across_holiday(self):
        # Jan 4 2027 Monday morning -> Jan 1 is holiday, Jan 2-3 weekend -> Dec 31 2026
        dt = datetime(2027, 1, 4, 8, 0, tzinfo=bf.WIB)
        self.assertEqual(bf.latest_completed_idx_session(dt), date(2026, 12, 31))

    def test_normal_monday_morning_rolls_back_to_friday(self):
        # Jan 11 2027 Monday 07:37 WIB -> Jan 8 2027 Friday
        dt = datetime(2027, 1, 11, 7, 37, tzinfo=bf.WIB)
        self.assertEqual(bf.latest_completed_idx_session(dt), date(2027, 1, 8))

    def test_shift_idx_trading_days_5_day_window_skips_holiday_and_weekend(self):
        # Ending Thu Jan 7 2027 -> Jan 7 (1), Jan 6 (2), [Jan 5 holiday], Jan 4 (3),
        # [Jan 2-3 weekend, Jan 1 holiday], Dec 31 (4), Dec 30 (5)
        self.assertEqual(bf.shift_idx_trading_days(date(2027, 1, 7), 5), date(2026, 12, 30))
        self.assertEqual(bf.shift_idx_trading_days(date(2027, 1, 7), 1), date(2027, 1, 7))


class TestBrokerAnalytics(unittest.TestCase):
    def test_big_acc_and_proxy_foreign_and_avg_delta(self):
        rows = [
            {"code": "AK", "buy_value": 30e9, "sell_value": 5e9, "buy_volume": 3_000_000, "sell_volume": 500_000, "buy_avg": 10000, "sell_avg": 10000},
            {"code": "BK", "buy_value": 20e9, "sell_value": 5e9, "buy_volume": 2_000_000, "sell_volume": 500_000, "buy_avg": 10200, "sell_avg": 10100},
            {"code": "SQ", "buy_value": 10e9, "sell_value": 4e9, "buy_volume": 1_000_000, "sell_volume": 400_000, "buy_avg": 9800, "sell_avg": 9900},
            {"code": "XL", "buy_value": 5e9, "sell_value": 20e9, "buy_volume": 500_000, "sell_volume": 2_000_000, "buy_avg": 10000, "sell_avg": 10000},
            {"code": "YP", "buy_value": 3e9, "sell_value": 15e9, "buy_volume": 300_000, "sell_volume": 1_500_000, "buy_avg": 10000, "sell_avg": 10000},
            {"code": "CC", "buy_value": 2e9, "sell_value": 4e9, "buy_volume": 200_000, "sell_volume": 400_000, "buy_avg": 10000, "sell_avg": 10000},
            {"code": "NI", "buy_value": 1e9, "sell_value": 18e9, "buy_volume": 100_000, "sell_volume": 1_800_000, "buy_avg": 10000, "sell_avg": 10000},
        ]
        # Net buyers: AK +25B, BK +15B, SQ +6B (sum=46B)
        # Net sellers: NI -17B, XL -15B, YP -12B (sum abs=44B), CC -2B
        # top3_net = 2B, ratio = 2/71 = +2.82% -> NEUTRAL; bump AK to make BIG_ACC
        rows[0]["buy_value"] = 50e9  # AK net +45B -> top3_net = 22B, total=91B -> +24.18% BIG_ACC
        res = bf.analyze_broker_summary(
            "BBCA",
            rows,
            provider="indexalpha",
            from_date="2027-01-04",
            to_date="2027-01-04",
            close_price=10100.0,
        )
        self.assertIsNotNone(res)
        self.assertEqual(res["accdist_status"], "BIG_ACC")
        self.assertEqual(res["foreign_flow_source"], "broker_proxy")
        self.assertAlmostEqual(res["foreign_net_b"], 60.0, places=2)  # AK +45 + BK +15
        self.assertFalse(res["retail_absorption_warning"])
        self.assertIsNotNone(res["top3_buy_avg"])
        self.assertIsNotNone(res["close_vs_top3_avg_pct"])
        self.assertIn("Big Acc", bf.format_broker_brief_line(res))
        self.assertLessEqual(len(bf.format_broker_compact_badge(res)), 95)

    def test_acc_neutral_dist_and_big_dist_with_retail_absorption(self):
        # Test exact DIST + retail absorption warning
        rows_dist = [
            {"code": "XL", "buy_value": 25e9, "sell_value": 5e9, "buy_avg": 500},
            {"code": "XC", "buy_value": 15e9, "sell_value": 5e9, "buy_avg": 505},
            {"code": "AK", "buy_value": 2e9, "sell_value": 30e9, "sell_avg": 510},
            {"code": "BK", "buy_value": 1e9, "sell_value": 15e9, "sell_avg": 510},
            {"code": "ZP", "buy_value": 1e9, "sell_value": 10e9, "sell_avg": 510},
        ]
        # buyers: XL +20, XC +10 (sum 30, 100% retail); sellers: AK -28, BK -14, ZP -9 (abs 51)
        # top3_net = 30 - 51 = -21; total_sell = 65 -> ratio = -32.31% BIG_DIST
        res = bf.analyze_broker_summary(
            "ABCD",
            rows_dist,
            provider="invezgo",
            from_date="2027-01-04",
            to_date="2027-01-04",
            exact_foreign={"net_foreign": -50_000_000_000},
        )
        self.assertEqual(res["accdist_status"], "BIG_DIST")
        self.assertTrue(res["retail_absorption_warning"])
        self.assertEqual(res["foreign_flow_source"], "exact")
        self.assertAlmostEqual(res["foreign_net_b"], -50.0, places=2)
        self.assertIn("Retail absorption risk!", bf.format_broker_brief_line(res))

        # Moderate ACC (ratio around +7%)
        rows_acc = [
            {"code": "SQ", "buy_value": 20e9, "sell_value": 10e9},  # +10
            {"code": "LG", "buy_value": 15e9, "sell_value": 10e9},  # +5
            {"code": "MG", "buy_value": 12e9, "sell_value": 10e9},  # +2
            {"code": "HP", "buy_value": 5e9, "sell_value": 10e9},   # -5
            {"code": "AZ", "buy_value": 5e9, "sell_value": 8e9},    # -3
            {"code": "GR", "buy_value": 5e9, "sell_value": 7e9},    # -2
            {"code": "EP", "buy_value": 25e9, "sell_value": 32e9},  # -7
        ]
        # buyers: SQ +10, LG +5, MG +2 (17); sellers: EP -7, HP -5, AZ -3 (15) -> +2/87 = +2.3%
        # adjust to get ~+8% ACC
        rows_acc[0]["buy_value"] = 28e9  # SQ +18 -> top3=(18+5+2)-(7+5+3)=10; total=95 -> +10.53% (conc=100% -> BIG_ACC)
        rows_acc.append({"code": "IF", "buy_value": 18e9, "sell_value": 10e9})  # +8
        rows_acc.append({"code": "DH", "buy_value": 18e9, "sell_value": 10e9})  # +8
        # buyers top3: SQ+18, IF+8, DH+8 = 34; total_pos = 41 -> conc = 82.9%
        # use clean non-concentrated moderate ACC:
        moderate_acc = [
            {"code": "SQ", "buy_value": 10e9, "sell_value": 0},
            {"code": "LG", "buy_value": 9e9, "sell_value": 0},
            {"code": "MG", "buy_value": 8e9, "sell_value": 0},
            {"code": "HP", "buy_value": 7e9, "sell_value": 0},
            {"code": "AZ", "buy_value": 7e9, "sell_value": 0},
            {"code": "GR", "buy_value": 7e9, "sell_value": 0},
            {"code": "EP", "buy_value": 6e9, "sell_value": 0},
            {"code": "IF", "buy_value": 0, "sell_value": 7e9},
            {"code": "DH", "buy_value": 0, "sell_value": 6e9},
            {"code": "KI", "buy_value": 0, "sell_value": 6e9},
            {"code": "YJ", "buy_value": 0, "sell_value": 35e9},  # wait too big
        ]
        # Clean symmetric case for ACC (~7%): buyers top3 = 27, sellers top3 = 20 -> diff = +7, total = 100
        moderate_acc = [
            {"code": "SQ", "buy_value": 9e9, "sell_value": 0},
            {"code": "LG", "buy_value": 9e9, "sell_value": 0},
            {"code": "MG", "buy_value": 9e9, "sell_value": 0},
            {"code": "HP", "buy_value": 8e9, "sell_value": 0},
            {"code": "AZ", "buy_value": 8e9, "sell_value": 0},
            {"code": "GR", "buy_value": 8e9, "sell_value": 0},
            {"code": "EP", "buy_value": 49e9, "sell_value": 49e9},  # neutral filler
            {"code": "IF", "buy_value": 0, "sell_value": 7e9},
            {"code": "DH", "buy_value": 0, "sell_value": 7e9},
            {"code": "KI", "buy_value": 0, "sell_value": 6e9},
        ]
        res_acc = bf.analyze_broker_summary("BBRI", moderate_acc, provider="custom", from_date="2027-01-04", to_date="2027-01-04")
        self.assertEqual(res_acc["accdist_status"], "ACC")

        # Moderate DIST (~-7%)
        moderate_dist = [
            {"code": "SQ", "buy_value": 7e9, "sell_value": 0},
            {"code": "LG", "buy_value": 7e9, "sell_value": 0},
            {"code": "MG", "buy_value": 6e9, "sell_value": 0},
            {"code": "EP", "buy_value": 49e9, "sell_value": 49e9},
            {"code": "IF", "buy_value": 0, "sell_value": 9e9},
            {"code": "DH", "buy_value": 0, "sell_value": 9e9},
            {"code": "KI", "buy_value": 0, "sell_value": 9e9},
            {"code": "HP", "buy_value": 0, "sell_value": 8e9},
            {"code": "AZ", "buy_value": 0, "sell_value": 8e9},
            {"code": "GR", "buy_value": 0, "sell_value": 8e9},
        ]
        res_dist = bf.analyze_broker_summary("BBRI", moderate_dist, provider="custom", from_date="2027-01-04", to_date="2027-01-04")
        self.assertEqual(res_dist["accdist_status"], "DIST")

        # NEUTRAL
        neutral_rows = [
            {"code": "SQ", "buy_value": 10e9, "sell_value": 0},
            {"code": "LG", "buy_value": 0, "sell_value": 10e9},
        ]
        res_neu = bf.analyze_broker_summary("TLKM", neutral_rows, provider="custom", from_date="2027-01-04", to_date="2027-01-04")
        self.assertEqual(res_neu["accdist_status"], "NEUTRAL")

    def test_duplicate_broker_merge_and_empty_rows(self):
        rows = [
            {"code": "AK", "buy_value": 10e9, "sell_value": 2e9, "buy_volume": 1000, "buy_avg": 1000},
            {"code": "ak", "buy_value": 5e9, "sell_value": 1e9, "buy_volume": 1000, "buy_avg": 1100},
            {"code": "BAD", "buy_value": 1e9, "sell_value": 0},  # invalid 3-char broker code
            {"code": "BK", "buy_value": 0, "sell_value": 0},     # empty activity
        ]
        res = bf.analyze_broker_summary("BBCA", rows, provider="file", from_date="2027-01-04", to_date="2027-01-04")
        self.assertEqual(res["buyer_count"], 1)
        self.assertEqual(res["top_buyers"][0]["code"], "AK")
        self.assertAlmostEqual(res["top_buyers"][0]["net_b"], 12.0, places=2)
        self.assertAlmostEqual(res["top3_buy_avg"], 1050.0, places=2)
        self.assertIsNone(bf.analyze_broker_summary("BBCA", [], provider="file", from_date="2027-01-04", to_date="2027-01-04"))


class TestBrokerProviders(unittest.TestCase):
    def test_resolve_provider_priority_and_none(self):
        self.assertEqual(bf.resolve_broker_provider({}), "none")
        self.assertEqual(bf.resolve_broker_provider({"BROKER_SUMMARY_PROVIDER": "off", "INDEXALPHA_API_KEY": "x"}), "none")
        self.assertEqual(bf.resolve_broker_provider({"INDEXALPHA_API_KEY": "a", "INVEZGO_API_KEY": "b"}), "indexalpha")
        self.assertEqual(bf.resolve_broker_provider({"INVEZGO_API_KEY": "b", "STOCKBIT_BEARER_TOKEN": "c"}), "invezgo")
        self.assertEqual(bf.resolve_broker_provider({"STOCKBIT_BEARER_TOKEN": "c"}), "stockbit")
        self.assertEqual(bf.resolve_broker_provider({"BROKER_SUMMARY_API_URL": "https://x"}), "custom")
        self.assertEqual(bf.resolve_broker_provider({"BROKER_SUMMARY_FILE": "/tmp/x.json"}), "file")

    def test_indexalpha_batch_max_tickers_foreign_and_fallback(self):
        session = MagicMock()
        # First date returns empty dict -> triggers fallback to previous trading day
        empty_batch = _fake_resp(200, {"success": True, "data": {"BBCA": [], "BBRI": []}, "error": None})
        good_batch = _fake_resp(200, {
            "success": True,
            "data": {
                "BBCA": [{"code": "AK", "buy_value": 20e9, "sell_value": 2e9, "buy_volume": 2_000_000, "buy_avg": 9000}],
                "BBRI": [{"code": "BK", "buy_value": 10e9, "sell_value": 1e9, "buy_volume": 1_000_000, "buy_avg": 4500}],
            },
            "error": None,
        })
        foreign_batch = _fake_resp(200, {
            "success": True,
            "data": {
                "BBCA": {"foreign_buy": 20e9, "foreign_sell": 5e9, "net_foreign": 15e9},
                "BBRI": {"foreign_buy": 10e9, "foreign_sell": 8e9, "net_foreign": 2e9},
            },
            "error": None,
        })
        session.post.side_effect = [empty_batch, good_batch, foreign_batch]

        summaries, meta = bf.fetch_broker_summaries(
            ["BBCA", "BBRI", "TLKM"],
            target_date="2027-01-06",
            max_tickers=2,
            env={
                "INDEXALPHA_API_KEY": "ia_test",
                "BROKER_SUMMARY_FETCH_FOREIGN": "true",
            },
            session=session,
        )
        self.assertEqual(meta["provider"], "indexalpha")
        self.assertEqual(meta["requested_count"], 2)
        self.assertEqual(meta["fetched_count"], 2)
        self.assertTrue(meta["fallback_used"])
        self.assertEqual(meta["to_date"], "2027-01-04")  # skips Jan 5 BEI holiday
        self.assertEqual(summaries["BBCA"]["foreign_flow_source"], "exact")
        self.assertAlmostEqual(summaries["BBCA"]["foreign_net_b"], 15.0, places=2)
        self.assertNotIn("TLKM", summaries)

    def test_invezgo_string_numbers_and_foreign_flow(self):
        session = MagicMock()
        all_rows = [
            {
                "code": "LG",
                "name": "TRIMEGAH",
                "buy_freq": "100",
                "buy_volume": "2000000",
                "buy_value": "20000000000",
                "sell_freq": "20",
                "sell_volume": "500000",
                "sell_value": "5000000000",
                "buy_avg": 9900.5,
                "sell_avg": 9950.0,
                "net_value": "15000000000",
            }
        ]
        fgn_rows = [{"code": "AK", "buy_value": "8000000000", "sell_value": "3000000000", "net_value": "5000000000"}]
        session.get.side_effect = [_fake_resp(200, all_rows), _fake_resp(200, fgn_rows)]

        summaries, meta = bf.fetch_broker_summaries(
            ["BBCA"],
            target_date="2027-01-04",
            env={"INVEZGO_API_KEY": "inv_key"},
            session=session,
        )
        self.assertEqual(meta["provider"], "invezgo")
        self.assertAlmostEqual(summaries["BBCA"]["top_buyers"][0]["net_b"], 15.0, places=2)
        self.assertEqual(summaries["BBCA"]["foreign_flow_source"], "exact")
        self.assertAlmostEqual(summaries["BBCA"]["foreign_net_b"], 5.0, places=2)

    def test_stockbit_parsing_and_403_graceful(self):
        session = MagicMock()
        payload = {
            "data": {
                "broker_summary": {
                    "brokers_buy": [{"netbs_broker_code": "AK", "bval": "12000000000", "blot": "10000", "netbs_buy_avg_price": "8500"}],
                    "brokers_sell": [{"netbs_broker_code": "XL", "sval": "-4000000000", "slot": "-3000", "netbs_sell_avg_price": "8520"}],
                }
            }
        }
        session.get.return_value = _fake_resp(200, payload)
        summaries, meta = bf.fetch_broker_summaries(
            ["BBCA"],
            target_date="2027-01-04",
            env={"STOCKBIT_BEARER_TOKEN": "jwt_tok"},
            session=session,
        )
        self.assertEqual(meta["fetched_count"], 1)
        self.assertEqual(summaries["BBCA"]["top_buyers"][0]["code"], "AK")
        self.assertEqual(summaries["BBCA"]["top_sellers"][0]["code"], "XL")

        session.get.return_value = _fake_resp(403, {"message": "blocked"})
        summaries2, meta2 = bf.fetch_broker_summaries(
            ["BBCA"],
            target_date="2027-01-04",
            env={"STOCKBIT_BEARER_TOKEN": "jwt_tok"},
            session=session,
        )
        self.assertEqual(summaries2, {})
        self.assertTrue(any("HTTP 403" in e for e in meta2["errors"]))

    def test_custom_url_template_and_file_provider(self):
        session = MagicMock()
        session.get.return_value = _fake_resp(200, {
            "brokers": [
                {"broker_code": "ZP", "buy_val": 9e9, "sell_val": 1e9, "bavg": 1200},
                {"broker_code": "YP", "buy_val": 1e9, "sell_val": 5e9, "savg": 1210},
            ]
        })
        summaries, meta = bf.fetch_broker_summaries(
            ["ASII"],
            target_date="2027-01-04",
            env={
                "BROKER_SUMMARY_API_URL": "https://example.test/api/{code}?from={from}&to={to}",
                "BROKER_SUMMARY_API_KEY": "secret",
            },
            session=session,
        )
        self.assertEqual(meta["provider"], "custom")
        self.assertEqual(summaries["ASII"]["top_buyers"][0]["code"], "ZP")
        called_url = session.get.call_args[0][0]
        self.assertIn("/ASII?from=2027-01-04&to=2027-01-04", called_url)

        with tempfile.TemporaryDirectory() as tmp:
            jpath = Path(tmp) / "brokers.json"
            jpath.write_text(json.dumps({
                "BBCA": [{"code": "AK", "buy_value": 5e9, "sell_value": 1e9, "buy_avg": 9000}]
            }), encoding="utf-8")
            fs, fm = bf.fetch_broker_summaries(["BBCA"], target_date="2027-01-04", env={"BROKER_SUMMARY_FILE": str(jpath)})
            self.assertEqual(fm["provider"], "file")
            self.assertEqual(fs["BBCA"]["top_buyers"][0]["code"], "AK")

            cpath = Path(tmp) / "export.csv"
            with cpath.open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["Ticker", "Broker", "Buy Volume", "Sell Volume", "Buy Value", "Sell Value", "Buy Frequency", "Sell Frequency", "Buy Avg Price", "Sell Avg Price"])
                w.writerow(["TLKM", "BK", 100000, 10000, 3000000000, 300000000, 50, 10, 3000, 3010])
            cs, cm = bf.fetch_broker_summaries(["TLKM"], target_date="2027-01-04", env={"BROKER_SUMMARY_FILE": str(cpath)})
            self.assertEqual(cm["fetched_count"], 1)
            self.assertEqual(cs["TLKM"]["top_buyers"][0]["code"], "BK")
            self.assertAlmostEqual(cs["TLKM"]["top3_buy_avg"], 3000.0, places=1)


if __name__ == "__main__":
    unittest.main()
