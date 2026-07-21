"""
market_data.py — Pulls real market data and computes returns around lunar phases.

v2 changes:
- NO fake-data fallback. If downloads fail, we abort instead of posting fake numbers.
- Every phase stat is compared against the asset's all-days BASELINE (the "edge").
- Simple Welch t-test flags whether an edge is distinguishable from noise.
- Half-cycle stats (new moon -> full moon vs full moon -> new moon) — the one
  lunar effect with academic backing (Yuan, Zheng & Zhu 2006).
- Simple strategy check: "hold only during new->full halves" vs buy & hold.
- Multi-asset "movers" ranking: which asset historically moved the most
  (average absolute move) on this phase's day, vs its own normal day.
- Cross-platform date formatting (no %-d, which crashes on Windows).
"""

import os
import json
import math
import ephem
import yfinance as yf
import pandas as pd
from datetime import datetime, date, timedelta, timezone

# ── Cache ────────────────────────────────────────────────────────────────
CACHE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_FILE = os.path.join(CACHE_DIR, "market_data_cache.json")
CACHE_MAX_AGE_HOURS = 24
CACHE_VERSION = 7  # bump this when the stats structure changes; old caches are discarded

# ── Assets ───────────────────────────────────────────────────────────────
# All tickers are real Yahoo Finance symbols.
ASSETS = {
    "sp500":  {"name": "S&P 500",      "ticker": "^GSPC",    "start": "1950-01-01"},
    "nasdaq": {"name": "Nasdaq",       "ticker": "^IXIC",    "start": "1971-02-05"},
    "gold":   {"name": "Gold",         "ticker": "GC=F",     "start": "2000-08-30"},
    "dxy":    {"name": "Dollar Index", "ticker": "DX-Y.NYB", "start": "2000-01-01"},
    "btc":    {"name": "Bitcoin",      "ticker": "BTC-USD",  "start": "2014-09-17"},
    "eth":    {"name": "Ethereum",     "ticker": "ETH-USD",  "start": "2017-11-09"},
}

# The bot refuses to post if these fail to download:
CORE_ASSETS = ["sp500", "btc"]

# In-memory download cache so we don't re-download within one run
_PRICE_CACHE = {}

# ── Mercury Retrograde Periods 2026 ─────────────────────────────────────
MERCURY_RETROGRADE_2026 = [
    (date(2026, 3, 15), date(2026, 4, 7)),
    (date(2026, 7, 18), date(2026, 8, 11)),
    (date(2026, 11, 9), date(2026, 11, 29)),
]

# ── Eclipse Seasons 2026 ────────────────────────────────────────────────
ECLIPSE_SEASONS_2026 = [
    (date(2026, 2, 1), date(2026, 3, 20)),
    (date(2026, 8, 1), date(2026, 9, 12)),
]

# Calendars below are hardcoded for 2026. verify against official
# sources (federalreserve.gov, bls.gov) and update yearly.
CALENDAR_YEARS_COVERED = [2026]

FOMC_DATES = [
    (date(2026, 1, 27), date(2026, 1, 28)),
    (date(2026, 3, 17), date(2026, 3, 18)),
    (date(2026, 4, 28), date(2026, 4, 29)),
    (date(2026, 6, 16), date(2026, 6, 17)),
    (date(2026, 7, 28), date(2026, 7, 29)),
    (date(2026, 9, 15), date(2026, 9, 16)),
    (date(2026, 10, 27), date(2026, 10, 28)),
    (date(2026, 12, 8), date(2026, 12, 9)),
]

CPI_DATES = [
    date(2026, 1, 13), date(2026, 2, 11), date(2026, 3, 11),
    date(2026, 4, 10), date(2026, 5, 12), date(2026, 6, 10),
    date(2026, 7, 14), date(2026, 8, 12), date(2026, 9, 11),
    date(2026, 10, 13), date(2026, 11, 12), date(2026, 12, 10),
]

PPI_DATES = [
    date(2026, 1, 14), date(2026, 2, 12), date(2026, 3, 12),
    date(2026, 4, 14), date(2026, 5, 13), date(2026, 6, 11),
    date(2026, 7, 15), date(2026, 8, 13), date(2026, 9, 10),
    date(2026, 10, 14), date(2026, 11, 13), date(2026, 12, 11),
]

