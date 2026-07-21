"""
test_logic.py — Offline tests for the v2 statistics logic.
Feeds a controlled synthetic price series directly into the internal math
functions to verify they compute what we expect. (This does NOT enable any
fake-data posting; it's a developer test only.)
Run: python test_logic.py
"""
import math
import pandas as pd
import numpy as np
from datetime import date, datetime, timezone

import market_data as md
import message_generator as mg

failures = []

def check(name, cond, detail=""):
    status = "PASS" if cond else "FAIL"
    print(f"[{status}] {name} {detail}")
    if not cond:
        failures.append(name)

# ── 1. Build a controlled price series ──────────────────────────────────
# Business days for 3 years, price grows +0.1% per day exactly.
dates = pd.bdate_range("2020-01-01", "2022-12-31")
prices = 100 * np.cumprod(np.full(len(dates), 1.001))
df = pd.DataFrame({"Close": prices}, index=dates)

pop = md._all_daily_returns_pct(df)
check("baseline avg ~ +0.10%", abs(md._mean(pop) - 0.1) < 1e-6, f"got {md._mean(pop):.6f}")

# ── 2. Phase-day returns on known dates ─────────────────────────────────
phase_dates = [date(2020, 6, 10), date(2021, 3, 13)]  # a Wed and a Saturday
do, da = md._phase_day_returns(df, phase_dates)
check("2 day-of returns computed", len(do) == 2)
check("day-of return equals +0.10%", all(abs(r - 0.1) < 1e-6 for r in do))

# ── 3. Edge and t-stat: identical distribution -> edge ~0, not significant
rng = np.random.default_rng(7)
noisy_pop = list(rng.normal(0.1, 1.0, 5000))
same_sample = list(rng.choice(noisy_pop, 60))
stats = md._window_stats(same_sample, noisy_pop)
check("edge ~ 0 when sample drawn from baseline", abs(stats["edge"]) < 0.35, f"edge={stats['edge']}")
check("not significant when no real difference", not stats["significant"], f"t={stats['t_stat']}")

# A genuinely different sample -> significant
big_sample = [1.0 + 0.01 * i for i in range(50)]  # ~+1.25% avg vs +0.1% baseline
stats2 = md._window_stats(big_sample, pop)
check("large edge detected", stats2["edge"] > 0.9, f"edge={stats2['edge']}")
check("flagged significant (|t|>=2)", stats2["significant"], f"t={stats2['t_stat']}")

# ── 4. Median robust to outliers ────────────────────────────────────────
check("median ignores outlier", md._median([0.1, 0.1, 0.1, 50.0]) == 0.1)

# ── 5. Abs-move / vol ratio ─────────────────────────────────────────────
a, b, r = md._abs_move_stats([2.0, -2.0], [1.0, -1.0])
check("abs move avg = 2.0", a == 2.0)
check("vol ratio = 2.0x", r == 2.0)

# ── 6. Half-cycle math on a rigged series ───────────────────────────────
# Price doubles between 'new' and 'full', halves between 'full' and 'new'.
seg_dates = pd.bdate_range("2020-01-01", "2020-06-30")
p = []
price = 100.0
news =  [date(2020, 1, 6), date(2020, 2, 3), date(2020, 3, 2)]
fulls = [date(2020, 1, 20), date(2020, 2, 17), date(2020, 3, 16)]
# Build a step series: +100% at each full date, -50% at each new date after
vals = {}
price = 100.0
for d in seg_dates:
    dd = d.date()
    if dd in fulls:
        price *= 2
    if dd in news and dd != news[0]:
        price *= 0.5
    vals[d] = price
df2 = pd.DataFrame({"Close": [vals[d] for d in seg_dates]}, index=seg_dates)
hc = md._half_cycle_stats(df2, news, fulls)
check("new->full avg = +100%", abs(hc["new_to_full_avg"] - 100.0) < 1.0, f"got {hc['new_to_full_avg']}")
check("full->new avg = -50%", abs(hc["full_to_new_avg"] + 50.0) < 1.0, f"got {hc['full_to_new_avg']}")
check("strategy compounds only new->full", hc["strategy_total"] > 500, f"got {hc['strategy_total']}")

