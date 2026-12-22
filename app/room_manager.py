import re
from dataclasses import dataclass, field

ROOM_RANK = {
    "single": 1,
    "double": 2,
    "family": 3,
}

FLOOR_WORDS = {
    "1": 1, "1st": 1, "first": 1, "ground": 1,
    "2": 2, "2nd": 2, "second": 2,
    "3": 3, "3rd": 3, "third": 3,
    "4": 4, "4th": 4, "fourth": 4, "top": 4,
}


@dataclass
class CommentConstraints:
    min_floor: int | None = None
    max_floor: int | None = None
    exact_floor: int | None = None
    forbidden_floors: set[int] = field(default_factory=set)
    min_room_rank: int = 1
    preferred_room: int | None = None
    quiet_preferred: bool = False
    low_floor_preferred: bool = False


def _word_to_floor(word: str) -> int | None:
    return FLOOR_WORDS.get(word.lower())


def parse_comment_constraints(comment: str | None) -> CommentConstraints:
    """Extract room and floor constraints from a booking's free-text comment."""
    c = CommentConstraints()
    if not comment:
        return c

    text = comment.lower()

    # Specific room number request (e.g., "room 203")
    room_match = re.search(r"\broom\s+(\d{3})\b", text)
    if room_match:
        c.preferred_room = int(room_match.group(1))

    # Mobility / step-free requirements -> floor 1
    if any(
        kw in text
        for kw in (
            "wheelchair",
            "step-free",
            "step free",
            "no stairs",
            "can't do stairs",
            "cannot do stairs",
            "cannot climb stairs",
            "can't climb stairs",
            "mobility",
            "crutches",
            "broken leg",
            "bad knee",
            "bad knees",
            "ground floor",
            "first floor only",
        )
    ):
        c.max_floor = 1

    # Heights / low floor requirements
    # e.g. "nothing above the second floor", "scared of heights", "floor 2 or lower"
    above_match = re.search(
        r"(?:nothing above|not above|no higher than|below|max(?:imum)?)\s+(?:the\s+)?(1st|2nd|3rd|4th|first|second|third|fourth|ground|\d)\s*(?:floor)?",
        text,
    )
    if above_match:
        fl = _word_to_floor(above_match.group(1))
        if fl:
            c.max_floor = min(c.max_floor, fl) if c.max_floor else fl

    lower_match = re.search(
        r"floor\s*(1|2|3|4)\s+or\s+(?:lower|below)",
        text,
    )
    if lower_match:
        fl = int(lower_match.group(1))
        c.max_floor = min(c.max_floor, fl) if c.max_floor else fl

    if any(kw in text for kw in ("scared of heights", "afraid of heights", "fear of heights", "vertigo")):
        c.max_floor = min(c.max_floor, 2) if c.max_floor else 2
        c.low_floor_preferred = True

    if "low floor" in text or "lower floor" in text:
        c.low_floor_preferred = True

    # Minimum floor / street noise / high floor requirements
    # e.g. "floor 3 or higher", "at least floor 2", "3rd floor or above"
    min_fl_match = re.search(
        r"(?:floor\s*(1|2|3|4)\s+or\s+(?:higher|above|up)|(?:at least|min(?:imum)?)\s+(?:the\s+)?(1st|2nd|3rd|4th|first|second|third|fourth|\d)\s*(?:floor)?|(1st|2nd|3rd|4th|first|second|third|fourth)\s+floor\s+or\s+(?:higher|above))",
        text,
    )
    if min_fl_match:
        raw = next((g for g in min_fl_match.groups() if g), None)
        fl = _word_to_floor(raw) if raw else None
        if fl:
            c.min_floor = max(c.min_floor, fl) if c.min_floor else fl

    if "street noise" in text or "away from street" in text or "away from the street" in text:
        c.min_floor = max(c.min_floor, 3) if c.min_floor else 3
        c.quiet_preferred = True

    if "top floor" in text or "highest floor" in text:
        c.min_floor = max(c.min_floor, 4) if c.min_floor else 4

    if any(kw in text for kw in ("quiet", "light sleeper", "high floor", "higher floor")):
        c.quiet_preferred = True

    # Forbidden floors: "not floor 1", "avoid the 4th floor"
    for m in re.finditer(
        r"(?:not|avoid|no)\s+(?:the\s+)?(?:(1st|2nd|3rd|4th|first|second|third|fourth|ground)\s+floor|floor\s*(1|2|3|4))",
        text,
    ):
        raw = m.group(1) or m.group(2)
        fl = _word_to_floor(raw)
        if fl:
            c.forbidden_floors.add(fl)

    # Room size / bed upgrades
    if any(
        kw in text
        for kw in (
            "bigger bed",
            "larger bed",
            "double bed",
            "king bed",
            "queen bed",
            "two beds",
            "2 beds",
            "twin beds",
        )
    ):
        c.min_room_rank = max(c.min_room_rank, ROOM_RANK["double"])

    if any(
        kw in text
        for kw in (
            "family room",
            "crib",
            "cot",
            "baby bed",
            "extra bed",
            "three beds",
            "3 beds",
            "large room",
            "spacious",
        )
    ):
        c.min_room_rank = max(c.min_room_rank, ROOM_RANK["family"])

    return c