JOBS_DATES = [
    date(2026, 1, 9), date(2026, 2, 6), date(2026, 3, 6),
    date(2026, 4, 3), date(2026, 5, 8), date(2026, 6, 5),
    date(2026, 7, 2), date(2026, 8, 7), date(2026, 9, 4),
    date(2026, 10, 2), date(2026, 11, 6), date(2026, 12, 4),
]

EARNINGS_SEASONS = [
    (date(2026, 1, 13), date(2026, 2, 14)),
    (date(2026, 4, 13), date(2026, 5, 15)),
    (date(2026, 7, 13), date(2026, 8, 14)),
    (date(2026, 10, 12), date(2026, 11, 13)),
]


def check_calendar_coverage(event_date):
    """Warn loudly if the hardcoded calendars don't cover the event's year."""
    if hasattr(event_date, "date"):
        event_date = event_date.date()
    if event_date.year not in CALENDAR_YEARS_COVERED:
        print("=" * 60)
        print(f"WARNING: The FOMC/CPI/PPI/Jobs/retrograde calendars in")
        print(f"market_data.py only cover {CALENDAR_YEARS_COVERED}, but this event")
        print(f"is in {event_date.year}. The 'Upcoming' section will be missing")
        print(f"items until you update the calendar tables.")
        print("=" * 60)
        return False
    return True


# ── Mercury retrograde / eclipse checks ─────────────────────────────────

def check_mercury_retrograde(event_date):
    """Returns (is_active, end_date_str) or (False, None)."""
    if hasattr(event_date, "date"):
        event_date = event_date.date()
    for start, end in MERCURY_RETROGRADE_2026:
        if start <= event_date <= end:
            return True, _fmt_date(end)
    return False, None


def check_eclipse_season(event_date):
    """Returns True if event_date is during an eclipse season."""
    if hasattr(event_date, "date"):
        event_date = event_date.date()
    for start, end in ECLIPSE_SEASONS_2026:
        if start <= event_date <= end:
            return True
    return False


# ── Date formatting (cross-platform, no %-d) ────────────────────────────

def _fmt_date(d):
    """Format date as 'Month Day' with no leading zero. Works on Windows too."""
    return f"{d.strftime('%B')} {d.day}"


def _fmt_range(d1, d2):
    """Format a date range like 'March 17-18' or 'March 30 - April 1'."""
    if d1.month == d2.month:
        return f"{d1.strftime('%B')} {d1.day}-{d2.day}"
    return f"{_fmt_date(d1)} - {_fmt_date(d2)}"


# ── Upcoming events (30-day window) ─────────────────────────────────────

def get_upcoming_events(event_date, event_phase, window_days=30):
    """
    Build a sorted list of upcoming events within window_days of event_date.
    Returns list of (sort_date, display_string).
    """
    if hasattr(event_date, "date"):
        event_date = event_date.date()
    cutoff = event_date + timedelta(days=window_days)
    items = []

    for start, end in FOMC_DATES:
        if event_date < start <= cutoff:
            items.append((start, f"FOMC Rate Decision — {_fmt_range(start, end)}"))
    for d in CPI_DATES:
        if event_date < d <= cutoff:
            items.append((d, f"CPI Release — {_fmt_date(d)}"))
    for d in PPI_DATES:
        if event_date < d <= cutoff:
            items.append((d, f"PPI Release — {_fmt_date(d)}"))
    for d in JOBS_DATES:
        if event_date < d <= cutoff:
            items.append((d, f"Jobs Report — {_fmt_date(d)}"))
    for start, end in EARNINGS_SEASONS:
        if event_date < start <= cutoff:
            items.append((start, f"Earnings Season starts {_fmt_date(start)}"))

    # Next lunar phase
    now_ephem = ephem.Date(datetime.combine(event_date, datetime.min.time()))
    phase_funcs = [
        (ephem.next_new_moon, "New Moon"),
        (ephem.next_full_moon, "Full Moon"),
        (ephem.next_first_quarter_moon, "First Quarter"),
        (ephem.next_last_quarter_moon, "Last Quarter"),
    ]
    candidates = []
    for func, name in phase_funcs:
        if name == event_phase:
            continue
        d = func(now_ephem)
        dt = ephem.Date(d).datetime().replace(tzinfo=timezone.utc)
        candidates.append((name, dt.date()))
    candidates.sort(key=lambda x: x[1])
    if candidates:
        next_name, next_date = candidates[0]
        if next_date <= cutoff:
            items.append((next_date, f"{next_name} — {_fmt_date(next_date)}"))

    items.sort(key=lambda x: x[0])
    return items


