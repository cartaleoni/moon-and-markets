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


# Explicit entry/exit windows. ALL historical stats are close-to-close, so
# the answer to "what time do I enter?" is always: at the daily close.
WINDOW_SPECS = {
    "day of":    {"enter": "the close of the trading day BEFORE the phase day",
                  "exit": "the phase-day close (a one-session hold)",
                  "short_win": "prior close → phase-day close"},
    "day after": {"enter": "the phase-day close",
                  "exit": "the next trading day's close",
                  "short_win": "phase-day close → next close"},
    "1 week":    {"enter": "the phase-day close",
                  "exit": "the close 5 trading days later",
                  "short_win": "phase-day close → +5 trading days"},
    "2 weeks":   {"enter": "the phase-day close",
                  "exit": "the close 10 trading days later",
                  "short_win": "phase-day close → +10 trading days"},
    "1 month":   {"enter": "the phase-day close",
                  "exit": "the close 21 trading days later",
                  "short_win": "phase-day close → +21 trading days"},
    "to next new moon":  {"enter": "the phase-day close",
                          "exit": "the first close on/after the next NEW moon (~2 weeks)",
                          "short_win": "phase close → next new moon"},
    "to next full moon": {"enter": "the phase-day close",
                          "exit": "the first close on/after the next FULL moon (~2 weeks)",
                          "short_win": "phase close → next full moon"},
    "full cycle":        {"enter": "the phase-day close",
                          "exit": "the first close on/after the SAME phase next cycle (~29.5 days)",
                          "short_win": "phase close → same phase next cycle"},
}


def _window_text(horizon):
    return WINDOW_SPECS.get(horizon, {}).get(
        "short_win", horizon)


def _trade_card(c, e, asset_info, dt_utc, phase):
    """
    Bulleted, explicit spec of the top historical pattern. Plain English:
    every entry/exit is a daily close, direction in caps, price levels shown.
    """
    last = asset_info.get("last_close")
    if last is None or e["avg_win"] is None or e["avg_loss"] is None:
        return []
    spec = WINDOW_SPECS.get(c["horizon"])
    if spec is None:
        return []
    is_long = (c["direction"] == "Long")
    direction = "LONG" if is_long else "SHORT (fade)"
    fav_pct = e["avg_win"] if is_long else -e["avg_win"]
    adv_pct = e["avg_loss"] if is_long else -e["avg_loss"]
    fav_level = last * (1 + fav_pct / 100)
    adv_level = last * (1 + adv_pct / 100)

    eastern_dt, _ = _utc_to_eastern(dt_utc)
    is_crypto = c["asset"] in ("Bitcoin", "Ethereum")
    if is_crypto:
        day_txt = (f"{eastern_dt.strftime('%a')}, "
                   f"{eastern_dt.strftime('%B')} {eastern_dt.day} (daily close, UTC)")
    elif eastern_dt.weekday() >= 5:
        day_txt = (f"the first trading day after {eastern_dt.strftime('%B')} "
                   f"{eastern_dt.day} (phase falls on a weekend)")
    else:
        day_txt = f"{eastern_dt.strftime('%a')}, {eastern_dt.strftime('%B')} {eastern_dt.day}"

    card = []
    card.append(f"• <b>Trade:</b> {direction} {_esc(c['asset'])}")
    card.append(f"• <b>Enter:</b> {spec['enter']} — phase day: {day_txt}. "
                f"Last close {_fmt_price(last)} "
                f"({asset_info.get('last_close_date', '')})")
    card.append(f"• <b>Exit:</b> {spec['exit']}")
    card.append(f"• <b>History</b> (n={c['n']}): {e['win_pct']:.0f}% won avg "
                f"{e['avg_win']:+.2f}% · {100 - e['win_pct']:.0f}% lost avg "
                f"{e['avg_loss']:+.2f}%")
    card.append(f"• <b>Hist. EV:</b> {e['ev']:+.2f}%/trade vs "
                f"{e['baseline_ev']:+.2f}% on random days"
                + (f" · R:R {e['rr']}" if e["rr"] is not None else ""))
    card.append(f"• <b>Levels:</b> avg winner ≈ {_fmt_price(fav_level)} · "
                f"avg loser ≈ {_fmt_price(adv_level)}")
    return card


