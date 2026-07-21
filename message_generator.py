"""
message_generator.py — Generates HTML-formatted Telegram posts from lunar event data.

v3 layout, built for traders:
  1. Setup into this phase (current market condition + how similar setups resolved)
  2. Forward returns table (1wk / 2wk / 1mo after the phase, vs baseline)
  3. Historical playbook (strongest asset x timeframe combos, ranked by t-stat)
  4. Typical path + best/worst instances ever (for targets/stops context)
  5. Movers, half-cycle, macro confluence, upcoming, disclaimer

Every number from real yfinance data — the bot refuses to post if downloads fail.
Honesty rule: every edge is labeled "no edge" / "within normal noise" /
"statistically notable" based on a Welch t-test.
"""

import market_data

LAST_PATTERN = None

from datetime import datetime, timedelta, timezone


def _utc_to_eastern(dt_utc):
    """
    Convert a UTC datetime to Eastern time.
    US DST: Second Sunday of March 2 AM to First Sunday of November 2 AM.
    Returns (eastern_datetime, tz_label).
    """
    year = dt_utc.year
    mar1 = datetime(year, 3, 1, tzinfo=timezone.utc)
    days_to_sunday = (6 - mar1.weekday()) % 7
    second_sunday = 1 + days_to_sunday + 7
    dst_start = datetime(year, 3, second_sunday, 7, 0, tzinfo=timezone.utc)

    nov1 = datetime(year, 11, 1, tzinfo=timezone.utc)
    days_to_sunday_nov = (6 - nov1.weekday()) % 7
    first_sunday = 1 + days_to_sunday_nov
    dst_end = datetime(year, 11, first_sunday, 6, 0, tzinfo=timezone.utc)

    if dst_start <= dt_utc < dst_end:
        return dt_utc + timedelta(hours=-4), "EDT"
    return dt_utc + timedelta(hours=-5), "EST"


def _format_time_eastern(dt_utc):
    eastern_dt, tz_label = _utc_to_eastern(dt_utc)
    hour, minute = eastern_dt.hour, eastern_dt.minute
    ampm = "AM" if hour < 12 else "PM"
    if hour == 0:
        hour = 12
    elif hour > 12:
        hour -= 12
    return f"{hour}:{minute:02d} {ampm} {tz_label}"


def _format_date_eastern(dt_utc):
    eastern_dt, _ = _utc_to_eastern(dt_utc)
    return f"{eastern_dt.strftime('%B')} {eastern_dt.day}"