# ── 7. Macro confluence rule ────────────────────────────────────────────
hits = md.get_macro_confluence(date(2026, 3, 17), days=2)  # FOMC decision is Mar 18
check("FOMC flagged within 2 days", any("FOMC" in h for h in hits), str(hits))
hits_far = md.get_macro_confluence(date(2026, 3, 25), days=2)
check("no FOMC flag 7 days away", not any("FOMC" in h for h in hits_far))

# ── 8. Calendar coverage warning ────────────────────────────────────────
check("2026 covered", md.check_calendar_coverage(date(2026, 5, 1)))
print("(the warning box below is expected — testing the 2027 rot-check)")
check("2027 triggers warning", not md.check_calendar_coverage(date(2027, 1, 5)))

# ── 9. Eastern time conversion ──────────────────────────────────────────
est, lbl = mg._utc_to_eastern(datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc))
check("January is EST (UTC-5)", lbl == "EST" and est.hour == 7)
edt, lbl2 = mg._utc_to_eastern(datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc))
check("July is EDT (UTC-4)", lbl2 == "EDT" and edt.hour == 8)

# ── 10. Full message render with stubbed v3 stats ───────────────────────
def W(avg, base, edge, t, sig, win, n, best=None, bd=None, worst=None, wd=None):
    return {"avg_return": avg, "median_return": avg, "pct_positive": win, "count": n,
            "baseline_avg": base, "edge": edge, "t_stat": t, "significant": sig,
            "best": best, "best_date": bd, "worst": worst, "worst_date": wd,
            "median_abs": round(abs(avg) + 1.0, 1),
            "avg_win": round(abs(avg) + 1.5, 2), "avg_loss": round(-abs(avg) - 1.2, 2)}