def _min_material_edge(horizon_label):
    """
    Minimum edge (percentage points) a pattern must clear to count as
    tradeable, scaled to the holding period. A statistically clean but
    tiny edge (e.g. +0.07% on a day trade) is noise a trader can't monetize
    after costs, so it is NEVER labeled 'notable' regardless of t-stat.
    """
    label = (horizon_label or "").lower()
    if "full cycle" in label:
        return 1.50
    if label.startswith("to next"):
        return 1.00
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

    out = []

    # ── Title + hook ──────────────────────────────────────────────────
    emoji = PHASE_EMOJI.get(phase, "")
    out.append(f"{emoji} {phase.upper()} — {date_str} @ {time_str}".strip())
    hook = PHASE_HOOK.get(phase)
    if hook:
        out.append(hook)
    out.append("")

    # ── 📌 Top historical pattern (trade card) ────────────────────────
    pb = stats.get("playbook", [])
    if pb:
        c = pb[0]
        notable = _is_notable(c["edge"], c["horizon"], c["significant"])
        verdict = "beats chance" if notable else "likely chance"
        out.append(f"\U0001F4CC <b>Top historical pattern</b> — verdict: {verdict}")
        _, e = _ev_line(c, full=True)
        name_to_asset = {a["name"]: a for a in stats["assets"].values()}
        card = _trade_card(c, e, name_to_asset.get(c["asset"], {}), dt_utc, phase)
        if card:
            out.extend(card)
        else:
            out.append(f"• {c['direction']} {_esc(c['asset'])} "
                       f"[{_window_text(c['horizon'])}]: {c['avg']:+.2f}% avg vs "
                       f"{c['baseline']:+.2f}% typical (n={c['n']})")
        if e["short_trap"]:
            out.append("• ⚠️ Caution: this short only says the window is weaker "
                       "than normal — actually shorting it lost money on average.")
        out.append("Past stats, not a forecast.")
    else:
        out.append("\U0001F4CC <b>Top historical pattern:</b> none — nothing beat "
                   "chance this phase. Trade the macro calendar instead.")
    out.append("")

    # ── 📈 Setup ──────────────────────────────────────────────────────
    setup_lines = []
    for key in ("sp500", "btc"):
        a = stats["assets"].get(key)
        if not a or not a.get("setup"):
            continue
        s = a["setup"]
        setup_lines.append(
            f"• <b>{_esc(a['name'])}</b>: {s['current_setup']:+.1f}% this past week "
            f"→ after similar weeks, the week following the {phase_lower} averaged "
            f"{s['fwd_avg']:+.2f}% ({s['fwd_win']:.0f}% up, {s['n']} cases)"
        )
    if setup_lines:
        out.append("\U0001F4C8 <b>Setup</b> (as of last close)")
        out.extend(setup_lines)
        out.append("")

    # ── 🏆 Scoreboard ─────────────────────────────────────────────────
    try:
        import scoreboard
        sb_lines = scoreboard.scoreboard_lines()
    except Exception as exc:
        print(f"  (scoreboard unavailable: {exc})")
        sb_lines = []
    if sb_lines:
        out.append("\U0001F3C6 <b>Scoreboard</b>")
        for l in sb_lines:
            out.append(f"• {l}")
        out.append("")

    # ── 🔍 History check: ONLY what beats chance gets a line ──────────
    out.append(f"\U0001F50D <b>History check</b> — what beats chance after {phase_lower}s")
    for key in ("sp500", "btc"):
        a = stats["assets"].get(key)
        if not a:
            continue
        combos = [("day of", a["day_of"]), ("day after", a["day_after"])] \
            + list(a["forward"].items())
        winners = []
        for label, s in combos:
            if s["count"] >= 30 and _is_notable(s, label, s["significant"]):
                winners.append(
                    f"{label}: {s['avg_return']:+.2f}% vs {s['baseline_avg']:+.2f}% "
                    f"typical ({s['pct_positive']:.0f}% up) — beats chance"
                )
        name = _esc(a["name"])
        n_ev = a["day_of"]["count"]
        if winners:
            for w in winners:
                out.append(f"• <b>{name}</b> ({n_ev} events), {w}")
        else:
            out.append(f"• <b>{name}</b> ({n_ev} events): nothing beats chance "
                       f"at any horizon.")
    out.append("")

    # ── 📊 What to expect ─────────────────────────────────────────────
    expect = []
    range_bits, recent_bits, risk_bits = [], [], []
    for key in ("sp500", "btc"):
        a = stats["assets"].get(key)
        if not a:
            continue
        f1 = a["forward"].get("1 week")
        if f1 and f1.get("median_abs"):
            range_bits.append(f"{_esc(a['name'])} ±{f1['median_abs']}%")
        r = a.get("recent")
        if r:
            recent_bits.append(f"{_esc(a['name'])} up {r['up']}/{r['k']}")
        p = a.get("path_2w")
        f2 = a["forward"].get("2 weeks")
        if p:
            worst = ""
            if f2 and f2.get("worst") is not None:
                worst = f" (worst ever {f2['worst']:+.1f}%, {f2['worst_date']})"
            risk_bits.append(f"{_esc(a['name'])} {p['avg_best']:+.1f}% / "
                             f"{p['avg_worst']:+.1f}%{worst}")
    if range_bits:
        expect.append("• <b>Typical week after:</b> " + " · ".join(range_bits))
    if recent_bits:
        expect.append(f"• <b>Last 10 {phase_lower}s</b> (1 wk later): "
                      + " · ".join(recent_bits) + " — small sample")
    if risk_bits:
        expect.append("• <b>2-week risk</b> (avg high/low): " + " · ".join(risk_bits))
    unusual = [(n, m, r) for n, m, r in stats["movers"] if r >= 1.15 or r <= 0.85][:2]
    if unusual:
        expect.append("• <b>Unusual:</b> "
                      + " · ".join(f"{_esc(n)} {r}x its normal day" for n, m, r in unusual))
    if expect:
        out.append("\U0001F4CA <b>What to expect</b>")
        out.extend(expect)
        out.append("")

    # ── 🌙 Cycle trades: hold phase-to-phase ──────────────────────────
    cycle_lines = []
    for key in ("sp500", "btc"):
        a = stats["assets"].get(key)
        cyc = (a or {}).get("cycle")
        if not cyc:
            continue
        for w in (cyc["half"], cyc["full"]):
            if w["count"] < 30:
                continue
            notable = _is_notable(w, w["label"], w["significant"])
            tagword = "beats chance" if notable else "likely chance"
            cycle_lines.append(
                f"• <b>{_esc(a['name'])}</b>, hold {w['label']}: "
                f"{w['avg_return']:+.2f}% avg vs {w['baseline_avg']:+.2f}% typical "
                f"({w['pct_positive']:.0f}% up) — {tagword} · "
                f"avg ride {w['avg_runup']:+.1f}% / drawdown {w['avg_drawdown']:+.1f}%"
            )
    if cycle_lines:
        nxt = market_data.get_next_primary_events(dt_utc)
        nxt_txt = " → ".join(f"{name} {d.strftime('%b')} {d.day}" for name, d in nxt)
        out.append(f"\U0001F319 <b>Cycle trades</b> — holding to the next lunar "
                   f"event ({nxt_txt})")
        out.extend(cycle_lines)
        out.append("")

    # ── 🧪 Also screened ──────────────────────────────────────────────
    if len(pb) > 1:
        out.append("\U0001F9EA <b>Also screened</b> (entries/exits = daily closes)")
        for c in pb[1:]:
            notable = _is_notable(c["edge"], c["horizon"], c["significant"])
            tagword = "beats chance" if notable else "likely chance"
            out.append(
                f"• {c['direction']} {_esc(c['asset'])} "
                f"[{_window_text(c['horizon'])}]: {c['avg']:+.2f}% avg vs "
                f"{c['baseline']:+.2f}% typical — {tagword} (n={c['n']})"
            )
        dirs_by_asset = {}
        for c in pb:
            dirs_by_asset.setdefault(c["asset"], set()).add(c["direction"])
        if any(len(d) > 1 for d in dirs_by_asset.values()):
            out.append("(Opposite directions on one asset = different windows, "
                       "not a contradiction.)")
        scanned = stats.get("playbook_scanned", 0)
        if scanned:
            out.append(f"({scanned} combos screened — luck alone makes "
                       f"~{max(1, round(scanned * 0.05))} look good.)")
        out.append("")

    # ── ⚠️ Macro + astro ──────────────────────────────────────────────
    confluence = market_data.get_macro_confluence(dt_utc, days=2)
    if confluence:
        out.append("⚠️ <b>Macro:</b> " + "; ".join(confluence)
                   + " — event vol will dominate any lunar pattern.")
    retro_active, retro_end = market_data.check_mercury_retrograde(dt_utc)
    eclipse_active = market_data.check_eclipse_season(dt_utc)
    astro = []
    if retro_active:
        astro.append(f"Mercury retrograde through {retro_end}")
    if eclipse_active:
        astro.append("eclipse season active")
    if astro:
        out.append("\U0001FA90 " + " · ".join(astro) + ".")
    if confluence or astro:
        out.append("")

    # ── 📅 Upcoming ───────────────────────────────────────────────────
    upcoming = market_data.get_upcoming_events(dt_utc, phase, window_days=30)[:4]
    if upcoming:
        out.append("\U0001F4C5 <b>Upcoming:</b> " + " · ".join(d for _, d in upcoming))
        out.append("")

    # ── Disclaimer ────────────────────────────────────────────────────
    out.append(
        "<i>Educational only. Not financial advice. 'Likely chance' means exactly "
        "that — most lunar patterns are luck. Trade at your own risk.</i>"
    )
    out.append("@moonandmarkets")
    lines = out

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
    message = "\n".join(lines)
    while "\n\n\n" in message:
        message = message.replace("\n\n\n", "\n\n")
    message = message.strip()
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
