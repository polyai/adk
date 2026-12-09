"""Send queued CLI usage events, in a process detached from the command that queued them.

Run as ``python -m poly.handlers.telemetry_sender`` with a JSON list of events on
stdin (see ``usage_data.send_in_background``). The command has already exited, so
nothing here can slow it down. Errors are dropped: usage data is best effort.

Copyright PolyAI Limited
"""

import json
import os
import sys
import threading

# However slow the network, the sender is gone after this long.
MAX_RUNTIME_SECONDS = 15


def send(events: list[dict]) -> None:
    """Send each event to its region's PostHog project, then flush."""
    from poly.handlers.posthog import get_posthog_client

    clients = set()
    for event in events:
        try:
            client = get_posthog_client(event.get("region") or "")
            client.capture(
                event=event["event"],
                distinct_id=event["distinct_id"],
                properties=event.get("properties") or {},
                groups=event.get("groups") or None,
                # No location from the developer's IP.
                disable_geoip=True,
            )
            clients.add(client)
        except Exception:
            continue
    for client in clients:
        try:
            client.flush()
        except Exception:
            pass


def main() -> None:
    """Read the events from stdin and send them."""
    timer = threading.Timer(MAX_RUNTIME_SECONDS, os._exit, args=(0,))
    timer.daemon = True
    timer.start()
    try:
        events = json.loads(sys.stdin.read() or "[]")
    except ValueError:
        return
    if isinstance(events, list):
        send(events)


if __name__ == "__main__":
    main()
