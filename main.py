import asyncio
import logging
import sys
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.api_client import HotelAPIClient
from app.hotel_runner import HotelRunner


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler("hotel.log", encoding="utf-8"),
        ],
    )


setup_logging()

client: HotelAPIClient | None = None
runner: HotelRunner | None = None
runner_task: asyncio.Task | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global client, runner, runner_task
    client = HotelAPIClient(max_rps=4.0)
    runner = HotelRunner(client)
    runner_task = asyncio.create_task(runner.run())
    try:
        yield
    finally:
        if runner_task and not runner_task.done():
            runner_task.cancel()
            try:
                await runner_task
            except asyncio.CancelledError:
                pass
        if client:
            await client.close()


app = FastAPI(title="Autonomous Hotel Manager", lifespan=lifespan)


@app.get("/")
def status():
    if not runner:
        return {"status": "starting"}
    return {
        "hotel_time": runner.hotel_time,
        "finished": runner.finished,
        "stats": runner.stats,
        "waiting_arrivals": runner.waiting_arrivals,
        "repair_queue": runner.repair_queue,
        "repair_in_progress": runner.repair_in_progress,
        "blocked_rooms": sorted(runner.blocked_rooms),
        "blocked_floors": sorted(runner.blocked_floors),
        "notices": runner.notices,
    }


@app.get("/rooms")
def get_rooms():
    if not runner:
        return {"rooms": []}
    return {"hotel_time": runner.hotel_time, "rooms": list(runner.rooms.values())}


@app.get("/bookings")
def get_bookings():
    if not runner:
        return {"bookings": []}
    return {"hotel_time": runner.hotel_time, "bookings": list(runner.bookings.values())}


class AssignRequest(BaseModel):
    booking_id: str
    room: int


class RoomActionRequest(BaseModel):
    room: int


class ReplyRequest(BaseModel):
    message_id: str
    text: str
    topics: list[str] = Field(default_factory=list)
    escalate: bool = False


@app.get("/notices")
def get_notices():
    if not runner:
        return {"notices": []}
    return {"hotel_time": runner.hotel_time, "notices": runner.notices}


@app.get("/messages")
def get_messages():
    if not runner:
        return {"messages": []}
    return {
        "hotel_time": runner.hotel_time,
        "messages": [
            {**m, "replied": m["message_id"] in runner.replied_messages}
            for m in runner.messages
        ],
    }


def _raise_upstream_error(exc: Exception):
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
        try:
            detail = exc.response.json()
        except Exception:
            detail = exc.response.text or str(exc)
        raise HTTPException(status_code=status_code, detail=detail)
    raise HTTPException(status_code=502, detail=str(exc))


@app.post("/assign")
async def manual_assign(req: AssignRequest):
    if not client or not runner:
        raise HTTPException(status_code=503, detail="Hotel runner not initialized")
    try:
        res = await client.assign_room(req.booking_id, req.room)
        if req.booking_id in runner.bookings:
            runner.bookings[req.booking_id]["room"] = req.room
        runner.stats["assigned"] += 1
        return res
    except Exception as exc:
        _raise_upstream_error(exc)


@app.post("/clean")
async def manual_clean(req: RoomActionRequest):
    if not client or not runner:
        raise HTTPException(status_code=503, detail="Hotel runner not initialized")
    try:
        res = await client.clean_room(req.room)
        runner.cleaning_started_at[req.room] = runner.hotel_minutes
        runner.stats["cleaned"] += 1
        return res
    except Exception as exc:
        _raise_upstream_error(exc)


@app.post("/repair")
async def manual_repair(req: RoomActionRequest):
    if not client or not runner:
        raise HTTPException(status_code=503, detail="Hotel runner not initialized")
    try:
        res = await client.repair_room(req.room)
        runner.repair_in_progress = req.room
        runner.repair_started_at = runner.hotel_minutes
        runner.stats["repaired"] += 1
        return res
    except Exception as exc:
        _raise_upstream_error(exc)


@app.post("/reply")
async def manual_reply(req: ReplyRequest):
    if not client or not runner:
        raise HTTPException(status_code=503, detail="Hotel runner not initialized")
    try:
        res = await client.reply_message(req.message_id, req.text, req.topics, req.escalate)
        runner.replied_messages.add(req.message_id)
        runner.stats["replied"] += 1
        return res
    except Exception as exc:
        _raise_upstream_error(exc)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=False)
