"""Server-rendered synthetic worklist. Run from the repository root."""

from datetime import UTC, datetime
from pathlib import Path
from secrets import compare_digest, token_hex
from zoneinfo import ZoneInfo

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import adt, auth
from .storage import audit, connect, practice
from .worklist import ACTIVE, CONTACTABLE, Invalid, act, classify, ingest, resolve_issue

HERE = Path(__file__).parent
app = FastAPI(
    title="Discharge follow-up", docs_url=None, redoc_url=None, openapi_url=None
)
app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
)
app.mount("/assets", StaticFiles(directory=HERE / "static"), name="assets")
pages = Jinja2Templates(directory=HERE / "templates")
COOKIE = "followup_session"
app.state.setup_token = None


@app.middleware("http")
async def guard(request, call_next):
    if request.method == "POST" and request.url.path != "/health":
        origin = request.headers.get("origin")
        if origin != str(request.base_url).rstrip("/"):
            return PlainTextResponse("Use the local form.", 403)
        size = request.headers.get("content-length", "")
        if not size.isdecimal() or len(size) > 8 or int(size) > 210000:
            return PlainTextResponse("Invalid request size.", 413)
    response = await call_next(request)
    response.headers.update(
        {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        }
    )
    return response


@app.exception_handler(psycopg.Error)
def database_problem(request, error):
    return PlainTextResponse(
        "Database unavailable or change not saved. Refresh and check the demo stack.",
        503,
    )


@app.get("/health")
def health():
    return {"status": "ok"}


def render(request, template, status=200, **values):
    return pages.TemplateResponse(
        request=request, name=template + ".html", context=values, status_code=status
    )


def redirect(where="/"):
    return RedirectResponse(where, status_code=303)


def authorize(c, request, csrf=None):
    user = auth.session(c, request.cookies.get(COOKIE))
    if csrf is not None and (
        not user or not csrf.isascii() or not compare_digest(user["csrf"], csrf)
    ):
        return None
    return user


def can_setup(request):
    # Only the explicitly launched single-user demo can bootstrap the first account.
    return bool(
        request.app.state.setup_token
        and request.client
        and request.client.host in ("127.0.0.1", "::1")
        and request.url.hostname in ("localhost", "127.0.0.1")
    )


@app.get("/login")
def login_page(request: Request):
    if can_setup(request):
        with connect() as c:
            if not c.execute("SELECT 1 FROM staff LIMIT 1").fetchone():
                return render(request, "setup", csrf=request.app.state.setup_token)
        request.app.state.setup_token = None
    return render(request, "login")


@app.post("/setup")
async def first_login(request: Request):
    if not can_setup(request):
        return redirect("/login")
    form = await request.form(max_files=0, max_fields=4)
    return await run_in_threadpool(
        register_reviewer,
        request,
        str(form.get("csrf", "")),
        str(form.get("password", "")),
        str(form.get("repeat", "")),
    )


def register_reviewer(request, csrf, password, repeat):
    expected = request.app.state.setup_token
    if not expected or not csrf.isascii() or not compare_digest(csrf, expected):
        return PlainTextResponse("Reload the local sign-in page.", 403)
    if password != repeat or not 12 <= len(password) <= 256:
        return render(
            request,
            "setup",
            422,
            csrf=expected,
            error="Use 12 to 256 characters and enter the same password twice.",
        )
    with connect() as c:
        c.execute("LOCK TABLE staff IN SHARE ROW EXCLUSIVE MODE")
        if c.execute("SELECT 1 FROM staff LIMIT 1").fetchone():
            return redirect("/login")
        auth.create(c, "reviewer", password)
        token = auth.login(c, "reviewer", password)
        if not token:
            raise RuntimeError("Could not sign in the first reviewer")
    request.app.state.setup_token = None
    return signed_in(token)


@app.post("/login")
async def sign_in(request: Request):
    form = await request.form()

    return await run_in_threadpool(
        login_request, request, str(form.get("name", "")), str(form.get("password", ""))
    )


def login_request(request, name, password):
    with connect() as c:
        token = auth.login(c, name, password)
    if not token:
        return render(
            request,
            "login",
            401,
            error="Unable to sign in. Check your details or try again in five minutes.",
        )
    return signed_in(token)


def signed_in(token):
    response = redirect()
    response.set_cookie(
        COOKIE, token, httponly=True, samesite="strict", max_age=auth.LIFETIME
    )
    return response


@app.post("/logout")
async def sign_out(request: Request):
    form = await request.form()
    with connect() as c:
        user = authorize(c, request, str(form.get("csrf", "")))
        if not user:
            return PlainTextResponse("Invalid session.", 403)
        c.execute(
            "DELETE FROM sessions WHERE token=%s",
            (auth.digest(request.cookies[COOKIE]),),
        )
        audit(c, user["username"], "Signed out")
    response = redirect("/login")
    response.delete_cookie(COOKIE)
    return response


def decorate(row, now):
    row["status"] = classify(row, now)
    row["contactable"] = row["state"] in CONTACTABLE
    row["active"] = row["state"] in ACTIVE
    return row


SELECT = """SELECT e.*,p.label,p.facility,p.mrn,p.deceased FROM episodes e
            JOIN patients p ON p.id=e.patient"""