def _esc(text):
    """Escape &, <, > for Telegram HTML parse_mode. Unescaped '&' in names
    like 'S&P 500' can make Telegram reject the whole message."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _fmt_price(p):
    """Format a price sensibly across asset classes (no currency symbol,
    since indexes and FX aren't dollar prices): 67,432 / 24.18 / 1.0842."""
    if p is None:
        return "n/a"
    if p >= 1000:
        return f"{p:,.0f}"
    if p >= 10:
        return f"{p:,.2f}"
    return f"{p:.4f}"


def _trade_reference_line(c, e, asset_info, phase_date_str):
    """
    Concrete reference levels for the top pattern. Mathematically consistent
    with the historical stats: the pattern's TRUE entry is the phase-day
    close (that is exactly how every historical sample was measured), which
    doesn't exist yet at posting time — so we anchor indicative levels to the
    last close and say so explicitly.
      favorable level = last_close moved by history's avg winner
      adverse level   = last_close moved by history's avg loser
    (direction-aware: for a short, the favorable level is BELOW last close)
    """
    last = asset_info.get("last_close")
    if last is None or e["avg_win"] is None or e["avg_loss"] is None:
        return None
    is_long = (c["direction"] == "Long")
    fav_pct = e["avg_win"] if is_long else -e["avg_win"]
    adv_pct = e["avg_loss"] if is_long else -e["avg_loss"]
    fav_level = last * (1 + fav_pct / 100)
    adv_level = last * (1 + adv_pct / 100)
    return (
        f"- Trade reference: pattern entry = {_esc(c['asset'])} close on "
        f"{phase_date_str} (last close {_fmt_price(last)}, "
        f"{asset_info.get('last_close_date', '')}). From that entry, history's "
        f"avg winner exited near {_fmt_price(fav_level)} ({fav_pct:+.2f}%), "
        f"avg loser near {_fmt_price(adv_level)} ({adv_pct:+.2f}%), "
        f"over {c['horizon']}."
    )


def _min_material_edge(horizon_label):
    """
    Minimum edge (percentage points) a pattern must clear to count as
    tradeable, scaled to the holding period. A statistically clean but
    tiny edge (e.g. +0.07% on a day trade) is noise a trader can't monetize
    after costs, so it is NEVER labeled 'notable' regardless of t-stat.
    """
    label = (horizon_label or "").lower()
    if "day" in label:      # day-of / day-after
        return 0.50
    if "1 week" in label:
        return 0.75
    if "2 week" in label:
        return 1.00
    if "1 month" in label:
        return 1.50
    return 0.50             # default / half-cycle etc.


def _is_notable(stats_or_edge, horizon_label, significant):
    """
    A pattern is 'notable' only if it clears BOTH bars:
      1. statistical: the Welch t-test flagged it (|t| >= 2)
      2. economic:    |edge| >= the period-scaled materiality floor
    `stats_or_edge` may be a stats dict or a raw edge float.
    """
    if not significant:
        return False
    edge = stats_or_edge["edge"] if isinstance(stats_or_edge, dict) else stats_or_edge
    return abs(edge) >= _min_material_edge(horizon_label)


def _edge_label(stats, horizon_label=None):
    """
    Deterministic honesty rules:
      n < 30                                   -> "sample too small"
      passes BOTH stat + materiality bars      -> "statistically notable"
      |edge| <= max(0.02, 5% of |baseline|)    -> "no edge" (scale-aware)
      otherwise                                -> "within normal noise"
    """
    if stats["count"] == 0:
        return "no data"
    if stats["count"] < 30:
        return f"sample too small (n={stats['count']})"
    if _is_notable(stats, horizon_label, stats["significant"]):
        return "statistically notable"
    if abs(stats["edge"]) <= max(0.02, 0.05 * abs(stats["baseline_avg"])):
        return "no edge"
    return "within normal noise"


def _trade_ev(c):
    """
    Deterministic expected-value decomposition for a playbook pattern.

    Long:        EV = avg return;  win% = pct_positive;
                 avg_win/avg_loss as stored.
    Fade/short:  EV = -avg return; win% = 100 - pct_positive;
                 winners are the sample's down moves, losers its up moves.
    baseline_ev = the EV of the same directional trade on random days
                 (the honest yardstick: BTC longs are +EV on ANY day).

    Returns dict: ev, baseline_ev, win_pct, avg_win, avg_loss, rr (reward:risk),
    ev_positive, beats_random, short_trap (True when a short "beats random"
    but still loses money in absolute terms).
    """
    is_long = (c["direction"] == "Long")
    if is_long:
        ev = c["avg"]
        baseline_ev = c["baseline"]
        win_pct = c["win"]
        avg_win, avg_loss = c.get("avg_win"), c.get("avg_loss")
    else:
        ev = -c["avg"]
        baseline_ev = -c["baseline"]
        win_pct = 100 - c["win"]
        # a short's winners are the sample's negative returns and vice versa
        aw, al = c.get("avg_loss"), c.get("avg_win")
        avg_win = -aw if aw is not None else None
        avg_loss = -al if al is not None else None
    rr = None
    if avg_win is not None and avg_loss is not None and avg_loss != 0:
        rr = round(avg_win / abs(avg_loss), 1)
    ev = round(ev, 2)
    baseline_ev = round(baseline_ev, 2)
    return {
        "ev": ev, "baseline_ev": baseline_ev, "win_pct": win_pct,
        "avg_win": avg_win, "avg_loss": avg_loss, "rr": rr,
        "ev_positive": ev > 0,
        "beats_random": ev > baseline_ev,
        "short_trap": (not is_long) and ev <= 0,
    }


def _ev_line(c, full=True):
    """Render the HISTORICAL EV readout for a playbook entry. The wording is
    deliberately past-tense everywhere: these are realized historical averages,
    not a forecast of the upcoming trade's expected value."""
    e = _trade_ev(c)
    sign = "+EV" if e["ev_positive"] else "-EV"
    if full and e["avg_win"] is not None and e["avg_loss"] is not None:
        core = (f"{sign} historically: {e['ev']:+.2f}%/trade "
                f"({e['win_pct']:.0f}% won avg {e['avg_win']:+.2f}%, "
                f"{100 - e['win_pct']:.0f}% lost avg {e['avg_loss']:+.2f}%"
                + (f", R:R {e['rr']}" if e["rr"] is not None else "") + ")")
    else:
        core = f"{sign} historically: {e['ev']:+.2f}%/trade"
    core += f"; random days averaged {e['baseline_ev']:+.2f}%"
    return core, e


def _fwd_line(label, s):
    """One forward-returns line: '1 week: +0.21% vs +0.17% typical (58% up)'."""
    return (f"{label}: {s['avg_return']:+.2f}% vs {s['baseline_avg']:+.2f}% typical "
            f"({s['pct_positive']:.0f}% up) — {_edge_label(s)}")


def generate_post(event):
    """
    Generate an HTML-formatted Telegram post for a lunar event.
    Returns the message string, or None if market data could not be
    computed (in which case NOTHING should be posted).
    """
    phase = event["phase"]
    dt_utc = event["datetime_utc"]

    print("  Pulling market data (this takes 10-30 seconds)...")
    stats = market_data.compute_phase_stats(phase)
    if stats is None:
        print("  ERROR: Could not compute market stats. Refusing to generate a post.")
        return None

    market_data.check_calendar_coverage(dt_utc)

    phase_lower = phase.lower()
    date_str = _format_date_eastern(dt_utc)
    time_str = _format_time_eastern(dt_utc)

    PHASE_EMOJI = {"New Moon": "\U0001F311", "Full Moon": "\U0001F315",
                   "First Quarter": "\U0001F313", "Last Quarter": "\U0001F317"}
    PHASE_HOOK = {
        "New Moon": "The waxing half begins — the side of the cycle the research has historically favored.",
        "Full Moon": "Peak lunation — the half of the cycle the research says has historically lagged starts now.",
        "First Quarter": "Halfway to full — mid-cycle check-in.",
        "Last Quarter": "The cycle winds down toward the next new moon.",
    }

    lines = []

    # ── Title + hook ──────────────────────────────────────────────────
    emoji = PHASE_EMOJI.get(phase, "")
    lines.append(f"{emoji} {phase.upper()} — {date_str} @ {time_str}".strip())
    hook = PHASE_HOOK.get(phase)
    if hook:
        lines.append(hook)
    lines.append("")

    # ── 1. Bottom line: strongest pattern + current setups ───────────
    lines.append("<b>Bottom line:</b>")
    pb = stats.get("playbook", [])
    if pb:
        c = pb[0]
        tag = ("statistically notable"
               if _is_notable(c["edge"], c["horizon"], c["significant"])
               else "within noise")
        ev_str, e = _ev_line(c, full=True)
        h = c["horizon"] if c["horizon"].startswith("day") else c["horizon"] + " after"
        lines.append(
            f"- Strongest historical pattern: {c['direction']} {_esc(c['asset'])}, "
            f"{h} — {ev_str} (n={c['n']}) — {tag}. Past stats, not a forecast."
        )
        if e["short_trap"]:
            lines.append(
                "- Caution: this short pattern only says the window is weaker "
                "than normal — actually shorting it lost money on average "
                "(and real shorts also pay borrow/funding costs)."
            )
        name_to_asset = {a["name"]: a for a in stats["assets"].values()}
        ref = _trade_reference_line(c, e, name_to_asset.get(c["asset"], {}),
                                    date_str)
        if ref:
            lines.append(ref)
    else:
        lines.append(
            "- No historical pattern cleared our statistical and size bars for "
            "this phase. That is the honest answer — trade the macro calendar instead."
        )
    for key in ("sp500", "btc"):
        a = stats["assets"].get(key)
        if not a or not a.get("setup"):
            continue
        s = a["setup"]
        lines.append(
            f"- {_esc(a['name'])} is {s['current_setup']:+.1f}% into this "
            f"{phase_lower} (as of last close); similar {s['setup_dir']}-weeks "
            f"resolved {s['fwd_avg']:+.2f}% avg over the next week "
            f"({s['fwd_win']:.0f}% up, n={s['n']})"
        )
    lines.append("")

    # ── 1b. Scoreboard: grade previously posted patterns ─────────────
    try:
        import scoreboard
        sb_lines = scoreboard.scoreboard_lines()
    except Exception as exc:
        print(f"  (scoreboard unavailable: {exc})")
        sb_lines = []
    if sb_lines:
        lines.append("<b>Scoreboard:</b>")
        lines.extend(sb_lines)
        lines.append("")

    # ── 2. Compressed verdicts: only rows that passed a test ─────────
    lines.append(f"<b>What history says after {phase_lower}s:</b>")
    for key in ("sp500", "btc"):
        a = stats["assets"].get(key)
        if not a:
            continue
        meaningful = []
        combos = [("day of", a["day_of"])] + list(a["forward"].items())
        for label, s in combos:
            if s["count"] > 0 and _edge_label(s, label) not in ("no edge", "no data"):
                if abs(s["edge"]) >= 0.10:
                    notable = _is_notable(s, label, s["significant"])
                    tag = ("notable" if notable else "noise-level")
                    meaningful.append(
                        f"{label} {s['avg_return']:+.2f}% vs "
                        f"{s['baseline_avg']:+.2f}% typical ({s['pct_positive']:.0f}% "
                        f"up) [{tag}]"
                    )
        name = _esc(a["name"])
        n_ev = a["day_of"]["count"]
        if meaningful:
            lines.append(f"{name} ({n_ev} events since {a['start_year']}): "
                         + "; ".join(meaningful))
        else:
            lines.append(
                f"{name} ({n_ev} events since {a['start_year']}): nothing "
                f"meaningful at any horizon — day-of through 1 month all look "
                f"like a normal week."
            )
    lines.append("")

    # ── 3. Expected ranges + recency ─────────────────────────────────
    range_bits, recent_bits = [], []
    for key in ("sp500", "btc"):
        a = stats["assets"].get(key)
        if not a:
            continue
        f1 = a["forward"].get("1 week")
        if f1 and f1.get("median_abs"):
            range_bits.append(f"{_esc(a['name'])} ±{f1['median_abs']}%")
        r = a.get("recent")
        if r:
            recent_bits.append(
                f"{_esc(a['name'])} up {r['up']}/{r['k']} (avg {r['avg']:+.1f}%)")
    if range_bits:
        lines.append("Expected 1-week range (median move after "
                     f"{phase_lower}s): " + ", ".join(range_bits))
    if recent_bits:
        lines.append(f"Last 10 {phase_lower}s, one week later: "
                     + "; ".join(recent_bits) + " — small sample.")
    lines.append("")

    # ── 4. Rest of the playbook + honesty caveat ─────────────────────
    if len(pb) > 1:
        lines.append("<b>Also screened:</b>")
        for i, c in enumerate(pb[1:], 2):
            tag = ("notable"
                   if _is_notable(c["edge"], c["horizon"], c["significant"])
                   else "noise-level")
            ev_str, _ = _ev_line(c, full=False)
            lines.append(
                f"{i}. {c['direction']} {_esc(c['asset'])}, {c['horizon']}: "
                f"{ev_str} (n={c['n']}) [{tag}]"
            )
    scanned = stats.get("playbook_scanned", 0)
    if scanned:
        expected_fp = max(1, round(scanned * 0.05))
        lines.append(
            f"({scanned} asset×timeframe combos screened; chance alone makes "
            f"~{expected_fp} look notable. Watchlist, not proof.)"
        )
    lines.append("")

    # ── 5. Risk map ──────────────────────────────────────────────────
    risk_lines = []
    for key in ("sp500", "btc"):
        a = stats["assets"].get(key)
        if not a:
            continue
        p = a.get("path_2w")
        f2 = a["forward"].get("2 weeks")
        if p:
            extreme = ""
            if f2 and f2.get("worst") is not None:
                extreme = f" (worst ever {f2['worst']:+.1f}%, {f2['worst_date']})"
            risk_lines.append(f"{_esc(a['name'])} avg high {p['avg_best']:+.1f}% / "
                              f"avg low {p['avg_worst']:+.1f}%{extreme}")
    if risk_lines:
        lines.append("<b>Risk map, 2 weeks out:</b> " + ". ".join(risk_lines) + ".")
        lines.append("")

    # ── 6. Unusual movers only (>=15% deviation from normal) ─────────
    unusual = [(n, m, r) for n, m, r in stats["movers"]
               if r >= 1.15 or r <= 0.85][:3]
    if unusual:
        bits = ", ".join(f"{_esc(n)} {r}x its normal day" for n, m, r in unusual)
        lines.append(f"Unusual movers on {phase_lower} days: {bits}.")
        lines.append("")

    # ── 7. Macro confluence + astro note ─────────────────────────────
    confluence = market_data.get_macro_confluence(dt_utc, days=2)
    if confluence:
        lines.append("<b>Macro:</b> " + "; ".join(confluence)
                     + " — event volatility will dominate any lunar pattern.")
    retro_active, retro_end = market_data.check_mercury_retrograde(dt_utc)
    eclipse_active = market_data.check_eclipse_season(dt_utc)
    astro = []
    if retro_active:
        astro.append(f"Mercury retrograde through {retro_end}")
    if eclipse_active:
        astro.append("eclipse season active")
    if astro:
        lines.append("Note: " + "; ".join(astro) + ".")
    if confluence or astro:
        lines.append("")

    # ── 8. Upcoming (single line) ────────────────────────────────────
    upcoming = market_data.get_upcoming_events(dt_utc, phase, window_days=30)[:4]
    if upcoming:
        lines.append("Upcoming: " + " · ".join(d for _, d in upcoming))
        lines.append("")

    # ── 9. Disclaimer ────────────────────────────────────────────────
    lines.append(
        "<i>Educational content only. Not financial advice. Historical patterns, "
        "not predictions — 'noise' means noise. Trade at your own risk.</i>"
    )
    lines.append("@moonandmarkets")

    message = "\n".join(lines)
    while "\n\n\n" in message:
        message = message.replace("\n\n\n", "\n\n")
    message = message.strip()

    # Expose the top pattern for scoreboard logging (set only on success).
    global LAST_PATTERN
    LAST_PATTERN = None
    if pb:
        c = pb[0]
        LAST_PATTERN = {"phase": phase,
                        "event_date": dt_utc.date().isoformat(),
                        "asset": c["asset"], "direction": c["direction"],
                        "horizon": c["horizon"]}

    # Never hand Telegram a message it will reject (4096-char limit).
    if len(message) >= 4096:
        print(f"  ERROR: Generated message is {len(message)} chars (limit 4096). "
              f"Refusing to post malformed content.")
        return None
    return message


if __name__ == "__main__":
    sample_event = {
        "phase": "New Moon",
        "datetime_utc": datetime(2026, 3, 19, 1, 23, tzinfo=timezone.utc),
    }
    post = generate_post(sample_event)
    if post is None:
        print("No post generated (data unavailable).")
    else:
        print(post)
        print(f"\nCharacter count: {len(post)}")
