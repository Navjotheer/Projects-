# Pet Rescue SMS

Python SMS intake for reporting found animals and searching recent found-animal reports for lost pets. The service collects species, the reporter’s breed description, color/size, and a browser-captured photo and location. It does not accept animal photos by MMS.

## Run locally

```sh
cd /Users/navjotsingh/Downloads/Projects-/pet-rescue-sms
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
uvicorn pet_rescue_sms.app:app --reload
```

The server listens at `http://127.0.0.1:8000`. `GET /health` reports whether it is running. The default capture link works in a browser on the same Mac. For a phone to open a local development link, set `PET_RESCUE_PUBLIC_URL` to a publicly reachable HTTPS tunnel URL before starting the server.

In a second terminal, type through the SMS conversation:

```sh
cd /Users/navjotsingh/Downloads/Projects-/pet-rescue-sms
source .venv/bin/activate
python -m pet_rescue_sms.cli
```

The simulator prints the capture URL. Open it in a browser, allow location, and take a photo; the page submits automatically. If location is declined, enter a street address or nearest intersection and submit. Return to the simulator and reply `DONE` to receive the local resource and feedback messages when Twilio credentials are not configured.

## Messaging setup

Configure your provider’s inbound SMS webhook as `POST /sms`. Set these environment variables to send the post-report resource and feedback texts automatically from the capture page:

- `PET_RESCUE_PUBLIC_URL`: public HTTPS base URL for this service
- `TWILIO_ACCOUNT_SID`
- `TWILIO_AUTH_TOKEN`
- `TWILIO_FROM_NUMBER`

The capture page requests browser location permission and requires a photo. It stores GPS coordinates and the browser-reported accuracy in meters. If location is declined, the user must enter a street address or nearest intersection; a ZIP code alone is not accepted. Photos are stored in `private_media/`, excluded from Git, and report metadata is stored in `pet_rescue.sqlite3`.

The starter resource directory is in `data/resources.json`. It includes the San José Animal Care & Services contact and a rough service radius for this MVP. The starter species/breed alias directory is `data/animal_taxonomy.json`; a reply such as `Husky` maps to canonical species `Dog` while the user’s original wording is preserved. Lost-pet search ranks saved found reports by species, breed, color/size words, and location text; its results are suggestions, not confirmed matches.

## Before production

Configure HTTPS, validate provider webhook signatures, use durable private object storage, and review location/photo retention. The current local SQLite and filesystem storage are for the MVP. Breed image analysis is not connected yet; `system_matched_breed` and its confidence remain separate from the user-reported description and breed. The image must be analyzed by a vision model on the backend; iOS Photos’ recognition is not generally embedded as breed metadata in the uploaded image.
