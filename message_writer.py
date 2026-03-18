"""
message_writer.py — Generates tight, data-only Telegram posts from lunar event data.

No zodiac. No astrology. Every sentence carries a number or fact.
Posts: 10-15 lines, 30-second read.
"""

import market_data


def _pos_descriptor(pct):
    """Turn a positive-percentage into a plain English phrase."""
    if pct >= 60:
        return f"Positive {pct:.0f}% of the time"
    elif pct >= 55:
        return f"Positive {pct:.0f}% of the time"
    elif pct >= 45:
        return f"Roughly a coin flip at {pct:.0f}% positive"
    else:
        return f"Positive only {pct:.0f}% of the time"


def _days_label(days_away, event_date, phase_date):
    """Describe when an event falls relative to the phase."""
    if days_away == 0:
        return "same day as this phase"
    diff = (event_date - phase_date).days
    if diff > 0:
        return f"{days_away} day{'s' if days_away != 1 else ''} after this phase"
    else:
        return f"{days_away} day{'s' if days_away != 1 else ''} before this phase"


def generate_post(event):
    """
    Generate a data-driven Telegram post for a lunar event.

    Args:
        event: dict from lunar_engine.get_upcoming_events()

    Returns:
        str: Formatted Telegram message
    """
    phase = event["phase"]
    phase_emoji = event["phase_emoji"]
    dt = event["datetime_utc"]

    # Pull real market stats
    stats = market_data.compute_phase_stats(phase)

    sp_all = stats["sp500_all"]
    sp_10y = stats["sp500_10y"]
    btc_all = stats["btc_all"]
    btc_10y = stats["btc_10y"]

    # Line 1-2: Phase + date
    date_str = dt.strftime("%B %d").replace(" 0", " ")
    time_str = dt.strftime("%H:%M UTC")

    lines = [
        f"{phase_emoji} *{phase.upper()}*",
        f"{date_str} \u00b7 {time_str}",
        "",
    ]

    # S&P 500 section
    phase_lower = phase.lower() + "s"
    lines.append(f"\U0001f4ca *S&P 500 around {phase_lower}:*")
    lines.append(
        f"{sp_all['avg_return']:+.2f}% avg over {sp_all['count']} events "
        f"(since {sp_all.get('start_year', 1950)}). "
        f"{_pos_descriptor(sp_all['pct_positive'])}."
    )
    lines.append(
        f"{sp_10y['avg_return']:+.2f}% avg over {sp_10y['count']} events "
        f"(last 10 years). "
        f"{_pos_descriptor(sp_10y['pct_positive'])}."
    )

    lines.append("")

    # BTC section
    lines.append(f"\u20bf *BTC around {phase_lower}:*")
    lines.append(
        f"{btc_all['avg_return']:+.2f}% avg over {btc_all['count']} events "
        f"(since {btc_all.get('start_year', 2014)}). "
        f"{_pos_descriptor(btc_all['pct_positive'])}."
    )
    lines.append(
        f"{btc_10y['avg_return']:+.2f}% avg over {btc_10y['count']} events "
        f"(last 10 years). "
        f"{_pos_descriptor(btc_10y['pct_positive'])}."
    )

    # Market calendar
    if hasattr(dt, "date"):
        phase_date = dt.date()
    else:
        phase_date = dt

    nearby = market_data.get_nearby_market_events(dt)

    # Confluence line (FOMC or CPI within 2 days)
    if nearby["confluence"]:
        lines.append("")
        for name, d, days_away in nearby["confluence"]:
            label = _days_label(days_away, d, phase_date)
            lines.append(f"\u26a1 *Confluence:* {name} lands {label}.")

    # This week line (other events within 5 days)
    other_events = [e for e in nearby["this_week"] if not (e[2] <= 2 and e[0] in ("FOMC", "CPI data"))]
    if other_events:
        items = []
        for name, d, days_away in other_events:
            label = _days_label(days_away, d, phase_date)
            items.append(f"{name} {label}")
        lines.append("")
        separator = " \u00b7 "
        lines.append(f"\U0001f440 *This week:* {separator.join(items)}")

    # Footer
    lines.append("")
    lines.append("\u26a0\ufe0f _Educational. Not financial advice._")
    lines.append("\U0001f319 @moonandmarkets")

    message = "\n".join(lines)

    while "\n\n\n" in message:
        message = message.replace("\n\n\n", "\n\n")

    return message.strip()


if __name__ == "__main__":
    from datetime import datetime, timezone

    sample_event = {
        "phase": "New Moon",
        "datetime_utc": datetime(2026, 3, 19, 1, 23, tzinfo=timezone.utc),
        "date_str": "March 19, 2026 at 01:23 UTC",
        "zodiac_sign": "Pisces",
        "zodiac_emoji": "\u2653",
        "zodiac_longitude": 358.08,
        "is_supermoon": False,
        "distance_km": 373320,
        "is_eclipse": False,
        "eclipse_type": None,
        "phase_emoji": "\U0001f311",
    }

    print(generate_post(sample_event))