def get_macro_confluence(event_date, days=2):
    """
    Deterministic rule: flag macro events landing within `days` calendar days
    of the lunar event. Returns list of strings like 'CPI on March 11 (1 day after)'.
    """
    if hasattr(event_date, "date"):
        event_date = event_date.date()

    def _proximity(d):
        delta = (d - event_date).days
        if abs(delta) > days:
            return None
        if delta == 0:
            return "same day"
        if delta > 0:
            return f"{delta} day{'s' if delta > 1 else ''} after"
        return f"{-delta} day{'s' if delta < -1 else ''} before"

    hits = []
    for start, end in FOMC_DATES:
        p = _proximity(end)  # decision day is the 2nd day
        if p:
            hits.append(f"FOMC decision {_fmt_date(end)} ({p})")
    for label, dates in [("CPI", CPI_DATES), ("PPI", PPI_DATES), ("Jobs Report", JOBS_DATES)]:
        for d in dates:
            p = _proximity(d)
            if p:
                hits.append(f"{label} {_fmt_date(d)} ({p})")
    return hits


# ── Historical phase dates ──────────────────────────────────────────────

def _get_all_phase_dates(phase_name, start_year, end_year):
    """Generate all dates for a given moon phase between start_year and end_year."""
    func_map = {
        "New Moon": ephem.next_new_moon,
        "Full Moon": ephem.next_full_moon,
        "First Quarter": ephem.next_first_quarter_moon,
        "Last Quarter": ephem.next_last_quarter_moon,
    }
    func = func_map[phase_name]
    dates = []
    current = ephem.Date(f"{start_year}/1/1")
    end = ephem.Date(f"{end_year}/12/31")
    while current < end:
        phase_date = func(current)
        if phase_date >= end:
            break
        dt = ephem.Date(phase_date).datetime().replace(tzinfo=timezone.utc)
        dates.append(dt.date())
        current = phase_date + 20
    return dates


# ── Price data (NO fake fallback) ───────────────────────────────────────

def _download_prices(ticker, start_date):
    """
    Download daily close prices from Yahoo Finance.
    Returns a DataFrame with a 'Close' column, or None on failure.
    There is deliberately NO synthetic-data fallback: we never post fake stats.
    """
    if ticker in _PRICE_CACHE:
        return _PRICE_CACHE[ticker]
    print(f"  Downloading {ticker} data from {start_date}...")
    try:
        df = yf.download(ticker, start=start_date,
                         end=datetime.now().strftime("%Y-%m-%d"),
                         progress=False, auto_adjust=True)
        if df.empty:
            raise ValueError(f"No data returned for {ticker}.")
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        out = df[["Close"]].copy()
        _PRICE_CACHE[ticker] = out
        return out
    except Exception as e:
        print(f"  WARNING: Could not download {ticker}: {e}")
        return None


def _find_trading_day_on_or_after(prices_df, target_date):
    """Find the first trading day on or after target_date."""
    target = pd.Timestamp(target_date)
    mask = prices_df.index >= target
    if mask.any():
        return prices_df.index[mask][0]
    return None


# ── Statistics helpers ──────────────────────────────────────────────────

def _mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def _median(xs):
    if not xs:
        return 0.0
    s = sorted(xs)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / 2


def _variance(xs):
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return sum((x - m) ** 2 for x in xs) / (len(xs) - 1)


def _welch_t(sample, population):
    """
    Welch's t-statistic for the difference in means between the phase-day
    sample and the all-days population. |t| >= 2 ~= significant at ~95%.
    """
    n1, n2 = len(sample), len(population)
    if n1 < 8 or n2 < 8:
        return 0.0
    v1, v2 = _variance(sample), _variance(population)
    denom = math.sqrt(v1 / n1 + v2 / n2)
    if denom < 1e-9:  # degenerate (near-constant) data — no meaningful test
        return 0.0
    return (_mean(sample) - _mean(population)) / denom


