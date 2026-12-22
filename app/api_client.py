import asyncio
import logging
import os
import time
import httpx
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("hotel.api")


class RateLimiter:
    """Simple async rate limiter to stay safely below the 5 req/s API limit."""

    def __init__(self, max_per_second: float = 4.0):
        self._min_interval = 1.0 / max_per_second
        self._lock = asyncio.Lock()
        self._last_call = 0.0

    async def acquire(self):
        async with self._lock:
            now = time.monotonic()
            wait_time = self._min_interval - (now - self._last_call)
            if wait_time > 0:
                await asyncio.sleep(wait_time)
            self._last_call = time.monotonic()


class HotelAPIClient:
    """Async client for the Azzurro Hotels API with rate limiting and retries."""

    def __init__(self, max_rps: float = 4.0):
        self.base_url = (
            os.getenv("HOTEL_API_BASE_URL")
            or "https://ai-interview.azzurrohotels.com/api/hotel/v1"
        ).rstrip("/")
        api_key = os.getenv("HOTEL_API_KEY")

        if not api_key:
            raise ValueError("HOTEL_API_KEY is missing in .env or environment")

        self._limiter = RateLimiter(max_per_second=max_rps)
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            timeout=20.0,
        )

    async def _request(self, method: str, endpoint: str, json_data: dict | None = None) -> dict:
        retryable_statuses = {429, 500, 502, 503, 504}
        max_attempts = 4

        for attempt in range(max_attempts):
            await self._limiter.acquire()
            try:
                if method == "GET":
                    response = await self.client.get(endpoint)
                else:
                    response = await self.client.post(endpoint, json=json_data)

                if response.status_code in retryable_statuses and attempt < max_attempts - 1:
                    delay = min(2 ** attempt, 8)
                    logger.warning(
                        "%s %s returned %s; retrying in %ss",
                        method,
                        endpoint,
                        response.status_code,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue

                if response.status_code >= 400:
                    logger.error(
                        "%s %s failed (%s): %s",
                        method,
                        endpoint,
                        response.status_code,
                        response.text,
                    )
                response.raise_for_status()
                return response.json() if response.content else {}

            except httpx.TransportError as exc:
                if attempt == max_attempts - 1:
                    raise
                delay = min(2 ** attempt, 8)
                logger.warning(
                    "%s %s transport error (%s); retrying in %ss",
                    method,
                    endpoint,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        raise RuntimeError(f"{method} {endpoint} failed after {max_attempts} attempts")

    async def get(self, endpoint: str) -> dict:
        return await self._request("GET", endpoint)

    async def post(self, endpoint: str, data: dict) -> dict:
        return await self._request("POST", endpoint, json_data=data)

    async def get_status(self) -> dict:
        return await self.get("/status")

    async def get_rooms(self) -> dict:
        return await self.get("/rooms")

    async def get_all_bookings(self) -> dict:
        first = await self.get("/bookings?page=1")
        bookings = list(first.get("bookings", []))
        pages = first.get("pages", 1)
        for page in range(2, pages + 1):
            res = await self.get(f"/bookings?page={page}")
            bookings.extend(res.get("bookings", []))
        return {
            "report_time": first.get("report_time"),
            "bookings": bookings,
            "hotel_time": first.get("hotel_time"),
        }

    async def get_events(self, after: int = 0) -> dict:
        return await self.get(f"/events?after={after}")

    async def assign_room(self, booking_id: str, room: int) -> dict:
        return await self.post("/assign", {"booking_id": booking_id, "room": room})

    async def clean_room(self, room: int) -> dict:
        return await self.post("/clean", {"room": room})

    async def repair_room(self, room: int) -> dict:
        return await self.post("/repair", {"room": room})

    async def reply_message(
        self, message_id: str, text: str, topics: list[str], escalate: bool
    ) -> dict:
        return await self.post(
            "/reply",
            {
                "message_id": message_id,
                "text": text,
                "topics": topics,
                "escalate": escalate,
            },
        )

    async def close(self):
        await self.client.aclose()
