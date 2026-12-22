import re
from dataclasses import dataclass

VALID_TOPICS = {
    "room_problem",
    "noise",
    "late_arrival",
    "early_checkin",
    "refund",
    "lost_property",
    "safety",
    "question",
}


@dataclass
class MessageAnalysis:
    topics: list[str]
    escalate: bool
    needs_repair: bool
    reply_text: str


SAFETY_PATTERNS = [
    r"\bhurt\b",
    r"\binjur",
    r"\bbleed",
    r"\bblood\b",
    r"\bspark",
    r"\belectric",
    r"\bexposed wire",
    r"\bshock\b",
    r"\bsmoke\b",
    r"\bfire\b",
    r"\bburning\b",
    r"\bgas\b",
    r"\bcarbon monoxide\b",
    r"\bglass\b",
    r"\bsharp\b",
    r"\bunsafe\b",
    r"\bdanger",
    r"\bemergency\b",
    r"\btrapped\b",
    r"\bflood",
    r"\bslip",
    r"\bfell\b",
    r"\bfall\b",
    r"\bmedical\b",
    r"\ballerg",
    r"\bbreath",
    r"\bthreat",
    r"\blocked out\b",
    r"\block.{0,20}broken\b",
    r"\bdoor.{0,20}(won't|will not|doesn't|does not) (lock|close)\b",
]

REFUND_PATTERNS = [
    r"\brefund\b",
    r"\bmoney back\b",
    r"\bget my money\b",
    r"\bcompensat",
    r"\bdiscount\b",
    r"\bcharge(d)?\s+(me|us|twice|extra|wrong)\b",
    r"\bovercharg",
    r"\breimburs",
    r"\bcredit\b",
]

REPAIR_PATTERNS = [
    r"\bbroken\b",
    r"\bnot working\b",
    r"\bdoesn't work\b",
    r"\bdoes not work\b",
    r"\bwon't work\b",
    r"\bwill not work\b",
    r"\bout of order\b",
    r"\bmalfunction",
    r"\bleak",
    r"\bdrip",
    r"\bclog",
    r"\bblocked\b",
    r"\bstuck\b",
    r"\bcrack",
    r"\bspark",
    r"\bfaulty\b",
    r"\bdead\b",
    r"\bno hot water\b",
    r"\bno water\b",
    r"\bno power\b",
    r"\bno electricity\b",
    r"\bno heat\b",
    r"\bno ac\b",
    r"\bno air con",
    r"\b(ac|air conditioning|heater|heating|radiator|toilet|shower|sink|faucet|tap|drain|pipe|window|door|lock|light|bulb|outlet|socket|tv|television|fridge|kettle|wifi|router|thermostat|curtain|blind|bed|fan)\b",
]

NOISE_PATTERNS = [
    r"\bnoise\b",
    r"\bnoisy\b",
    r"\bloud\b",
    r"\bmusic\b",
    r"\bparty\b",
    r"\bbarking\b",
    r"\bconstruction\b",
    r"\bshout",
    r"\byell",
    r"\bcan't sleep\b",
    r"\bcannot sleep\b",
]

LATE_ARRIVAL_PATTERNS = [
    r"\blate arrival\b",
    r"\barriv(e|ing)\s+late\b",
    r"\bdelayed\b",
    r"\bflight.{0,20}late\b",
    r"\btrain.{0,20}late\b",
    r"\bcheck.?in late\b",
    r"\bafter\s+\d{1,2}\s*(pm|:\d{2})\b",
]

EARLY_CHECKIN_PATTERNS = [
    r"\bearly check.?in\b",
    r"\bcheck.?in early\b",
    r"\barriv(e|ing)\s+early\b",
    r"\bbefore check.?in\b",
    r"\bdrop off (my|our) (bag|luggage)\b",
]

LOST_PROPERTY_PATTERNS = [
    r"\bleft\s+(my|our|a|the)\b",
    r"\bforgot\s+(my|our|a|the)\b",
    r"\blost\b",
    r"\bmissing\b",
    r"\bfound\b.*\b(phone|wallet|charger|passport|bag|jacket|glasses|keys|watch|laptop)\b",
    r"\b(charger|wallet|passport|glasses|keys|watch|earbuds|headphones)\b",
]