def _all_daily_returns_pct(prices_df):
    """All close-to-close daily returns, in percent."""
    rets = prices_df["Close"].pct_change().dropna() * 100
    return [float(r) for r in rets]


def _phase_day_returns(prices_df, phase_dates):
    """
    Day-of return:    close(day_of)   / close(prior day) - 1
    Day-after return: close(next day) / close(day_of)    - 1
    Returns (day_of_list, day_after_list) in percent.
    Note: if a phase falls on a weekend/holiday, 'day of' is the first
    trading day on or after it (so for stocks that return can span the weekend).
    """
    day_of, day_after = [], []
    for d in phase_dates:
        t = _find_trading_day_on_or_after(prices_df, d)
        if t is None:
            continue
        idx = prices_df.index.get_loc(t)
        if idx < 1:
            continue
        prev_close = float(prices_df.iloc[idx - 1]["Close"])
        t_close = float(prices_df.iloc[idx]["Close"])
        if prev_close <= 0:
            continue
        day_of.append(((t_close - prev_close) / prev_close) * 100)
        if idx + 1 < len(prices_df) and t_close > 0:
            next_close = float(prices_df.iloc[idx + 1]["Close"])
            day_after.append(((next_close - t_close) / t_close) * 100)
    return day_of, day_after


def _window_stats(sample, population):
    """
    Compare a sample of phase-day returns against all daily returns.
    Returns dict with avg, median, pct_positive, count, plus baseline,
    edge (avg - baseline), t-stat, and a significance flag.
    """
    if not sample:
        return {"avg_return": 0.0, "median_return": 0.0, "pct_positive": 0.0,
                "count": 0, "baseline_avg": round(_mean(population), 3),
                "edge": 0.0, "t_stat": 0.0, "significant": False,
                "avg_win": None, "avg_loss": None}
    avg = _mean(sample)
    base = _mean(population)
    # Round FIRST so the significance flag always matches the t value shown
    t = round(_welch_t(sample, population), 2)
    wins = [r for r in sample if r > 0]
    losses = [r for r in sample if r < 0]
    return {
        "avg_return": round(avg, 3),
        "median_return": round(_median(sample), 3),
        "pct_positive": round(100 * sum(1 for r in sample if r > 0) / len(sample), 0),
        "count": len(sample),
        "baseline_avg": round(base, 3),
        "edge": round(avg - base, 3),
        "t_stat": t,
        "significant": abs(t) >= 2.0,
        "avg_win": round(_mean(wins), 2) if wins else None,
        "avg_loss": round(_mean(losses), 2) if losses else None,
    }


def _abs_move_stats(sample, population):
    """
    Average absolute move on phase days vs a normal day (volatility proxy).
    Returns (avg_abs_move, baseline_abs_move, ratio).
    """
    if not sample or not population:
        return 0.0, 0.0, 1.0
    a = _mean([abs(x) for x in sample])
    b = _mean([abs(x) for x in population])
    ratio = a / b if b > 0 else 1.0
    return round(a, 2), round(b, 2), round(ratio, 2)


# ── Half-cycle stats + simple strategy check ────────────────────────────

def _half_cycle_stats(prices_df, new_dates, full_dates):
    """
    Split the lunar cycle into halves:
      new -> full  (waxing half, ~15 days)
      full -> new  (waning half, ~15 days)
    Computes the average return of each half, and a simple strategy check:
    holding only during new->full halves, compounded, vs buy & hold over
    the same total period.
    """
    events = sorted([(d, "new") for d in new_dates] + [(d, "full") for d in full_dates])
    new_to_full, full_to_new = [], []
    strat_growth = 1.0
    first_price, last_price = None, None

    for (d1, k1), (d2, k2) in zip(events, events[1:]):
        t1 = _find_trading_day_on_or_after(prices_df, d1)
        t2 = _find_trading_day_on_or_after(prices_df, d2)
        if t1 is None or t2 is None or t1 >= t2:
            continue
        p1 = float(prices_df.loc[t1]["Close"])
        p2 = float(prices_df.loc[t2]["Close"])
        if p1 <= 0:
            continue
        r = (p2 - p1) / p1 * 100
        if first_price is None:
            first_price = p1
        last_price = p2
        if k1 == "new" and k2 == "full":
            new_to_full.append(r)
            strat_growth *= (1 + r / 100)
        elif k1 == "full" and k2 == "new":
            full_to_new.append(r)

    buy_hold_total = None
    if first_price and last_price and first_price > 0:
        buy_hold_total = round((last_price / first_price - 1) * 100, 0)

    return {
        "new_to_full_avg": round(_mean(new_to_full), 2),
        "full_to_new_avg": round(_mean(full_to_new), 2),
        "n_halves": min(len(new_to_full), len(full_to_new)),
        "strategy_total": round((strat_growth - 1) * 100, 0),
        "buy_hold_total": buy_hold_total,
    }


