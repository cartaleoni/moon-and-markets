"""
scoreboard.py — Tracks and grades the bot's own published patterns.

Every real post logs its top pattern (asset, direction, horizon, event date).
Once the horizon has elapsed, the pattern is graded against realized prices:
a Long "paid" if the realized return was positive, a Fade/short if negative.
The next post then shows the result and the running record.

Why this exists: accountability is the difference between a stats feed and a
channel people trust. No astro-finance channel grades its own record — this
one does, wins and losses alike.

State lives in pattern_log.json (runtime file, gitignored). Grading uses the
same real yfinance prices as everything else — no prices, no grading, and the
scoreboard section simply stays silent.
"""

import json
import os
from datetime import datetime, date, timedelta

import market_data as md

LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "pattern_log.json")

# Trading-day horizons; calendar-day wait before grading (buffer for weekends)
HORIZONS = {
    "day of":    {"tdays": 0, "wait_cal": 4},
    "day after": {"tdays": 1, "wait_cal": 5},
    "1 week":    {"tdays": 5, "wait_cal": 10},
    "2 weeks":   {"tdays": 10, "wait_cal": 17},
    "1 month":   {"tdays": 21, "wait_cal": 33},
    # Cycle horizons: exit is the ACTUAL next lunar event, found via ephem
    "to next new moon":  {"cycle_target": "new", "wait_cal": 22},
    "to next full moon": {"cycle_target": "full", "wait_cal": 22},
    "full cycle":        {"cycle_target": "same", "wait_cal": 37},
}


def _cycle_exit_date(event_date_iso, phase, target):
    """The real exit date for a cycle pattern: next new/full moon, or the
    same phase next lunation, computed with ephem from the event date."""
    import ephem
    from datetime import datetime as _dt, timezone as _tz
    start = ephem.Date(_dt.fromisoformat(event_date_iso)) + 1  # day after event
    if target == "new":
        func = ephem.next_new_moon
    elif target == "full":
        func = ephem.next_full_moon
    else:
        func_map = {"New Moon": ephem.next_new_moon,
                    "Full Moon": ephem.next_full_moon,
                    "First Quarter": ephem.next_first_quarter_moon,
                    "Last Quarter": ephem.next_last_quarter_moon}
        func = func_map.get(phase, ephem.next_new_moon)
    d = ephem.Date(func(start)).datetime().replace(tzinfo=_tz.utc)
    return d.date()

_NAME_TO_TICKER = {cfg["name"]: cfg["ticker"] for cfg in md.ASSETS.values()}


def _load():
    if os.path.exists(LOG_FILE):
        try:
            with open(LOG_FILE) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return []
    return []


def _save(entries):
    with open(LOG_FILE, "w") as f:
        json.dump(entries, f, indent=2)


def log_pattern(pattern):
    """
    Record a just-posted pattern. Called by send_to_telegram AFTER a
    successful post (never in preview mode). Deduplicates on
    (phase, event_date, asset, horizon).
    """
    if not pattern:
        return
    entries = _load()
    key = (pattern["phase"], pattern["event_date"],
           pattern["asset"], pattern["horizon"])
    for e in entries:
        if (e["phase"], e["event_date"], e["asset"], e["horizon"]) == key:
            return  # already logged
    pattern = dict(pattern)
    pattern["status"] = "pending"
    pattern["logged_at"] = datetime.now().isoformat()
    entries.append(pattern)
    _save(entries)
    print(f"  Scoreboard: tracking {pattern['direction']} {pattern['asset']}, "
          f"{pattern['horizon']} ({pattern['event_date']}).")


def _realized_return(ticker, event_date, tdays):
    """
    Realized % return for the pattern window. Entry = close of the first
    trading day on/after the event date; exit = close `tdays` trading days
    later. For 'day of' (tdays=0): prior close -> event-day close.
    Returns None if prices are unavailable or the window hasn't completed.
    """
    cfg_start = None
    for c in md.ASSETS.values():
        if c["ticker"] == ticker:
            cfg_start = c["start"]
            break
    if cfg_start is None:
        return None
    prices = md._download_prices(ticker, cfg_start)
    if prices is None:
        return None
    t = md._find_trading_day_on_or_after(prices, date.fromisoformat(event_date))
    if t is None:
        return None
    idx = prices.index.get_loc(t)
    closes = prices["Close"]
    if tdays == 0:
        if idx < 1:
            return None
        p0, p1 = float(closes.iloc[idx - 1]), float(closes.iloc[idx])
        entry_ts = prices.index[idx - 1]
    else:
        if idx + tdays >= len(prices):
            return None  # window not complete yet
        p0, p1 = float(closes.iloc[idx]), float(closes.iloc[idx + tdays])
        entry_ts = prices.index[idx]
    if p0 <= 0:
        return None
    return {"pct": round((p1 / p0 - 1) * 100, 2),
            "entry_price": round(p0, 4), "exit_price": round(p1, 4),
            "entry_date": entry_ts.strftime("%b %d")}


