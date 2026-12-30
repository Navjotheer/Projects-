"""Interactive local simulator for the SMS conversation."""

from __future__ import annotations

from .app import get_conversation, handle_message, initialize_database


def main() -> None:
    initialize_database()
    phone = "local-cli-test"
    print("Pet Rescue SMS local simulator")
    print("Type :q at any prompt to exit. Type START to begin or restart.\n")

    # Begin in a known state for each simulator session.
    for message in handle_message(phone, "START", None):
        print(f"Service: {message}")

    while True:
        reply = input("You: ").strip()
        if reply == ":q":
            print("Simulator closed. Any completed reports remain in the local database.")
            return
        if not reply:
            continue

        step, _ = get_conversation(phone)
        media_url = None
        if step == "photo":
            # This exercises the MMS branch without claiming to upload an image.
            media_url = "local-simulator://photo-attachment"

        for message in handle_message(phone, reply, media_url):
            print(f"Service: {message}")


if __name__ == "__main__":
    main()