# ── Forward returns, setup conditioning, path stats, playbook ───────────

FORWARD_HORIZONS = [(5, "1 week"), (10, "2 weeks"), (21, "1 month")]


def _event_indices(prices_df, phase_dates):
    """Map each phase date to its trading-day index in the price series."""
    out = []
    for d in phase_dates:
        t = _find_trading_day_on_or_after(prices_df, d)
        if t is None:
            continue
        out.append(prices_df.index.get_loc(t))
    return out


def _forward_stats(prices_df, phase_dates, horizon):
    """
    Cumulative return from the phase-day close to `horizon` trading days later,
    compared against ALL rolling horizon-day returns (the baseline).
    Also returns (best_return, best_date, worst_return, worst_date).
    """
    closes = prices_df["Close"]
    rets, ret_dates = [], []
    for idx in _event_indices(prices_df, phase_dates):
        if idx + horizon >= len(prices_df):
            continue
        p0, p1 = float(closes.iloc[idx]), float(closes.iloc[idx + horizon])
        if p0 <= 0:
            continue
        rets.append((p1 / p0 - 1) * 100)
        ret_dates.append(prices_df.index[idx].date())

    baseline = [float(x) for x in (closes.pct_change(horizon).dropna() * 100)]
    stats = _window_stats(rets, baseline)

    best_r = best_d = worst_r = worst_d = None
    if rets:
        bi = max(range(len(rets)), key=lambda i: rets[i])
        wi = min(range(len(rets)), key=lambda i: rets[i])
        best_r, best_d = round(rets[bi], 1), ret_dates[bi]
        worst_r, worst_d = round(rets[wi], 1), ret_dates[wi]
    stats["best"] = best_r
    stats["best_date"] = best_d.strftime("%b %Y") if best_d else None
    stats["worst"] = worst_r
    stats["worst_date"] = worst_d.strftime("%b %Y") if worst_d else None
    stats["median_abs"] = round(_median([abs(r) for r in rets]), 1) if rets else 0.0
    return stats


def _path_stats(prices_df, phase_dates, horizon=10):
    """
    Average best point (max run-up) and average worst point (max drawdown)
    within `horizon` trading days after the phase-day close.
    Useful for thinking about targets and stops.
    """
    closes = prices_df["Close"]
    best_pts, worst_pts = [], []
    for idx in _event_indices(prices_df, phase_dates):
        if idx + horizon >= len(prices_df):
            continue
        p0 = float(closes.iloc[idx])
        if p0 <= 0:
            continue
        window = closes.iloc[idx + 1: idx + horizon + 1]
        cum = (window / p0 - 1) * 100
        best_pts.append(float(cum.max()))
        worst_pts.append(float(cum.min()))
    if not best_pts:
        return None
    return {"avg_best": round(_mean(best_pts), 1),
            "avg_worst": round(_mean(worst_pts), 1),
            "n": len(best_pts)}