fake_stats = {
 "assets": {
  "sp500": {"name": "S&P 500", "start_year": 1950,
    "last_close": 6845.22, "last_close_date": "Jul 21",
    "day_of": W(0.02, 0.03, -0.01, -0.3, False, 53, 938),
    "day_after": W(0.01, 0.03, -0.02, -0.5, False, 52, 938),
    "abs_move": 0.66, "baseline_abs_move": 0.65, "vol_ratio": 1.02,
    "forward": {
      "1 week": W(0.21, 0.17, 0.04, 0.4, False, 58, 936, 13.7, "Nov 2008", -18.2, "Oct 1987"),
      "2 weeks": W(0.39, 0.34, 0.05, 0.3, False, 59, 934, 16.1, "Oct 1974", -22.4, "Oct 1987"),
      "1 month": W(0.74, 0.71, 0.03, 0.2, False, 61, 930, 21.0, "Oct 1974", -26.8, "Oct 1987")},
    "path_2w": {"avg_best": 1.4, "avg_worst": -1.3, "n": 934},
    "setup": {"current_setup": 1.2, "setup_dir": "up", "fwd_avg": 0.12, "fwd_win": 56, "n": 512},
    "recent": {"k": 10, "up": 7, "avg": 0.6},
    "cycle": {"half": dict(W(0.34, 0.41, -0.07, -0.4, False, 56, 930), label="to next new moon", avg_runup=1.9, avg_drawdown=-1.6),
              "full": dict(W(0.71, 0.79, -0.08, -0.3, False, 58, 928), label="full cycle", avg_runup=2.8, avg_drawdown=-2.4)}},
  "btc": {"name": "Bitcoin", "start_year": 2014,
    "last_close": 67432.10, "last_close_date": "Jul 21",
    "day_of": W(0.31, 0.18, 0.13, 0.5, False, 51, 140),
    "day_after": W(-0.42, 0.18, -0.60, -2.1, True, 46, 140),
    "abs_move": 2.9, "baseline_abs_move": 2.6, "vol_ratio": 1.12,
    "forward": {
      "1 week": W(1.4, 1.1, 0.3, 0.3, False, 54, 139, 32.0, "Dec 2017", -33.0, "Mar 2020"),
      "2 weeks": W(3.1, 2.2, 0.9, 0.6, False, 57, 138, 61.0, "Dec 2017", -41.0, "Nov 2018"),
      "1 month": W(5.8, 4.6, 1.2, 0.5, False, 59, 136, 98.0, "Dec 2017", -49.0, "Nov 2018")},
    "path_2w": {"avg_best": 5.2, "avg_worst": -4.8, "n": 138},
    "setup": {"current_setup": -3.4, "setup_dir": "down", "fwd_avg": 2.1, "fwd_win": 60, "n": 64},
    "recent": {"k": 10, "up": 6, "avg": 1.9},
    "cycle": {"half": dict(W(2.4, 1.9, 0.5, 0.4, False, 55, 138), label="to next new moon", avg_runup=6.1, avg_drawdown=-5.0),
              "full": dict(W(4.2, 3.9, 0.3, 0.2, False, 56, 136), label="full cycle", avg_runup=9.3, avg_drawdown=-7.2)}},
 },
 "movers": [["Ethereum", 3.6, 1.08], ["Bitcoin", 2.9, 1.12], ["Nasdaq", 0.95, 1.02],
            ["Gold", 0.8, 0.98], ["S&P 500", 0.66, 1.02], ["Dollar Index", 0.32, 0.95]],
 "half_cycle": {
   "sp500": {"name": "S&P 500", "start_year": 1950,
    "last_close": 6845.22, "last_close_date": "Jul 21", "new_to_full_avg": 0.41,
             "full_to_new_avg": 0.22, "n_halves": 939, "strategy_total": 4200, "buy_hold_total": 26000},
   "btc": {"name": "Bitcoin", "start_year": 2014,
    "last_close": 67432.10, "last_close_date": "Jul 21", "new_to_full_avg": 2.1,
           "full_to_new_avg": 3.4, "n_halves": 139, "strategy_total": 1800, "buy_hold_total": 24000}},
 "playbook": [
   {"asset": "Bitcoin", "horizon": "day after", "direction": "Fade/short", "avg": -0.42,
    "baseline": 0.18, "edge": -0.60, "win": 46, "n": 140, "t": -2.1, "significant": True,
    "avg_win": 2.1, "avg_loss": -2.6},
   {"asset": "Ethereum", "horizon": "2 weeks", "direction": "Long", "avg": 4.5,
    "baseline": 2.9, "edge": 1.6, "win": 58, "n": 108, "t": 0.9, "significant": False,
    "avg_win": 11.0, "avg_loss": -5.2},
   {"asset": "S&P 500", "horizon": "1 week", "direction": "Long", "avg": 0.21,
    "baseline": 0.17, "edge": 0.04, "win": 58, "n": 936, "t": 0.4, "significant": False,
    "avg_win": 1.4, "avg_loss": -1.5}],
 "playbook_scanned": 30,
}
md.compute_phase_stats = lambda phase: fake_stats  # stub for render test only
event = {"phase": "Full Moon", "datetime_utc": datetime(2026, 3, 3, 11, 38, tzinfo=timezone.utc)}
post = mg.generate_post(event)
check("post generated", post is not None)
check("post under Telegram 4096 limit", post is not None and len(post) < 4096, f"len={len(post) if post else 0}")
check("top pattern section", "Top historical pattern" in post)
check("trade line explicit", "<b>Trade:</b>" in post)
check("setup section present", "Setup</b>" in post)
check("history check present", "History check" in post)
check("typical week present", "Typical week after" in post)
check("recency line present", "Last 10 full moons" in post)
check("risk present", "2-week risk" in post and "worst" in post)
check("multiple-comparisons caveat", "luck alone" in post)
check("plain-english verdicts", "chance" in post)
check("cycle trades section", "Cycle trades" in post)
check("cycle ride/drawdown shown", "avg ride" in post and "drawdown" in post)
check("cycle header shows next events", "new moon" in post.lower() and "full moon" in post.lower())
check("EV readout present", "Hist. EV" in post and "/trade" in post)
check("random-day yardstick present", "on random days" in post)
check("R:R present in top pattern", "R:R" in post)
check("not-a-forecast wording", "not a forecast" in post)
check("trade card enter line", "Enter:" in post)
check("trade card exit line", "Exit:" in post)
check("explicit direction caps", ("LONG" in post) or ("SHORT" in post))
check("reference uses last close", "Last close" in post)
check("also-screened windows explicit", "[phase-day close" in post or "[prior close" in post)
check("phase emoji in title", post.startswith("\U0001F311") or post[0] in "\U0001F311\U0001F315\U0001F313\U0001F317")
check("disclaimer present", "Not financial advice" in post)

print()
print("=" * 60)
print("SAMPLE RENDERED POST:")
print("=" * 60)
print(post)
print("=" * 60)
print(f"\n{'ALL TESTS PASSED' if not failures else 'FAILURES: ' + str(failures)}")
