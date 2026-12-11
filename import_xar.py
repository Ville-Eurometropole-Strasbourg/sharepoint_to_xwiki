"""Import XAR files into XWiki through the REST API, in the given order.

POST /rest/wikis/xwiki, the REST equivalent of the import screen with
"Import as backup package" and "Replace the page history".

Credentials come from config.get_xwiki_config (XWIKI_URL,
XWIKI_ADMIN_USER, XWIKI_ADMIN_PASSWORD from the environment or .env).
Prints file names, HTTP status and durations only.
"""

import argparse
import os
import sys
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import get_xwiki_config  # noqa: E402

TIMEOUT = (10, 900)
CONTENT_TYPES = ("application/octet-stream", "octet/stream")


def import_xar(base_url, auth, path, history):
    url = f"{base_url}/rest/wikis/xwiki"
    params = {"backup": "true", "history": history}
    with open(path, "rb") as handle:
        data = handle.read()
    for content_type in CONTENT_TYPES:
        response = requests.post(
            url,
            params=params,
            data=data,
            auth=auth,
            headers={"Content-Type": content_type},
            timeout=TIMEOUT,
        )
        if response.status_code != 415:
            return response.status_code, content_type
    return response.status_code, content_type


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xar", nargs="+", help="XAR files, imported in this order")
    parser.add_argument(
        "--history", default="REPLACE", choices=["REPLACE", "RESET", "ADD"]
    )
    args = parser.parse_args()

    base_url, user, password = get_xwiki_config()
    auth = (user, password)
    failures = 0
    for path in args.xar:
        start = time.monotonic()
        status, content_type = import_xar(base_url, auth, path, args.history)
        elapsed = time.monotonic() - start
        print(
            f"{os.path.basename(path)}: HTTP {status} ({content_type}), {elapsed:.0f} s"
        )
        if status != 200:
            failures += 1
            print("Stopping: fix this file before importing the next ones.")
            break
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