def _setup_conditional(prices_df, phase_dates, lookback=5, horizon=5):
    """
    Deterministic conditional stat:
    1. Measure the CURRENT lookback-day return into the upcoming phase.
    2. Split all historical phase events into 'up into phase' vs 'down into phase'.
    3. Report the historical forward return for the bucket matching today.
    """
    closes = prices_df["Close"]
    if len(closes) < lookback + 2:
        return None
    current_setup = (float(closes.iloc[-1]) / float(closes.iloc[-1 - lookback]) - 1) * 100

    up_fwd, down_fwd = [], []
    for idx in _event_indices(prices_df, phase_dates):
        if idx < lookback or idx + horizon >= len(prices_df):
            continue
        p_in0 = float(closes.iloc[idx - lookback])
        p0 = float(closes.iloc[idx])
        p1 = float(closes.iloc[idx + horizon])
        if p_in0 <= 0 or p0 <= 0:
            continue
        r_in = (p0 / p_in0 - 1) * 100
        r_fwd = (p1 / p0 - 1) * 100
        (up_fwd if r_in >= 0 else down_fwd).append(r_fwd)

    bucket = up_fwd if current_setup >= 0 else down_fwd
    if len(bucket) < 20:
        return None
    return {
        "current_setup": round(current_setup, 1),
        "setup_dir": "up" if current_setup >= 0 else "down",
        "fwd_avg": round(_mean(bucket), 2),
        "fwd_win": round(100 * sum(1 for r in bucket if r > 0) / len(bucket), 0),
        "n": len(bucket),
    }


def _recent_stats(prices_df, phase_dates, horizon=5, k=10):
    """
    The last k phase events: how many were up `horizon` trading days later,
    and the average return. Small sample by design — always labeled as such
    in the post. Returns None if fewer than k complete events exist.
    """
    closes = prices_df["Close"]
    rets = []
    for idx in _event_indices(prices_df, phase_dates):
        if idx + horizon >= len(prices_df):
            continue
        p0, p1 = float(closes.iloc[idx]), float(closes.iloc[idx + horizon])
        if p0 <= 0:
            continue
        rets.append((p1 / p0 - 1) * 100)
    last = rets[-k:]
    if len(last) < k:
        return None
    return {"k": k, "up": sum(1 for r in last if r > 0),
            "avg": round(_mean(last), 2)}


# Which primary phase ends each phase's half-cycle window
CYCLE_TARGET = {
    "Full Moon": ("New Moon", "to next new moon"),
    "New Moon": ("Full Moon", "to next full moon"),
    "First Quarter": ("Full Moon", "to next full moon"),
    "Last Quarter": ("New Moon", "to next new moon"),
}


def get_next_primary_events(dt_utc):
    """Next new moon and full moon after dt_utc, as (name, date) sorted by date."""
    now = ephem.Date(dt_utc.replace(tzinfo=None))
    out = []
    for func, name in [(ephem.next_new_moon, "new moon"),
                       (ephem.next_full_moon, "full moon")]:
        d = ephem.Date(func(now)).datetime().replace(tzinfo=timezone.utc)
        out.append((name, d.date()))
    out.sort(key=lambda x: x[1])
    return out


def _cycle_window_stats(prices_df, phase_dates, target_dates, baseline_tdays):
    """
    Event-to-event window: close(first td >= phase date) -> close(first td >=
    next target date). Returns the _window_stats core (vs a rolling
    baseline_tdays baseline) PLUS avg max run-up and avg max drawdown inside
    the window — the ride a holder actually sits through.
    """
    import bisect
    closes = prices_df["Close"]
    tsorted = sorted(target_dates)
    rets, runups, drawdowns = [], [], []
    for d in phase_dates:
        i = bisect.bisect_right(tsorted, d)
        if i >= len(tsorted):
            continue
        t1 = _find_trading_day_on_or_after(prices_df, d)
        t2 = _find_trading_day_on_or_after(prices_df, tsorted[i])
        if t1 is None or t2 is None or t1 >= t2:
            continue
        i1 = prices_df.index.get_loc(t1)
        i2 = prices_df.index.get_loc(t2)
        p0 = float(closes.iloc[i1])
        if p0 <= 0:
            continue
        window = closes.iloc[i1 + 1: i2 + 1]
        if len(window) == 0:
            continue
        cum = (window / p0 - 1) * 100
        rets.append(float(cum.iloc[-1]))
        runups.append(float(cum.max()))
        drawdowns.append(float(cum.min()))
    baseline = [float(x) for x in
                (closes.pct_change(baseline_tdays).dropna() * 100)]
    stats = _window_stats(rets, baseline)
    stats["avg_runup"] = round(_mean(runups), 1) if runups else 0.0
    stats["avg_drawdown"] = round(_mean(drawdowns), 1) if drawdowns else 0.0
    return stats