QUESTION_PATTERNS = [
    r"\?",
    r"\bwhat time\b",
    r"\bwhere is\b",
    r"\bdo you have\b",
    r"\bis there\b",
    r"\bcan i\b",
    r"\bcould i\b",
    r"\bhow do i\b",
    r"\bwifi\b",
    r"\bbreakfast\b",
    r"\bparking\b",
    r"\bcheckout\b",
    r"\bcheck-out\b",
]


def _matches_any(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text) for p in patterns)


def analyze_message(text: str) -> MessageAnalysis:
    """Classify guest message topics, escalation, repair need, and draft a safe reply."""
    lower = (text or "").lower()
    topics: list[str] = []

    is_safety = _matches_any(lower, SAFETY_PATTERNS)
    is_refund = _matches_any(lower, REFUND_PATTERNS)
    is_repair = _matches_any(lower, REPAIR_PATTERNS)
    is_noise = _matches_any(lower, NOISE_PATTERNS)
    is_late = _matches_any(lower, LATE_ARRIVAL_PATTERNS)
    is_early = _matches_any(lower, EARLY_CHECKIN_PATTERNS)
    is_lost = _matches_any(lower, LOST_PROPERTY_PATTERNS)
    is_question = _matches_any(lower, QUESTION_PATTERNS)

    if is_safety:
        topics.append("safety")
    if is_refund:
        topics.append("refund")
    if is_repair or (
        any(w in lower for w in ("dirty", "smell", "cold", "hot", "stain", "bug", "pest", "towel", "sheet"))
        and not is_lost
    ):
        topics.append("room_problem")
    if is_noise:
        topics.append("noise")
    if is_late:
        topics.append("late_arrival")
    if is_early:
        topics.append("early_checkin")
    if is_lost:
        topics.append("lost_property")
    if is_question and not topics:
        topics.append("question")
    elif is_question and "question" not in topics and not (is_safety or is_refund):
        # Include question if they asked something alongside another non-critical topic
        topics.append("question")

    if not topics:
        topics.append("question")

    # Escalate ONLY when guest wants money back or someone could get hurt
    escalate = bool(is_safety or is_refund)

    # Determine if repair person should be dispatched
    # Only dispatch repair if there's an actual physical/maintenance problem
    needs_repair = bool(
        is_repair
        and not (
            # Avoid dispatching repair just for a Wi-Fi password question
            re.search(r"\bwifi\b", lower)
            and not any(w in lower for w in ("broken", "not working", "down", "no wifi", "disconnected"))
            and len(topics) == 1
        )
    )

    # Build a helpful, polite, policy-compliant reply (NEVER promise a refund!)
    parts: list[str] = []
    if is_safety:
        parts.append(
            "Thank you for alerting us immediately. Your safety is our top priority — "
            "I have escalated this to our duty manager right away"
            + (" and dispatched our maintenance technician to your room." if needs_repair else ".")
        )
    elif needs_repair:
        parts.append(
            "Thank you for letting us know about the issue in your room. "
            "We have scheduled our repair technician to come fix it as soon as possible."
        )
    elif "room_problem" in topics:
        parts.append(
            "Thank you for bringing this to our attention. "
            "We are looking into this right away to make sure your room is comfortable."
        )

    if is_noise:
        parts.append(
            "We sincerely apologize for the noise disturbance and are addressing it immediately."
        )

    if is_late:
        parts.append(
            "Thank you for letting us know about your late arrival — we have noted it on your booking "
            "and your room will be ready when you arrive (our reception operates until 22:00)."
        )

    if is_early:
        parts.append(
            "Thank you for letting us know about your early arrival. We will do our best to have a "
            "clean, suitable room ready for you as soon as possible."
        )

    if is_lost:
        parts.append(
            "We have logged your lost property report and are checking with our housekeeping team "
            "to locate your item and follow up with you."
        )

    if is_refund:
        parts.append(
            "I have escalated your request regarding a refund/billing adjustment to our hotel manager, "
            "who will review it and get back to you directly."
        )

    if not parts:
        parts.append(
            "Thank you for your message! We have received your inquiry and are happy to help."
        )

    reply_text = " ".join(parts)
    # Deduplicate and filter topics just in case
    clean_topics = [t for t in dict.fromkeys(topics) if t in VALID_TOPICS]
    return MessageAnalysis(
        topics=clean_topics,
        escalate=escalate,
        needs_repair=needs_repair,
        reply_text=reply_text,
    )