@app.get("/")
def worklist(request: Request, tab: str = "active", q: str = ""):
    with connect() as c:
        user = authorize(c, request)
        if not user:
            return redirect("/login")
        now = datetime.now(UTC)
        cfg = practice()
        rows = [
            decorate(r, now)
            for r in c.execute(
                SELECT + " ORDER BY e.due ASC NULLS LAST,e.id"
            ).fetchall()
        ]
        pools = {
            "active": [r for r in rows if r["active"]],
            "overdue": [r for r in rows if r["status"] == "overdue"],
            "priority": [r for r in rows if r["status"] in ("priority", "due today")],
            "review": [r for r in rows if r["state"] in ("review", "coordination")],
            "history": [r for r in rows if not r["active"]],
        }
        if tab not in pools:
            tab = "active"
        shown = [
            r
            for r in pools[tab]
            if q.strip().casefold()
            in f"{r['visit']} {r['label']} {r['mrn']}".casefold()
        ]
        issues = c.execute(
            "SELECT * FROM messages WHERE issue IS NOT NULL ORDER BY received DESC"
        ).fetchall()
        users = c.execute(
            "SELECT * FROM patients WHERE NOT deceased ORDER BY label"
        ).fetchall()
    return render(
        request,
        "queue",
        user=user,
        rows=shown,
        tab=tab,
        q=q,
        counts={
            k: len(v) + (len(issues) if k == "review" else 0) for k, v in pools.items()
        },
        issues=issues,
        patients=users,
        today=now.astimezone(ZoneInfo(cfg.dates.zone)).date(),
        cfg=cfg,
    )


@app.get("/visit/{eid}")
def visit(request: Request, eid: int):
    with connect() as c:
        user = authorize(c, request)
        if not user:
            return redirect("/login")
        row = c.execute(SELECT + " WHERE e.id=%s", (eid,)).fetchone()
        if not row:
            return PlainTextResponse("Unknown visit.", 404)
        events = c.execute(
            "SELECT * FROM history WHERE episode=%s ORDER BY id DESC", (eid,)
        ).fetchall()
    return render(
        request,
        "visit",
        user=user,
        row=decorate(row, datetime.now(UTC)),
        events=events,
    )


@app.get("/log")
def log(request: Request):
    with connect() as c:
        user = authorize(c, request)
        if not user:
            return redirect("/login")
        events = c.execute(
            "SELECT * FROM history ORDER BY id DESC LIMIT 250"
        ).fetchall()
    return render(request, "log", user=user, events=events)


@app.post("/intake")
async def intake(request: Request):
    form = await request.form(max_files=1, max_fields=12)
    with connect() as c:
        user = authorize(c, request, str(form.get("csrf", "")))
        if not user:
            return PlainTextResponse("Invalid session.", 403)
        try:
            if form.get("format") == "manual":
                p = c.execute(
                    "SELECT facility,mrn FROM patients WHERE id=%s",
                    (str(form["patient"]),),
                ).fetchone()
                if not p or form["event"] not in ("A01", "A03", "A08", "A13"):
                    raise ValueError()
                raw = adt.generate(
                    form["event"],
                    "ui-" + token_hex(12),
                    p["facility"],
                    p["mrn"],
                    str(form["visit"]).strip(),
                    ""
                    if form["event"] == "A01"
                    else str(form.get("date", "")).replace("-", ""),
                    str(form["disposition"]),
                    admitted=str(form.get("date", "")).replace("-", "")
                    if form["event"] == "A01"
                    else "",
                )
            else:
                upload = form.get("upload")
                if getattr(upload, "filename", ""):
                    data = await upload.read(65537)
                    await upload.close()
                    if len(data) > 65536:
                        raise Invalid("File exceeds 64 KiB.")
                    raw = data.decode("utf-8-sig")
                else:
                    raw = str(form.get("raw", ""))
            eid, _ = ingest(c, raw, user["username"])
        except (KeyError, ValueError, TypeError) as e:
            return render(
                request,
                "problem",
                422,
                user=user,
                error=str(e)
                if isinstance(e, Invalid)
                else "Check the synthetic identifiers, date and message format.",
            )
    return redirect(f"/visit/{eid}" if eid else "/?tab=review")


@app.post("/resolve")
async def resolve(request: Request):
    form = await request.form()
    with connect() as c:
        user = authorize(c, request, str(form.get("csrf", "")))
        if not user:
            return PlainTextResponse("Invalid session.", 403)
        try:
            resolve_issue(
                c,
                str(form["facility"]),
                str(form["message_id"]),
                user["username"],
                str(form["reason"]),
            )
        except (Invalid, KeyError) as e:
            return render(
                request,
                "problem",
                409,
                user=user,
                error=str(e) if isinstance(e, Invalid) else "Invalid notice.",
            )
    return redirect("/?tab=review")


@app.post("/visit/{eid}")
async def action(request: Request, eid: int):
    form = await request.form()
    with connect() as c:
        user = authorize(c, request, str(form.get("csrf", "")))
        if not user:
            return PlainTextResponse("Invalid session.", 403)
        try:
            act(
                c,
                eid,
                int(form["version"]),
                str(form["action"]),
                user["username"],
                str(form.get("note", "")),
            )
        except (ValueError, KeyError) as e:
            return render(
                request,
                "problem",
                409,
                user=user,
                eid=eid,
                error=str(e) if isinstance(e, Invalid) else "Invalid visit update.",
            )
    return redirect(f"/visit/{eid}")