def _build_playbook(forward_all, min_n=30, top_k=3, min_edge=0.10):
    """
    Rank every asset x horizon combo by statistical strength (|t|), the only
    fair way to compare a 0.2% S&P edge against a 2% ETH edge.
    Direction: 'Long' if edge > 0, 'Fade/short' if edge < 0.
    Returns (top_k list, number_of_combos_scanned) — the scanned count is
    disclosed in the post because screening many combos guarantees that some
    look 'notable' by pure chance (multiple-comparisons effect).
    """
    candidates = []
    scanned = 0
    for asset_name, horizons in forward_all.items():
        for label, s in horizons.items():
            if s["count"] < min_n:
                continue
            scanned += 1
            # Economic materiality: a statistically clean but tiny edge
            # (e.g. +0.04% on the Dollar Index) is not a tradeable pattern.
            if abs(s["edge"]) < min_edge:
                continue
            direction = "Long" if s["edge"] > 0 else "Fade/short"
            candidates.append({
                "asset": asset_name, "horizon": label, "direction": direction,
                "avg": s["avg_return"], "baseline": s["baseline_avg"],
                "edge": s["edge"], "win": s["pct_positive"], "n": s["count"],
                "t": s["t_stat"], "significant": s["significant"],
                "avg_win": s["avg_win"], "avg_loss": s["avg_loss"],
            })
    candidates.sort(key=lambda c: abs(c["t"]), reverse=True)
    return candidates[:top_k], scanned


# ── Cache management ────────────────────────────────────────────────────

def _load_cache():
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            return None
        if data.get("version") != CACHE_VERSION:
            return None
        cached_time = datetime.fromisoformat(data.get("timestamp", "2000-01-01"))
        age_hours = (datetime.now() - cached_time).total_seconds() / 3600
        if age_hours < CACHE_MAX_AGE_HOURS:
            return data.get("results")
    return None


def _save_cache(results):
    data = {"version": CACHE_VERSION,
            "timestamp": datetime.now().isoformat(),
            "results": results}
    with open(CACHE_FILE, "w") as f:
        json.dump(data, f, indent=2)


# ── Main public function ────────────────────────────────────────────────

