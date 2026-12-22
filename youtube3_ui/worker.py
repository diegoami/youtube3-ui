"""Run one UI action in its own process.

The server starts this module with the job's JSON on stdin and reads its
output as the job log; the result goes to the file the job names.
"""

import argparse
import json
import logging
import sys
import traceback

from googleapiclient.errors import HttpError

from youtube3 import ChannelNotFoundException
from youtube3.download import DownloadError

from . import actions

# Failures a user can act on: their message alone is the report.
EXPECTED = (ValueError, OSError, DownloadError, HttpError, ChannelNotFoundException,
            argparse.ArgumentTypeError)


def run(spec):
    """The outcome of a job as {"ok": True, "result": ...} or {"ok": False, "error": ...}."""
    try:
        return {"ok": True, "result": actions.ACTIONS[spec["action"]](**spec.get("params", {}))}
    except Exception as error:
        if isinstance(error, EXPECTED):
            # The message says what to do; the type would only get in the way.
            return {"ok": False, "error": str(error) or type(error).__name__}
        traceback.print_exc()
        return {"ok": False, "error": f"{type(error).__name__}: {error}"}


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    spec = json.load(sys.stdin)
    outcome = run(spec)
    with open(spec["result_path"], "w", encoding="utf-8") as result:
        json.dump(outcome, result, default=str)


if __name__ == "__main__":
    main()
