"""PowerFlow 7.1 daily scanner."""
from __future__ import annotations

import market
import html
import json
import logging
import math
import os
import smtplib
import ssl
import time
from dataclasses import asdict, dataclass, field
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


import numpy as np
import pandas as pd


# ═══════════════════════════════════════════════════════════
#  로거
# ═══════════════════════════════════════════════════════════
LOGGER = logging.getLogger("pf_v71")


def setup_logging(level: int = logging.INFO) -> None:
    if LOGGER.handlers:
        return
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


# ═══════════════════════════════════════════════════════════
#  시그널 모드
# ═══════════════════════════════════════════════════════════
MODE_META: Dict[str, Dict] = {
    "BOTH":         {"icon": "⚡", "desc": "반전+연속 복합", "priority": 1},
    "STRONG_REV":   {"icon": "🔄", "desc": "강한 매수 반전", "priority": 2},
    "STRONG_CONT":  {"icon": "🚀", "desc": "강한 추세 지속", "priority": 3},
    "REVERSAL":     {"icon": "↩️", "desc": "매수세 반전",   "priority": 4},
    "CONTINUATION": {"icon": "📈", "desc": "추세 지속",      "priority": 5},
    "SQUEEZE_POP":  {"icon": "💥", "desc": "압축 해제 폭발", "priority": 6},
}

MODE_SCORE_LABEL = {
    "BOTH":         "★★★",
    "STRONG_REV":   "★★☆",
    "STRONG_CONT":  "★★☆",
    "REVERSAL":     "★☆☆",
    "CONTINUATION": "★☆☆",
    "SQUEEZE_POP":  "◈◈◈",
}


# ═══════════════════════════════════════════════════════════
#  설정 Dataclasses
# ═══════════════════════════════════════════════════════════
@dataclass(frozen=True)
class DataConfig:
    # ── 30분봉 (주 시그널 타임프레임) ──
    intraday_timespan: str = "minute"
    intraday_multiplier: int = 30
    intraday_lookback_days: int = 30

    # ── 일봉 (MTF 트렌드 컨텍스트) ──
    daily_lookback_days: int = 365

    # ── 공통 ──
    adjusted: bool = False
    benchmark_symbol: str = "QQQ"
    market_symbol: str = "SPY"
    min_intraday_bars: int = 110
    min_daily_bars: int = 60




@dataclass(frozen=True)
class SignalConfig:
    # ── CLV ──
    clv_pre_window: int = 3
    clv_post_window: int = 2

    # ── REVERSAL ──
    strong_rev_pre_max: float = -0.20
    strong_rev_post_min: float = 0.38
    rev_pre_max: float = 0.05
    rev_post_min: float = 0.22

    # ── CONTINUATION ──
    cont_post_min: float = 0.30
    cont_clv_min: float = 0.25
    strong_cont_post_min: float = 0.48
    strong_cont_clv_min: float = 0.40

    # ── MF Z-score ──
    mf_window: int = 20
    mf_z_strong: float = 2.2
    mf_z_normal: float = 1.4
    mf_z_soft: float = 0.8

    # ── 절대 거래량 스파이크 ──
    vol_window: int = 20
    vol_strong: float = 2.0
    vol_normal: float = 1.45
    vol_soft: float = 1.10

    # ── 슬롯 RVOL (같은 시간대 단일 봉) ──
    slot_rvol_window: int = 10
    slot_rvol_strong: float = 2.0
    slot_rvol_normal: float = 1.4
    slot_rvol_soft: float = 1.1

    # ── Session RVOL (개장 이후 누적 거래량) ──
    session_rvol_window: int = 12
    session_rvol_strong: float = 2.0
    session_rvol_normal: float = 1.35
    session_rvol_soft: float = 1.10

    # ── 추세 ──
    ema_fast: int = 9
    ema_slow: int = 21
    ema_slope_bars: int = 2

    # ── 변동성 ──
    atr_window: int = 14
    bb_window: int = 20
    bb_std: float = 2.0
    kc_window: int = 20
    kc_atr_mult: float = 1.5
    nr7_window: int = 7
    atr_expand_th: float = 1.15

    # ── 돌파 레벨 (30m) ──
    intraday_hh_window: int = 13
    breakout_buf: float = 0.0
    box_window: int = 20

    # ── ORB / VWAP / Pullback ──
    opening_range_bars: int = 1           # 30m 1봉 = 첫 30분 OR
    vwap_reclaim_tolerance: float = 0.001
    pullback_lookback: int = 3            # 돌파 후 최대 몇 봉 내 첫 눌림 볼지
    pullback_touch_tolerance: float = 0.004
    max_vwap_extension: float = 0.035     # VWAP에서 3.5% 이상 이격 시 과열 판정
    max_breakout_extension: float = 0.04  # 돌파 레벨 위 4% 초과 시 추격 억제

    # ── 상대강도 ──
    rs_short: int = 5
    rs_long: int = 20

    # ── 캔들 품질 ──
    max_wick_ratio: float = 0.45
    min_body_ratio: float = 0.30
    min_close_high: float = 0.50

    # ── 유동성 ──
    dollar_vol_min_m: float = 5.0
    min_price: float = 5.0

    # ── 모드별 PASS_SCORE ──
    score_both: float = 9.0
    score_strong_rev: float = 7.8
    score_strong_cont: float = 7.4
    score_reversal: float = 6.8
    score_continuation: float = 6.4
    score_squeeze_pop: float = 6.0

    # ── 일봉 MTF ──
    daily_ema_fast: int = 20
    daily_ema_slow: int = 50
    require_daily_uptrend: bool = True
    require_structural_trigger: bool = True
    require_above_vwap_for_breakout: bool = True

    # ── v7 추가 ──
    squeeze_require_positive_mf: bool = True   # 압축 해제는 자금 유입일 때만
    hold_tolerance: float = 0.005               # 종가가 시그널 봉 종가 대비 -0.5%까지는 '유지'로 인정


@dataclass(frozen=True)
class ScanConfig:
    top_n: int = 30


@dataclass(frozen=True)
class ScannerConfig:
    data: DataConfig = field(default_factory=DataConfig)
    signal: SignalConfig = field(default_factory=SignalConfig)
    scan: ScanConfig = field(default_factory=ScanConfig)


# ═══════════════════════════════════════════════════════════
#  티커 / 섹터 매핑
# ═══════════════════════════════════════════════════════════
SECTOR_ETF_MAP: Dict[str, str] = {
    "TECH": "XLK", "SEMIS": "SMH", "SOFTWARE": "IGV",
    "COMM": "XLC", "CONSUMER": "XLY", "FINANCIALS": "XLF",
    "INDUSTRIALS": "XLI", "DEFENSE": "ITA",
    "HEALTHCARE": "XLV", "BIOTECH": "XBI", "ENERGY": "XLE",
}

DEFAULT_TICKER_SECTOR: Dict[str, str] = {
    "MSFT": "SOFTWARE", "AAPL": "TECH",   "META": "COMM",
    "AMZN": "CONSUMER", "GOOGL": "COMM",  "NVDA": "SEMIS",
    "AMD":  "SEMIS",    "AVGO": "SEMIS",  "ARM":  "SEMIS",
    "QCOM": "SEMIS",    "MU":   "SEMIS",  "MRVL": "SEMIS",
    "ASML": "SEMIS",    "AMAT": "SEMIS",  "LRCX": "SEMIS",
    "CRWD": "SOFTWARE", "PANW": "SOFTWARE","ZS":  "SOFTWARE",
    "DDOG": "SOFTWARE", "SNOW": "SOFTWARE","ORCL":"SOFTWARE",
    "ADBE": "SOFTWARE", "INTU": "SOFTWARE","NOW": "SOFTWARE",
    "CRM":  "SOFTWARE", "NFLX": "COMM",   "UBER":"TECH",
    "DASH": "TECH",     "ABNB": "TECH",   "SPOT":"COMM",
    "V":    "FINANCIALS","MA":  "FINANCIALS","PYPL":"FINANCIALS",
    "COIN": "FINANCIALS","SQ":  "FINANCIALS",
    "LMT":  "DEFENSE",  "NOC": "DEFENSE", "RTX": "DEFENSE",
    "AXON": "INDUSTRIALS","PLTR":"TECH",
    "ISRG": "HEALTHCARE","DXCM":"HEALTHCARE","TMO":"HEALTHCARE",
    "ILMN": "BIOTECH",  "UNH": "HEALTHCARE",
}

