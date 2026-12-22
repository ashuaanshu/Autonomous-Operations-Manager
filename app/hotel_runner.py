import asyncio
import logging
import re
from datetime import datetime

from app.api_client import HotelAPIClient
from app.message_handler import analyze_message
from app.room_manager import (
    booking_priority_key,
    is_room_suitable,
    select_best_room,
)
from app.time_utils import parse_hotel_time

logger = logging.getLogger("hotel.runner")


class HotelRunner:
    """Autonomous hotel operations manager."""

    def __init__(self, client: HotelAPIClient):
        self.client = client
        self.hotel_time: str = "06:00"
        self.hotel_minutes: int = 360
        self.finished: bool = False

        self.rooms: dict[int, dict] = {}
        self.bookings: dict[str, dict] = {}
        self.last_event_id: int = 0
        self.seen_event_ids: set[int] = set()

        self.dirty_since: dict[int, int] = {}
        self.cleaning_started_at: dict[int, int] = {}
        self.max_cleaners: int = 2

        self.repair_queue: list[int] = []
        self.repair_in_progress: int | None = None
        self.repair_started_at: int | None = None

        self.replied_messages: set[str] = set()
        self.messages: list[dict] = []
        self.waiting_arrivals: list[str] = []
        self.blocked_rooms: set[int] = set()
        self.no_clean_rooms: set[int] = set()
        self.blocked_floors: set[int] = set()
        self.notices: list[dict] = []
        self.stats = {
            "assigned": 0,
            "cleaned": 0,
            "repaired": 0,
            "replied": 0,
            "notices": 0,
        }

    def _update_time(self, hotel_time: str | None):
        if hotel_time:
            self.hotel_time = hotel_time
            parsed = parse_hotel_time(hotel_time)
            if parsed is not None:
                self.hotel_minutes = parsed

    async def initialize(self):
        status = await self.client.get_status()
        self.finished = bool(status.get("finished", False))
        self._update_time(status.get("hotel_time"))
        if self.finished:
            logger.info("Hotel day is already finished (hotel_time=%s).", self.hotel_time)
            return

        await self._sync_rooms()
        await self._sync_bookings(initial=True)
        await self._poll_events()

        logger.info(
            "Initialized at hotel_time=%s | rooms=%d | bookings=%d | last_event_id=%d",
            self.hotel_time,
            len(self.rooms),
            len(self.bookings),
            self.last_event_id,
        )

    async def _sync_rooms(self):
        data = await self.client.get_rooms()
        self._update_time(data.get("hotel_time"))
        for r in data.get("rooms", []):
            rnum = r["room"]
            self.rooms[rnum] = r
            if not r.get("clean", True) and rnum not in self.dirty_since:
                self.dirty_since[rnum] = self.hotel_minutes
            elif r.get("clean", True):
                self.dirty_since.pop(rnum, None)
                self.cleaning_started_at.pop(rnum, None)
            if not r.get("cleaner_inside", False):
                # Only clear if it's been >5 mins or confirmed clean
                pass

    async def _sync_bookings(self, initial: bool = False):
        data = await self.client.get_all_bookings()
        self._update_time(data.get("hotel_time"))
        for b in data.get("bookings", []):
            bid = b["booking_id"]
            if initial or bid not in self.bookings:
                self.bookings[bid] = b

    async def _poll_events(self):
        while True:
            res = await self.client.get_events(after=self.last_event_id)
            self._update_time(res.get("hotel_time"))
            events = res.get("events", [])
            next_id = res.get("next", self.last_event_id)

            for ev in events:
                await self._handle_event(ev)

            if next_id > self.last_event_id:
                self.last_event_id = next_id

            if len(events) < 50:
                break

    async def _handle_event(self, ev: dict):
        eid = ev.get("event_id")
        if eid is not None:
            if eid in self.seen_event_ids:
                return
            self.seen_event_ids.add(eid)

        etype = ev.get("type")
        occurred_at = ev.get("occurred_at", self.hotel_time)
        data = ev.get("data") or {}
        logger.info("EVENT [%s] %s: %s", occurred_at, etype, data)

        if etype == "booking.created":
            bid = data.get("booking_id")
            if bid:
                self.bookings[bid] = data

        elif etype == "booking.changed":
            bid = data.get("booking_id")
            if bid and bid in self.bookings:
                self.bookings[bid].update(data)
                b = self.bookings[bid]
                assigned_room = b.get("room")
                if assigned_room and assigned_room in self.rooms:
                    room_obj = self.rooms[assigned_room]
                    if not is_room_suitable(
                        room_obj,
                        b,
                        blocked_rooms=self.blocked_rooms,
                        blocked_floors=self.blocked_floors,
                        allow_dirty=(b.get("status") == "in_house"),
                    ):
                        logger.warning(
                            "Booking %s changed and room %s is no longer suitable; reassigning.",
                            bid,
                            assigned_room,
                        )
                        await self._assign_booking(bid)

        elif etype == "booking.cancelled":
            bid = data.get("booking_id")
            if bid and bid in self.bookings:
                self.bookings[bid]["status"] = "cancelled"
                self.bookings[bid]["room"] = None
            if bid in self.waiting_arrivals:
                self.waiting_arrivals.remove(bid)

        elif etype == "guest.arrived":
            bid = data.get("booking_id")
            if bid:
                if bid not in self.bookings:
                    await self._sync_bookings()
                b = self.bookings.get(bid)
                if b:
                    b["status"] = "in_house"
                    await self._handle_arrival(bid)

        elif etype == "guest.checked_out":
            bid = data.get("booking_id")
            rnum = data.get("room")
            if bid and bid in self.bookings:
                self.bookings[bid]["status"] = "checked_out"
            if rnum and rnum in self.rooms:
                self.rooms[rnum]["occupied_by"] = None
                self.rooms[rnum]["clean"] = False
                self.dirty_since[rnum] = self.hotel_minutes

        elif etype == "cleaning.finished":
            rnum = data.get("room")
            if rnum and rnum in self.rooms:
                self.rooms[rnum]["clean"] = True
                self.rooms[rnum]["cleaner_inside"] = False
                self.dirty_since.pop(rnum, None)
                self.cleaning_started_at.pop(rnum, None)

        elif etype == "repair.finished":
            rnum = data.get("room")
            if self.repair_in_progress == rnum:
                self.repair_in_progress = None
                self.repair_started_at = None
            if rnum in self.repair_queue:
                self.repair_queue.remove(rnum)

        elif etype == "message.received":
            await self._handle_message(data)

        elif etype == "notice":
            await self._handle_notice(data.get("text", ""), occurred_at)

    async def _handle_arrival(self, bid: str):
        b = self.bookings.get(bid)
        if not b:
            return
        assigned = b.get("room")
        if assigned and assigned in self.rooms:
            r = self.rooms[assigned]
            occ = r.get("occupied_by")
            if (
                (occ is None or occ == bid)
                and r.get("clean", False)
                and not r.get("cleaner_inside", False)
                and is_room_suitable(
                    r,
                    b,
                    blocked_rooms=self.blocked_rooms,
                    blocked_floors=self.blocked_floors,
                )
            ):
                # Already has a valid pre-assigned room; ensure API knows if needed
                if occ is None:
                    await self._call_assign(bid, assigned)
                return

        ok = await self._assign_booking(bid)
        if not ok and bid not in self.waiting_arrivals:
            self.waiting_arrivals.append(bid)
            logger.warning("No clean suitable room yet for arrived guest %s; queued!", bid)

    def _reserved_rooms(self, exclude_booking_id: str | None = None) -> set[int]:
        reserved: set[int] = set()
        for bid, b in self.bookings.items():
            if bid == exclude_booking_id:
                continue
            if b.get("status") in ("in_house", "expected") and b.get("room"):
                reserved.add(b["room"])
        for rnum, r in self.rooms.items():
            if r.get("occupied_by") is not None and r.get("occupied_by") != exclude_booking_id:
                reserved.add(rnum)
        return reserved

    async def _call_assign(self, bid: str, rnum: int) -> bool:
        try:
            await self.client.assign_room(bid, rnum)
            self.bookings[bid]["room"] = rnum
            if self.bookings[bid].get("status") == "in_house" and rnum in self.rooms:
                self.rooms[rnum]["occupied_by"] = bid
            self.stats["assigned"] += 1
            logger.info("ASSIGNED booking %s -> room %s", bid, rnum)
            return True
        except Exception as exc:
            logger.error("Failed to assign %s -> %s: %s", bid, rnum, exc)
            return False

    async def _assign_booking(self, bid: str) -> bool:
        b = self.bookings.get(bid)
        if not b or b.get("status") in ("cancelled", "checked_out"):
            return False

        reserved = self._reserved_rooms(exclude_booking_id=bid)
        best = select_best_room(
            list(self.rooms.values()),
            b,
            reserved_rooms=reserved,
            blocked_rooms=self.blocked_rooms,
            blocked_floors=self.blocked_floors,
        )

        # If no unreserved room, check if we can steal a room pre-assigned to a later `expected` booking
        if not best and b.get("status") == "in_house":
            in_house_reserved = {
                other["room"]
                for obid, other in self.bookings.items()
                if obid != bid and other.get("status") == "in_house" and other.get("room")
            }
            for rnum, r in self.rooms.items():
                if r.get("occupied_by") is not None and r.get("occupied_by") != bid:
                    in_house_reserved.add(rnum)

            best = select_best_room(
                list(self.rooms.values()),
                b,
                reserved_rooms=in_house_reserved,
                blocked_rooms=self.blocked_rooms,
                blocked_floors=self.blocked_floors,
            )
            if best:
                for obid, other in self.bookings.items():
                    if obid != bid and other.get("status") == "expected" and other.get("room") == best["room"]:
                        logger.info("Releasing pre-assigned room %s from expected %s for arrived %s", best["room"], obid, bid)
                        other["room"] = None

        if not best:
            return False

        return await self._call_assign(bid, best["room"])

    async def _process_waiting_arrivals(self):
        still_waiting = []
        for bid in self.waiting_arrivals:
            b = self.bookings.get(bid)
            if not b or b.get("status") in ("cancelled", "checked_out"):
                continue
            ok = await self._assign_booking(bid)
            if not ok:
                still_waiting.append(bid)
        self.waiting_arrivals = still_waiting

    async def _preassign_upcoming_bookings(self):
        expected = [
            b for b in self.bookings.values()
            if b.get("status") == "expected" and not b.get("room")
        ]
        if not expected:
            return

        def sort_key(b: dict):
            arr = parse_hotel_time(b.get("arrival_time"))
            arr_val = arr if arr is not None else 9999
            return (arr_val, booking_priority_key(b))

        expected.sort(key=sort_key)

        for b in expected:
            arr = parse_hotel_time(b.get("arrival_time"))
            # Pre-assign if arriving within 90 hotel minutes (or arrival_time unknown)
            if arr is None or arr <= self.hotel_minutes + 90:
                await self._assign_booking(b["booking_id"])

    async def _run_cleaning_scheduler(self):
        # Clean up stale cleaning_started_at (> 40 hotel mins)
        stale = [
            r for r, t in self.cleaning_started_at.items()
            if self.hotel_minutes - t > 40
        ]
        for r in stale:
            self.cleaning_started_at.pop(r, None)

        active_cleaners = {
            r["room"] for r in self.rooms.values() if r.get("cleaner_inside")
        } | set(self.cleaning_started_at.keys())

        if len(active_cleaners) >= self.max_cleaners:
            return

        in_house_rooms = {
            b["room"] for b in self.bookings.values()
            if b.get("status") == "in_house" and b.get("room")
        }

        dirty_rooms = [
            r for r in self.rooms.values()
            if not r.get("clean", True)
            and not r.get("cleaner_inside", False)
            and r.get("occupied_by") is None
            and r["room"] not in in_house_rooms
            and r["room"] not in self.cleaning_started_at
            and r["room"] not in self.no_clean_rooms
            and r["floor"] not in self.blocked_floors
        ]

        if not dirty_rooms:
            return

        def clean_priority(r: dict):
            rnum = r["room"]
            dirty_time = self.dirty_since.get(rnum, self.hotel_minutes)
            # Prioritize floor 1 and family rooms slightly if dirty around the same time,
            # while ensuring oldest dirty room is always cleaned well before 4 hours.
            age = self.hotel_minutes - dirty_time
            urgent = 0 if age >= 120 else 1
            floor1_or_family = 0 if (r["floor"] == 1 or r["type"] == "family") else 1
            return (urgent, -age, floor1_or_family, rnum)

        dirty_rooms.sort(key=clean_priority)

        slots = self.max_cleaners - len(active_cleaners)
        for r in dirty_rooms[:slots]:
            rnum = r["room"]
            try:
                await self.client.clean_room(rnum)
                self.cleaning_started_at[rnum] = self.hotel_minutes
                r["cleaner_inside"] = True
                self.stats["cleaned"] += 1
                logger.info("DISPATCHED cleaner -> room %s", rnum)
            except Exception as exc:
                logger.error("Failed to clean room %s: %s", rnum, exc)

    async def _run_repair_scheduler(self):
        if self.repair_in_progress is not None:
            if self.repair_started_at is not None and (self.hotel_minutes - self.repair_started_at) > 55:
                logger.warning("Repair timeout fallback cleared for room %s", self.repair_in_progress)
                self.repair_in_progress = None
                self.repair_started_at = None
            else:
                return

        if not self.repair_queue:
            return

        rnum = self.repair_queue.pop(0)
        try:
            await self.client.repair_room(rnum)
            self.repair_in_progress = rnum
            self.repair_started_at = self.hotel_minutes
            self.stats["repaired"] += 1
            logger.info("DISPATCHED repair -> room %s", rnum)
        except Exception as exc:
            logger.error("Failed to repair room %s: %s", rnum, exc)

    async def _handle_message(self, data: dict):
        mid = data.get("message_id")
        if mid:
            self.messages.append(
                {
                    "message_id": mid,
                    "booking_id": data.get("booking_id"),
                    "text": data.get("text", ""),
                    "replied": mid in self.replied_messages,
                }
            )
        if not mid or mid in self.replied_messages:
            return

        bid = data.get("booking_id")
        text = data.get("text", "")
        analysis = analyze_message(text)

        try:
            await self.client.reply_message(
                message_id=mid,
                text=analysis.reply_text,
                topics=analysis.topics,
                escalate=analysis.escalate,
            )
            self.replied_messages.add(mid)
            self.stats["replied"] += 1
            logger.info(
                "REPLIED to %s (booking=%s) | topics=%s | escalate=%s",
                mid,
                bid,
                analysis.topics,
                analysis.escalate,
            )
        except Exception as exc:
            if "409" in str(exc):
                self.replied_messages.add(mid)
                logger.info("Message %s was already replied (409); skipping.", mid)
            else:
                logger.error("Failed to reply to message %s: %s", mid, exc)

        if analysis.needs_repair and bid:
            rnum = None
            if bid in self.bookings:
                rnum = self.bookings[bid].get("room")
            if not rnum:
                for r in self.rooms.values():
                    if r.get("occupied_by") == bid:
                        rnum = r["room"]
                        break
            if rnum and rnum not in self.repair_queue and rnum != self.repair_in_progress:
                if "safety" in analysis.topics:
                    self.repair_queue.insert(0, rnum)
                else:
                    self.repair_queue.append(rnum)
                logger.info("QUEUED repair for room %s (from message %s)", rnum, mid)

    async def _handle_notice(self, text: str, occurred_at: str):
        self.notices.append({"occurred_at": occurred_at, "text": text})
        self.stats["notices"] += 1
        banner = (
            "\n" + "=" * 70 + "\n"
            f"CRITICAL NOTICE AT {occurred_at}:\n{text}\n"
            + "=" * 70 + "\n"
        )
        logger.warning(banner)
        with open("notices.log", "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat()}] [hotel_time={occurred_at}] {text}\n")

        lower = text.lower()
        mentioned_rooms = [int(m.group(1)) for m in re.finditer(r"\b([1-4]0[1-5])\b", lower)]

        # Heuristic auto-handling for common facility / inspection notices
        # 1. Rooms that must be vacated / kept empty & clean / out of service
        if any(
            kw in lower
            for kw in (
                "out of service",
                "closed",
                "unusable",
                "evacuate",
                "shut down",
                "flooded",
                "no power",
                "no water",
                "must be empty",
                "need to be moved",
                "needs to be moved",
                "vacate",
                "empty and clean",
                "inspector",
            )
        ):
            is_facility_closure = any(
                kw in lower for kw in ("out of service", "closed", "unusable", "flooded", "no power", "no water")
            )
            for rnum in mentioned_rooms:
                if rnum in self.rooms:
                    self.blocked_rooms.add(rnum)
                    if is_facility_closure:
                        self.no_clean_rooms.add(rnum)
                    logger.warning("Notice: blocking room %s (no_clean=%s)", rnum, is_facility_closure)
                    await self._relocate_if_occupied(rnum)

            # Floor closure
            for m in re.finditer(r"\bfloor\s+(1|2|3|4)\b", lower):
                fl = int(m.group(1))
                self.blocked_floors.add(fl)
                logger.warning("Notice: blocking floor %s", fl)
                for rnum, r in self.rooms.items():
                    if r["floor"] == fl:
                        await self._relocate_if_occupied(rnum)

        # 2. Cleaner availability notice (e.g. "one cleaner is sick")
        if "cleaner" in lower and any(kw in lower for kw in ("sick", "ill", "home", "unavailable", "only 1", "only one")):
            self.max_cleaners = 1
            logger.warning("Notice: reducing max_cleaners to 1")

    async def _relocate_if_occupied(self, rnum: int):
        for bid, b in self.bookings.items():
            if b.get("status") == "in_house" and b.get("room") == rnum:
                logger.warning("Relocating guest %s out of blocked room %s", bid, rnum)
                await self._assign_booking(bid)

    async def run(self):
        await self.initialize()
        tick = 0
        while not self.finished:
            try:
                await self._poll_events()
                await self._sync_rooms()
                await self._process_waiting_arrivals()
                await self._preassign_upcoming_bookings()
                await self._run_cleaning_scheduler()
                await self._run_repair_scheduler()

                if tick % 10 == 0:
                    status = await self.client.get_status()
                    self.finished = bool(status.get("finished", False))
                    self._update_time(status.get("hotel_time"))
                    logger.info(
                        "HEARTBEAT hotel_time=%s | finished=%s | waiting=%d | repair_q=%d",
                        self.hotel_time,
                        self.finished,
                        len(self.waiting_arrivals),
                        len(self.repair_queue),
                    )

                if tick % 30 == 0:
                    await self._sync_bookings(initial=False)

                tick += 1
                await asyncio.sleep(1.0)

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Error in main loop: %s", exc)
                await asyncio.sleep(2.0)

        logger.info(
            "Hotel day finished at %s! Summary: assigned=%d, cleaned=%d, repaired=%d, replied=%d, notices=%d",
            self.hotel_time,
            self.stats["assigned"],
            self.stats["cleaned"],
            self.stats["repaired"],
            self.stats["replied"],
            self.stats["notices"],
        )
