import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
import market as m
import powerflow_scanner_v7 as p


class PowerFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = m.schedule("2025-11-28 14:00-05:00")
        cls.grid = m.grid(cls.plan)
        cls.raw = pd.DataFrame(dict(Open=100.,High=101.,Low=99.,Close=101.,Volume=100000.),index=cls.grid)

    def test_early_close_and_missing(self):
        self.assertEqual(len(m.expected(self.plan.iloc[-1])),14)
        self.assertEqual(len(m.expected(self.plan.iloc[-2])),26)
        self.assertEqual(m.regular(self.raw,self.grid,self.plan).index[-1].strftime("%H:%M"),"12:30")
        with self.assertRaises(ValueError):
            m.regular(self.raw.iloc[:-1],self.grid,self.plan)
        self.assertEqual(m.schedule("2025-11-28 13:15-05:00").index[-1],pd.Timestamp("2025-11-26"))

    def test_same_returns(self):
        x=m.regular(self.raw,self.grid,self.plan)
        f=p.add_intraday_features(x,self.raw,x,x,x,p.SignalConfig())
        for col in ["RS_OPEN_QQQ","RS_OPEN_SPY","RS_OPEN_SEC"]:
            self.assertTrue(f[col].eq(0).all())

    def test_exact_dates(self):
        idx=self.plan.index[-51:]
        hist=pd.DataFrame([dict(session_date=str(idx[0].date()),ticker="T",ret_1d_pct=10)]).reindex(columns=p.HISTORY_COLS)
        daily=pd.DataFrame(dict(Close=range(100,151)),index=idx).drop(idx[5])
        out=p.update_history_returns(hist,{"T":daily},self.plan).iloc[0]
        self.assertEqual(out.ret_1d_pct,1)
        self.assertTrue(pd.isna(out.ret_5d_pct))
        self.assertEqual(out.ret_50d_pct,50)

    def test_pipeline(self):
        raw=self.raw.copy()
        raw.iloc[:]=[100.,100.2,99.8,100.,100000.]
        raw.iloc[-12:-10]=[100.,102.,99.9,102.,500000.]
        daily=pd.DataFrame(dict(Close=range(3,103),High=range(4,104)),index=self.plan.index[-100:])
        def fetch(symbols,intra,plan):
            return {s:raw if intra else daily for s in symbols},1
        with tempfile.TemporaryDirectory() as tmp, patch.object(m,"schedule",return_value=self.plan), patch.object(m,"download",side_effect=fetch) as download, patch.dict(os.environ,dict(DRY_RUN="true",FORCE_RUN="false"),clear=True):
            old=os.getcwd()
            try:
                os.chdir(tmp)
                Path("tickers.txt").write_text("TEST")
                p.main()
                self.assertFalse(Path("results").exists())
                self.assertFalse(p.STATE_FILE.exists())
                self.assertTrue(Path("preview/report.html").exists())
                self.assertTrue(Path("preview/report.txt").exists())
                self.assertTrue(Path("preview/signal_history.csv").exists())

                os.environ.update(DRY_RUN="false")
                # The old marker must not prevent the first scan after migration.
                p.STATE_FILE.write_text(json.dumps({"last_session_reported":"2025-11-28","runs":[]}))
                Path("results").mkdir()
                Path("results/mail_status.json").write_text("{}")
                p.main()
                self.assertFalse(Path("results/mail_status.json").exists())
                self.assertEqual(len(p.load_history()),1)
                state=p.load_state()
                self.assertEqual(state["last_session_processed"],"2025-11-28")
                self.assertNotIn("last_session_reported", state)
                self.assertEqual(len(state["runs"]),1)
                for name in ["scan_2025-11-28.csv","excluded.csv","performance_summary.csv","run_meta.json","latest_scan.txt"]:
                    self.assertTrue((Path("results")/name).exists(),name)

                # Duplicate scheduled run must neither fetch nor alter history.
                calls=download.call_count
                original=Path("results/signal_history.csv").read_bytes()
                p.main()
                self.assertEqual(download.call_count,calls)
                self.assertEqual(Path("results/signal_history.csv").read_bytes(),original)

                # Rescan can refresh a completed session without duplicate records.
                os.environ["FORCE_RUN"]="true"
                p.main()
                self.assertGreater(download.call_count,calls)
                self.assertEqual(len(p.load_history()),1)
                self.assertEqual(len(p.load_state()["runs"]),1)

                # Recover an incomplete result if a file was accidentally removed.
                os.environ["FORCE_RUN"]="false"
                Path("results/excluded.csv").unlink()
                p.main()
                self.assertTrue(Path("results/excluded.csv").is_file())
                self.assertEqual(len(p.load_history()),1)
            finally:
                os.chdir(old)

    def test_summary(self):
        hist=pd.DataFrame([dict(session_date="2025-11-18",ticker="T",mode="BOTH",
            held=True,ret_1d_pct=1,ret_5d_pct=-3)])
        summary=p.performance_summary(hist)
        self.assertEqual(summary.loc["전체","5D 승률%"],0)
        self.assertIn("종가유지 · BOTH",p._perf_table(summary))

    def test_insufficient_data(self):
        empty=pd.DataFrame(columns=p.HISTORY_COLS)
        with patch.object(p,"scan",return_value=(empty,{},2,{"T":"missing"})), patch.object(
                p,"load_tickers",return_value=(["T"],{})),patch.object(p,"save_state") as state, patch.object(
                p,"save_results") as save, patch.dict(os.environ,dict(FORCE_RUN="true")):
            with self.assertRaisesRegex(RuntimeError,"70%"):
                p.main()
            state.assert_not_called()
            save.assert_not_called()

    def test_daily_close_metadata(self):
        session = self.plan.index[-1]
        close = self.plan.market_close.iloc[-1]
        data = self.raw.iloc[:2].copy()
        data.index = self.plan.index[-2:].tz_localize(m.TZ)
        data.loc[data.index[-1], "Close"] = float("nan")
        meta = dict(symbol="T", regularMarketPrice=100.5,
                    regularMarketTime=close + pd.Timedelta(seconds=2))
        with patch.object(m.yf, "Ticker") as factory:
            ticker = factory.return_value
            ticker.history.return_value = data
            ticker.history_metadata = meta
            df = m.daily_history("T", self.plan)
            self.assertEqual(df.at[session, "Close"], 100.5)
            self.assertEqual(df.Close.iloc[0], 101.)
            for override in [dict(symbol="X"), dict(regularMarketPrice=110.),
                             dict(regularMarketTime=close - pd.Timedelta(seconds=1)),
                             dict(regularMarketTime=close + pd.Timedelta(hours=1)),
                             dict(regularMarketTime=None), dict(regularMarketPrice=None)]:
                with self.subTest(override=override):
                    ticker.history_metadata = {**meta, **override}
                    self.assertNotIn(session, m.daily_history("T", self.plan).index)
            data.loc[data.index[-1], "Close"] = 100.
            ticker.history_metadata = meta
            self.assertEqual(m.daily_history("T", self.plan).at[session, "Close"], 100.)

    @patch.object(m.time, "sleep")
    @patch.object(m, "daily_history")
    def test_retry_only_missing_daily(self, history, sleep):
        data = pd.DataFrame(dict(Close=[100.]), index=self.plan.index[-1:])
        history.side_effect = [None, data, data]
        out, calls = m.download(["A", "B"], False, self.plan)
        self.assertEqual(set(out), {"A", "B"})
        self.assertEqual(calls, 3)
        self.assertEqual([c.args[0] for c in history.call_args_list], ["A", "B", "A"])

    @patch.object(m.time, "sleep")
    @patch.object(m, "intraday_history")
    def test_cooldown_preserves_successes(self, history, sleep):
        history.side_effect = [self.raw, m.yf.exceptions.YFRateLimitError(), self.raw]
        out, calls = m.download(["A", "B"], True, self.plan)
        self.assertEqual(set(out), {"A", "B"})
        self.assertEqual(calls, 3)
        sleep.assert_called_once_with(30)
        self.assertEqual([c.args[0] for c in history.call_args_list], ["A", "B", "B"])