def _realized_between(ticker, start_iso, end_iso):
    """Entry = close of first trading day on/after start; exit = close of
    first trading day on/after end. Returns same dict as _realized_return,
    or None if the exit day hasn't completed yet."""
    cfg_start = None
    for c in md.ASSETS.values():
        if c["ticker"] == ticker:
            cfg_start = c["start"]
            break
    if cfg_start is None:
        return None
    prices = md._download_prices(ticker, cfg_start)
    if prices is None:
        return None
    t1 = md._find_trading_day_on_or_after(prices, date.fromisoformat(start_iso))
    t2 = md._find_trading_day_on_or_after(prices, date.fromisoformat(end_iso))
    if t1 is None or t2 is None or t1 >= t2:
        return None
    p0 = float(prices.loc[t1]["Close"])
    p1 = float(prices.loc[t2]["Close"])
    if p0 <= 0:
        return None
    return {"pct": round((p1 / p0 - 1) * 100, 2),
            "entry_price": round(p0, 4), "exit_price": round(p1, 4),
            "entry_date": t1.strftime("%b %d")}


def grade_pending():
    """Grade every pending pattern whose waiting period has elapsed."""
    entries = _load()
    changed = False
    today = date.today()
    for e in entries:
        if e.get("status") != "pending":
            continue
        h = HORIZONS.get(e["horizon"])
        if h is None:
            continue
        ev_date = date.fromisoformat(e["event_date"])
        if today < ev_date + timedelta(days=h["wait_cal"]):
            continue  # too early to grade
        ticker = _NAME_TO_TICKER.get(e["asset"])
        if ticker is None:
            continue
        if "cycle_target" in h:
            exit_iso = _cycle_exit_date(e["event_date"], e["phase"],
                                        h["cycle_target"]).isoformat()
            result = _realized_between(ticker, e["event_date"], exit_iso)
        else:
            result = _realized_return(ticker, e["event_date"], h["tdays"])
        if result is None:
            continue
        realized = result["pct"]
        paid = realized > 0 if e["direction"] == "Long" else realized < 0
        e["status"] = "graded"
        e["realized"] = realized
        e["entry_price"] = result["entry_price"]
        e["exit_price"] = result["exit_price"]
        e["entry_date"] = result["entry_date"]
        e["paid"] = bool(paid)
        e["graded_at"] = datetime.now().isoformat()
        changed = True
    if changed:
        _save(entries)
    return entries


def scoreboard_lines(max_recent=1):
    """
    Lines for the post: the most recently graded pattern's result plus the
    running record. Empty list if nothing has been graded yet.
    """
    entries = grade_pending()
    graded = [e for e in entries if e.get("status") == "graded"]
    if not graded:
        return []
    graded.sort(key=lambda e: (e["event_date"], e.get("graded_at", "")))
    lines = []
    def _fp(p):
        if p is None:
            return "n/a"
        if p >= 1000:
            return f"{p:,.0f}"
        if p >= 10:
            return f"{p:,.2f}"
        return f"{p:.4f}"

    for e in graded[-max_recent:]:
        verdict = "pattern paid" if e["paid"] else "pattern failed"
        if e.get("entry_price") is not None:
            lines.append(
                f"Last tracked pattern — {e['direction']} {e['asset']}, "
                f"{e['horizon']} after the {e['event_date']} "
                f"{e['phase'].lower()}: entry {_fp(e['entry_price'])} "
                f"({e.get('entry_date', 'phase-day')} close) → exit "
                f"{_fp(e['exit_price'])} ({e['realized']:+.2f}%) — {verdict}."
            )
        else:
            lines.append(
                f"Last tracked pattern — {e['direction']} {e['asset']}, "
                f"{e['horizon']} after the {e['event_date']} "
                f"{e['phase'].lower()}: actual {e['realized']:+.2f}% — {verdict}."
            )
    wins = sum(1 for e in graded if e["paid"])
    losses = len(graded) - wins
    pct = round(100 * wins / len(graded))
    lines.append(f"Running record since tracking began: {wins}-{losses} "
                 f"({pct}% paid). We publish losses too.")
    return lines


if __name__ == "__main__":
    print("Pattern log:")
    for e in grade_pending():
        print(" ", e)
    print("\nScoreboard lines:")
    for line in scoreboard_lines():
        print(" ", line)
