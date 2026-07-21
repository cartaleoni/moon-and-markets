"""
audit_50.py — Full-pipeline audit of the bot's output.

1. Generates realistic synthetic price data (fat tails, vol clustering) with
   ZERO lunar signal by construction, and patches it into market_data.
2. Renders a message for every real lunar event in 2026 (~50 events, computed
   with ephem) — covering weekends, DST boundaries, retrograde/eclipse windows,
   and macro-confluence dates.
3. Runs ~20 automated checks per message (formatting, HTML validity, numeric
   sanity, label honesty, internal consistency).
4. False-positive analysis: because the data has no lunar signal, every
   "statistically notable" claim is a false positive. Measured across
   5 independent random seeds x 4 phases.

This tests the PIPELINE. Real-data accuracy is verified on the user's machine
with `python send_to_telegram.py --preview`.
"""

import os
import re
import numpy as np
import pandas as pd
from datetime import datetime, timezone
import ephem

import market_data as md
import message_generator as mg

RESULTS = {"checks": 0, "failures": []}


def check(msg_id, name, cond, detail=""):
    RESULTS["checks"] += 1
    if not cond:
        RESULTS["failures"].append(f"[{msg_id}] {name} {detail}")


# ── 1. Synthetic data with NO lunar signal ──────────────────────────────

ASSET_PARAMS = {
    "^GSPC":    {"start": "1950-01-01", "mu": 0.00033, "vol": 0.0095, "p0": 17.0},
    "^IXIC":    {"start": "1971-02-05", "mu": 0.00040, "vol": 0.0125, "p0": 100.0},
    "GC=F":     {"start": "2000-08-30", "mu": 0.00035, "vol": 0.0105, "p0": 270.0},
    "DX-Y.NYB": {"start": "2000-01-01", "mu": 0.00001, "vol": 0.0045, "p0": 100.0},
    "BTC-USD":  {"start": "2014-09-17", "mu": 0.00180, "vol": 0.0380, "p0": 450.0},
    "ETH-USD":  {"start": "2017-11-09", "mu": 0.00150, "vol": 0.0480, "p0": 300.0},
}


def make_synthetic(ticker, seed):
    p = ASSET_PARAMS[ticker]
    rng = np.random.default_rng(seed * 1000 + abs(hash(ticker)) % 997)
    if ticker in ("BTC-USD", "ETH-USD"):
        idx = pd.date_range(p["start"], datetime.now().strftime("%Y-%m-%d"))
    else:
        idx = pd.bdate_range(p["start"], datetime.now().strftime("%Y-%m-%d"))
    n = len(idx)
    # Vol clustering + fat tails (student-t), no calendar/lunar dependence at all
    vol = np.empty(n)
    vol[0] = p["vol"]
    shocks = rng.standard_t(df=4, size=n) / np.sqrt(2.0)  # unit-ish variance
    for i in range(1, n):
        vol[i] = 0.94 * vol[i - 1] + 0.06 * p["vol"] * (1 + 0.5 * abs(shocks[i - 1]))
    rets = p["mu"] + vol * shocks
    prices = p["p0"] * np.cumprod(1 + np.clip(rets, -0.5, 1.0))
    return pd.DataFrame({"Close": prices}, index=idx)


def patch_downloads(seed):
    md._PRICE_CACHE.clear()
    if os.path.exists(md.CACHE_FILE):
        os.remove(md.CACHE_FILE)
    md._download_prices = lambda ticker, start, _s=seed: (
        md._PRICE_CACHE.setdefault(ticker, make_synthetic(ticker, _s)))


# ── 2. All real 2026 lunar events via ephem ─────────────────────────────

def all_2026_events():
    events = []
    for func, name in [(ephem.next_new_moon, "New Moon"),
                       (ephem.next_full_moon, "Full Moon"),
                       (ephem.next_first_quarter_moon, "First Quarter"),
                       (ephem.next_last_quarter_moon, "Last Quarter")]:
        cur = ephem.Date("2026/1/1")
        while True:
            d = func(cur)
            dt = ephem.Date(d).datetime().replace(tzinfo=timezone.utc)
            if dt.year > 2026:
                break
            events.append({"phase": name, "datetime_utc": dt})
            cur = d + 20
    events.sort(key=lambda e: e["datetime_utc"])
    return events


# ── 3. Per-message checks ───────────────────────────────────────────────

TAG_RE = re.compile(r"</?[bi]>")
BAD_ENTITY_RE = re.compile(r"&(?!amp;|lt;|gt;|#)")


