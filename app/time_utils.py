import re


def parse_hotel_time(time_str: str | None) -> int | None:
    """Parse hotel time strings like '14:15', '4:55pm', '9:00 am' into minutes since 00:00."""
    if not time_str:
        return None
    s = time_str.strip().lower()
    m = re.match(r"^(\d{1,2}):(\d{2})\s*(am|pm)?$", s)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2))
    ampm = m.group(3)
    if ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    return hour * 60 + minute


def format_hotel_time(minutes: int) -> str:
    """Format minutes since 00:00 as HH:MM."""
    h = (minutes // 60) % 24
    m = minutes % 60
    return f"{h:02d}:{m:02d}"
