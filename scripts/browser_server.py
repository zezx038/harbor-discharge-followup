"""Disposable test application for browser_test.py. Run via the test runner."""

import secrets
import sys
import threading

import uvicorn
from psycopg import sql

from followup import app, demo, review, storage

schema = sys.argv[1]
if (
    not schema.startswith("browser_")
    or len(schema) != 28
    or not all(x in "0123456789abcdef" for x in schema[8:])
):
    raise SystemExit("Use the browser_test.py runner.")


def temp():
    c = storage.connect()
    c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    return c


with storage.connect() as c:
    c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
try:
    with temp() as c:
        storage.install(c)
        app.app.state.setup_token = secrets.token_urlsafe(32)
        c.execute("INSERT INTO patients SELECT * FROM public.patients")
        demo.seed(c)
    app.connect = temp
    server = review.ReviewServer(
        uvicorn.Config(
            app.app, host="127.0.0.1", port=58101, access_log=False, log_level="warning"
        )
    )
    server.open_windows = False

    @app.app.get("/browser-instance")
    def instance():
        return {"schema": schema}

    def stop():
        sys.stdin.readline()
        server.should_exit = True

    threading.Thread(target=stop, daemon=True).start()
    server.run()
finally:
    with storage.connect() as c:
        c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