def audit_text(msg_id, post, event):
    check(msg_id, "post generated", post is not None)
    if post is None:
        return
    check(msg_id, "under 4096 chars", len(post) < 4096, f"len={len(post)}")
    check(msg_id, "over 400 chars (not empty shell)", len(post) > 400, f"len={len(post)}")
    scrub = post.lower().replace("financial", "").replace("@moonandmarkets", "")
    check(msg_id, "no NaN", "nan" not in scrub)
    check(msg_id, "no literal None", "None" not in post)
    check(msg_id, "no inf", " inf" not in post)
    # HTML validity for Telegram parse_mode=HTML
    check(msg_id, "balanced <b> tags", post.count("<b>") == post.count("</b>"))
    check(msg_id, "balanced <i> tags", post.count("<i>") == post.count("</i>"))
    stripped = TAG_RE.sub("", post)
    bad = BAD_ENTITY_RE.findall(stripped)
    check(msg_id, "no unescaped & (Telegram parse killer)", not bad,
          f"{len(bad)} raw '&' found")
    check(msg_id, "no other < or > outside tags",
          "<" not in stripped.replace("&lt;", "") and ">" not in stripped.replace("&gt;", ""))
    # Content
    check(msg_id, "title matches phase", event["phase"].upper() in post.split("\n")[0])
    check(msg_id, "disclaimer present", "Not financial advice" in post)
    check(msg_id, "handle present", "@moonandmarkets" in post)
    check(msg_id, "no leading-zero dates", not re.search(r"[A-Z][a-z]+ 0\d", post))
    check(msg_id, "EST/EDT label present", (" EST" in post) or (" EDT" in post))
    check(msg_id, "top pattern section", "Top historical pattern" in post)
    check(msg_id, "history check section", "History check" in post)
    check(msg_id, "cycle trades section", "Cycle trades" in post)
    if "<b>Trade:</b>" in post:
        check(msg_id, "top pattern has EV readout", "/trade" in post and "on random days" in post)
        check(msg_id, "historical framing explicit", "not a forecast" in post)
        check(msg_id, "trade card with explicit enter/exit", "Enter:" in post and "Exit:" in post and "Last close" in post)
    # honesty: every pattern line must carry a plain-english verdict
    for line in post.split("\n"):
        if line.startswith("\u2022 Long ") or line.startswith("\u2022 Fade") \
                or "verdict:" in line:
            check(msg_id, "pattern line has chance verdict", "chance" in line, line[:70])


def audit_data(msg_id, stats):
    if stats is None:
        return
    for key, a in stats["assets"].items():
        for wname in ["day_of", "day_after"]:
            s = a[wname]
            check(msg_id, f"{key}.{wname} edge consistent",
                  abs(s["edge"] - (s["avg_return"] - s["baseline_avg"])) < 0.011,
                  f"{s['edge']} vs {s['avg_return']}-{s['baseline_avg']}")
            check(msg_id, f"{key}.{wname} significant iff |t|>=2",
                  s["significant"] == (abs(s["t_stat"]) >= 2.0))
            check(msg_id, f"{key}.{wname} win in range",
                  0 <= s["pct_positive"] <= 100)
            check(msg_id, f"{key}.{wname} count>0", s["count"] > 0)
            if s.get("avg_win") is not None:
                check(msg_id, f"{key}.{wname} avg_win>0", s["avg_win"] > 0)
            if s.get("avg_loss") is not None:
                check(msg_id, f"{key}.{wname} avg_loss<0", s["avg_loss"] < 0)
            if s.get("avg_win") is not None and s.get("avg_loss") is not None and s["count"] > 0:
                recon = (s["pct_positive"] / 100) * s["avg_win"] + \
                        ((100 - s["pct_positive"]) / 100) * s["avg_loss"]
                check(msg_id, f"{key}.{wname} EV identity ~holds",
                      abs(recon - s["avg_return"]) < 0.30,
                      f"recon={recon:.2f} vs avg={s['avg_return']}")
        for label, f in a["forward"].items():
            check(msg_id, f"{key} fwd {label} count>50", f["count"] > 50)
            check(msg_id, f"{key} fwd {label} best>=avg>=worst",
                  f["best"] >= f["avg_return"] >= f["worst"])
        p = a.get("path_2w")
        if p:
            check(msg_id, f"{key} path best>=0>=worst",
                  p["avg_best"] >= 0 >= p["avg_worst"],
                  f"{p['avg_best']}/{p['avg_worst']}")
        su = a.get("setup")
        if su:
            check(msg_id, f"{key} setup n>=20", su["n"] >= 20)
        check(msg_id, f"{key} last_close positive", a.get("last_close", 0) > 0)
        cyc = a.get("cycle")
        if cyc:
            for wname in ("half", "full"):
                w = cyc[wname]
                check(msg_id, f"{key} cycle {wname} runup>=drawdown",
                      w["avg_runup"] >= w["avg_drawdown"])
                check(msg_id, f"{key} cycle {wname} n>50", w["count"] > 50)
    for c in stats.get("playbook", []):
        check(msg_id, "playbook direction matches edge sign",
              (c["edge"] > 0) == (c["direction"] == "Long"))
        check(msg_id, "playbook n>=30", c["n"] >= 30)
    # movers sorted descending
    mv = [m[1] for m in stats["movers"]]
    check(msg_id, "movers sorted desc", mv == sorted(mv, reverse=True))


