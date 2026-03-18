"""
message_generator.py — Generates HTML-formatted Telegram posts from lunar event data.

No emojis. No zodiac. Every number from real yfinance data.
Uses HTML tags for Telegram parse_mode="HTML".
"""

import market_data
from datetime import datetime, timedelta, timezone


def _utc_to_eastern(dt_utc):
    """
    Convert a UTC datetime to Eastern time.
    US DST: Second Sunday of March 2 AM to First Sunday of November 2 AM.
    Returns (eastern_datetime, tz_label).
    """
    year = dt_utc.year

    # Second Sunday of March
    mar1 = datetime(year, 3, 1, tzinfo=timezone.utc)
    days_to_sunday = (6 - mar1.weekday()) % 7
    second_sunday = 1 + days_to_sunday + 7
    # DST starts at 2 AM EST = 7 AM UTC
    dst_start = datetime(year, 3, second_sunday, 7, 0, tzinfo=timezone.utc)

    # First Sunday of November
    nov1 = datetime(year, 11, 1, tzinfo=timezone.utc)
    days_to_sunday_nov = (6 - nov1.weekday()) % 7
    first_sunday = 1 + (days_to_sunday_nov if days_to_sunday_nov > 0 else 0)
    if days_to_sunday_nov == 0:
        first_sunday = 1
    # DST ends at 2 AM EDT = 6 AM UTC
    dst_end = datetime(year, 11, first_sunday, 6, 0, tzinfo=timezone.utc)

    if dst_start <= dt_utc < dst_end:
        offset = timedelta(hours=-4)
        tz_label = "EDT"
    else:
        offset = timedelta(hours=-5)
        tz_label = "EST"

    return dt_utc + offset, tz_label


def _format_time_eastern(dt_utc):
    """Format UTC datetime as 'H:MM AM/PM EST/EDT'."""
    eastern_dt, tz_label = _utc_to_eastern(dt_utc)
    hour = eastern_dt.hour
    minute = eastern_dt.minute
    ampm = "AM" if hour < 12 else "PM"
    if hour == 0:
        hour = 12
    elif hour > 12:
        hour -= 12
    return f"{hour}:{minute:02d} {ampm} {tz_label}"


def _format_date_eastern(dt_utc):
    """Format as 'Month Day' in Eastern time, no leading zero."""
    eastern_dt, _ = _utc_to_eastern(dt_utc)
    return eastern_dt.strftime("%B %-d")


def _interpretation(pct_positive):
    """
    60%+ -> "Positive X% of the time."
    40% or below -> "Negative more often than not (Y% down)."
    41-59% -> "Roughly a coin flip at X% positive."
    """
    pct = int(pct_positive)
    if pct >= 60:
        return f"Positive {pct}% of the time."
    elif pct <= 40:
        return f"Negative more often than not ({100 - pct}% down)."
    else:
        return f"Roughly a coin flip at {pct}% positive."


