# Pet Rescue SMS

A Python SMS intake service for people reporting found animals. The current MVP collects an animal type, the reporter’s breed guess, color/size details, an MMS photo, and a text location. It saves the report and sends local resource contacts plus an SMS feedback prompt.

The first service area is San José, California. The lost-pet intake and automated image breed suggestion are planned next; the schema already keeps `user_reported_breed` and `system_matched_breed` separate.

## Run locally

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
uvicorn pet_rescue_sms.app:app --reload
```

The service listens at `http://127.0.0.1:8000`. `GET /health` reports whether it is running. Configure a messaging provider’s inbound SMS/MMS webhook to `POST /sms` when a public callback URL is available.

To type through the conversation locally without a messaging provider, open a second terminal in the project folder and run:

```sh
python -m pet_rescue_sms.cli
```

Type replies at the `You:` prompt. When the service asks for a photo, any reply simulates an MMS attachment so you can continue the flow; it does not upload or analyze a real image. Type `:q` to exit. Completed reports and feedback use the same local SQLite database as the webhook.

Set `PET_RESCUE_DB` to choose a database file and `PET_RESCUE_RESOURCES` to choose the JSON resource directory. The checked-in resource entry is editable in `data/resources.json`.

## Conversation

1. User texts the number; the service asks `FOUND` or `LOST`.
2. `FOUND` collects animal type, user-reported breed, color/size/markings, an MMS photo, and city/ZIP or nearest intersection.
3. The service saves a report, says “Thank you for reporting this [animal]! Your report has been saved.”, sends the local resource list, and asks whether the information was helpful. `FEEDBACK` collects a free-text comment.
4. `STOP`, `START`, and `HELP` are handled by the webhook.

## Current MVP limits

- Photo media is stored as the provider’s incoming media URL. Before production, download it using provider credentials and move it to durable private object storage; provider media URLs should not be treated as permanent storage.
- `system_matched_breed` is intentionally empty until an image classification provider is connected.
- The starter resource list is San José focused. The resource selector will need ZIP/city coverage rules before expanding the service area.
- Add provider webhook signature validation and configure production secrets before exposing the endpoint publicly.
