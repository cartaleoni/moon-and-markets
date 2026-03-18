"""
lunar_engine.py — Moon phase calculator using the ephem astronomy library.

Calculates upcoming moon phases, detects eclipses and supermoons,
determines zodiac sign, and returns structured event data.
"""

import ephem
from datetime import datetime, timedelta, timezone


# Zodiac sign boundaries (ecliptic longitude in degrees)
ZODIAC_SIGNS = [
    (0, "Aries", "♈"),
    (30, "Taurus", "♉"),
    (60, "Gemini", "♊"),
    (90, "Cancer", "♋"),
    (120, "Leo", "♌"),
    (150, "Virgo", "♍"),
    (180, "Libra", "♎"),
    (210, "Scorpio", "♏"),
    (240, "Sagittarius", "♐"),
    (270, "Capricorn", "♑"),
    (300, "Aquarius", "♒"),
    (330, "Pisces", "♓"),
]

# Average lunar distance in km — used for supermoon detection
AVERAGE_LUNAR_DISTANCE_KM = 384400
SUPERMOON_THRESHOLD_KM = 360000  # perigee threshold for supermoon


def get_zodiac_sign(ra_radians, dec_radians, date):
    """
    Determine which zodiac sign the moon is in based on ecliptic longitude.
    Uses ephem's Ecliptic coordinate conversion.
    """
    moon = ephem.Moon(date)
    # Get ecliptic coordinates
    ecl = ephem.Ecliptic(moon)
    longitude_deg = float(ecl.lon) * 180.0 / 3.14159265358979

    # Normalize to 0-360
    longitude_deg = longitude_deg % 360

    sign_name = "Aries"
    sign_emoji = "♈"
    for start_deg, name, emoji in reversed(ZODIAC_SIGNS):
        if longitude_deg >= start_deg:
            sign_name = name
            sign_emoji = emoji
            break

    return sign_name, sign_emoji, round(longitude_deg, 2)


def get_moon_distance_km(date):
    """Get the Earth-Moon distance in km for a given date."""
    moon = ephem.Moon(date)
    # moon.earth_distance is in AU
    distance_au = moon.earth_distance
    distance_km = distance_au * 149597870.7  # 1 AU in km
    return distance_km


def is_supermoon(date):
    """
    Check if a full moon qualifies as a supermoon.
    A supermoon occurs when the full moon is within ~360,000 km of Earth.
    """
    distance = get_moon_distance_km(date)
    return distance < SUPERMOON_THRESHOLD_KM, round(distance, 0)


def check_eclipse(date, phase_type):
    """
    Simple eclipse detection:
    - Lunar eclipse can occur near a full moon
    - Solar eclipse can occur near a new moon

    Uses the angular separation between sun and moon's node
    to estimate eclipse likelihood.
    """
    moon = ephem.Moon(date)
    sun = ephem.Sun(date)

    # Get ecliptic latitudes
    moon_ecl = ephem.Ecliptic(moon)
    sun_ecl = ephem.Ecliptic(sun)

    # Eclipse happens when moon is near the ecliptic plane (low latitude)
    moon_lat_deg = abs(float(moon_ecl.lat) * 180.0 / 3.14159265358979)

    if phase_type == "Full Moon" and moon_lat_deg < 1.5:
        return True, "Lunar Eclipse"
    elif phase_type == "New Moon" and moon_lat_deg < 1.5:
        return True, "Solar Eclipse"

    return False, None


def get_upcoming_events(days_ahead=3):
    """
    Find all moon phase events within the next `days_ahead` days.

    Returns a list of event dictionaries with keys:
        - phase: str (New Moon, Full Moon, First Quarter, Last Quarter)
        - datetime_utc: datetime
        - date_str: str (formatted date/time)
        - zodiac_sign: str
        - zodiac_emoji: str
        - zodiac_longitude: float
        - is_supermoon: bool
        - distance_km: float
        - is_eclipse: bool
        - eclipse_type: str or None
        - phase_emoji: str
    """
    now = ephem.now()
    now_dt = ephem.Date(now).datetime().replace(tzinfo=timezone.utc)
    cutoff_dt = now_dt + timedelta(days=days_ahead)

    events = []

    # Phase calculation functions and their names/emojis
    phase_functions = [
        (ephem.next_new_moon, "New Moon", "🌑"),
        (ephem.next_full_moon, "Full Moon", "🌕"),
        (ephem.next_first_quarter_moon, "First Quarter", "🌓"),
        (ephem.next_last_quarter_moon, "Last Quarter", "🌗"),
    ]

    for func, phase_name, phase_emoji in phase_functions:
        phase_date = func(now)
        phase_dt = ephem.Date(phase_date).datetime().replace(tzinfo=timezone.utc)

        if phase_dt <= cutoff_dt:
            # Get zodiac info
            sign_name, sign_emoji, longitude = get_zodiac_sign(None, None, phase_date)

            # Check supermoon (only relevant for full moons)
            supermoon = False
            distance = get_moon_distance_km(phase_date)
            if phase_name == "Full Moon":
                supermoon, distance = is_supermoon(phase_date)

            # Check eclipse
            eclipse, eclipse_type = check_eclipse(phase_date, phase_name)

            event = {
                "phase": phase_name,
                "datetime_utc": phase_dt,
                "date_str": phase_dt.strftime("%B %d, %Y at %H:%M UTC"),
                "zodiac_sign": sign_name,
                "zodiac_emoji": sign_emoji,
                "zodiac_longitude": longitude,
                "is_supermoon": supermoon,
                "distance_km": round(distance, 0),
                "is_eclipse": eclipse,
                "eclipse_type": eclipse_type,
                "phase_emoji": phase_emoji,
            }
            events.append(event)

    # Sort by date
    events.sort(key=lambda e: e["datetime_utc"])
    return events


if __name__ == "__main__":
    print("=== Lunar Engine Test ===")
    print(f"Checking events in the next 7 days...\n")
    events = get_upcoming_events(days_ahead=7)
    if events:
        for e in events:
            print(f"{e['phase_emoji']} {e['phase']} — {e['date_str']}")
            print(f"   Zodiac: {e['zodiac_emoji']} {e['zodiac_sign']} ({e['zodiac_longitude']}°)")
            print(f"   Distance: {e['distance_km']:,.0f} km")
            print(f"   Supermoon: {e['is_supermoon']}")
            print(f"   Eclipse: {e['is_eclipse']} ({e['eclipse_type']})")
            print()
    else:
        print("No moon phase events in the next 7 days.")
