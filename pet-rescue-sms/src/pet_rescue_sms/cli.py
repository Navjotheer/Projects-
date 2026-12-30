"""Interactive local simulator for the SMS conversation."""

from __future__ import annotations

from .app import handle_message, initialize_database


def main() -> None:
    initialize_database()
    phone = "local-cli-test"
    print("Pet Rescue SMS local simulator")
    print("Keep the FastAPI server running so you can open capture links in a browser.")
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

        for message in handle_message(phone, reply):
            print(f"Service: {message}")


if __name__ == "__main__":
    main()
