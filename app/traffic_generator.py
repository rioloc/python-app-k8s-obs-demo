"""In-cluster simulated user.

Each Pod of the traffic-generator Deployment is one "user": it thinks for a
random THINK_MIN..THINK_MAX seconds, then makes a session of REQUESTS_PER_SESSION
sequential GETs at /orders (each opens a NEW PostgreSQL connection = the leak)
and occasionally creates an order (POST path does not leak).

Mode is env-driven (ConfigMap):
  slow users: THINK_MIN=10 THINK_MAX=15 (~0.33 req/s/user, no failures)
  fast users: THINK_MIN=0.5 THINK_MAX=1  (~5 req/s/user, triggers exhaustion)
Scale the user count with `kubectl scale deploy/traffic-generator --replicas=N`.
"""

import json
import os
import random
import time
import urllib.request

TARGET = os.environ.get("TARGET", "http://python-app.demo.svc.cluster.local:8000")
THINK_MIN = float(os.environ.get("THINK_MIN", "10"))
THINK_MAX = float(os.environ.get("THINK_MAX", "15"))
REQUESTS_PER_SESSION = int(os.environ.get("REQUESTS_PER_SESSION", "3"))
POST_EVERY_SESSIONS = int(os.environ.get("POST_EVERY_SESSIONS", "5"))
PAUSE_BETWEEN_REQUESTS = float(os.environ.get("PAUSE_BETWEEN_REQUESTS", "0.5"))
TIMEOUT = float(os.environ.get("TIMEOUT", "5"))


def get() -> int:
    try:
        with urllib.request.urlopen(f"{TARGET}/orders", timeout=TIMEOUT) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:  # timeouts / connection errors still count as failures
        print(f"GET failed: {e}", flush=True)
        return 0


def post() -> int:
    body = json.dumps(
        {"customer": "demo", "item": "widget", "quantity": 1}
    ).encode()
    req = urllib.request.Request(
        f"{TARGET}/orders", data=body, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status
    except Exception as e:
        print(f"POST failed: {e}", flush=True)
        return 0


def main() -> None:
    print(
        f"user: session of {REQUESTS_PER_SESSION} GETs every "
        f"{THINK_MIN}-{THINK_MAX}s against {TARGET}",
        flush=True,
    )
    session = 0
    while True:
        time.sleep(random.uniform(THINK_MIN, THINK_MAX))
        session += 1
        statuses = []
        for i in range(REQUESTS_PER_SESSION):
            statuses.append(get())
            if i < REQUESTS_PER_SESSION - 1:
                time.sleep(PAUSE_BETWEEN_REQUESTS)
        if session % POST_EVERY_SESSIONS == 0:
            statuses.append(post())
        ok = sum(1 for s in statuses if 200 <= s < 300)  # POST returns 201
        print(
            f"{time.strftime('%H:%M:%S')} session {session}: {ok}/{len(statuses)} ok",
            flush=True,
        )


if __name__ == "__main__":
    main()