REQUIRED_COLS = ["Open", "High", "Low", "Close", "Volume"]
DEFAULT_TICKERS_FILE = Path("tickers.txt")
DEFAULT_RESULTS_DIR = Path("results")
STATE_FILE = Path("state.json")                       # 마지막으로 메일 보낸 세션 날짜
HISTORY_FILE = DEFAULT_RESULTS_DIR / "signal_history.csv"  # 시그널 성과 추적

SESSION_TZ = "America/New_York"
SESSION_OPEN = (9, 30)
SESSION_CLOSE = (16, 0)
PREMARKET_OPEN = (4, 0)
POSTMARKET_CLOSE = (20, 0)

def _filter_premarket_bars(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty or df.index.tz is None:
        return df
    hr = df.index.hour
    mn = df.index.minute
    mask = (
        ((hr > PREMARKET_OPEN[0]) | ((hr == PREMARKET_OPEN[0]) & (mn >= PREMARKET_OPEN[1]))) &
        ((hr < 9) | ((hr == 9) & (mn < 30)))
    )
    return df.loc[mask]


def _ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False, min_periods=max(2, span // 2)).mean()


def _atr(df: pd.DataFrame, window: int) -> pd.Series:
    pc = df["Close"].shift(1)
    tr = pd.concat([
        (df["High"] - df["Low"]),
        (df["High"] - pc).abs(),
        (df["Low"] - pc).abs(),
    ], axis=1).max(axis=1)
    return tr.rolling(window, min_periods=max(3, window // 2)).mean()


def _zscore(s: pd.Series, window: int) -> pd.Series:
    mn = s.rolling(window, min_periods=max(5, window // 2)).mean().shift(1)
    sd = s.rolling(window, min_periods=max(5, window // 2)).std(ddof=0).shift(1)
    return (s - mn) / sd.replace(0.0, np.nan)


def _clv(df: pd.DataFrame) -> pd.Series:
    rng = (df["High"] - df["Low"]).replace(0, np.nan)
    return (((df["Close"] - df["Low"]) - (df["High"] - df["Close"])) / rng
            ).clip(-1.0, 1.0).fillna(0.0)


def _rs(close: pd.Series, bench: pd.Series, window: int) -> pd.Series:
    return (close / close.shift(window) - 1.0) - (bench / bench.shift(window) - 1.0)


def _session_keys(index: pd.DatetimeIndex) -> pd.Series:
    return pd.Series(index.tz_convert(SESSION_TZ).strftime("%Y-%m-%d"), index=index)


def _slot_rvol(df: pd.DataFrame, window_days: int) -> pd.Series:
    if df.empty or df.index.tz is None:
        return pd.Series(np.nan, index=df.index)
    slot_key = df.index.strftime("%H:%M")
    tmp = df[["Volume"]].copy()
    tmp["SLOT"] = slot_key
    slot_avg = (tmp.groupby("SLOT")["Volume"]
                  .transform(lambda s: s.shift(1).rolling(window_days, min_periods=3).mean()))
    return df["Volume"] / slot_avg.replace(0, np.nan)


def _session_rvol_since_open(df: pd.DataFrame, window_days: int) -> pd.Series:
    if df.empty:
        return pd.Series(np.nan, index=df.index)
    tmp = df[["Volume"]].copy()
    tmp["SESSION_DATE"] = _session_keys(df.index)
    tmp["REG_BAR_IDX"] = tmp.groupby("SESSION_DATE").cumcount() + 1
    tmp["CUM_VOL"] = tmp.groupby("SESSION_DATE")["Volume"].cumsum()
    avg_cum = (tmp.groupby("REG_BAR_IDX")["CUM_VOL"]
                 .transform(lambda s: s.shift(1).rolling(window_days, min_periods=3).mean()))
    return tmp["CUM_VOL"] / avg_cum.replace(0, np.nan)


def _event_cross_above(series: pd.Series, level: pd.Series) -> pd.Series:
    prev_s = series.shift(1)
    prev_l = level.shift(1).fillna(level)
    same_day = _session_keys(series.index).eq(_session_keys(series.index).shift(1))
    return same_day & prev_s.lt(prev_l) & series.ge(level)


def _compute_premarket_stats(raw_df: pd.DataFrame) -> pd.DataFrame:
    pm = _filter_premarket_bars(raw_df)
    if pm.empty:
        return pd.DataFrame(columns=["PM_HIGH", "PM_LOW", "PM_VOL"])
    tmp = pm.copy()
    tmp["SESSION_DATE"] = _session_keys(tmp.index)
    stats = tmp.groupby("SESSION_DATE").agg(
        PM_HIGH=("High", "max"),
        PM_LOW=("Low", "min"),
        PM_VOL=("Volume", "sum"),
    )
    return stats.sort_index()


def _trim_partial_daily(daily_df: pd.DataFrame, cutoff_date: Optional[str] = None) -> pd.DataFrame:
    """cutoff_date(YYYY-MM-DD) 당일 이후 일봉 제거 → 시그널 세션 '이전'까지의 추세만 사용 (lookahead 방지)"""
    if daily_df.empty:
        return daily_df
    cutoff = (pd.Timestamp(cutoff_date).date() if cutoff_date
              else pd.Timestamp.now(tz=SESSION_TZ).date())
    return daily_df.loc[[pd.Timestamp(i).date() < cutoff for i in daily_df.index]]


# ═══════════════════════════════════════════════════════════
#  일봉 MTF 컨텍스트
# ═══════════════════════════════════════════════════════════
def compute_daily_context(daily_df: pd.DataFrame, cfg: SignalConfig,
                          cutoff_date: Optional[str] = None) -> Dict:
    daily = _trim_partial_daily(daily_df, cutoff_date)
    if daily.empty or len(daily) < cfg.daily_ema_slow:
        return {
            "daily_uptrend": False,
            "daily_last_close": np.nan,
            "daily_ema_stack": False,
            "daily_20h_pct": np.nan,
            "daily_ctx_bars": len(daily),
        }

    ema_f = _ema(daily["Close"], cfg.daily_ema_fast)
    ema_s = _ema(daily["Close"], cfg.daily_ema_slow)

    last_c = float(daily["Close"].iloc[-1])
    last_ef = float(ema_f.iloc[-1])
    last_es = float(ema_s.iloc[-1])
    slope_ok = float(ema_f.diff(3).iloc[-1]) > 0 if len(ema_f) > 3 else False
    stack = last_c >= last_ef >= last_es

    high_20 = float(daily["High"].rolling(20, min_periods=10).max().iloc[-1]) \
        if len(daily) >= 20 else np.nan
    pct_from_hh = (last_c / high_20 - 1.0) if pd.notna(high_20) and high_20 > 0 else np.nan

    return {
        "daily_uptrend": bool(stack and slope_ok),
        "daily_last_close": last_c,
        "daily_ema_stack": bool(stack),
        "daily_20h_pct": pct_from_hh,
        "daily_ctx_bars": len(daily),
    }


# ═══════════════════════════════════════════════════════════
#  Intraday 피처 엔지니어링
# ═══════════════════════════════════════════════════════════
def add_intraday_features(
    session_df: pd.DataFrame,
    raw_df: pd.DataFrame,
    bench_close: pd.DataFrame,
    market_close: pd.DataFrame,
    sector_close: Optional[pd.DataFrame],
    cfg: SignalConfig,
) -> pd.DataFrame:
    out = session_df.copy()
    out["SESSION_DATE"] = _session_keys(out.index)
    out["REG_BAR_IDX"] = out.groupby("SESSION_DATE").cumcount() + 1

    # CLV
    out["CLV"] = _clv(out)
    out["PRE_CLV"] = (
        out["CLV"].shift(cfg.clv_post_window)
        .rolling(cfg.clv_pre_window, min_periods=2).mean()
    )
    out["POST_CLV"] = out["CLV"].rolling(cfg.clv_post_window, min_periods=1).mean()

    # EMA / 추세
    out["EMA_FAST"] = _ema(out["Close"], cfg.ema_fast)
    out["EMA_SLOW"] = _ema(out["Close"], cfg.ema_slow)
    out["EMA_SLOPE"] = out["EMA_FAST"].diff(cfg.ema_slope_bars)
    out["INTRA_UPTREND"] = (
        (out["Close"] >= out["EMA_FAST"]) &
        (out["EMA_FAST"] >= out["EMA_SLOW"]) &
        (out["EMA_SLOPE"] > 0)
    )

    # VWAP (세션 누적)
    tp = (out["High"] + out["Low"] + out["Close"]) / 3.0
    tpv = tp * out["Volume"]
    out["VWAP"] = tpv.groupby(out["SESSION_DATE"]).cumsum() / \
        out["Volume"].groupby(out["SESSION_DATE"]).cumsum().replace(0, np.nan)
    out["ABOVE_VWAP"] = out["Close"] >= out["VWAP"]
    out["DIST_VWAP"] = (out["Close"] / out["VWAP"]) - 1.0

    prev_close = out["Close"].shift(1)
    prev_vwap = out["VWAP"].shift(1)
    same_day = out["SESSION_DATE"].eq(out["SESSION_DATE"].shift(1))
    out["VWAP_RECLAIM"] = (
        same_day &
        prev_close.lt(prev_vwap * (1 - cfg.vwap_reclaim_tolerance)) &
        out["Close"].gt(out["VWAP"] * (1 + cfg.vwap_reclaim_tolerance)) &
        out["Low"].le(out["VWAP"] * (1 + cfg.vwap_reclaim_tolerance)) &
        (out["CLV"] >= max(0.0, cfg.cont_clv_min - 0.05))
    )

    # Money Flow / Volume
    out["DOLLAR_VOL"] = out["Close"] * out["Volume"]
    out["SIGNED_FLOW"] = out["CLV"] * out["DOLLAR_VOL"]
    out["MF_Z"] = _zscore(out["SIGNED_FLOW"], cfg.mf_window)

    vol_ma = out["Volume"].rolling(
        cfg.vol_window,
        min_periods=max(5, cfg.vol_window // 2),
    ).mean().shift(1)
    out["VOL_SPIKE"] = out["Volume"] / vol_ma.replace(0, np.nan)
    out["RVOL_SLOT"] = _slot_rvol(out, cfg.slot_rvol_window)
    out["SESSION_RVOL"] = _session_rvol_since_open(out, cfg.session_rvol_window)

    # ATR / Range / Squeeze
    out["ATR"] = _atr(out, cfg.atr_window)
    out["RANGE"] = out["High"] - out["Low"]
    out["ATR_EXPAND"] = out["RANGE"] / out["ATR"].replace(0, np.nan)

    basis = out["Close"].rolling(
        cfg.bb_window, min_periods=max(5, cfg.bb_window // 2)
    ).mean()
    dev = out["Close"].rolling(
        cfg.bb_window, min_periods=max(5, cfg.bb_window // 2)
    ).std(ddof=0)
    out["BB_UP"] = basis + cfg.bb_std * dev
    out["BB_LO"] = basis - cfg.bb_std * dev
    kc_mid = _ema(out["Close"], cfg.kc_window)
    kc_atr = _atr(out, cfg.kc_window)
    out["KC_UP"] = kc_mid + cfg.kc_atr_mult * kc_atr
    out["KC_LO"] = kc_mid - cfg.kc_atr_mult * kc_atr
    out["IN_SQUEEZE"] = (out["BB_UP"] <= out["KC_UP"]) & (out["BB_LO"] >= out["KC_LO"])
    prev_in_sq = out["IN_SQUEEZE"].shift(1).eq(True)
    curr_in_sq = out["IN_SQUEEZE"].eq(True)
    out["SQ_RELEASE"] = prev_in_sq & (~curr_in_sq)

    nr_rank = out["RANGE"].rolling(cfg.nr7_window, min_periods=cfg.nr7_window).apply(
        lambda x: 1.0 if x.iloc[-1] == x.min() else 0.0, raw=False
    )
    out["NR7"] = nr_rank.fillna(0.0).astype(bool)
    out["INSIDE_BAR"] = (
        (out["High"] <= out["High"].shift(1)) &
        (out["Low"] >= out["Low"].shift(1))
    )
    prev_nr7 = out["NR7"].shift(1).eq(True)
    prev_inside = out["INSIDE_BAR"].shift(1).eq(True)
    out["NR7_EXPAND"] = (
        (prev_nr7 | prev_inside) &
        (out["ATR_EXPAND"] >= cfg.atr_expand_th)
    )

    # 최근 고가 / 박스 상단
    out["HIGH_N"] = out["High"].shift(1).rolling(
        cfg.intraday_hh_window,
        min_periods=max(3, cfg.intraday_hh_window // 2),
    ).max()
    out["BOX_TOP"] = out["Close"].shift(1).rolling(
        cfg.box_window,
        min_periods=max(5, cfg.box_window // 2),
    ).max()

    out["BREAKOUT_N"] = _event_cross_above(
        out["Close"], out["HIGH_N"] * (1 + cfg.breakout_buf)
    )
    out["BOX_BREAK"] = _event_cross_above(out["Close"], out["BOX_TOP"])

    # Opening Range (첫 30분)
    or_stats = out.groupby("SESSION_DATE").agg(
        OR_HIGH=("High", lambda s: s.iloc[:cfg.opening_range_bars].max()),
        OR_LOW=("Low", lambda s: s.iloc[:cfg.opening_range_bars].min()),
        OR_CLOSE=("Close", lambda s: s.iloc[cfg.opening_range_bars - 1]
                  if len(s) >= cfg.opening_range_bars else s.iloc[-1]),
    )
    out["OR_HIGH"] = out["SESSION_DATE"].map(or_stats["OR_HIGH"].to_dict())
    out["OR_LOW"] = out["SESSION_DATE"].map(or_stats["OR_LOW"].to_dict())
    out["ABOVE_OR"] = out["Close"] >= out["OR_HIGH"] * (1 + cfg.breakout_buf)
    out["ORB_BREAK"] = (
        (out["REG_BAR_IDX"] > cfg.opening_range_bars) &
        _event_cross_above(out["Close"], out["OR_HIGH"] * (1 + cfg.breakout_buf))
    )

    # Premarket high / low
    pm_stats = _compute_premarket_stats(raw_df)
    if not pm_stats.empty:
        out["PM_HIGH"] = out["SESSION_DATE"].map(pm_stats["PM_HIGH"].to_dict())
        out["PM_LOW"] = out["SESSION_DATE"].map(pm_stats["PM_LOW"].to_dict())
        out["PM_VOL"] = out["SESSION_DATE"].map(pm_stats["PM_VOL"].to_dict())
        out["HAS_PM"] = out["PM_HIGH"].notna()
        out["ABOVE_PMH"] = out["Close"] >= out["PM_HIGH"] * (1 + cfg.breakout_buf)
        out["PMH_BREAK"] = (
            out["HAS_PM"] &
            _event_cross_above(out["Close"], out["PM_HIGH"] * (1 + cfg.breakout_buf))
        )
    else:
        out["PM_HIGH"] = np.nan
        out["PM_LOW"] = np.nan
        out["PM_VOL"] = np.nan
        out["HAS_PM"] = False
        out["ABOVE_PMH"] = False
        out["PMH_BREAK"] = False

    # 캔들 품질
    rng_safe = out["RANGE"].replace(0, np.nan)
    out["REAL_BODY"] = (out["Close"] - out["Open"]).abs()
    out["UPPER_WICK"] = out["High"] - out[["Open", "Close"]].max(axis=1)
    out["WICK_RATIO"] = out["UPPER_WICK"] / rng_safe
    out["BODY_RATIO"] = out["REAL_BODY"] / rng_safe
    out["CLOSE_HIGH"] = (out["Close"] - out["Low"]) / rng_safe

    # 유동성
    out["LIQ_OK"] = (
        (out["DOLLAR_VOL"] >= cfg.dollar_vol_min_m * 1_000_000) &
        (out["Close"] >= cfg.min_price)
    )

    # RS (멀티 기준)
    bench = bench_close["Close"].reindex(out.index).ffill()
    mkt = market_close["Close"].reindex(out.index).ffill()
    out["RS_QQQ_5"] = _rs(out["Close"], bench, cfg.rs_short)
    out["RS_QQQ_20"] = _rs(out["Close"], bench, cfg.rs_long)
    out["RS_SPY_20"] = _rs(out["Close"], mkt, cfg.rs_long)

    sess_open = out.groupby("SESSION_DATE")["Open"].transform("first")
    bench_open = bench_close["Open"].groupby(_session_keys(bench_close.index)).transform("first").reindex(out.index)
    mkt_open = market_close["Open"].groupby(_session_keys(market_close.index)).transform("first").reindex(out.index)
    out["RS_OPEN_QQQ"] = (out["Close"] / sess_open - 1.0) - (bench / bench_open - 1.0)
    out["RS_OPEN_SPY"] = (out["Close"] / sess_open - 1.0) - (mkt / mkt_open - 1.0)

    if sector_close is not None and not sector_close.empty:
        sec = sector_close["Close"].reindex(out.index).ffill()
        sec_open = sector_close["Open"].groupby(_session_keys(sector_close.index)).transform("first").reindex(out.index)
        out["RS_SEC_5"] = _rs(out["Close"], sec, cfg.rs_short)
        out["RS_SEC_20"] = _rs(out["Close"], sec, cfg.rs_long)
        out["RS_OPEN_SEC"] = (out["Close"] / sess_open - 1.0) - (sec / sec_open - 1.0)
    else:
        out["RS_SEC_5"] = np.nan
        out["RS_SEC_20"] = np.nan
        out["RS_OPEN_SEC"] = np.nan

    # Breakout 이후 첫 눌림
    out["BREAKOUT_EVENT"] = out[["BREAKOUT_N", "BOX_BREAK", "ORB_BREAK", "PMH_BREAK"]].any(axis=1)
    recent_break = (
        out.groupby("SESSION_DATE")["BREAKOUT_EVENT"]
           .transform(lambda s: s.shift(1).rolling(cfg.pullback_lookback, min_periods=1).max())
           .fillna(0.0).astype(bool)
    )

    tol = cfg.pullback_touch_tolerance
    touch_vwap = out["Low"].le(out["VWAP"] * (1 + tol)) & out["Close"].ge(out["VWAP"])
    touch_ema = out["Low"].le(out["EMA_FAST"] * (1 + tol)) & out["Close"].ge(out["EMA_FAST"])
    touch_or = out["OR_HIGH"].notna() & out["Low"].le(out["OR_HIGH"] * (1 + tol)) & \
        out["Close"].ge(out["OR_HIGH"] * (1 - tol))
    touch_pmh = out["PM_HIGH"].notna() & out["Low"].le(out["PM_HIGH"] * (1 + tol)) & \
        out["Close"].ge(out["PM_HIGH"] * (1 - tol))

    pullback_candidate = (
        recent_break &
        (~out["BREAKOUT_EVENT"]) &
        (touch_vwap | touch_ema | touch_or | touch_pmh) &
        (out["CLOSE_HIGH"] >= max(0.45, cfg.min_close_high - 0.05)) &
        (out["CLV"] >= 0) &
        out["DIST_VWAP"].le(cfg.max_vwap_extension)
    )
    # 같은 돌파 이후 '처음' 나온 눌림만 인정 (v6: 직전 봉만 확인 → 두 번째 눌림도 통과하던 버그)
    break_id = out.groupby("SESSION_DATE")["BREAKOUT_EVENT"].cumsum()
    cand_cum = pullback_candidate.astype(int).groupby(
        [out["SESSION_DATE"], break_id]).cumsum()
    out["FIRST_PULLBACK"] = pullback_candidate & cand_cum.eq(1)

    # 확장/과열 필터용 레벨
    breakout_ref = pd.concat([
        out["HIGH_N"],
        out["BOX_TOP"],
        out["OR_HIGH"],
        out["PM_HIGH"],
    ], axis=1).max(axis=1, skipna=True)
    out["BREAKOUT_REF"] = breakout_ref
    out["DIST_BREAKOUT"] = np.where(
        breakout_ref.gt(0),
        (out["Close"] / breakout_ref) - 1.0,
        np.nan,
    )

    # 구조적 트리거 종합
    out["ACTIONABLE_TRIGGER"] = out[[
        "ORB_BREAK", "PMH_BREAK", "VWAP_RECLAIM",
        "FIRST_PULLBACK", "BREAKOUT_N", "BOX_BREAK",
        "SQ_RELEASE", "NR7_EXPAND"
    ]].any(axis=1)

    return out


# ═══════════════════════════════════════════════════════════
#  모드 분류
# ═══════════════════════════════════════════════════════════
def _classify_mode(row: pd.Series, cfg: SignalConfig) -> Tuple[str, float]:
    pre = float(row.get("PRE_CLV", 0) or 0)
    post = float(row.get("POST_CLV", 0) or 0)
    clv = float(row.get("CLV", 0) or 0)
    sq_rel = bool(row.get("SQ_RELEASE", False))
    nr7_exp = bool(row.get("NR7_EXPAND", False))
    in_uptrend = bool(row.get("INTRA_UPTREND", False))
    vwap_reclaim = bool(row.get("VWAP_RECLAIM", False))
    first_pullback = bool(row.get("FIRST_PULLBACK", False))
    orb_break = bool(row.get("ORB_BREAK", False))
    pmh_break = bool(row.get("PMH_BREAK", False))
    above_vwap = bool(row.get("ABOVE_VWAP", False))

    is_strong_rev = (pre <= cfg.strong_rev_pre_max) and (post >= cfg.strong_rev_post_min)
    is_rev = (pre <= cfg.rev_pre_max) and (post >= cfg.rev_post_min)
    is_strong_cont = (post >= cfg.strong_cont_post_min) and (clv >= cfg.strong_cont_clv_min)
    is_cont = (post >= cfg.cont_post_min) and (clv >= cfg.cont_clv_min) and in_uptrend
    is_squeeze_pop = (sq_rel or nr7_exp)

    if (is_strong_rev or is_rev) and (is_strong_cont or is_cont):
        return "BOTH", cfg.score_both
    if is_strong_rev:
        return "STRONG_REV", cfg.score_strong_rev
    if is_strong_cont:
        return "STRONG_CONT", cfg.score_strong_cont
    if is_rev:
        return "REVERSAL", cfg.score_reversal
    if is_cont:
        return "CONTINUATION", cfg.score_continuation

    # v6 추가: 구조적 트리거가 있으면 모드 기준을 약간 완화
    if vwap_reclaim and (post >= max(0.12, cfg.rev_post_min - 0.10)):
        return "REVERSAL", cfg.score_reversal
    if first_pullback and in_uptrend and above_vwap and (clv >= 0.0):
        return "CONTINUATION", cfg.score_continuation
    if (orb_break or pmh_break) and in_uptrend and above_vwap and (clv >= max(0.15, cfg.cont_clv_min - 0.10)):
        return "CONTINUATION", cfg.score_continuation

    if is_squeeze_pop:
        return "SQUEEZE_POP", cfg.score_squeeze_pop
    return "NONE", 9999.0


# ═══════════════════════════════════════════════════════════
#  점수 산출
# ═══════════════════════════════════════════════════════════
def _compute_score(row: pd.Series, daily_ctx: Dict, cfg: SignalConfig) -> float:
    def f(k: str, default=0.0):
        v = row.get(k, default)
        return float(v) if pd.notna(v) else default

    score = 0.0
    mf_z = f("MF_Z")
    vol_sp = f("VOL_SPIKE")
    rvol_slot = f("RVOL_SLOT")
    rvol_session = f("SESSION_RVOL")
    post_clv = f("POST_CLV")
    rs_q20 = f("RS_QQQ_20")
    rs_s20 = f("RS_SEC_20")
    rs_open_q = f("RS_OPEN_QQQ")
    rs_open_s = f("RS_OPEN_SEC")
    dist_vwap = f("DIST_VWAP")
    dist_break = f("DIST_BREAKOUT")

    # 활동성
    if mf_z >= cfg.mf_z_strong:    score += 2.2
    elif mf_z >= cfg.mf_z_normal:  score += 1.2
    elif mf_z >= cfg.mf_z_soft:    score += 0.5

    if vol_sp >= cfg.vol_strong:   score += 1.5
    elif vol_sp >= cfg.vol_normal: score += 0.9
    elif vol_sp >= cfg.vol_soft:   score += 0.3

    if rvol_slot >= cfg.slot_rvol_strong:   score += 1.7
    elif rvol_slot >= cfg.slot_rvol_normal: score += 0.9
    elif rvol_slot >= cfg.slot_rvol_soft:   score += 0.3

    if rvol_session >= cfg.session_rvol_strong:   score += 1.8
    elif rvol_session >= cfg.session_rvol_normal: score += 1.0
    elif rvol_session >= cfg.session_rvol_soft:   score += 0.3

    # 추세 / 컨텍스트
    if bool(row.get("INTRA_UPTREND", False)):   score += 0.9
    if bool(row.get("ABOVE_VWAP", False)):      score += 0.6
    if daily_ctx.get("daily_uptrend", False):   score += 1.2
    if daily_ctx.get("daily_ema_stack", False): score += 0.4

    # 상대강도
    if rs_q20 > 0:     score += 0.7
    if rs_s20 > 0:     score += 0.5
    if f("RS_QQQ_5") > 0: score += 0.3
    if rs_open_q > 0:  score += 0.5
    if rs_open_s > 0:  score += 0.3

    # 구조적 트리거
    if bool(row.get("VWAP_RECLAIM", False)): score += 1.2
    if bool(row.get("ORB_BREAK", False)):    score += 1.3
    if bool(row.get("PMH_BREAK", False)):    score += 1.1
    if bool(row.get("FIRST_PULLBACK", False)): score += 1.4
    if bool(row.get("BREAKOUT_N", False)):   score += 0.5
    if bool(row.get("BOX_BREAK", False)):    score += 0.5

    # 변동성 이벤트
    if bool(row.get("SQ_RELEASE", False)):   score += 1.3
    if bool(row.get("NR7_EXPAND", False)):   score += 0.8
    if bool(row.get("IN_SQUEEZE", False)):   score += 0.2

    # 캔들 품질
    wick_ok = f("WICK_RATIO", 1.0) <= cfg.max_wick_ratio
    body_ok = f("BODY_RATIO") >= cfg.min_body_ratio
    close_ok = f("CLOSE_HIGH") >= cfg.min_close_high
    if wick_ok and body_ok and close_ok:
        score += 1.0
    elif wick_ok and body_ok:
        score += 0.4

    # 유동성
    if bool(row.get("LIQ_OK", False)):
        score += 0.4

    # 연속 부스터
    score += max(0.0, post_clv) * 1.8
    score += min(max(0.0, mf_z), 5.0) * 0.4
    score += math.log1p(max(0.0, vol_sp)) * 0.8
    score += math.log1p(max(0.0, rvol_slot)) * 0.6
    score += math.log1p(max(0.0, rvol_session)) * 0.7
    score += min(max(0.0, rs_q20), 0.05) * 30.0
    score += min(max(0.0, rs_open_q), 0.05) * 18.0

    # 과열/추격 페널티
    if dist_vwap > cfg.max_vwap_extension:
        score -= 1.6
    elif dist_vwap > cfg.max_vwap_extension * 0.8:
        score -= 0.6

    if pd.notna(dist_break):
        if dist_break > cfg.max_breakout_extension:
            score -= 1.2
        elif dist_break > cfg.max_breakout_extension * 0.75:
            score -= 0.4

    return round(score, 4)


def _passes_hard_gate(row: pd.Series, mode: str, daily_ctx: Dict, cfg: SignalConfig) -> bool:
    mf_z = float(row.get("MF_Z", 0) or 0)
    vol_sp = float(row.get("VOL_SPIKE", 0) or 0)
    rvol_slot = float(row.get("RVOL_SLOT", 0) or 0)
    rvol_session = float(row.get("SESSION_RVOL", 0) or 0)
    liq = bool(row.get("LIQ_OK", False))
    above_vwap = bool(row.get("ABOVE_VWAP", False))
    structural = bool(row.get("ACTIONABLE_TRIGGER", False))
    is_pullback = bool(row.get("FIRST_PULLBACK", False))
    is_breakoutish = any(bool(row.get(k, False)) for k in [
        "BREAKOUT_N", "BOX_BREAK", "ORB_BREAK", "PMH_BREAK"
    ])

    if not liq:
        return False

    # v6 버그 수정: 정배열 + EMA20 상승 기울기까지 확인
    if cfg.require_daily_uptrend and not daily_ctx.get("daily_uptrend", False):
        return False

    if cfg.require_structural_trigger and not structural:
        return False

    if cfg.require_above_vwap_for_breakout and is_breakoutish and not above_vwap:
        return False

    dist_vwap = row.get("DIST_VWAP", np.nan)
    if pd.notna(dist_vwap) and dist_vwap > cfg.max_vwap_extension and not is_pullback:
        return False

    dist_break = row.get("DIST_BREAKOUT", np.nan)
    if pd.notna(dist_break) and dist_break > cfg.max_breakout_extension and not is_pullback:
        return False

    if mode == "SQUEEZE_POP":
        if cfg.squeeze_require_positive_mf and not (mf_z > 0):
            return False
        hits = sum([
            mf_z >= cfg.mf_z_soft,
            rvol_slot >= cfg.slot_rvol_soft,
            rvol_session >= cfg.session_rvol_soft,
        ])
        return hits >= 1

    if is_pullback:
        hits = sum([
            above_vwap,
            mf_z >= cfg.mf_z_soft,
            rvol_slot >= cfg.slot_rvol_soft,
            rvol_session >= cfg.session_rvol_soft,
        ])
        return hits >= 2

    hits = sum([
        mf_z >= cfg.mf_z_normal,
        vol_sp >= cfg.vol_normal,
        rvol_slot >= cfg.slot_rvol_normal,
        rvol_session >= cfg.session_rvol_normal,
    ])
    return hits >= 2


def _setup_tags(row: pd.Series) -> List[str]:
    tags = []
    if bool(row.get("ORB_BREAK", False)):      tags.append("ORB")
    if bool(row.get("VWAP_RECLAIM", False)):   tags.append("VWAP")
    if bool(row.get("PMH_BREAK", False)):      tags.append("PMH")
    if bool(row.get("FIRST_PULLBACK", False)): tags.append("1stPB")
    if bool(row.get("BREAKOUT_N", False)):     tags.append("HH")
    if bool(row.get("BOX_BREAK", False)):      tags.append("BOX")
    if bool(row.get("SQ_RELEASE", False)):     tags.append("SQ")
    if bool(row.get("NR7_EXPAND", False)):     tags.append("NR7")
    return tags



# ═══════════════════════════════════════════════════════════
#  단일 티커 스캔 (장 마감 후: 해당 세션 전체 봉 검사)
# ═══════════════════════════════════════════════════════════
def scan_one_ticker(
    ticker: str,
    raw_df: pd.DataFrame,
    session_df: pd.DataFrame,
    daily_df: pd.DataFrame,
    bench_close: pd.DataFrame,
    market_close: pd.DataFrame,
    sector_close: Optional[pd.DataFrame],
    cfg_s: SignalConfig,
    cfg_d: DataConfig,
    session_date: str,
) -> Optional[Dict]:
    if session_df.empty or len(session_df) < cfg_d.min_intraday_bars:
        return None

    daily_ctx = compute_daily_context(daily_df, cfg_s, cutoff_date=session_date)
    feat = add_intraday_features(session_df, raw_df, bench_close, market_close, sector_close, cfg_s)

    day = feat.loc[feat["SESSION_DATE"] == session_date]
    if day.empty:
        return None

    # 그날 13개 봉 전부 평가 → 통과한 봉 목록
    passed = []
    for ts, row in day.iterrows():
        mode, min_score = _classify_mode(row, cfg_s)
        if mode == "NONE":
            continue
        if not _passes_hard_gate(row, mode, daily_ctx, cfg_s):
            continue
        score = _compute_score(row, daily_ctx, cfg_s)
        if score < min_score:
            continue
        passed.append({"ts": ts, "row": row, "mode": mode, "pass_score": score})

    if not passed:
        return None

    best = max(passed, key=lambda d: d["pass_score"])
    first = passed[0]
    row = best["row"]

    def _f(k, d=np.nan):
        v = row.get(k, d)
        return float(v) if pd.notna(v) else d

    # ── 종가 기준 정보 ──
    last = day.iloc[-1]
    day_close = float(daily_df.at[pd.Timestamp(session_date), "Close"])
    day_high = float(day["High"].max())
    day_low = float(day["Low"].min())
    day_open = float(day["Open"].iloc[0])
    close_vwap = float(last["VWAP"]) if pd.notna(last["VWAP"]) else np.nan
    rng = day_high - day_low
    day_clv = ((day_close - day_low) - (day_high - day_close)) / rng if rng > 0 else 0.0

    prev_daily = _trim_partial_daily(daily_df, session_date)
    prev_close = float(prev_daily["Close"].iloc[-1]) if not prev_daily.empty else np.nan
    day_chg = (day_close / prev_close - 1.0) if pd.notna(prev_close) and prev_close > 0 else np.nan

    sig_close = _f("Close")
    held = bool(
        pd.notna(close_vwap)
        and day_close >= close_vwap
        and day_close >= sig_close * (1 - cfg_s.hold_tolerance)
    )

    tags = _setup_tags(row)
    return {
        "session_date": session_date,
        "ticker": ticker,
        "held": held,
        "mode": best["mode"],
        "setup_tags": ", ".join(tags) if tags else "—",
        "pass_score": round(best["pass_score"], 3),
        "best_bar": pd.Timestamp(best["ts"]).strftime("%H:%M"),
        "first_bar": pd.Timestamp(first["ts"]).strftime("%H:%M"),
        "n_signal_bars": len(passed),
        "sig_close": round(sig_close, 4),
        "day_close": round(day_close, 4),
        "day_open": round(day_open, 4),
        "day_chg_pct": round(day_chg * 100, 2) if pd.notna(day_chg) else np.nan,
        "close_vs_sig_pct": round((day_close / sig_close - 1) * 100, 2) if sig_close else np.nan,
        "close_vwap": round(close_vwap, 4) if pd.notna(close_vwap) else np.nan,
        "close_vs_vwap_pct": round((day_close / close_vwap - 1) * 100, 2) if pd.notna(close_vwap) and close_vwap else np.nan,
        "day_clv": round(day_clv, 3),
        "mf_z": round(_f("MF_Z", 0), 3),
        "vol_spike": round(_f("VOL_SPIKE", 0), 3),
        "rvol_slot": round(_f("RVOL_SLOT", 0), 3),
        "session_rvol_close": round(float(last["SESSION_RVOL"]) if pd.notna(last["SESSION_RVOL"]) else 0.0, 3),
        "rs_open_qqq_close": round(float(last["RS_OPEN_QQQ"]) if pd.notna(last["RS_OPEN_QQQ"]) else 0.0, 4),
        "rs_qqq_20": round(_f("RS_QQQ_20", 0), 4),
        "daily_uptrend": bool(daily_ctx.get("daily_uptrend", False)),
        "daily_20h_pct": round(daily_ctx.get("daily_20h_pct", np.nan) * 100, 2)
            if pd.notna(daily_ctx.get("daily_20h_pct", np.nan)) else np.nan,
    }

def load_state(path: Path = STATE_FILE) -> Dict:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"last_session_reported": None, "runs": []}


def save_state(state: Dict, session_date: str, n_signals: int, api_calls: int,
               path: Path = STATE_FILE) -> None:
    state["last_session_reported"] = session_date
    runs = state.setdefault("runs", [])
    runs.append({
        "session_date": session_date,
        "run_time_et": pd.Timestamp.now(tz=SESSION_TZ).strftime("%Y-%m-%d %H:%M"),
        "signals": n_signals,
        "api_calls": api_calls,
    })
    state["runs"] = runs[-60:]
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


# ═══════════════════════════════════════════════════════════
#  성과 추적 (다음날 1D / 5D 수익률)
# ═══════════════════════════════════════════════════════════
HISTORY_COLS = [
    "session_date", "ticker", "held", "mode", "setup_tags", "pass_score",
    "day_close", "ret_1d_pct", "ret_5d_pct",
]


def load_history(path: Path = HISTORY_FILE) -> pd.DataFrame:
    if path.exists():
        try:
            df = pd.read_csv(path, encoding="utf-8-sig", dtype={"session_date": str})
            for c in HISTORY_COLS:
                if c not in df.columns:
                    df[c] = np.nan
            return df[HISTORY_COLS]
        except Exception as exc:
            raise RuntimeError("history 로드 실패") from exc
    return pd.DataFrame(columns=HISTORY_COLS)


def performance_summary(hist: pd.DataFrame, lookback_sessions: int = 40) -> pd.DataFrame:
    """최근 N세션 시그널의 그룹별 성과 (1D 수익률이 채워진 것만)"""
    h = hist.dropna(subset=["ret_1d_pct"]).copy()
    if h.empty:
        return pd.DataFrame()
    sessions = sorted(h["session_date"].astype(str).unique())[-lookback_sessions:]
    h = h[h["session_date"].astype(str).isin(sessions)]
    h["held"] = h["held"].astype(str).str.lower().isin(["true", "1"])
    h["group"] = h["held"].map({True:"종가유지", False:"장중이탈"}) + " · " + h["mode"].astype(str)

    def _agg(g: pd.DataFrame) -> pd.Series:
        r5 = g["ret_5d_pct"].dropna()
        return pd.Series({
            "건수": len(g),
            "1D 승률%": round((g["ret_1d_pct"] > 0).mean() * 100, 1),
            "1D 평균%": round(g["ret_1d_pct"].mean(), 2),
            "5D 건수": len(r5),
            "5D 승률%": round((r5 > 0).mean()*100,1) if len(r5) else np.nan,
            "5D 평균%": round(r5.mean(), 2) if len(r5) else np.nan,
        })

    rows = [_agg(g).rename(k) for k, g in h.groupby("group")]
    rows.append(_agg(h).rename("전체"))
    return pd.DataFrame(rows)


# ═══════════════════════════════════════════════════════════
#  Gmail 메일
# ═══════════════════════════════════════════════════════════
def _mode_display(mode: str) -> str:
    meta = MODE_META.get(mode, {})
    return f"{meta.get('icon', '')} {meta.get('desc', mode)}"


def _fmt(v, spec: str = "{:.2f}", na: str = "—") -> str:
    try:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            return na
        return spec.format(v)
    except Exception:
        return na


_TD = 'style="padding:6px 8px;border-bottom:1px solid #e5e7eb;white-space:nowrap"'
_TH = 'style="padding:6px 8px;background:#f3f4f6;text-align:left;font-weight:600;white-space:nowrap"'


def _signal_table(df: pd.DataFrame) -> str:
    if df.empty:
        return '<p style="color:#6b7280">해당 없음</p>'
    heads = ["#", "티커", "모드", "트리거", "점수", "시그널봉", "종가", "일변동",
             "종가/시그널", "종가/VWAP", "MF_Z", "RVOL(종가)", "RS시가(QQQ)", "섹터"]
    out = ['<table style="border-collapse:collapse;font-size:13px">',
           "<tr>" + "".join(f"<th {_TH}>{h}</th>" for h in heads) + "</tr>"]
    for i, (_, r) in enumerate(df.iterrows(), start=1):
        chg = r.get("day_chg_pct", np.nan)
        color = "#059669" if pd.notna(chg) and chg >= 0 else "#dc2626"
        cells = [
            str(i),
            f"<b>{html.escape(str(r['ticker']))}</b>",
            html.escape(_mode_display(r["mode"])),
            html.escape(str(r["setup_tags"])),
            _fmt(r["pass_score"], "{:.1f}"),
            f"{r['best_bar']} (첫 {r['first_bar']}, {int(r['n_signal_bars'])}회)",
            "$" + _fmt(r["day_close"]),
            f'<span style="color:{color}">{_fmt(chg, "{:+.2f}%")}</span>',
            _fmt(r["close_vs_sig_pct"], "{:+.2f}%"),
            _fmt(r["close_vs_vwap_pct"], "{:+.2f}%"),
            _fmt(r["mf_z"]),
            _fmt(r["session_rvol_close"], "{:.2f}×"),
            _fmt(r["rs_open_qqq_close"] * 100 if pd.notna(r["rs_open_qqq_close"]) else np.nan, "{:+.2f}%p"),
            html.escape(str(r.get("sector", ""))),
        ]
        out.append("<tr>" + "".join(f"<td {_TD}>{c}</td>" for c in cells) + "</tr>")
    out.append("</table>")
    return "\n".join(out)


def _perf_table(perf: pd.DataFrame) -> str:
    if perf.empty:
        return '<p style="color:#6b7280">아직 수익률이 확정된 과거 시그널이 없습니다 (다음 거래일부터 누적).</p>'
    out = ['<table style="border-collapse:collapse;font-size:13px">',
           f"<tr><th {_TH}>그룹</th>" + "".join(f"<th {_TH}>{c}</th>" for c in perf.columns) + "</tr>"]
    for name, r in perf.iterrows():
        cells = [html.escape(str(name))] + [
            _fmt(v, "{:.0f}") if c in ("건수", "5D 건수") else _fmt(v, "{:.2f}")
            for c, v in r.items()
        ]
        out.append("<tr>" + "".join(f"<td {_TD}>{c}</td>" for c in cells) + "</tr>")
    out.append("</table>")
    return "\n".join(out)


def build_email(df: pd.DataFrame, session_date: str, api_calls: int,
                perf: pd.DataFrame) -> Tuple[str, str, str]:
    n = len(df)
    held = df[df["held"]] if n else df
    faded = df[~df["held"]] if n else df
    subject = f"[PowerFlow] {session_date} 종가 기준 시그널 {n}건 (종가유지 {len(held)}건)"

    mode_counts = df["mode"].value_counts().to_dict() if n else {}
    mode_str = " · ".join(f"{MODE_META.get(m, {}).get('icon', '')} {m} {c}" for m, c in mode_counts.items()) or "—"

    body_html = f"""<html><body style="font-family:-apple-system,Segoe UI,Malgun Gothic,sans-serif;color:#111827">
<h2 style="margin:0 0 4px">PowerFlow v7 · {html.escape(session_date)} 미국장 마감 리포트</h2>
<p style="margin:0 0 12px;color:#6b7280">시그널 {n}건 · 종가유지 {len(held)}건 · 장중이탈 {len(faded)}건 · 조회 요청 {api_calls}회<br>{html.escape(mode_str)}</p>

<h3 style="margin:18px 0 6px">✅ 종가까지 유지된 시그널</h3>
<p style="margin:0 0 6px;color:#6b7280;font-size:12px">종가 ≥ 마감 VWAP 이고, 종가가 시그널 봉 종가 대비 -0.5% 이내</p>
{_signal_table(held)}

<h3 style="margin:18px 0 6px">⚠️ 장중 발생 후 이탈</h3>
{_signal_table(faded)}

<h3 style="margin:18px 0 6px">📊 과거 시그널 성과 (최근 신호일 40일, 종가 기준)</h3>
{_perf_table(perf)}

<p style="margin-top:18px;color:#9ca3af;font-size:11px">30분봉(정규장 조기 폐장 반영) 기준 · 데이터 Yahoo Finance · 투자 판단의 참고용이며 매매 권유가 아닙니다.</p>
</body></html>"""

    lines = [subject, ""]
    for label, part in (("[종가유지]", held), ("[장중이탈]", faded)):
        lines.append(label)
        if part.empty:
            lines.append("  해당 없음")
        for _, r in part.iterrows():
            lines.append(
                f"  {r['ticker']:<6} {r['mode']:<12} {r['setup_tags']:<14} "
                f"점수 {r['pass_score']:.1f}  종가 ${r['day_close']:.2f}  "
                f"일변동 {_fmt(r['day_chg_pct'], '{:+.2f}%')}"
            )
        lines.append("")
    return subject, body_html, "\n".join(lines)


@dataclass(frozen=True)
class MailResult:
    status: str
    detail: str = ""
    attempts: int = 0

    @property
    def sent(self) -> bool:
        return self.status == "sent"


def send_gmail(subject: str, body_html: str, body_text: str) -> MailResult:
    user = os.getenv("GMAIL_USER", "").strip()
    pw = "".join(os.getenv("GMAIL_APP_PASSWORD", "").split())
    to_raw = os.getenv("MAIL_TO", "").strip() or user
    recipients = list(dict.fromkeys(x.strip() for x in to_raw.split(",") if x.strip()))
    missing = [name for name, value in (
        ("GMAIL_USER", user), ("GMAIL_APP_PASSWORD", pw), ("MAIL_TO", recipients)
    ) if not value]
    if missing:
        return MailResult("missing_configuration", ", ".join(missing))

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = formataddr(("PowerFlow Scanner", user))
        msg["To"] = ", ".join(recipients)
        msg.attach(MIMEText(body_text, "plain", "utf-8"))
        msg.attach(MIMEText(body_html, "html", "utf-8"))
        payload = msg.as_string()
    except (ValueError, TypeError, UnicodeError):
        return MailResult("invalid_configuration", "메일 헤더 또는 주소 설정 확인")

    # Only retry when SMTP has not accepted any message, never blindly retry
    # after a lost response during DATA. TLS is mandatory on both ports.
    context = ssl.create_default_context()
    for attempt, port in enumerate((465, 587, 465), 1):
        client = None
        sending = False
        try:
            if port == 465:
                client = smtplib.SMTP_SSL("smtp.gmail.com", port, context=context, timeout=30)
            else:
                client = smtplib.SMTP("smtp.gmail.com", port, timeout=30)
                client.ehlo()
                client.starttls(context=context)
                client.ehlo()
            client.login(user, pw)
            sending = True
            refused = client.sendmail(user, recipients, payload)
            if refused:
                return MailResult("partial_delivery", "일부 수신자 거부; 강제 재발송 전 수신 확인", attempt)
            return MailResult("sent", "SMTP 서버 수락", attempt)
        except smtplib.SMTPAuthenticationError as exc:
            return MailResult("authentication_failed", f"SMTP {exc.smtp_code}; 앱 비밀번호 확인", attempt)
        except smtplib.SMTPRecipientsRefused:
            return MailResult("recipient_refused", "모든 수신자 거부; MAIL_TO 확인", attempt)
        except smtplib.SMTPResponseException as exc:
            if not 400 <= exc.smtp_code < 500:
                return MailResult("smtp_rejected", f"SMTP {exc.smtp_code}", attempt)
            # Explicit temporary rejection means the server did not accept the message.
            detail = f"SMTP {exc.smtp_code}"
        except (OSError, smtplib.SMTPException) as exc:
            if sending:
                return MailResult("delivery_unknown", "발송 응답 끊김; 중복 방지를 위해 수신 확인 필요", attempt)
            detail = type(exc).__name__
        finally:
            if client is not None:
                try:
                    client.quit()
                except (OSError, smtplib.SMTPException):
                    # A failed QUIT cannot invalidate a successful DATA response.
                    try:
                        client.close()
                    except OSError:
                        pass
        if attempt < 3:
            LOGGER.warning("메일 연결/임시 거부 %d/3 (%s); 재시도", attempt, detail)
            time.sleep(5 * attempt)
    return MailResult("temporary_failure", detail, 3)


def record_mail_result(dest: Path, date: str, result: MailResult) -> None:
    record = {"session_date": date, **asdict(result)}
    target = dest / "mail_status.json"
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(target)
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as f:
            f.write(f"### PowerFlow {date}\n- 스캔 결과 저장: 완료\n"
                    f"- 이메일: **{result.status}** — {result.detail}\n"
                    "- 미발송 리포트: Actions Artifacts의 preview/email_preview.html\n")
    if result.sent:
        LOGGER.info("메일 발송 성공")
    elif result.status != "preview":
        LOGGER.warning("메일 미완료 [%s]: %s; 스캔 결과는 보존됨", result.status, result.detail)
        if os.getenv("GITHUB_ACTIONS") == "true":
            print(f"::warning title=PowerFlow mail::{result.status}: {result.detail}")


# ═══════════════════════════════════════════════════════════
#  결과 저장
# ═══════════════════════════════════════════════════════════
def save_results(df: pd.DataFrame, config: ScannerConfig, api_calls: int,
                 session_date: str, results_dir: Path) -> None:
    results_dir.mkdir(parents=True, exist_ok=True)
    # 세션당 1파일 (재실행 시 덮어쓰기 → 중복 행 없음)
    df.to_csv(results_dir / f"scan_{session_date}.csv", index=False, encoding="utf-8-sig")

    lines = [f"===== PowerFlow v7 (Daily Close)  session {session_date} ====="]
    if df.empty:
        lines.append("시그널 없음")
    else:
        cols = ["ticker", "held", "mode", "setup_tags", "pass_score", "best_bar",
                "day_close", "day_chg_pct", "close_vs_vwap_pct", "mf_z", "sector"]
        lines.append(df[[c for c in cols if c in df.columns]].to_string(index=False))
    (results_dir / "latest_scan.txt").write_text("\n".join(lines), encoding="utf-8")

    meta = {
        "session_date": session_date,
        "run_time_et": pd.Timestamp.now(tz=SESSION_TZ).strftime("%Y-%m-%d %H:%M"),
        "data_source": "Yahoo Finance",
        "signal_count": len(df),
        "api_calls_used": api_calls,
        "config": {
            "data": asdict(config.data),
            "signal": asdict(config.signal),
            "scan": asdict(config.scan),
        },
    }
    (results_dir / "run_meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
    )


# ═══════════════════════════════════════════════════════════
#  티커 로더
# ═══════════════════════════════════════════════════════════
def load_tickers(path: Path) -> Tuple[List[str], Dict[str, str]]:
    """tickers.txt 형식: 한 줄에 'TICKER [SECTOR]'. SECTOR 예: TECH SEMIS SOFTWARE COMM
    CONSUMER FINANCIALS INDUSTRIALS DEFENSE HEALTHCARE BIOTECH ENERGY"""
    if not path.exists():
        return list(DEFAULT_TICKER_SECTOR.keys()), dict(DEFAULT_TICKER_SECTOR)
    tickers: List[str] = []
    sector_map: Dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        sym = parts[0].upper()
        sector = parts[1].upper() if len(parts) >= 2 else DEFAULT_TICKER_SECTOR.get(sym, "UNKNOWN")
        if sym not in sector_map:
            tickers.append(sym)
            sector_map[sym] = sector
    if not tickers:
        return list(DEFAULT_TICKER_SECTOR.keys()), dict(DEFAULT_TICKER_SECTOR)
    return tickers, sector_map


# ═══════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════
def _env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() == "true"


HORIZONS = (1,5,10,20,40,50)
HISTORY_COLS += [f"ret_{h}d_pct" for h in HORIZONS[2:]]


def update_history_returns(hist, daily, plan):
    """Use matching session dates and split-consistent closes. Never shift over gaps."""
    hist = hist.copy()
    for h in HORIZONS:
        field = f"ret_{h}d_pct"
        hist[field] = pd.to_numeric(hist[field], errors="coerce").astype(float)
    for i, row in hist.iterrows():
        day = pd.Timestamp(row.session_date)
        if day not in plan.index:
            continue
        pos = plan.index.get_loc(day)
        prices = daily.get(row.ticker)
        for h in HORIZONS:
            col = f"ret_{h}d_pct"
            if pos+h >= len(plan):
                hist.at[i,col] = np.nan
                continue
            target = plan.index[pos+h]
            if prices is not None and day in prices.index and target in prices.index:
                start, end = prices.at[day,"Close"], prices.at[target,"Close"]
                if start > 0 and end > 0:
                    hist.at[i,col] = round(100*(end/start-1), 4)
    return hist


def scan(tickers, sectors, plan, cfg, hist):
    session = plan.index[-1]
    date = str(session.date())
    etfs = {s:SECTOR_ETF_MAP.get(sectors.get(s)) for s in tickers}
    symbols = list(dict.fromkeys(["QQQ","SPY"]+sorted(set(filter(None,etfs.values())))+tickers))
    raw, calls = market.download(symbols,True,plan)
    recent = hist.loc[hist.session_date >= str(plan.index[-55].date()),"ticker"].tolist()
    daily, n = market.download(tickers+recent,False,plan)
    slots = market.grid(plan)
    bars, skipped, rows = {}, {}, []
    for s in symbols:
        try:
            bars[s] = market.regular(raw.get(s),slots,plan)
            if len(bars[s]) < cfg.data.min_intraday_bars:
                del bars[s]
                raise ValueError("30분봉 이력 부족")
        except ValueError as err:
            skipped[s] = str(err)
    if not {"QQQ","SPY"}.issubset(bars):
        raise RuntimeError("QQQ/SPY 시세 누락. 발송 중단")
    for s in tickers:
        if s not in bars:
            continue
        if s not in daily or not plan.index[-51:].isin(daily[s].index).all() or daily[s].Close.iloc[-1] <= 0:
            skipped[s] = "일봉 미확정 또는 이력 부족"
            continue
        if etfs[s] and etfs[s] not in bars:
            skipped[s] = "섹터 ETF 누락"
            continue
        rec = scan_one_ticker(s,raw[s],bars[s],daily[s],bars["QQQ"],bars["SPY"],
                              bars.get(etfs[s]),cfg.signal,cfg.data,date)
        if rec:
            rec["sector"] = sectors.get(s,"UNKNOWN")
            rows.append(rec)
    out = pd.DataFrame(rows) if rows else pd.DataFrame(columns=HISTORY_COLS)
    if rows:
        out = out.sort_values(["held","pass_score","session_rvol_close"],
                              ascending=False).head(cfg.scan.top_n).reset_index(drop=True)
    return out, daily, calls+n, {s:skipped[s] for s in tickers if s in skipped}


def main():
    setup_logging()
    dry = _env_bool("DRY_RUN")
    plan = market.schedule()
    date = str(plan.index[-1].date())
    state = load_state()
    force = _env_bool("FORCE_RUN")
    blocked_delivery = None
    if not dry and not force:
        if state.get("last_session_reported") == date:
            LOGGER.info("%s 이미 발송됨", date)
            return
        # Ambiguous/partial delivery cannot safely be retried automatically.
        status_path = DEFAULT_RESULTS_DIR / "mail_status.json"
        if status_path.exists():
            previous = json.loads(status_path.read_text(encoding="utf-8"))
            if previous.get("session_date") == date and previous.get("status") in {
                "delivery_unknown", "partial_delivery"
            }:
                blocked_delivery = MailResult(previous["status"],
                    "수신 확인 후 resend 선택 필요", previous.get("attempts", 0))
    cfg = ScannerConfig(scan=ScanConfig(top_n=int(os.getenv("TOP_N","30"))))
    if cfg.scan.top_n < 1:
        raise ValueError("TOP_N must be positive")
    tickers,sectors = load_tickers(DEFAULT_TICKERS_FILE)
    dest = Path("preview" if dry else "results")
    hist = load_history()
    df,daily,calls,skipped = scan(tickers,sectors,plan,cfg,hist)
    count = len(tickers)-len(skipped)
    note = f"분석 {count}/{len(tickers)} · 제외 {len(skipped)}건 " + ", ".join(skipped)
    LOGGER.info("%s %s", date, note)
    for reason in sorted(set(skipped.values())):
        excluded = [s for s, why in skipped.items() if why == reason]
        LOGGER.info("%s (%d): %s", reason, len(excluded), ", ".join(excluded))
    if count < .70*len(tickers):
        raise RuntimeError("유효 데이터 70% 미만. 발송과 운영 저장 중단")
    hist = hist[hist.session_date < date].copy()
    hist = update_history_returns(hist,daily,plan)
    perf = performance_summary(hist)
    subject,body,txt = build_email(df,date,calls,perf)
    if skipped:
        subject = f"[일부 제외 {count}/{len(tickers)}] " + subject
    body = body.replace("</h2>", "</h2><p>"+html.escape(note)+"</p>")
    txt += "\n"+note
    hist = pd.concat([hist,df.reindex(columns=HISTORY_COLS)],ignore_index=True)
    hist = hist.drop_duplicates(["session_date","ticker"],keep="last")
    save_results(df,cfg,calls,date,dest)
    pd.DataFrame(list(skipped.items()),columns=["ticker","reason"]).to_csv(
        dest/"excluded.csv",index=False,encoding="utf-8-sig")
    perf.to_csv(dest/"performance_summary.csv",index_label="group",encoding="utf-8-sig")
    hist.to_csv(dest/"signal_history.csv",index=False,encoding="utf-8-sig")
    # The complete report is downloadable even when SMTP is unavailable.
    preview = Path("preview")
    preview.mkdir(parents=True, exist_ok=True)
    (preview/"email_preview.html").write_text(body, encoding="utf-8")
    (preview/"email_preview.txt").write_text(subject + "\n\n" + txt, encoding="utf-8")
    if dry:
        record_mail_result(dest, date, MailResult("preview", "미발송 테스트"))
        return
    result = blocked_delivery or send_gmail(subject, body, txt)
    if result.sent:
        save_state(state, date, len(df), calls)
    record_mail_result(dest, date, result)


if __name__ == "__main__":
    main()