# ── 4. Run ──────────────────────────────────────────────────────────────

def run():
    print("Generating all 2026 lunar events...")
    events = all_2026_events()
    print(f"  {len(events)} events found.\n")

    # --- Message rendering audit on seed 0 ---
    patch_downloads(seed=0)
    playbook_trades = []
    notable_msgs = 0
    lengths = []
    print("Rendering + auditing messages (seed 0)...")
    phase_stats = {}
    for i, ev in enumerate(events):
        msg_id = f"{i:02d}-{ev['phase'][:4]}-{ev['datetime_utc'].date()}"
        post = mg.generate_post(ev)
        audit_text(msg_id, post, ev)
        if post:
            lengths.append(len(post))
            if "statistically notable" in post:
                notable_msgs += 1
        if ev["phase"] not in phase_stats:
            phase_stats[ev["phase"]] = md.compute_phase_stats(ev["phase"])
        audit_data(msg_id, phase_stats[ev["phase"]])
        for c in (phase_stats[ev["phase"]] or {}).get("playbook", [])[:1]:
            playbook_trades.append((ev["phase"], c["direction"], c["asset"],
                                    c["horizon"], c["t"], c["significant"]))

    # --- False-positive analysis across 5 independent seeds ---
    print("\nFalse-positive analysis (5 seeds x 4 phases, no signal in data)...")
    fp_notable, combos_scanned = 0, 0
    for seed in range(1, 6):
        patch_downloads(seed)
        for phase in ["New Moon", "Full Moon", "First Quarter", "Last Quarter"]:
            stats = md.compute_phase_stats(phase)
            if stats is None:
                continue
            for key, a in stats["assets"].items():
                pool = [a["day_of"], a["day_after"]] + list(a["forward"].values())
                for s in pool:
                    combos_scanned += 1
                    if s["significant"]:
                        fp_notable += 1

    # ── Report ──────────────────────────────────────────────────────────
    print("\n" + "=" * 64)
    print("AUDIT REPORT")
    print("=" * 64)
    print(f"Messages rendered:        {len(events)}")
    print(f"Automated checks run:     {RESULTS['checks']}")
    print(f"Failures:                 {len(RESULTS['failures'])}")
    for f in RESULTS["failures"][:40]:
        print(f"  FAIL {f}")
    if len(RESULTS["failures"]) > 40:
        print(f"  ... and {len(RESULTS['failures']) - 40} more")
    if lengths:
        print(f"Message length:           min {min(lengths)} / avg {sum(lengths)//len(lengths)} / max {max(lengths)} (limit 4096)")
    print(f"Msgs containing a 'statistically notable' claim: {notable_msgs}/{len(events)}")
    print()
    print("Top playbook 'trade' per phase (dedup):")
    for t in sorted(set(playbook_trades)):
        print(f"  {t[0]:14s} -> {t[1]} {t[2]}, {t[3]} (t={t[4]}, notable={t[5]})")
    print()
    exp = combos_scanned * 0.05
    print(f"FALSE-POSITIVE TEST (data contains ZERO lunar signal):")
    print(f"  Stat combos scanned:    {combos_scanned}")
    print(f"  Flagged 'notable':      {fp_notable}  (expected by pure chance ~{exp:.0f} at |t|>=2)")
    print(f"  -> every one of these is a false positive; the playbook caveat line")
    print(f"     exists precisely because of this multiple-comparisons effect.")
    print("=" * 64)
    print("VERDICT:", "PASS" if not RESULTS["failures"] else "FAIL")
    return len(RESULTS["failures"])


if __name__ == "__main__":
    raise SystemExit(1 if run() else 0)
