#!/usr/bin/env python3
"""A stand-in coding agent for testing a run end to end without a real CLI or model.

It posts one streamed request to `$STUB_PROXY_URL/v1/responses`, writes `/work/OUTPUT.txt`
containing `done`, prints its whole environment, and exits 0. `STUB_MODE=crash` posts, then
exits 3. `STUB_MODE=commit` also commits `OUTPUT.txt` to the workspace's git repository before
printing and exiting 0.

Three modes start a streamed call and read its first event. `STUB_MODE=cut` then closes the
connection, waits until the fake provider has sent the rest of the reply, and exits 0.
`STUB_MODE=hang` (the provider never finishes) and `STUB_MODE=hang-slow` (the provider
finishes about three seconds later) print `in call` and sleep for an hour with the call open.
"""

import http.client
import json
import os
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlsplit

PLACEHOLDER_KEY = "sk-placeholder"
CALL_BODY = json.dumps({"model": "gpt-6.1-sol", "input": "hi", "stream": True}).encode()
CALL_HEADERS = {"Content-Type": "application/json", "Authorization": f"Bearer {PLACEHOLDER_KEY}"}
OPEN_CALL_ROUTES = {
    "cut": "/slow/v1/responses",
    "hang": "/stall/v1/responses",
    "hang-slow": "/slow/v1/responses",
}
# Longer than the fake provider takes to finish a slow reply.
AFTER_CUT_S = 5


def post_one_request() -> None:
    request = urllib.request.Request(
        os.environ["STUB_PROXY_URL"] + "/v1/responses",
        data=CALL_BODY,
        headers=CALL_HEADERS,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        response.read()


def open_call(route: str) -> http.client.HTTPConnection:
    """Start a streamed call and read the reply's first event, leaving the call open."""
    connection = http.client.HTTPConnection(urlsplit(os.environ["STUB_PROXY_URL"]).netloc)
    connection.request("POST", route, body=CALL_BODY, headers=CALL_HEADERS)
    response = connection.getresponse()
    received = b""
    while b"\n\n" not in received:
        chunk = response.read1()
        if not chunk:
            raise RuntimeError(f"the reply ended before its first event: {response.status}")
        received += chunk
    return connection


def main() -> int:
    mode = os.environ.get("STUB_MODE", "")
    if mode in OPEN_CALL_ROUTES:
        connection = open_call(OPEN_CALL_ROUTES[mode])
        if mode == "cut":
            connection.close()
            time.sleep(AFTER_CUT_S)
            return 0
        print("in call", flush=True)
        time.sleep(3600)
        return 0
    post_one_request()
    if mode == "crash":
        return 3
    with open("/work/OUTPUT.txt", "w") as output:
        output.write("done")
    if mode == "commit":
        subprocess.run(["git", "add", "OUTPUT.txt"], cwd="/work", check=True)
        subprocess.run(["git", "commit", "-qm", "Add OUTPUT.txt"], cwd="/work", check=True)
    for name, value in os.environ.items():
        print(f"{name}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
