"""Dashboard backend.

    .venv/bin/uvicorn app.main:app --port 8000
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from automation.apply import SKIP_ENTRY
from automation.manager import RunConflict, RunManager
from workday.urls import UnsupportedUrl, parse_job_url

from . import db, security
from .config import SESSION_COOKIE, SESSION_DAYS, STATIC_DIR
from .profile_schema import DEFAULT_PROFILE, DEFAULT_SETTINGS, merge, new_profile

manager = RunManager()


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    manager.mark_orphans_failed()
    yield


app = FastAPI(title="Workday Auto-Apply", lifespan=lifespan, docs_url=None, redoc_url=None)


# ---- auth plumbing -------------------------------------------------------------------------
_attempts: dict[str, list[float]] = defaultdict(list)


def _throttle(key: str, limit: int = 8, window: int = 300) -> None:
    now = time.time()
    _attempts[key] = [t for t in _attempts[key] if now - t < window]
    if len(_attempts[key]) >= limit:
        raise HTTPException(429, "Too many attempts. Try again in a few minutes.")
    _attempts[key].append(now)


def current_user(request: Request) -> dict:
    user = security.user_for_token(request.cookies.get(SESSION_COOKIE))
    if not user:
        raise HTTPException(401, "Please sign in.")
    return user


def _set_cookie(resp: Response, token: str) -> None:
    resp.set_cookie(SESSION_COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="strict")


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@app.post("/api/auth/register")
def register(body: Credentials, request: Request, response: Response):
    email = body.email.strip().lower()
    _throttle("reg:" + (request.client.host if request.client else "?"))
    if not EMAIL_RE.match(email):
        raise HTTPException(400, "Enter a valid email address.")
    if len(body.password) < 10:
        raise HTTPException(400, "Use a password of at least 10 characters.")
    if db.one("SELECT 1 FROM users WHERE email = ?", email):
        raise HTTPException(409, "An account with this email already exists.")
    uid = db.execute("INSERT INTO users(email, password_hash, created_at) VALUES (?,?,?)",
                     email, security.hash_password(body.password), db.now())
    db.execute("INSERT INTO profiles(user_id, data, updated_at) VALUES (?,?,?)",
               uid, json.dumps(new_profile(email)), db.now())
    db.execute("INSERT INTO user_settings(user_id, data) VALUES (?,?)", uid, json.dumps(DEFAULT_SETTINGS))
    _set_cookie(response, security.create_session(uid))
    return {"id": uid, "email": email}


@app.post("/api/auth/login")
def login(body: Credentials, request: Request, response: Response):
    email = body.email.strip().lower()
    _throttle("login:" + email)
    row = db.one("SELECT id, password_hash FROM users WHERE email = ?", email)
    # same message for unknown email and wrong password
    if not row or not security.verify_password(body.password, row["password_hash"]):
        raise HTTPException(401, "Incorrect email or password.")
    _set_cookie(response, security.create_session(row["id"]))
    return {"id": row["id"], "email": email}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    security.delete_session(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@app.get("/api/me")
def me(user: dict = Depends(current_user)):
    return user


# ---- profile ------------------------------------------------------------------------------------------
def _profile(uid: int) -> dict:
    row = db.one("SELECT data FROM profiles WHERE user_id = ?", uid)
    return merge(DEFAULT_PROFILE, json.loads(row["data"]) if row else {})


@app.get("/api/profile")
def get_profile(user: dict = Depends(current_user)):
    return _profile(user["id"])


@app.put("/api/profile")
def put_profile(body: dict, user: dict = Depends(current_user)):
    merged = merge(_profile(user["id"]), body)
    if len(json.dumps(merged)) > 200_000:
        raise HTTPException(413, "Profile is too large.")
    db.execute("INSERT INTO profiles(user_id, data, updated_at) VALUES (?,?,?) "
               "ON CONFLICT(user_id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at",
               user["id"], json.dumps(merged), db.now())
    return merged


# ---- resume (stored in the database) --------------------------------------------------------------------
ALLOWED_RESUME = {".pdf": "application/pdf", ".doc": "application/msword",
                  ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


@app.post("/api/resume")
async def upload_resume(file: UploadFile = File(...), user: dict = Depends(current_user)):
    ext = ("." + file.filename.rsplit(".", 1)[-1].lower()) if file.filename and "." in file.filename else ""
    if ext not in ALLOWED_RESUME:
        raise HTTPException(400, "Upload a PDF, DOC or DOCX file.")
    data = await file.read(5 * 1024 * 1024 + 1)
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(413, "Workday accepts files up to 5 MB.")
    if ext == ".pdf" and not data.startswith(b"%PDF"):
        raise HTTPException(400, "That file does not look like a PDF.")
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", file.filename)[:120]
    db.execute("UPDATE resumes SET is_active = 0 WHERE user_id = ?", user["id"])
    db.execute("INSERT INTO resumes(user_id, filename, content_type, content, uploaded_at, is_active) VALUES (?,?,?,?,?,1)",
               user["id"], name, ALLOWED_RESUME[ext], data, db.now())
    return {"filename": name, "size": len(data)}


@app.get("/api/resume")
def resume_meta(user: dict = Depends(current_user)):
    r = db.one("SELECT filename, length(content) AS size, uploaded_at FROM resumes WHERE user_id = ? AND is_active = 1 "
               "ORDER BY id DESC LIMIT 1", user["id"])
    return r or {}


@app.get("/api/resume/file")
def resume_file(user: dict = Depends(current_user)):
    r = db.one("SELECT filename, content_type, content FROM resumes WHERE user_id = ? AND is_active = 1 "
               "ORDER BY id DESC LIMIT 1", user["id"])
    if not r:
        raise HTTPException(404, "No resume uploaded.")
    return Response(r["content"], media_type=r["content_type"],
                    headers={"Content-Disposition": f'attachment; filename="{r["filename"]}"'})


@app.delete("/api/resume")
def delete_resume(user: dict = Depends(current_user)):
    db.execute("DELETE FROM resumes WHERE user_id = ?", user["id"])
    return {"ok": True}


# ---- answer bank -----------------------------------------------------------------------------------------
class Answer(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    answer: str = Field(min_length=1, max_length=2000)


@app.get("/api/answers")
def list_answers(user: dict = Depends(current_user)):
    return db.rows("SELECT id, question, answer, source FROM answer_bank WHERE user_id = ? ORDER BY id DESC", user["id"])


@app.post("/api/answers")
def add_answer(body: Answer, user: dict = Depends(current_user)):
    from automation.resolver import norm_question
    db.execute("INSERT INTO answer_bank(user_id, question, norm_question, answer, source, created_at) VALUES (?,?,?,?, 'user', ?) "
               "ON CONFLICT(user_id, norm_question) DO UPDATE SET answer = excluded.answer, question = excluded.question",
               user["id"], body.question.strip(), norm_question(body.question), body.answer.strip(), db.now())
    return {"ok": True}


@app.delete("/api/answers/{aid}")
def delete_answer(aid: int, user: dict = Depends(current_user)):
    db.execute("DELETE FROM answer_bank WHERE id = ? AND user_id = ?", aid, user["id"])
    return {"ok": True}


# ---- settings -----------------------------------------------------------------------------------------------
def _settings(uid: int) -> dict:
    row = db.one("SELECT data FROM user_settings WHERE user_id = ?", uid)
    return {**DEFAULT_SETTINGS, **(json.loads(row["data"]) if row else {})}


class SettingsIn(BaseModel):
    auto_submit: bool = False
    imap_auto_verify: bool = False
    imap_host: str = "imap.gmail.com"
    imap_user: str = ""
    imap_password: str | None = None   # only sent when the user types a new one


@app.get("/api/settings")
def get_settings(user: dict = Depends(current_user)):
    s = _settings(user["id"])
    return {"auto_submit": s["auto_submit"], "imap_auto_verify": s["imap_auto_verify"], "imap_host": s["imap_host"],
            "imap_user": s["imap_user"], "imap_password_set": bool(s["imap_password_enc"])}


@app.put("/api/settings")
def put_settings(body: SettingsIn, user: dict = Depends(current_user)):
    s = _settings(user["id"])
    s.update(auto_submit=body.auto_submit, imap_auto_verify=body.imap_auto_verify,
             imap_host=body.imap_host.strip() or "imap.gmail.com", imap_user=body.imap_user.strip())
    if body.imap_password:
        s["imap_password_enc"] = security.encrypt_secret(body.imap_password.replace(" ", ""))
    if body.imap_auto_verify and not (s["imap_user"] and s["imap_password_enc"]):
        raise HTTPException(400, "Enter your email and an app password to enable automatic verification.")
    db.execute("INSERT INTO user_settings(user_id, data) VALUES (?,?) ON CONFLICT(user_id) DO UPDATE SET data = excluded.data",
               user["id"], json.dumps(s))
    return get_settings(user)


# ---- Workday accounts (one per company; password is encrypted but recoverable) ---------------------------------
@app.get("/api/accounts")
def list_accounts(user: dict = Depends(current_user)):
    return db.rows("SELECT id, tenant, host, email, verified, created_at FROM workday_accounts WHERE user_id = ? ORDER BY tenant",
                   user["id"])


class AccountIn(BaseModel):
    company: str = Field(min_length=2, max_length=2000)   # a job link from that company, or its Workday name ("cisco")
    email: str = Field(default="", max_length=254)
    password: str = Field(min_length=1, max_length=200)


@app.post("/api/accounts")
def add_account(body: AccountIn, user: dict = Depends(current_user)):
    """Use a Workday login the user already has at a company, instead of creating a new one."""
    _throttle(f"addacct:{user['id']}", limit=20, window=3600)
    company = body.company.strip()
    if company.lower().startswith("http"):
        try:
            ref = parse_job_url(company)
        except UnsupportedUrl as e:
            raise HTTPException(400, str(e))
        tenant, host = ref.tenant, ref.host
    else:
        tenant, host = company.lower(), ""
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", tenant):
            raise HTTPException(400, "Paste a job link from that company, or its Workday name (letters, digits, dashes).")
    email = body.email.strip() or _profile(user["id"])["contact"]["email"]
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email or ""):
        raise HTTPException(400, "Enter the email address you use on that company's Workday site.")
    # verified = 0 until a sign-in with it succeeds; a run that finds it unverified finishes verification itself
    db.execute("INSERT INTO workday_accounts(user_id, tenant, host, email, password_enc, verified, created_at) VALUES (?,?,?,?,?,0,?) "
               "ON CONFLICT(user_id, tenant) DO UPDATE SET email = excluded.email, password_enc = excluded.password_enc, "
               "verified = 0, host = CASE WHEN excluded.host != '' THEN excluded.host ELSE host END",
               user["id"], tenant, host, email, security.encrypt_secret(body.password), db.now())
    return {"tenant": tenant, "email": email}


class Reveal(BaseModel):
    password: str


@app.post("/api/accounts/{aid}/reveal")
def reveal_account_password(aid: int, body: Reveal, user: dict = Depends(current_user)):
    _throttle(f"reveal:{user['id']}", limit=5)
    u = db.one("SELECT password_hash FROM users WHERE id = ?", user["id"])
    if not u or not security.verify_password(body.password, u["password_hash"]):
        raise HTTPException(403, "Incorrect dashboard password.")
    row = db.one("SELECT email, password_enc FROM workday_accounts WHERE id = ? AND user_id = ?", aid, user["id"])
    if not row:
        raise HTTPException(404, "Not found.")
    return {"email": row["email"], "password": security.decrypt_secret(row["password_enc"])}


@app.delete("/api/accounts/{aid}")
def delete_account(aid: int, user: dict = Depends(current_user)):
    db.execute("DELETE FROM workday_accounts WHERE id = ? AND user_id = ?", aid, user["id"])
    return {"ok": True}


# ---- applications ---------------------------------------------------------------------------------------------
class NewApplication(BaseModel):
    url: str = Field(min_length=10, max_length=2000)
    auto_submit: bool | None = None   # overrides the setting for this run only


def _own_app(app_id: int, uid: int) -> dict:
    row = db.one("SELECT * FROM applications WHERE id = ? AND user_id = ?", app_id, uid)
    if not row:
        raise HTTPException(404, "Application not found.")
    return row


@app.post("/api/applications")
async def start_application(body: NewApplication, user: dict = Depends(current_user)):
    _throttle(f"apply:{user['id']}", limit=20, window=3600)
    auto = _settings(user["id"])["auto_submit"] if body.auto_submit is None else body.auto_submit
    try:
        app_id = manager.start(user["id"], body.url, dry_run=not auto)
    except UnsupportedUrl as e:
        raise HTTPException(400, str(e))
    except RunConflict as e:
        raise HTTPException(409, str(e))
    return {"id": app_id}


@app.get("/api/applications")
def list_applications(user: dict = Depends(current_user)):
    return db.rows("SELECT id, url, company, job_title, location, status, current_step, error, dry_run, started_at, "
                   "finished_at, submitted_at FROM applications WHERE user_id = ? ORDER BY id DESC LIMIT 200", user["id"])


@app.get("/api/applications/{app_id}")
def application_detail(app_id: int, user: dict = Depends(current_user)):
    a = _own_app(app_id, user["id"])
    q = db.one("SELECT id, label, widget, options, required, skippable FROM pending_questions "
               "WHERE application_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1", app_id)
    if q:
        q["options"] = json.loads(q["options"]) if q["options"] else None
        q["skippable"] = bool(q["skippable"])
    return {**a, "question": q, "live": manager.get(app_id) is not None and a["status"] not in
            ("submitted", "not_submitted", "failed", "cancelled")}


@app.get("/api/applications/{app_id}/events")
def application_events(app_id: int, user: dict = Depends(current_user)):
    _own_app(app_id, user["id"])
    return db.rows("SELECT ts, level, step, message FROM run_events WHERE application_id = ? ORDER BY id", app_id)


@app.get("/api/applications/{app_id}/screenshot/{name}")
def application_screenshot(app_id: int, name: str, user: dict = Depends(current_user)):
    _own_app(app_id, user["id"])
    if name not in ("review", "failed", "submitted", "submit_failed"):
        raise HTTPException(404, "Not found.")
    from .config import RUN_ARTIFACTS
    path = RUN_ARTIFACTS / str(app_id) / f"{name}.png"
    if not path.exists():
        raise HTTPException(404, "No screenshot.")
    return FileResponse(path, media_type="image/png")


def _live_run(app_id: int, uid: int):
    _own_app(app_id, uid)
    run = manager.get(app_id)
    if not run:
        raise HTTPException(409, "This run is not active.")
    return run


@app.post("/api/applications/{app_id}/cancel")
async def cancel_application(app_id: int, user: dict = Depends(current_user)):
    _own_app(app_id, user["id"])
    return {"cancelled": manager.cancel(app_id)}


class Decision(BaseModel):
    decision: str  # submit | discard


@app.post("/api/applications/{app_id}/decision")
async def decide(app_id: int, body: Decision, user: dict = Depends(current_user)):
    if body.decision not in ("submit", "discard"):
        raise HTTPException(400, "decision must be 'submit' or 'discard'.")
    run = _live_run(app_id, user["id"])
    if run.status != "awaiting_confirmation":
        raise HTTPException(409, "This application is not waiting for confirmation.")
    run.signal("decision", body.decision)
    return {"ok": True}


@app.post("/api/applications/{app_id}/verified")
async def email_verified(app_id: int, user: dict = Depends(current_user)):
    run = _live_run(app_id, user["id"])
    if run.status != "awaiting_verification":
        raise HTTPException(409, "This run is not waiting for email verification.")
    run.signal("verified")
    return {"ok": True}


class QuestionAnswer(BaseModel):
    answer: str = Field(default="", max_length=2000)
    skip: bool = False   # "don't fill this entry, remove it" (only offered for fields inside a removable entry)


@app.post("/api/applications/{app_id}/questions/{qid}")
async def answer_question(app_id: int, qid: int, body: QuestionAnswer, user: dict = Depends(current_user)):
    run = _live_run(app_id, user["id"])
    q = db.one("SELECT id, skippable FROM pending_questions WHERE id = ? AND application_id = ? AND status = 'open'", qid, app_id)
    if not q:
        raise HTTPException(404, "That question is no longer open.")
    if body.skip:
        if not q["skippable"]:
            raise HTTPException(400, "This question can't be skipped.")
        run.signal(f"q{qid}", SKIP_ENTRY)
    else:
        if not body.answer.strip():
            raise HTTPException(400, "Please provide an answer.")
        run.signal(f"q{qid}", body.answer)
    return {"ok": True}


# ---- live view ------------------------------------------------------------------------------------------------------
@app.websocket("/ws/applications/{app_id}")
async def live(ws: WebSocket, app_id: int):
    # CSWSH defence: only accept sockets opened by pages from this same host
    origin = ws.headers.get("origin")
    if origin and urlparse(origin).netloc != ws.headers.get("host"):
        await ws.close(code=4403)
        return
    user = security.user_for_token(ws.cookies.get(SESSION_COOKIE))
    row = db.one("SELECT id FROM applications WHERE id = ? AND user_id = ?", app_id, user["id"]) if user else None
    if not row:
        await ws.close(code=4401)
        return
    await ws.accept()
    run = manager.get(app_id)
    if not run:  # finished earlier: replay the stored log, nothing live to stream
        await ws.send_json({"type": "history", "events": db.rows(
            "SELECT ts, level, step, message FROM run_events WHERE application_id = ? ORDER BY id", app_id)})
        final = db.one("SELECT status FROM applications WHERE id = ?", app_id)
        await ws.send_json({"type": "end", "status": final["status"] if final else None})
        await ws.close()
        return
    q = run.hub.subscribe()
    await ws.send_json({"type": "history", "events": db.rows(
        "SELECT ts, level, step, message FROM run_events WHERE application_id = ? ORDER BY id", app_id)})
    await ws.send_json({"type": "status", "status": run.status, "step": run.step})
    if run.hub.last_frame:
        await ws.send_bytes(run.hub.last_frame)

    async def pump():
        while True:
            kind, item = await q.get()
            if kind == "frame":
                await ws.send_bytes(item)
            else:
                await ws.send_json(item)
                if item.get("type") == "end":
                    return

    async def receive():
        while True:
            try:
                raw = await ws.receive_text()
            except WebSocketDisconnect:
                return
            if len(raw) > 4096:        # nothing legitimate is this big
                continue
            try:
                msg = json.loads(raw)
            except ValueError:         # garbage from a client must not end the viewer's stream
                continue
            if isinstance(msg, dict):
                await run.handle_input(msg)

    tasks = [asyncio.create_task(pump()), asyncio.create_task(receive())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except WebSocketDisconnect:
        pass
    finally:
        for t in tasks:
            t.cancel()
        run.hub.unsubscribe(q)
        try:
            await ws.close()
        except Exception:
            pass


# ---- frontend ---------------------------------------------------------------------------------------------------
@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
