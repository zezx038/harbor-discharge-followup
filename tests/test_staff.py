"""Exercise actual form handlers with a disposable PostgreSQL schema."""

import os
import re
import secrets
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from psycopg import sql

import followup.app as server
from followup import auth
from followup.storage import connect, install

ORIGIN = "http://127.0.0.1:58100"


@unittest.skipUnless(
    os.getenv("FOLLOWUP_INTEGRATION") == "1", "requires demo PostgreSQL"
)
class StaffTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = "staff_" + uuid4().hex
        with connect() as c:
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.cleanup)
        self.password = secrets.token_urlsafe(30)
        with self.temp() as c:
            install(c)
            auth.create(c, "demo", self.password)
            c.execute(
                """INSERT INTO patients VALUES ('p1','DEMO','S01','Sample Person',FALSE)"""
            )
        mock = patch.object(server, "connect", self.temp)
        mock.start()
        self.addCleanup(mock.stop)
        self.web = httpx.AsyncClient(
            base_url=ORIGIN,
            transport=httpx.ASGITransport(app=server.app),
            headers={"origin": ORIGIN},
        )
        self.addAsyncCleanup(self.web.aclose)

    def temp(self):
        c = connect()
        c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
        return c

    def cleanup(self):
        with connect() as c:
            c.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(self.schema)
                )
            )

    async def login(self):
        r = await self.web.post(
            "/login", data={"name": "demo", "password": self.password}
        )
        self.assertEqual(r.status_code, 303)
        self.assertIn("HttpOnly", r.headers["set-cookie"])
        r = await self.web.get("/")
        self.assertEqual(r.status_code, 200)
        self.csrf = re.search('name="csrf" value="([^"]+)"', r.text)[1]

    async def test_access(self):
        for path in ("/", "/visit/1", "/log"):
            self.assertEqual((await self.web.get(path)).status_code, 303)
        r = await self.web.post("/login", data={"name": "demo", "password": "wrong"})
        self.assertEqual(r.status_code, 401)
        await self.login()
        r = await self.web.post("/intake", data={"csrf": "wrong"})
        self.assertEqual(r.status_code, 403)
        r = await self.web.post(
            "/logout",
            data={"csrf": self.csrf},
            headers={"origin": "https://invalid.example"},
        )
        self.assertEqual(r.status_code, 403)
        r = await self.web.post("/logout", data={"csrf": self.csrf})
        self.assertEqual(r.status_code, 303)
        self.assertEqual((await self.web.get("/")).status_code, 303)
        with self.temp() as c:
            self.assertIsNone(c.execute("SELECT * FROM sessions").fetchone())
            rows = c.execute("SELECT * FROM history").fetchall()
            self.assertNotIn(self.password, str(rows))

    async def test_temporary_lock(self):
        for _ in range(5):
            r = await self.web.post(
                "/login", data={"name": "demo", "password": "incorrect"}
            )
            self.assertEqual(r.status_code, 401)
        r = await self.web.post(
            "/login", data={"name": "demo", "password": self.password}
        )
        self.assertEqual(r.status_code, 401)
        with self.temp() as c:
            c.execute("UPDATE staff SET locked_until=now()-interval '1 minute'")
        await self.login()

    async def test_flow(self):
        await self.login()
        data = dict(
            csrf=self.csrf,
            format="manual",
            event="A03",
            patient="p1",
            date="2025-11-15",
            visit="S01",
            disposition="01",
        )
        r = await self.web.post("/intake", data=data)
        self.assertEqual(r.status_code, 303)
        path = r.headers["location"]
        visit = await self.web.get(path)
        self.assertIn("Log attempt", visit.text)
        data = dict(
            csrf=self.csrf,
            version="1",
            action="voicemail",
            note="<script>not markup</script>",
        )
        self.assertEqual((await self.web.post(path, data=data)).status_code, 303)
        self.assertEqual((await self.web.post(path, data=data)).status_code, 409)
        r = await self.web.get(path)
        self.assertNotIn("<script>not markup", r.text)
        self.assertIn("&lt;script&gt;", r.text)
        data.update(version="2", action="close", note="")
        self.assertEqual((await self.web.post(path, data=data)).status_code, 409)
        data.update(note="Reviewed this synthetic fixture")
        self.assertEqual((await self.web.post(path, data=data)).status_code, 303)
        self.assertNotIn("Log attempt", (await self.web.get(path)).text)
        self.assertIn(
            "Reviewed this synthetic fixture", (await self.web.get("/log")).text
        )

    async def test_upload_boundaries(self):
        from followup.adt import generate

        await self.login()
        valid = generate("A03", "T1", "DEMO", "S01", "V111", "20250101").encode()
        for raw, code in ((valid + b" " * 65536, 422), (valid, 303)):
            r = await self.web.post(
                "/intake", data={"csrf": self.csrf}, files={"upload": ("test.hl7", raw)}
            )
            self.assertEqual(r.status_code, code)
        with self.temp() as c:
            self.assertEqual(
                c.execute("SELECT count(*) AS n FROM messages").fetchone()["n"], 1
            )

    async def test_resolve_notice_requires_reason_and_valid_session(self):
        from followup.adt import generate

        await self.login()
        raw = generate("A08", "E1", "DEMO", "S01", "TYPO", "20250101")
        r = await self.web.post("/intake", data={"csrf": self.csrf, "raw": raw})
        self.assertEqual(r.status_code, 303)
        page = (await self.web.get("/?tab=review")).text
        self.assertIn("Notices needing review · 1", page)
        self.assertIn("coordination</span><strong>1</strong>", page)
        data = dict(facility="DEMO", message_id="E1", reason="Reviewed demo source")
        self.assertEqual((await self.web.post("/resolve", data=data)).status_code, 403)
        data["csrf"] = self.csrf
        self.assertEqual(
            (
                await self.web.post("/resolve", data={**data, "reason": "  "})
            ).status_code,
            409,
        )
        self.assertEqual((await self.web.post("/resolve", data=data)).status_code, 303)
        self.assertEqual((await self.web.post("/resolve", data=data)).status_code, 409)
        self.assertNotIn("Notices needing review", (await self.web.get("/")).text)
        self.assertIn("Reviewed demo source", (await self.web.get("/log")).text)

    async def test_reviewer_first_use_and_relaunch(self):
        from followup import review

        await self.login()
        await self.web.post(
            "/intake",
            data=dict(
                csrf=self.csrf,
                format="manual",
                event="A03",
                patient="p1",
                date="2025-11-15",
                visit="S02",
                disposition="01",
            ),
        )
        with (
            patch.object(review, "connect", self.temp),
            patch.object(review.sys.stdin, "isatty", return_value=True),
            patch.object(
                review, "getpass", side_effect=[self.password, self.password]
            ) as ask,
            patch("builtins.print"),
        ):
            review.ensure_reviewer()
            review.ensure_reviewer()
            self.assertEqual(ask.call_count, 2)
        r = await self.web.post(
            "/login", data={"name": "reviewer", "password": self.password}
        )
        self.assertEqual(r.status_code, 303)
        with self.temp() as c:
            row = c.execute("SELECT * FROM staff WHERE username='reviewer'").fetchone()
            self.assertNotIn(self.password, str(row))

    async def test_first_user_only_local_explicit_unclaimed(self):
        with self.temp() as c:
            c.execute("DELETE FROM staff WHERE username='demo'")
        self.assertNotIn("Welcome to Harbor", (await self.web.get("/login")).text)
        with patch.object(server.app.state, "setup_token", secrets.token_urlsafe(32)):
            response = await self.web.get("/login")
            self.assertIn("Welcome to Harbor", response.text)
            token = re.search('name="csrf" value="([^"]+)"', response.text)[1]
            data = {"csrf": token, "password": self.password, "repeat": self.password}
            for values, status in (
                ({"csrf": "invalid"}, 403),
                ({"repeat": "wrong"}, 422),
            ):
                self.assertEqual(
                    (
                        await self.web.post("/setup", data={**data, **values})
                    ).status_code,
                    status,
                )
            self.assertEqual(
                (
                    await self.web.post(
                        "/setup",
                        data=data,
                        headers={"origin": "https://invalid.example"},
                    )
                ).status_code,
                403,
            )
            async with httpx.AsyncClient(
                base_url=ORIGIN,
                headers={"origin": ORIGIN},
                transport=httpx.ASGITransport(
                    app=server.app, client=("192.0.2.7", 1234)
                ),
            ) as other:
                self.assertNotIn("Welcome to Harbor", (await other.get("/login")).text)
                self.assertEqual(
                    (await other.post("/setup", data=data)).headers["location"],
                    "/login",
                )
            first = await self.web.post("/setup", data=data)
            self.assertEqual(first.headers["location"], "/")
            self.assertEqual((await self.web.get("/")).status_code, 200)
            self.assertIsNone(server.app.state.setup_token)
            self.assertNotIn("Welcome to Harbor", (await self.web.get("/login")).text)
            server.app.state.setup_token = token
            self.assertEqual(
                (await self.web.post("/setup", data=data)).headers["location"], "/login"
            )
            with self.temp() as c:
                self.assertEqual(
                    c.execute("SELECT username FROM staff").fetchall(),
                    [{"username": "reviewer"}],
                )
                self.assertNotIn(
                    self.password, str(c.execute("SELECT * FROM history").fetchall())
                )
