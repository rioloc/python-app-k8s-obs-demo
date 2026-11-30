"""Apply the SQL migrations bundled in the image (migrations/ directory).

Run by the init container at Pod startup, BEFORE the app container starts:

    python -m app.migrate

The SQL is idempotent (IF NOT EXISTS / ON CONFLICT), so this is safe to run
on every Pod start. Retries until the database is reachable.
"""

import pathlib
import time

import psycopg

MIGRATIONS_DIR = pathlib.Path(__file__).resolve().parent.parent / "migrations"


def main() -> None:
    scripts = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not scripts:
        raise SystemExit(f"no migrations found in {MIGRATIONS_DIR}")
    for attempt in range(30):
        try:
            with psycopg.connect(connect_timeout=2) as conn, conn.cursor() as cur:
                for script in scripts:
                    cur.execute(script.read_text())
                    print(f"applied {script.name}", flush=True)
            print("migrations applied", flush=True)
            return
        except psycopg.OperationalError:
            print(f"database unreachable (attempt {attempt + 1}), retrying...", flush=True)
            time.sleep(1)
    raise SystemExit("database unreachable after 30 attempts")


if __name__ == "__main__":
    main()
