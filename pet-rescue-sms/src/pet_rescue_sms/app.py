"""SMS and hosted photo/location capture for the Pet Rescue MVP."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import secrets
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from html import escape as html_escape
from pathlib import Path
from urllib.parse import parse_qs
from xml.sax.saxutils import escape

from fastapi import FastAPI, File, Form, Request, Response, UploadFile
from fastapi.responses import HTMLResponse


ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.environ.get("PET_RESCUE_DB", ROOT / "pet_rescue.sqlite3"))
RESOURCES_PATH = Path(os.environ.get("PET_RESCUE_RESOURCES", ROOT / "data" / "resources.json"))
TAXONOMY_PATH = Path(os.environ.get("PET_RESCUE_TAXONOMY", ROOT / "data" / "animal_taxonomy.json"))
MEDIA_DIR = Path(os.environ.get("PET_RESCUE_MEDIA_DIR", ROOT / "private_media"))
PUBLIC_BASE_URL = os.environ.get("PET_RESCUE_PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/")
MAX_PHOTO_BYTES = 8 * 1024 * 1024
app = FastAPI(title="Pet Rescue SMS", version="0.2.0")


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    return db


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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
                report_type TEXT NOT NULL DEFAULT 'found',
                reporter_phone TEXT NOT NULL,
                animal_type TEXT NOT NULL,
                user_reported_description TEXT,
                user_reported_breed TEXT,
                system_matched_breed TEXT,
                system_breed_confidence REAL,
                color_size_notes TEXT,
                photo_path TEXT,
                location_text TEXT NOT NULL,
                latitude REAL,
                longitude REAL,
                location_accuracy_meters REAL,
                seen_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
            );
            CREATE TABLE IF NOT EXISTS capture_tokens (
                token TEXT PRIMARY KEY,
                phone TEXT NOT NULL,
                created_at TEXT NOT NULL,
                used_at TEXT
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
        # Keep existing local databases usable after adding capture and search fields.
        columns = {row["name"] for row in db.execute("PRAGMA table_info(reports)")}
        for name, declaration in (
            ("report_type", "TEXT NOT NULL DEFAULT 'found'"),
            ("photo_path", "TEXT"),
            ("latitude", "REAL"),
            ("longitude", "REAL"),
            ("location_accuracy_meters", "REAL"),
            ("user_reported_description", "TEXT"),
        ):
            if name not in columns:
                db.execute(f"ALTER TABLE reports ADD COLUMN {name} {declaration}")


def load_resources() -> list[dict]:
    try:
        return json.loads(RESOURCES_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def resource_text(location: str = "", latitude: float | None = None, longitude: float | None = None) -> str:
    normalized_location = location.casefold()
    selected = []
    for item in load_resources():
        area_matches = item.get("area", "").casefold() in normalized_location
        gps_matches = False
        if latitude is not None and longitude is not None:
            # A starter service-radius check; use detailed service boundaries as coverage grows.
            radius = float(item.get("service_radius_miles", 0))
            dy = (latitude - float(item.get("latitude", 0))) * 69.0
            dx = (longitude - float(item.get("longitude", 0))) * 54.6
            gps_matches = (dx * dx + dy * dy) ** 0.5 <= radius
        if area_matches or gps_matches:
            selected.append(item)
    if not selected:
        return "I don’t have a verified resource contact listed for that area yet."
    return "Here are local resources near your area:\n" + "\n".join(
        f"• {item['name']}: {item['phone']}" for item in selected
    )


def get_conversation(phone: str) -> tuple[str | None, dict]:
    with connect() as db:
        row = db.execute("SELECT step, data_json FROM conversations WHERE phone = ?", (phone,)).fetchone()
    if not row:
        return None, {}
    return row["step"], json.loads(row["data_json"])


def save_conversation(phone: str, step: str, data: dict) -> None:
    with connect() as db:
        db.execute(
            """INSERT INTO conversations(phone, step, data_json, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(phone) DO UPDATE SET step=excluded.step,
                 data_json=excluded.data_json, updated_at=excluded.updated_at""",
            (phone, step, json.dumps(data), now_iso()),
        )


def create_capture_token(phone: str) -> str:
    token = secrets.token_urlsafe(24)
    with connect() as db:
        db.execute(
            "INSERT INTO capture_tokens(token, phone, created_at) VALUES (?, ?, ?)",
            (token, phone, now_iso()),
        )
    return token


def complete_report(
    phone: str,
    data: dict,
    photo_path: str,
    area: str,
    lat: float | None,
    lon: float | None,
    accuracy_meters: float | None,
) -> int:
    location = area.strip() or (f"GPS {lat:.5f}, {lon:.5f}" if lat is not None and lon is not None else "Location not provided")
    now = now_iso()
    with connect() as db:
        cur = db.execute(
            """INSERT INTO reports(
                report_type, reporter_phone, animal_type, user_reported_description, user_reported_breed,
                color_size_notes, photo_path, location_text, latitude, longitude, location_accuracy_meters,
                seen_at, created_at
            ) VALUES ('found', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                phone,
                data["animal_type"],
                data.get("user_reported_description"),
                data.get("user_reported_breed"),
                data.get("color_size_notes"),
                photo_path,
                location,
                lat,
                lon,
                accuracy_meters,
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


def final_report_messages(data: dict) -> list[str]:
    return [
        f"Thank you for reporting this {data['animal_type']}! Your report has been saved.",
        resource_text(data.get("location_text", ""), data.get("latitude"), data.get("longitude")),
        "Was this information helpful? Reply YES or NO. To leave a comment, reply FEEDBACK.",
    ]


def load_taxonomy() -> dict:
    try:
        return json.loads(TAXONOMY_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {"species": [], "breeds": []}


def normalize_animal_details(text: str) -> tuple[str, str | None, str]:
    """Map a species or breed reply to canonical species and preserve the exact reply."""
    raw = text.strip()
    normalized = raw.casefold().strip()
    taxonomy = load_taxonomy()
    species_map = {
        alias.casefold(): item["name"]
        for item in taxonomy.get("species", [])
        for alias in [item["name"], *item.get("aliases", [])]
    }
    breed_map = {
        alias.casefold(): item
        for item in taxonomy.get("breeds", [])
        for alias in [item["name"], *item.get("aliases", [])]
    }

    parts = [part.strip() for part in raw.replace("/", ",").split(",", 1)]
    if len(parts) == 2:
        first, second = parts
        canonical_species = species_map.get(first.casefold())
        matched_breed = breed_map.get(second.casefold())
        if canonical_species:
            return canonical_species, second or None, raw
        first_breed = breed_map.get(first.casefold())
        if first_breed:
            return first_breed["species"], first, raw
        if matched_breed:
            return matched_breed["species"], second, raw

    if normalized in breed_map:
        return breed_map[normalized]["species"], raw, raw
    if normalized in species_map:
        return species_map[normalized], None, raw
    # Handle replies such as "husky mix" or "maybe a husky" using a known breed alias.
    for alias, item in sorted(breed_map.items(), key=lambda entry: len(entry[0]), reverse=True):
        if alias in normalized:
            return item["species"], raw, raw
    for alias, canonical_species in species_map.items():
        if alias in normalized:
            return canonical_species, None, raw
    return "Unknown", raw or None, raw


def find_possible_sightings(data: dict, location: str) -> list[str]:
    species = data.get("animal_type", "").casefold().strip()
    breed = (data.get("user_reported_breed") or "").casefold()
    description_words = set((data.get("color_size_notes") or "").casefold().split())
    location_words = set(location.casefold().replace(",", " ").split())
    with connect() as db:
        rows = db.execute(
            "SELECT id, animal_type, user_reported_breed, system_matched_breed, color_size_notes, location_text, created_at "
            "FROM reports WHERE report_type = 'found' AND status = 'open'"
        ).fetchall()
    ranked: list[tuple[int, sqlite3.Row]] = []
    for row in rows:
        if row["animal_type"].casefold().strip() != species:
            continue
        score = 1
        candidate_breed = " ".join(filter(None, [row["user_reported_breed"], row["system_matched_breed"]])).casefold()
        if breed and breed in candidate_breed:
            score += 3
        candidate_words = set((row["color_size_notes"] or "").casefold().split())
        score += min(2, len(description_words & candidate_words))
        candidate_location = row["location_text"].casefold()
        if location_words and any(word in candidate_location for word in location_words if len(word) > 2):
            score += 2
        ranked.append((score, row))
    ranked.sort(key=lambda item: (item[0], item[1]["created_at"]), reverse=True)
    result = []
    for _, row in ranked[:3]:
        description = ", ".join(filter(None, [row["user_reported_breed"], row["color_size_notes"]])) or "description not provided"
        result.append(f"Possible sighting #{row['id']}: {description}; reported near {row['location_text']}.")
    return result


def send_via_twilio(phone: str, messages: list[str]) -> bool:
    account_sid = os.environ.get("TWILIO_ACCOUNT_SID")
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN")
    from_number = os.environ.get("TWILIO_FROM_NUMBER")
    if not (account_sid and auth_token and from_number):
        return False
    credentials = base64.b64encode(f"{account_sid}:{auth_token}".encode()).decode()
    url = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json"
    try:
        for message in messages:
            payload = urllib.parse.urlencode({"To": phone, "From": from_number, "Body": message}).encode()
            request = urllib.request.Request(url, data=payload, headers={"Authorization": f"Basic {credentials}"})
            with urllib.request.urlopen(request, timeout=10):
                pass
        return True
    except (urllib.error.URLError, urllib.error.HTTPError):
        return False


def handle_message(phone: str, body: str) -> list[str]:
    text = body.strip()
    normalized = text.upper()
    step, data = get_conversation(phone)

    greeting = "Thank you for using Pet Rescue. Reply FOUND to report a stray animal or LOST to check the database for a lost pet."
    animal_prompt = "Please respond with the species or breed."
    if normalized in {"STOP", "UNSUBSCRIBE", "CANCEL", "END", "QUIT"}:
        save_conversation(phone, "opted_out", {})
        return ["You’re opted out and won’t receive more messages. Reply START to begin again."]
    if normalized == "START":
        save_conversation(phone, "choose_report", {})
        return [greeting]
    if normalized == "HELP":
        return ["Reply FOUND to report a stray, LOST to search found-animal reports, or STOP to opt out."]
    if step == "opted_out":
        return ["You’re opted out. Reply START to begin again."]
    if step == "feedback_comment":
        record_feedback(phone, data, None, text)
        save_conversation(phone, "done", data)
        return ["Thanks for your feedback!"]
    if step == "feedback_rating" and normalized in {"YES", "NO"}:
        record_feedback(phone, data, normalized, None)
        save_conversation(phone, "done", data)
        return ["Thanks for your feedback!"]
    if normalized == "FEEDBACK" and step in {"feedback_rating", "done"}:
        save_conversation(phone, "feedback_comment", data)
        return ["Please text your feedback in one message. Thanks for helping us improve."]

    if step is None or step == "done":
        save_conversation(phone, "choose_report", {})
        return [greeting]
    if step == "choose_report":
        if normalized not in {"FOUND", "STRAY", "FOUND ANIMAL", "LOST"}:
            return ["Please reply FOUND or LOST."]
        data = {"report_type": "lost" if normalized == "LOST" else "found"}
        save_conversation(phone, "animal_details", data)
        return [animal_prompt]
    if step == "animal_details":
        animal_type, breed, reported_description = normalize_animal_details(text)
        data["animal_type"] = animal_type
        data["user_reported_description"] = reported_description
        data["user_reported_breed"] = None if (breed or "").upper() in {"NOT SURE", "UNKNOWN"} else breed
        save_conversation(phone, "color_size", data)
        return [f"What is the color and size of the {animal_type.casefold()}?" if animal_type != "Unknown" else "What is the color and size of the animal?"]
    if step == "color_size":
        data["color_size_notes"] = text
        if data["report_type"] == "lost":
            save_conversation(phone, "lost_location", data)
            return ["Where was your pet last seen? Send the street address or nearest intersection. A ZIP code alone is too broad."]
        token = create_capture_token(phone)
        data["capture_token"] = token
        save_conversation(phone, "awaiting_capture", data)
        link = f"{PUBLIC_BASE_URL}/capture/{token}"
        return [f"Click this link to take a photo of the {data['animal_type']} and share where you found it: {link}"]
    if step == "lost_location":
        matches = find_possible_sightings(data, text)
        if matches:
            result = "Possible matches in recent found-animal reports:\n" + "\n".join(matches)
            result += "\nThese are suggestions only. Contact the local shelter to confirm a match."
        else:
            result = "I didn’t find a likely match in current reports. Your search details are saved for this conversation; contact your local shelter too."
        save_conversation(phone, "done", data)
        return [result]
    if step == "awaiting_capture":
        if normalized == "DONE" and data.get("report_id"):
            save_conversation(phone, "feedback_rating", data)
            return final_report_messages(data)
        return [f"Please use your photo and location link: {PUBLIC_BASE_URL}/capture/{data['capture_token']}"]
    if step == "feedback_rating":
        return ["Was this information helpful? Reply YES or NO. To leave a comment, reply FEEDBACK."]
    return ["I got a little lost. Reply START to begin again."]


def make_twiml(messages: list[str]) -> Response:
    body = "".join(f"<Message>{escape(message)}</Message>" for message in messages)
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><Response>{body}</Response>', media_type="application/xml")


@app.on_event("startup")
def startup() -> None:
    initialize_database()


@app.post("/sms")
async def sms_webhook(request: Request) -> Response:
    form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
    phone = form.get("From", [""])[0].strip()
    body = form.get("Body", [""])[0]
    if not phone:
        return make_twiml(["Sorry, I couldn’t identify this phone number."])
    return make_twiml(handle_message(phone, body))


@app.get("/capture/{token}", response_class=HTMLResponse)
def capture_page(token: str) -> Response:
    with connect() as db:
        row = db.execute("SELECT used_at FROM capture_tokens WHERE token = ?", (token,)).fetchone()
    if not row or row["used_at"]:
        return HTMLResponse("<h1>This capture link is invalid or has already been used.</h1>", status_code=404)
    page = f"""<!doctype html>
<html lang="en"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Pet Rescue report</title>
<style>body{{font:17px system-ui;max-width:34rem;margin:2rem auto;padding:0 1rem}}label{{display:block;margin:1rem 0}}button{{font:inherit;padding:.7rem 1rem}}#status{{color:#333}}</style>
<h1>Finish your Pet Rescue report</h1>
<p>We’ll ask your browser for your current location now. Allow location access for the most precise sighting point. Tap Take photo to open your camera; your report submits automatically after the photo and location are ready.</p>
<form method="post" enctype="multipart/form-data">
  <label>Photo of the animal<br><input id="photo" name="photo" type="file" accept="image/*" capture="environment" required></label>
  <label id="area-label">Street address or nearest intersection (optional if GPS is shared)<br><input id="area" name="area" autocomplete="street-address"></label>
  <input name="latitude" id="latitude" type="hidden"><input name="longitude" id="longitude" type="hidden"><input name="accuracy_meters" id="accuracy_meters" type="hidden">
  <p id="status">Requesting location permission…</p><button id="submit" type="submit" hidden>Submit report</button>
</form>
<script>
const photo=document.getElementById('photo');
const area=document.getElementById('area');
const areaLabel=document.getElementById('area-label');
const submit=document.getElementById('submit');
const status=document.getElementById('status');
let locationState='pending';
let submitted=false;
function submitWhenReady(){{
 if(submitted||!photo.files.length)return;
 if(locationState==='ready'){{submitted=true;status.textContent='Submitting your report…';document.querySelector('form').requestSubmit();}}
 else if(locationState==='denied'){{areaLabel.hidden=false;area.required=true;submit.hidden=false;status.textContent='Enter a street address or nearest intersection, then submit your report.';}}
}}
photo.addEventListener('change',submitWhenReady);
if(navigator.geolocation){{
 navigator.geolocation.getCurrentPosition(p=>{{
  document.getElementById('latitude').value=p.coords.latitude;
  document.getElementById('longitude').value=p.coords.longitude;
  document.getElementById('accuracy_meters').value=p.coords.accuracy;
  locationState='ready';status.textContent='Location captured (about '+Math.round(p.coords.accuracy)+' meters accuracy). Take a photo and it will submit automatically.';submitWhenReady();
 }},()=>{{locationState='denied';status.textContent='Location wasn’t shared. Enter a street address or nearest intersection instead.';submitWhenReady();}},{{enableHighAccuracy:true,timeout:15000,maximumAge:0}});
}}else{{locationState='denied';status.textContent='Location is unavailable in this browser. Enter a street address or nearest intersection after taking a photo.';submitWhenReady();}}
</script></html>"""
    return HTMLResponse(page)


@app.post("/capture/{token}")
async def submit_capture(
    token: str,
    photo: UploadFile = File(...),
    area: str = Form(""),
    latitude: str = Form(""),
    longitude: str = Form(""),
    accuracy_meters: str = Form(""),
) -> Response:
    with connect() as db:
        token_row = db.execute("SELECT phone, created_at, used_at FROM capture_tokens WHERE token = ?", (token,)).fetchone()
    if not token_row or token_row["used_at"]:
        return HTMLResponse("<h1>This capture link is invalid or has already been used.</h1>", status_code=404)
    created = datetime.fromisoformat(token_row["created_at"])
    if (datetime.now(timezone.utc) - created).total_seconds() > 86400:
        return HTMLResponse("<h1>This capture link has expired. Reply to your text for a new link.</h1>", status_code=410)
    media_type = (photo.content_type or "").lower()
    if not media_type.startswith("image/"):
        return HTMLResponse("<h1>Please upload an image file.</h1>", status_code=400)
    contents = await photo.read(MAX_PHOTO_BYTES + 1)
    if len(contents) > MAX_PHOTO_BYTES:
        return HTMLResponse("<h1>That image is too large. Please choose one under 8 MB.</h1>", status_code=413)
    try:
        lat = float(latitude) if latitude else None
        lon = float(longitude) if longitude else None
        accuracy = float(accuracy_meters) if accuracy_meters else None
    except ValueError:
        lat = lon = accuracy = None
    if (lat is None) != (lon is None):
        lat = lon = accuracy = None
    if (lat is None or lon is None) and not area.strip():
        return HTMLResponse("<h1>Share your location or enter a street address/nearest intersection before submitting.</h1>", status_code=400)

    extension = mimetypes.guess_extension(media_type) or ".img"
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}{extension}"
    stored_path = MEDIA_DIR / filename
    stored_path.write_bytes(contents)

    phone = token_row["phone"]
    step, data = get_conversation(phone)
    if step != "awaiting_capture" or data.get("capture_token") != token:
        stored_path.unlink(missing_ok=True)
        return HTMLResponse("<h1>This report is no longer waiting for a photo.</h1>", status_code=409)
    data["latitude"] = lat
    data["longitude"] = lon
    data["location_text"] = area.strip() or f"GPS {lat:.5f}, {lon:.5f}"
    data["report_id"] = complete_report(phone, data, filename, area, lat, lon, accuracy)
    data["location_accuracy_meters"] = accuracy
    with connect() as db:
        db.execute("UPDATE capture_tokens SET used_at = ? WHERE token = ?", (now_iso(), token))

    messages = final_report_messages(data)
    sent = send_via_twilio(phone, messages)
    if sent:
        save_conversation(phone, "feedback_rating", data)
        page_message = "Your report is saved. We’ve texted you the local resources and feedback prompt."
    else:
        save_conversation(phone, "awaiting_capture", data)
        page_message = "Your report is saved. Reply DONE to the text conversation to receive local resources and the feedback prompt."
    return HTMLResponse(f"<!doctype html><meta name='viewport' content='width=device-width'><title>Report saved</title><h1>Thank you</h1><p>{html_escape(page_message)}</p>You can close this page.")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
