"""JSON output helpers for machine-readable CLI output.

Copyright PolyAI Limited
"""

import json
import os
import sys


def json_print(data: dict) -> None:
    """Print data as formatted JSON to stdout.

    Args:
        data: Dictionary to serialize and print.
    """
    json.dump(data, sys.stdout, indent=2, default=str)
    sys.stdout.write("\n")


def jsonl_print(data: dict) -> None:
    """Print data as one line of compact JSON to stdout and flush it straight away.

    Exits 1 if the reader has closed stdout, without a BrokenPipeError traceback.

    Args:
        data: Dictionary to serialize and print.
    """
    try:
        sys.stdout.write(json.dumps(data, default=str) + "\n")
        sys.stdout.flush()
    except BrokenPipeError:
        # Point stdout at devnull so the flush at interpreter exit doesn't raise again.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        sys.exit(1)


def commands_to_dicts(commands: list) -> list[dict]:
    """Convert a list of Command protobufs to JSON-serializable dicts.

    Args:
        commands: List of Command protobuf messages.

    Returns:
        list[dict]: Each Command serialized via MessageToDict.
    """
    from google.protobuf.json_format import MessageToDict

    return [MessageToDict(cmd, preserving_proto_field_name=True) for cmd in commands]
