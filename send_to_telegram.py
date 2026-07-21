"""
send_to_telegram.py — Check for lunar events and post to Telegram.

Usage:
    python send_to_telegram.py            # Check for events and post if any
    python send_to_telegram.py --test     # Send a test connection message
    python send_to_telegram.py --days 7   # Check next 7 days instead of 3
    python send_to_telegram.py --force    # Post even if already posted
    python send_to_telegram.py --preview  # Generate and print but do NOT send
"""

import json
import os
import sys
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv

import lunar_engine
import message_generator

# ── Load .env and validate credentials ────────────────────────────────────
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = os.getenv("CHANNEL_ID")

if not BOT_TOKEN or not CHANNEL_ID:
    print("ERROR: Missing required environment variables.")
    if not BOT_TOKEN:
        print("  - BOT_TOKEN is not set.")
    if not CHANNEL_ID:
        print("  - CHANNEL_ID is not set.")
    print("Please create a .env file with BOT_TOKEN and CHANNEL_ID.")
    sys.exit(1)

POSTED_EVENTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "posted_events.json")
DAYS_AHEAD = 3
TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}"


def telegram_request(method, data=None):
    """Make a request to the Telegram Bot API."""
    url = f"{TELEGRAM_API}/{method}"
    resp = requests.post(url, json=data, timeout=30)
    result = resp.json()
    if not result.get("ok"):
        raise Exception(f"Telegram API error: {result.get('description', 'Unknown error')}")
    return result["result"]


def load_posted_events():
    if os.path.exists(POSTED_EVENTS_FILE):
        with open(POSTED_EVENTS_FILE, "r") as f:
            return json.load(f)
    return []


def save_posted_events(posted):
    with open(POSTED_EVENTS_FILE, "w") as f:
        json.dump(posted, f, indent=2)


def make_event_key(event):
    dt = event["datetime_utc"]
    date_key = dt.strftime("%Y-%m-%d_%H:%M")
    return f"{event['phase']}_{date_key}"


def send_test_message():
    print("Testing Telegram connection...")
    print(f"  Bot Token: {BOT_TOKEN[:10]}...{BOT_TOKEN[-5:]}")
    print(f"  Channel: {CHANNEL_ID}")
    try:
        me = telegram_request("getMe")
        print(f"  Bot authenticated: @{me['username']} ({me['first_name']})")
        msg = telegram_request("sendMessage", {
            "chat_id": CHANNEL_ID,
            "text": "Moon & Markets Bot connected. Lunar market stats active.",
            "parse_mode": "HTML",
        })
        print(f"  Test message sent. Message ID: {msg['message_id']}")
        return True
    except Exception as e:
        print(f"  Error: {e}")
        return False


def check_and_post(days_ahead=DAYS_AHEAD, force=False, preview=False):
    now_utc = datetime.now(timezone.utc)
    print(f"Scanning for lunar events in the next {days_ahead} days...")
    print(f"  Current time: {now_utc.strftime('%B %d, %Y at %H:%M UTC')}")
    print()

    events = lunar_engine.get_upcoming_events(days_ahead=days_ahead)
    if not events:
        print("  No moon phase events found in this window.")
        print("  Try running with --days 7 to look further ahead.")
        return

    print(f"  Found {len(events)} event(s):")
    for e in events:
        print(f"    - {e['phase']} on {e['date_str']}")
    print()

    posted = load_posted_events()
    posted_keys = set(posted)
    sent_count = 0
    skipped_count = 0

    for event in events:
        key = make_event_key(event)
        if key in posted_keys and not force:
            print(f"  Skipping {event['phase']} — already posted")
            skipped_count += 1
            continue

        print(f"  Generating post for {event['phase']}...")
        post_text = message_generator.generate_post(event)

        # If market data failed, generate_post returns None. NEVER post in that case.
        if post_text is None:
            print(f"  SKIPPED {event['phase']}: market data unavailable. Nothing was sent.")
            print("  (Check your internet connection and try again later.)")
            continue

        print()
        print("=" * 60)
        print("GENERATED POST (HTML):")
        print("=" * 60)
        print(post_text)
        print("=" * 60)
        print(f"  Character count: {len(post_text)}")
        print(f"  Word count: {len(post_text.split())}")
        print()

        if preview:
            print("  PREVIEW MODE — not sending to Telegram.")
            continue

        try:
            msg = telegram_request("sendMessage", {
                "chat_id": CHANNEL_ID,
                "text": post_text,
                "parse_mode": "HTML",
            })
            print(f"  Posted to Telegram. Message ID: {msg['message_id']}")
            posted.append(key)
            posted_keys.add(key)
            save_posted_events(posted)
            sent_count += 1
            # Log the post's top pattern for the accountability scoreboard
            try:
                import scoreboard
                scoreboard.log_pattern(message_generator.LAST_PATTERN)
            except Exception as exc:
                print(f"  (scoreboard logging skipped: {exc})")
        except Exception as e:
            print(f"  Failed to send: {e}")
        print()

    if preview:
        print(f"Summary: {len(events)} event(s) previewed. Nothing sent.")
    else:
        print(f"Summary: {sent_count} posted, {skipped_count} skipped (already posted)")


def main():
    args = sys.argv[1:]
    if "--test" in args:
        send_test_message()
        return

    days = DAYS_AHEAD
    if "--days" in args:
        idx = args.index("--days")
        if idx + 1 < len(args):
            try:
                days = int(args[idx + 1])
            except ValueError:
                print(f"ERROR: --days needs a number, got '{args[idx + 1]}'. Example: --days 7")
                sys.exit(1)
        else:
            print("ERROR: --days needs a number. Example: --days 7")
            sys.exit(1)

    force = "--force" in args
    preview = "--preview" in args
    check_and_post(days_ahead=days, force=force, preview=preview)


if __name__ == "__main__":
    main()
