"""Yahoo OHLCV and NYSE regular sessions. All intraday timestamps are ET."""
import logging
import time
import pandas as pd
import pandas_market_calendars as calendars
import yfinance as yf

TZ = "America/New_York"
COLS = ["Open","High","Low","Close","Volume"]


def schedule(now=None):
    now = pd.Timestamp.now(tz=TZ) if now is None else pd.Timestamp(now).tz_convert(TZ)
    plan = calendars.get_calendar("NYSE").schedule(
        start_date=now.date()-pd.Timedelta(days=400), end_date=now.date())
    return plan[plan.market_close + pd.Timedelta(minutes=30) <= now]


def clean(data, intraday):
    df = data[COLS].dropna().astype(float)
    if intraday:
        df.index = df.index.tz_convert(TZ)
    else:
        df.index = df.index.tz_localize(None).normalize()
    return df.loc[~df.index.duplicated(keep="last")].sort_index()


def daily_history(name, plan):
    # Keep the metadata from the same Yahoo response, without a second quote request.
    ticker = yf.Ticker(name)
    data = ticker.history(period="1y", interval="1d", auto_adjust=False,
                          actions=False, timeout=15)
    if data.empty:
        return None
    data = data[COLS].copy()
    data.index = data.index.tz_localize(None).normalize()
    data = data.loc[~data.index.duplicated(keep="last")]
    session = plan.index[-1]
    if session in data.index and pd.isna(data.at[session, "Close"]):
        meta = ticker.history_metadata
        stamp = meta.get("regularMarketTime")
        price = meta.get("regularMarketPrice")
        if stamp is not None and price is not None and meta.get("symbol") == name:
            when = (pd.Timestamp(stamp, unit="s", tz="UTC")
                    if isinstance(stamp, (int, float)) else pd.Timestamp(stamp))
            close = plan.market_close.iloc[-1]
            row = data.loc[session]
            if (when.tzinfo is not None and close <= when <= close + pd.Timedelta(minutes=5)
                    and row.Volume > 0 and float(price) > 0
                    and row.Low - 0.0001 <= float(price) <= row.High + 0.0001):
                data.at[session, "Close"] = float(price)
                logging.info("%s %s 종가 복구 regularMarketPrice=%s (%s)",
                             name, session.date(), price, when)
    df = clean(data, False)
    return df.loc[df.index.isin(plan.index)]


def intraday_history(name, plan):
    data = yf.Ticker(name).history(period="1mo", interval="15m", prepost=True,
                                   auto_adjust=False, actions=False, timeout=15)
    if data.empty:
        return None
    df = clean(data, True)
    dates = df.index.tz_localize(None).normalize()
    df = df.loc[dates.isin(plan.index)]
    if expected(plan.iloc[-1]).isin(df.index).all():
        return df
    return None


def download(symbols, intraday, plan):
    output = {}
    calls = 0
    pending = list(dict.fromkeys(symbols))
    fetch = intraday_history if intraday else daily_history
    label = "15분봉" if intraday else "일봉"
    # Limit cooldowns to 15 minutes per timeframe within the Actions timeout.
    cooldowns = 0
    for attempt in range(3):
        if not pending:
            break
        if attempt:
            time.sleep(10*attempt)
        for i, sym in enumerate(pending):
            if i and i % 12 == 0:
                time.sleep(1)
            for _ in range(2):
                calls += 1
                try:
                    df = fetch(sym.replace(".", "-"), plan)
                    if df is not None and (intraday or plan.index[-1] in df.index):
                        output[sym] = df
                except yf.exceptions.YFRateLimitError:
                    if cooldowns >= 30:
                        logging.warning("%s 요청 제한 지속, 수집 중단", label)
                        return output, calls
                    cooldowns += 1
                    logging.warning("%s %s 요청 제한, 30초 대기 (%d/30)", label, sym, cooldowns)
                    time.sleep(30)
                    continue
                except Exception as exc:
                    logging.warning("Yahoo %s failed %s", sym, type(exc).__name__)
                break
        pending = [s for s in pending if s not in output]
        logging.info("%s 시도 %d 미수신 %d건", label, attempt + 1, len(pending))
    return output,calls


def expected(row):
    return pd.date_range(row.market_open, row.market_close,
                         freq="15min", inclusive="left").tz_convert(TZ)


def grid(plan):
    parts = [expected(row) for row in plan.tail(25).itertuples()]
    return parts[0].append(parts[1:])


def regular(raw, slots, plan):
    if raw is None or not expected(plan.iloc[-1]).isin(raw.index).all():
        raise ValueError("정규장 15분봉 누락")
    x = raw.reindex(slots)
    x = x.where(x.Volume.gt(0) & x.Close.gt(0), axis=0)
    a = x.iloc[::2].copy()
    b = x.iloc[1::2].set_axis(a.index)
    a["High"] = a.High.combine(b.High, max)
    a["Low"] = a.Low.combine(b.Low, min)
    a["Close"] = b.Close
    a["Volume"] += b.Volume
    a = a.dropna()
    if not expected(plan.iloc[-1])[::2].isin(a.index).all():
        raise ValueError("정규장 거래량 또는 가격 누락")
    return a