def compute_phase_stats(phase_name):
    """
    Compute market stats around a given moon phase for all assets.

    Returns dict:
      {
        "assets": { key: { name, start_year, day_of{...}, day_after{...},
                           abs_move, baseline_abs_move, vol_ratio } },
        "movers": [ [name, abs_move, vol_ratio], ... ]  # sorted, biggest first
        "half_cycle": { "sp500": {...}, "btc": {...} },
      }
    Returns None if core data (S&P 500 or Bitcoin) can't be downloaded —
    the bot must NOT post in that case.
    """
    cache = _load_cache()
    if cache and phase_name in cache:
        print(f"  Using cached data for {phase_name}")
        return cache[phase_name]

    print(f"  Computing real returns for {phase_name}...")

    now = datetime.now()
    all_phase_dates = _get_all_phase_dates(phase_name, 1950, now.year + 1)

    assets_out = {}
    movers = []

    for key, cfg in ASSETS.items():
        prices = _download_prices(cfg["ticker"], cfg["start"])
        if prices is None:
            if key in CORE_ASSETS:
                print(f"  ERROR: Could not download core asset {cfg['name']}. Aborting — nothing will be posted.")
                return None
            print(f"  Skipping {cfg['name']} (download failed).")
            continue

        start_year = int(cfg["start"][:4])
        asset_dates = [d for d in all_phase_dates if d.year >= start_year]
        population = _all_daily_returns_pct(prices)
        day_of, day_after = _phase_day_returns(prices, asset_dates)

        do_stats = _window_stats(day_of, population)
        da_stats = _window_stats(day_after, population)
        abs_move, base_abs, ratio = _abs_move_stats(day_of, population)

        assets_out[key] = {
            "name": cfg["name"],
            "start_year": start_year,
            "last_close": round(float(prices["Close"].iloc[-1]), 4),
            "last_close_date": prices.index[-1].strftime("%b %d"),
            "day_of": do_stats,
            "day_after": da_stats,
            "abs_move": abs_move,
            "baseline_abs_move": base_abs,
            "vol_ratio": ratio,
        }
        movers.append([cfg["name"], abs_move, ratio])

        # Forward returns for every horizon (1wk / 2wk / 1mo)
        fwd = {}
        for horizon, label in FORWARD_HORIZONS:
            fwd[label] = _forward_stats(prices, asset_dates, horizon)
        assets_out[key]["forward"] = fwd

        # Cycle windows: phase -> next primary event (~half cycle), and
        # phase -> same phase next lunation (full cycle, ~29.5 days)
        target_phase, half_label = CYCLE_TARGET[phase_name]
        target_all = _get_all_phase_dates(target_phase, 1950, now.year + 1)
        t_dates = [d for d in target_all if d.year >= start_year]
        half = _cycle_window_stats(prices, asset_dates, t_dates, baseline_tdays=10)
        half["label"] = half_label
        full = _cycle_window_stats(prices, asset_dates, asset_dates,
                                   baseline_tdays=21)
        full["label"] = "full cycle"
        assets_out[key]["cycle"] = {"half": half, "full": full}

        # Typical path + current-setup conditioning for the headline assets
        if key in ("sp500", "btc"):
            assets_out[key]["path_2w"] = _path_stats(prices, asset_dates, horizon=10)
            assets_out[key]["setup"] = _setup_conditional(prices, asset_dates,
                                                          lookback=5, horizon=5)
            assets_out[key]["recent"] = _recent_stats(prices, asset_dates,
                                                      horizon=5, k=10)

    movers.sort(key=lambda x: x[1], reverse=True)

    # Playbook: rank all asset x horizon combos (incl. day-of / day-after)
    # by statistical strength
    forward_all = {}
    for a in assets_out.values():
        combos = dict(a["forward"])
        combos["day of"] = a["day_of"]
        combos["day after"] = a["day_after"]
        cyc = a.get("cycle", {})
        if cyc:
            combos[cyc["half"]["label"]] = cyc["half"]
            combos["full cycle"] = cyc["full"]
        forward_all[a["name"]] = combos
    playbook, playbook_scanned = _build_playbook(forward_all)

    # Half-cycle stats (phase-independent, but cached under each phase for simplicity)
    new_dates = _get_all_phase_dates("New Moon", 1950, now.year + 1)
    full_dates = _get_all_phase_dates("Full Moon", 1950, now.year + 1)
    half_cycle = {}
    for key in ["sp500", "btc"]:
        cfg = ASSETS[key]
        prices = _PRICE_CACHE.get(cfg["ticker"])
        if prices is None:
            continue
        start_year = int(cfg["start"][:4])
        hn = [d for d in new_dates if d.year >= start_year]
        hf = [d for d in full_dates if d.year >= start_year]
        half_cycle[key] = _half_cycle_stats(prices, hn, hf)
        half_cycle[key]["name"] = cfg["name"]
        half_cycle[key]["start_year"] = start_year

    result = {"assets": assets_out, "movers": movers,
              "half_cycle": half_cycle, "playbook": playbook,
              "playbook_scanned": playbook_scanned}

    cache = _load_cache() or {}
    cache[phase_name] = result
    _save_cache(cache)
    return result


if __name__ == "__main__":
    print("=== Market Data Test (v2) ===\n")
    stats = compute_phase_stats("Full Moon")
    if stats is None:
        print("\nCould not compute stats (download failed). Nothing would be posted.")
    else:
        for key, a in stats["assets"].items():
            do = a["day_of"]
            print(f"\n{a['name']} (since {a['start_year']}):")
            print(f"  Day of: {do['avg_return']:+.2f}% avg vs {do['baseline_avg']:+.2f}% baseline "
                  f"-> edge {do['edge']:+.2f}% (t={do['t_stat']}, n={do['count']})")
            print(f"  Typical move: {a['abs_move']}% vs {a['baseline_abs_move']}% normal "
                  f"({a['vol_ratio']}x)")
        print("\nMovers ranking:", stats["movers"])
        for key, hc in stats["half_cycle"].items():
            print(f"\n{hc['name']} half-cycle: new->full {hc['new_to_full_avg']:+.2f}% "
                  f"vs full->new {hc['full_to_new_avg']:+.2f}% "
                  f"({hc['n_halves']} cycles). Strategy total {hc['strategy_total']}% "
                  f"vs buy&hold {hc['buy_hold_total']}%")
