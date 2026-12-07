import unittest
from unittest.mock import patch

import pandas as pd

from sellputer import quality


class DownloadClosesTest(unittest.TestCase):
    def test_chunked_download_merges_multi_and_single_ticker_chunks(self):
        idx = pd.date_range("2026-11-01", periods=3, freq="B")
        calls = []

        def fake_download(tickers, **kwargs):
            calls.append(list(tickers))
            if len(tickers) == 1:
                # yfinance returns single-column Close DataFrame or Series for 1 ticker
                df = pd.DataFrame({"Close": [10.0, 11.0, 12.0]}, index=idx)
                return df
            data = {("Close", t): [100.0 + i, 101.0 + i, 102.0 + i] for i, t in enumerate(tickers)}
            return pd.DataFrame(data, index=idx)

        with patch("sellputer.quality.yf.download", side_effect=fake_download), patch("sellputer.quality.time.sleep"):
            out = quality.download_closes(["AAPL", "MSFT", "NVDA"], period="1y", chunk_size=2)

        self.assertEqual(calls, [["AAPL", "MSFT"], ["NVDA"]])
        self.assertEqual(sorted(out.columns.tolist()), ["AAPL", "MSFT", "NVDA"])
        self.assertEqual(float(out["NVDA"].iloc[-1]), 12.0)

    def test_chunked_download_retries_transient_failure(self):
        idx = pd.date_range("2026-11-01", periods=2, freq="B")
        attempts = {"n": 0}

        def fake_download(tickers, **kwargs):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("429 Too Many Requests")
            return pd.DataFrame({"Close": [50.0, 52.0]}, index=idx)

        with patch("sellputer.quality.yf.download", side_effect=fake_download), patch("sellputer.quality.time.sleep"):
            out = quality.download_closes(["TSLA"], period="1y", chunk_size=10)

        self.assertEqual(attempts["n"], 2)
        self.assertIn("TSLA", out.columns)
        self.assertEqual(float(out["TSLA"].iloc[-1]), 52.0)


if __name__ == "__main__":
    unittest.main()
