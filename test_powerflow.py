import os
import json
import smtplib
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
        with tempfile.TemporaryDirectory() as tmp, patch.object(m,"schedule",return_value=self.plan), patch.object(m,"download",side_effect=fetch), patch.object(p.smtplib,"SMTP_SSL") as smtp, patch.dict(os.environ,dict(DRY_RUN="true",FORCE_RUN="true",GMAIL_USER="test@example.org",GMAIL_APP_PASSWORD="test",MAIL_TO="")):
            old=os.getcwd()
            try:
                os.chdir(tmp)
                Path("tickers.txt").write_text("TEST")
                smtp.return_value.sendmail.return_value={}
                p.main()
                self.assertFalse(Path("results").exists())
                self.assertFalse(p.STATE_FILE.exists())
                self.assertTrue(Path("preview/email_preview.html").exists())
                smtp.assert_not_called()
                os.environ.update(DRY_RUN="false",FORCE_RUN="false")
                with patch.dict(os.environ, {"GMAIL_APP_PASSWORD": ""}):
                    p.main()
                status = json.loads(Path("results/mail_status.json").read_text())
                self.assertEqual(status["status"], "missing_configuration")
                self.assertIn("GMAIL_APP_PASSWORD", status["detail"])
                self.assertFalse(p.STATE_FILE.exists())
                self.assertTrue(Path("preview/email_preview.html").exists())
                self.assertEqual(len(p.load_history()),1)
                p.main()
                p.main()
                smtp.assert_called_once()
                self.assertEqual(len(p.load_history()),1)
                self.assertEqual(p.load_state()["last_session_reported"],"2025-11-28")
                self.assertEqual(json.loads(Path("results/mail_status.json").read_text())["status"], "sent")
            finally:
                os.chdir(old)

    def test_mail_auth_failure(self):
        with patch.dict(os.environ, dict(GMAIL_USER="test@example.org", GMAIL_APP_PASSWORD="test", MAIL_TO="")), patch.object(p.smtplib,"SMTP_SSL") as smtp:
            smtp.return_value.login.side_effect = smtplib.SMTPAuthenticationError(535, b"secret error")
            result = p.send_gmail("subject", "<p>body</p>", "body")
            self.assertEqual(result.status, "authentication_failed")
            self.assertNotIn("secret error", result.detail)
            smtp.return_value.sendmail.assert_not_called()

    def test_mail_tls_fallback(self):
        with patch.dict(os.environ, dict(GMAIL_USER="test@example.org", GMAIL_APP_PASSWORD="ab cd", MAIL_TO="")), patch.object(p.smtplib,"SMTP_SSL", side_effect=TimeoutError), patch.object(p.smtplib,"SMTP") as smtp, patch.object(p.time,"sleep"):
            smtp.return_value.sendmail.return_value={}
            smtp.return_value.quit.side_effect=OSError
            result = p.send_gmail("subject", "<p>body</p>", "body")
            self.assertTrue(result.sent)
            self.assertEqual(result.attempts, 2)
            smtp.return_value.starttls.assert_called_once()
            smtp.return_value.login.assert_called_once_with("test@example.org", "abcd")

    def test_mail_ambiguous_not_retried(self):
        with patch.dict(os.environ, dict(GMAIL_USER="test@example.org", GMAIL_APP_PASSWORD="test", MAIL_TO="")), patch.object(p.smtplib,"SMTP_SSL") as smtp, patch.object(p.smtplib,"SMTP") as fallback:
            smtp.return_value.sendmail.side_effect=smtplib.SMTPServerDisconnected("lost")
            self.assertEqual(p.send_gmail("subject", "<p>body</p>", "body").status, "delivery_unknown")
            fallback.assert_not_called()
            smtp.assert_called_once()

    def test_mail_partial_not_retried(self):
        with patch.dict(os.environ, dict(GMAIL_USER="test@example.org", GMAIL_APP_PASSWORD="test", MAIL_TO="a@example.org,b@example.org")), patch.object(p.smtplib,"SMTP_SSL") as smtp:
            smtp.return_value.sendmail.return_value={"b@example.org": (550, b"refused")}
            result = p.send_gmail("subject", "<p>body</p>", "body")
            self.assertEqual(result.status, "partial_delivery")
            self.assertNotIn("b@example.org", result.detail)
            smtp.assert_called_once()

    def test_mail_temporary_failure(self):
        with patch.dict(os.environ, dict(GMAIL_USER="test@example.org", GMAIL_APP_PASSWORD="test", MAIL_TO="")), patch.object(p.smtplib,"SMTP_SSL", side_effect=TimeoutError) as ssl, patch.object(p.smtplib,"SMTP", side_effect=TimeoutError) as tls, patch.object(p.time,"sleep") as sleep:
            result = p.send_gmail("subject", "<p>body</p>", "body")
            self.assertEqual(result.status, "temporary_failure")
            self.assertEqual(result.attempts, 3)
            self.assertEqual(ssl.call_count, 2)
            tls.assert_called_once()
            self.assertEqual(sleep.call_count, 2)

    def test_summary(self):
        hist=pd.DataFrame([dict(session_date="2025-11-18",ticker="T",mode="BOTH",
            held=True,ret_1d_pct=1,ret_5d_pct=-3)])
        summary=p.performance_summary(hist)
        self.assertEqual(summary.loc["전체","5D 승률%"],0)
        self.assertIn("종가유지 · BOTH",p._perf_table(summary))

    def test_insufficient_data(self):
        empty=pd.DataFrame(columns=p.HISTORY_COLS)
        with patch.object(p,"scan",return_value=(empty,{},2,{"T":"missing"})), patch.object(
                p,"load_tickers",return_value=(["T"],{})),patch.object(p,"send_gmail") as send, patch.object(
                p,"save_results") as save, patch.dict(os.environ,dict(FORCE_RUN="true")):
            with self.assertRaisesRegex(RuntimeError,"70%"):
                p.main()
            send.assert_not_called()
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
