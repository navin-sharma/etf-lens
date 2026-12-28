import csv, io, math, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import etf_scanner as es

class CriteriaTests(unittest.TestCase):
    def test_v2_criteria_weights_sum_to_one(self):
        c = es.load_criteria()
        etf = [s for s in c["sleeves"] if s["asset_type"] == "ETF"]
        self.assertAlmostEqual(sum(s["weight"] for s in etf), 1.0, places=6)
        self.assertTrue(all(s["seed_tickers"] for s in c["sleeves"]))
        stocks = [s for s in c["sleeves"] if s["asset_type"] == "Stock"]
        self.assertEqual(len(stocks), 1); self.assertEqual(stocks[0]["weight"], 0.0)

    def test_legacy_v1_schema_normalises(self):
        c = es.normalize_criteria({"venue": {"allowed_suffixes": [".SW"]},
            "sleeves": [{"sleeve": "US", "pattern": "s&p", "weight": 60}]})
        s = c["sleeves"][0]
        self.assertEqual(s["name"], "US"); self.assertEqual(s["include_patterns"], ["s&p"])
        self.assertAlmostEqual(s["weight"], 1.0)  # normalised

    def test_eligibility_excludes_leveraged_and_wrong_venue(self):
        c = es.load_criteria()
        ok = {"symbol": "SPXS.SW", "quoteType": "ETF", "exchange": "EBS",
              "longname": "Invesco S&P 500 UCITS ETF"}
        bad = dict(ok, symbol="SPXL.SW", longname="S&P 500 3x Leveraged")
        us = dict(ok, symbol="SPY", exchange="PCX")
        self.assertTrue(es.is_eligible(ok, c, ["s&p 500"]))
        self.assertFalse(es.is_eligible(bad, c, ["s&p 500"]))
        self.assertFalse(es.is_eligible(us, c, ["s&p 500"]))

class MetricTests(unittest.TestCase):
    def test_metrics_and_score(self):
        closes = [100 * (1.001 ** i) for i in range(800)]
        m = es.compute_metrics(closes, [10000] * 800)
        self.assertAlmostEqual(m["return_1y"], 1.001 ** 252 - 1, places=3)
        self.assertGreater(m["return_3y_ann"], 0.2)
        self.assertAlmostEqual(m["max_drawdown_3y"], 0.0, places=6)
        score = es.discovery_score(m, 0.0005, "ETF")
        self.assertTrue(50 < score <= 100)

    def test_missing_data_graceful(self):
        m = es.compute_metrics([], [])
        self.assertIsNone(m["last_close"])
        self.assertIsNone(es.discovery_score(m, None, "ETF"))
        self.assertEqual(es.fmt(None), "")

    def test_score_bounds_and_cost_effect(self):
        m = {"return_1y": 0.1, "return_3y_ann": 0.08, "volatility_1y": 0.15,
             "max_drawdown_3y": -0.2, "avg_volume_3m": 50000}
        cheap = es.discovery_score(m, 0.0005, "ETF")
        pricey = es.discovery_score(m, 0.009, "ETF")
        self.assertGreater(cheap, pricey)
        self.assertTrue(0 <= pricey <= 100)

class CsvTests(unittest.TestCase):
    def test_csv_fields_roundtrip(self):
        row = {f: "" for f in es.CSV_FIELDS}
        row.update({"asset_type": "Stock", "ticker": "NESN", "score": "71.2",
                    "target_weight": "0.0000"})
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=es.CSV_FIELDS); w.writeheader(); w.writerow(row)
        parsed = list(csv.DictReader(io.StringIO(buf.getvalue())))
        self.assertEqual(parsed[0]["asset_type"], "Stock")
        self.assertIn("score", es.CSV_FIELDS); self.assertIn("selected", es.CSV_FIELDS)

if __name__ == "__main__":
    unittest.main()