def is_room_suitable(
    room: dict,
    booking: dict,
    blocked_rooms: set[int] | None = None,
    blocked_floors: set[int] | None = None,
    allow_dirty: bool = False,
) -> bool:
    """Check whether a room satisfies all hard constraints for a booking."""
    if blocked_rooms and room["room"] in blocked_rooms:
        return False
    if blocked_floors and room["floor"] in blocked_floors:
        return False
    if not allow_dirty and not room.get("clean", True):
        return False
    if room.get("cleaner_inside", False):
        return False

    constraints = parse_comment_constraints(booking.get("comment"))
    required_rank = max(
        ROOM_RANK.get(booking.get("room_type", "single"), 1),
        constraints.min_room_rank,
    )
    if ROOM_RANK.get(room["type"], 0) < required_rank:
        return False

    floor = room["floor"]
    if booking.get("step_free") and floor != 1:
        return False
    if constraints.min_floor is not None and floor < constraints.min_floor:
        return False
    if constraints.max_floor is not None and floor > constraints.max_floor:
        return False
    if constraints.exact_floor is not None and floor != constraints.exact_floor:
        return False
    if floor in constraints.forbidden_floors:
        return False

    return True


def select_best_room(
    rooms: list[dict],
    booking: dict,
    reserved_rooms: set[int] | None = None,
    blocked_rooms: set[int] | None = None,
    blocked_floors: set[int] | None = None,
) -> dict | None:
    """Select the best available, clean, suitable room for a booking."""
    reserved = reserved_rooms or set()
    constraints = parse_comment_constraints(booking.get("comment"))
    required_rank = max(
        ROOM_RANK.get(booking.get("room_type", "single"), 1),
        constraints.min_room_rank,
    )

    candidates = []
    for room in rooms:
        if room["occupied_by"] is not None:
            continue
        if room["room"] in reserved:
            continue
        if not is_room_suitable(
            room,
            booking,
            blocked_rooms=blocked_rooms,
            blocked_floors=blocked_floors,
        ):
            continue
        candidates.append(room)

    if not candidates:
        return None

    needs_floor_1 = bool(booking.get("step_free")) or (constraints.max_floor == 1)

    def sort_key(room: dict):
        room_rank = ROOM_RANK[room["type"]]
        # 1. Exact preferred room if requested
        not_preferred = 0 if room["room"] == constraints.preferred_room else 1
        # 2. Avoid wasting bigger rooms (especially family)
        upgrade_waste = room_rank - required_rank
        # 3. Preserve floor 1 for step_free / floor-1 guests when possible
        waste_floor_1 = 1 if (not needs_floor_1 and room["floor"] == 1) else 0
        # 4. Soft floor preference
        if constraints.quiet_preferred:
            floor_pref = -room["floor"]
        elif constraints.low_floor_preferred:
            floor_pref = room["floor"]
        else:
            floor_pref = room["floor"]
        return (not_preferred, upgrade_waste, waste_floor_1, floor_pref, room["room"])

    candidates.sort(key=sort_key)
    return candidates[0]


def booking_priority_key(booking: dict) -> tuple:
    """Sort key so more constrained / earlier-arriving bookings get rooms first."""
    constraints = parse_comment_constraints(booking.get("comment"))
    must_floor_1 = 0 if (booking.get("step_free") or constraints.max_floor == 1) else 1
    has_floor_constraint = 0 if (
        constraints.min_floor or constraints.max_floor or constraints.exact_floor or constraints.forbidden_floors
    ) else 1
    rank = -max(ROOM_RANK.get(booking.get("room_type", "single"), 1), constraints.min_room_rank)
    return (must_floor_1, has_floor_constraint, rank)