def generate_post(event):
    """
    Generate an HTML-formatted Telegram post for a lunar event.

    Args:
        event: dict with at minimum:
            - phase: str ("New Moon", "Full Moon", etc.)
            - datetime_utc: datetime (UTC)

    Returns:
        str: HTML message ready for Telegram parse_mode="HTML".
    """
    phase = event["phase"]
    dt_utc = event["datetime_utc"]

    # Pull real market stats
    print("   Pulling market data (this takes 10-20 seconds)...")
    stats = market_data.compute_phase_stats(phase)
    if stats is None:
        return "ERROR: Could not compute market stats. Check internet connection."

    sp_do = stats["sp500_all_day_of"]
    sp_da = stats["sp500_all_day_after"]
    sp_10y_do = stats["sp500_10y_day_of"]
    sp_10y_da = stats["sp500_10y_day_after"]

    btc_do = stats["btc_all_day_of"]
    btc_da = stats["btc_all_day_after"]
    btc_10y_do = stats["btc_10y_day_of"]
    btc_10y_da = stats["btc_10y_day_after"]

    phase_lower = phase.lower() + "s"
    date_str = _format_date_eastern(dt_utc)
    time_str = _format_time_eastern(dt_utc)

    lines = []

    # ── Title ─────────────────────────────────────────────────────────
    lines.append(f"{phase.upper()} occurs on {date_str} @ {time_str}")
    lines.append("")

    # ── S&P 500 section ───────────────────────────────────────────────
    lines.append(f"<b>S&amp;P 500 around {phase_lower}:</b>")
    lines.append("")
    lines.append(
        f"Day of: {sp_do['avg_return']:+.2f}% avg over {sp_do['count']} events "
        f"(since {sp_do.get('start_year', 1950)})."
    )
    lines.append(_interpretation(sp_do["pct_positive"]))
    lines.append("")
    lines.append(
        f"Day after: {sp_da['avg_return']:+.2f}% avg over {sp_da['count']} events "
        f"(since {sp_do.get('start_year', 1950)})."
    )
    lines.append(_interpretation(sp_da["pct_positive"]))
    lines.append("")
    lines.append(
        f"Last 10 years — Day of: {sp_10y_do['avg_return']:+.2f}% | "
        f"Day after: {sp_10y_da['avg_return']:+.2f}% "
        f"({sp_10y_do['count']} events)"
    )
    lines.append("")

    # ── Divider ───────────────────────────────────────────────────────
    lines.append("———")
    lines.append("")

    # ── BTC section ───────────────────────────────────────────────────
    lines.append(f"<b>BTC around {phase_lower}:</b>")
    lines.append("")
    lines.append(
        f"Day of: {btc_do['avg_return']:+.2f}% avg over {btc_do['count']} events "
        f"(since {btc_do.get('start_year', 2014)})."
    )
    lines.append(_interpretation(btc_do["pct_positive"]))
    lines.append("")
    lines.append(
        f"Day after: {btc_da['avg_return']:+.2f}% avg over {btc_da['count']} events "
        f"(since {btc_do.get('start_year', 2014)})."
    )
    lines.append(_interpretation(btc_da["pct_positive"]))
    lines.append("")
    lines.append(
        f"Last 10 years — Day of: {btc_10y_do['avg_return']:+.2f}% | "
        f"Day after: {btc_10y_da['avg_return']:+.2f}% "
        f"({btc_10y_do['count']} events)"
    )
    lines.append("")

    # ── Divider ───────────────────────────────────────────────────────
    lines.append("———")
    lines.append("")

    # ── Note (only if retrograde or eclipse active) ───────────────────
    retro_active, retro_end = market_data.check_mercury_retrograde(dt_utc)
    eclipse_active = market_data.check_eclipse_season(dt_utc)

    if retro_active and eclipse_active:
        lines.append(
            f"Note: Mercury retrograde active through {retro_end}. "
            f"Historically linked to tech glitches, miscommunication, and deal reversals. "
            f"Eclipse season also active. Historically volatile 5-week window around eclipses."
        )
        lines.append("")
    elif retro_active:
        lines.append(
            f"Note: Mercury retrograde active through {retro_end}. "
            f"Historically linked to tech glitches, miscommunication, and deal reversals."
        )
        lines.append("")
    elif eclipse_active:
        lines.append(
            "Note: Eclipse season active. Historically volatile 5-week window around eclipses."
        )
        lines.append("")

    # ── Upcoming section ──────────────────────────────────────────────
    upcoming = market_data.get_upcoming_events(dt_utc, phase, window_days=30)

    # Take 4-6 items
    upcoming = upcoming[:6]

    if upcoming:
        lines.append("<b>Upcoming:</b>")
        for _, display in upcoming:
            lines.append(f"- {display}")
        lines.append("")

    # ── Footer ────────────────────────────────────────────────────────
    lines.append("Educational. Not financial advice.")
    lines.append("@moonandmarkets")

    message = "\n".join(lines)

    # Clean up triple newlines
    while "\n\n\n" in message:
        message = message.replace("\n\n\n", "\n\n")

    return message.strip()


if __name__ == "__main__":
    sample_event = {
        "phase": "New Moon",
        "datetime_utc": datetime(2026, 3, 19, 1, 23, tzinfo=timezone.utc),
    }
    print(generate_post(sample_event))
