"""Small Twilio-compatible SMS webhook for the found-animal MVP."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs
from xml.sax.saxutils import escape

from fastapi import FastAPI, Request, Response


ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.environ.get("PET_RESCUE_DB", ROOT / "pet_rescue.sqlite3"))
RESOURCES_PATH = Path(os.environ.get("PET_RESCUE_RESOURCES", ROOT / "data" / "resources.json"))
app = FastAPI(title="Pet Rescue SMS", version="0.1.0")


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    return db


def initialize_database() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                phone TEXT PRIMARY KEY,
                step TEXT NOT NULL,
                data_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reporter_phone TEXT NOT NULL,
                animal_type TEXT NOT NULL,
                user_reported_breed TEXT,
                system_matched_breed TEXT,
                system_breed_confidence REAL,
                color_size_notes TEXT,
                photo_media_url TEXT,
                location_text TEXT NOT NULL,
                seen_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
            );
            CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reporter_phone TEXT NOT NULL,
                report_id INTEGER,
                rating TEXT,
                comment TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(report_id) REFERENCES reports(id)
            );
            """
        )


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_resources() -> list[dict[str, str]]:
    try:
        return json.loads(RESOURCES_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def resource_text(location: str) -> str:
    normalized_location = location.casefold()
    resources = [
        item for item in load_resources()
        if item.get("area", "").casefold() in normalized_location
    ]
    if not resources:
        return "I don’t have a verified resource contact listed for that area yet. If you share the city, I can look for a local contact."
    lines = ["Here are local resources near your area:"]
    lines.extend(f"• {item['name']}: {item['phone']}" for item in resources)
    return "\n".join(lines)


def get_conversation(phone: str) -> tuple[str | None, dict]:
    with connect() as db:
        row = db.execute(
            "SELECT step, data_json FROM conversations WHERE phone = ?", (phone,)
        ).fetchone()
    if not row:
        return None, {}
    return row["step"], json.loads(row["data_json"])


def save_conversation(phone: str, step: str, data: dict) -> None:
    with connect() as db:
        db.execute(
            """INSERT INTO conversations(phone, step, data_json, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(phone) DO UPDATE SET
                 step=excluded.step, data_json=excluded.data_json,
                 updated_at=excluded.updated_at""",
            (phone, step, json.dumps(data), now_iso()),
        )


def record_report(phone: str, data: dict) -> int:
    now = now_iso()
    with connect() as db:
        cur = db.execute(
            """INSERT INTO reports(
                reporter_phone, animal_type, user_reported_breed,
                system_matched_breed, system_breed_confidence,
                color_size_notes, photo_media_url, location_text,
                seen_at, created_at
            ) VALUES (?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?)""",
            (
                phone,
                data["animal_type"],
                data.get("user_reported_breed"),
                data.get("color_size_notes"),
                data.get("photo_media_url"),
                data["location_text"],
                data.get("seen_at", now),
                now,
            ),
        )
        return int(cur.lastrowid)


def record_feedback(phone: str, data: dict, rating: str | None, comment: str | None) -> None:
    with connect() as db:
        db.execute(
            "INSERT INTO feedback(reporter_phone, report_id, rating, comment, created_at) VALUES (?, ?, ?, ?, ?)",
            (phone, data.get("report_id"), rating, comment, now_iso()),
        )


def make_twiml(messages: list[str]) -> Response:
    body = "".join(f"<Message>{escape(message)}</Message>" for message in messages)
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><Response>{body}</Response>', media_type="application/xml")


def handle_message(phone: str, body: str, media_url: str | None) -> list[str]:
    text = body.strip()
    normalized = text.upper()
    step, data = get_conversation(phone)

    if normalized in {"STOP", "UNSUBSCRIBE", "CANCEL", "END", "QUIT"}:
        save_conversation(phone, "opted_out", {})
        return ["You’re opted out and won’t receive more messages. Reply START to begin again."]
    if normalized == "START":
        save_conversation(phone, "choose_report", {})
        return ["Welcome to Pet Rescue. Are you reporting an animal you found, or looking for a lost pet? Reply FOUND or LOST."]
    if normalized == "HELP":
        return ["Reply FOUND to report an animal you found, LOST to look for a pet, or STOP to opt out."]
    if step == "opted_out":
        return ["You’re opted out. Reply START to begin again."]
    if normalized in {"YES", "NO"} and step == "feedback_rating":
        record_feedback(phone, data, normalized, None)
        save_conversation(phone, "done", data)
        return ["Thanks for your feedback!"]
    if normalized == "FEEDBACK" and step in {"feedback_rating", "done"}:
        save_conversation(phone, "feedback_comment", data)
        return ["Please text your feedback in one message. Thanks for helping us improve."]
    if step == "feedback_comment":
        record_feedback(phone, data, None, text)
        save_conversation(phone, "done", data)
        return ["Thanks for your feedback!"]

    if step is None or step == "done":
        save_conversation(phone, "choose_report", {})
        return ["Welcome to Pet Rescue. Are you reporting an animal you found, or looking for a lost pet? Reply FOUND or LOST."]
    if step == "choose_report":
        if normalized == "LOST":
            save_conversation(phone, "lost_not_available", {})
            return ["Lost-pet reporting is coming soon. For now, contact your local shelter. Reply FOUND to report an animal you found."]
        if normalized not in {"FOUND", "STRAY", "FOUND ANIMAL"}:
            return ["Please reply FOUND to report an animal you found, or LOST to look for a lost pet."]
        save_conversation(phone, "animal_type", {})
        return ["What kind of animal did you find? For example, dog or cat."]
    if step == "lost_not_available":
        if normalized == "FOUND":
            save_conversation(phone, "animal_type", {})
            return ["What kind of animal did you find? For example, dog or cat."]
        return ["Lost-pet reporting is coming soon. Reply FOUND to report an animal you found."]
    if step == "animal_type":
        data["animal_type"] = text
        save_conversation(phone, "breed", data)
        return ["What breed do you think it is? Reply with a breed, MIXED, or NOT SURE."]
    if step == "breed":
        data["user_reported_breed"] = None if normalized in {"NOT SURE", "UNKNOWN"} else text
        save_conversation(phone, "color_size", data)
        return ["What color and size is the animal? You can include distinctive markings."]
    if step == "color_size":
        data["color_size_notes"] = text
        save_conversation(phone, "photo", data)
        return ["Please send a photo of the animal when you’re ready."]
    if step == "photo":
        if not media_url:
            return ["I didn’t receive a photo. Please attach a photo to your next text."]
        data["photo_media_url"] = media_url
        save_conversation(phone, "location", data)
        return ["Where did you see the animal? Send the city and ZIP code or the nearest intersection."]
    if step == "location":
        data["location_text"] = text
        save_conversation(phone, "seen_at", data)
        return ["When did you see the animal? Reply NOW or send the date and approximate time."]
    if step == "seen_at":
        data["seen_at"] = now_iso() if normalized == "NOW" else text
        data["report_id"] = record_report(phone, data)
        save_conversation(phone, "feedback_rating", data)
        return [
            f"Thank you for reporting this {data['animal_type']}! Your report has been saved.",
            resource_text(data["location_text"]),
            "Was this information helpful? Reply YES or NO. To leave a comment, reply FEEDBACK.",
        ]
    if step == "feedback_rating":
        return ["Was this information helpful? Reply YES or NO. To leave a comment, reply FEEDBACK."]
    return ["I got a little lost. Reply START to begin a new report."]


@app.on_event("startup")
def startup() -> None:
    initialize_database()


@app.post("/sms")
async def sms_webhook(request: Request) -> Response:
    # Twilio sends application/x-www-form-urlencoded fields. Parse directly so
    # local setup does not need an additional multipart dependency.
    form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
    phone = form.get("From", [""])[0].strip()
    body = form.get("Body", [""])[0]
    media_url = form.get("MediaUrl0", [""])[0] or None
    if not phone:
        return make_twiml(["Sorry, I couldn’t identify this phone number."])
    return make_twiml(handle_message(phone, body, media_url))


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}

