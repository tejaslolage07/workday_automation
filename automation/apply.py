"""One job application, end to end.

    metadata (plain HTTP) -> headless browser (+ live screen stream) -> Apply -> [account: create /
    verify email / sign in] -> wizard (profile answers, pause-and-ask for unknown questions)
    -> Review -> wait for the user's confirmation (dry run) or submit (auto-submit) -> done.

Statuses: queued running awaiting_verification awaiting_answer awaiting_confirmation
          submitted not_submitted failed cancelled
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from playwright.async_api import Page, async_playwright

from app import db, security
from app.config import RUN_ARTIFACTS, VIEWPORT
from workday import auth as wauth
from workday.forms import FieldInfo, collect_options
from workday.mailcheck import ImapConfig, wait_for_verification
from workday.sections import ensure_entries, entry_panel, remove_entry, section_of, submit_application
from workday.urls import JobRef
from workday.wizard import RESCAN, StepRecord, run_wizard

from .hub import RunHub
from .resolver import ProfileResolver, norm_question
from .screencast import Screencast

TERMINAL = {"submitted", "not_submitted", "failed", "cancelled"}
HUMAN_WAIT_SECONDS = 30 * 60
# The answer the user sends to say "don't fill this entry, drop it" (a school that is not in the company's list, ...)
SKIP_ENTRY = object()
# list placeholders that are not real choices (a typeahead with no match shows "No Items.")
_PLACEHOLDER_OPTION = re.compile(r"^\s*(select one|no items\.?|no matches( found)?|loading\.*)\s*$", re.I)


class RunFailed(Exception):
    """A problem worth showing to the user as-is."""


class ApplyRun:
    def __init__(self, app_id: int, user_id: int, ref: JobRef, dry_run: bool, sem: asyncio.Semaphore):
        self.id, self.user_id, self.ref, self.dry_run, self.sem = app_id, user_id, ref, dry_run, sem
        self.hub = RunHub()
        self.resolver: ProfileResolver | None = None  # set once the wizard starts; _ask tells it about skipped entries
        self.status = "queued"
        self.step = ""
        self.page: Page | None = None
        self.task: asyncio.Task | None = None
        self._signals: dict[str, asyncio.Future] = {}
        self._early: dict[str, object] = {}
        self.dir = RUN_ARTIFACTS / str(app_id)
        self.profile: dict = {}
        self.bank: list[dict] = []
        self.guest = False   # True when the tenant let us apply without an account
        self.company = ""

    # ---- events & state -------------------------------------------------------------
    def emit(self, level: str, message: str, step: str | None = None) -> None:
        ts = db.now()
        db.execute("INSERT INTO run_events(application_id, ts, level, step, message) VALUES (?,?,?,?,?)",
                   self.id, ts, level, step or self.step, message)
        self.hub.event({"type": "log", "ts": ts, "level": level, "step": step or self.step, "message": message})

    def say(self, message: str) -> None:
        self.emit("info", message.strip())

    def set_status(self, status: str, error: str | None = None) -> None:
        self.status = status
        fields = ["status = ?", "current_step = ?"]
        args: list = [status, self.step]
        if error is not None:
            fields.append("error = ?"); args.append(error)
        if status in TERMINAL:
            fields.append("finished_at = ?"); args.append(db.now())
        if status == "submitted":
            fields.append("submitted_at = ?"); args.append(db.now())
        db.execute(f"UPDATE applications SET {', '.join(fields)} WHERE id = ?", *args, self.id)
        self.hub.event({"type": "status", "status": status, "step": self.step, "error": error})

    # ---- waiting for the human ---------------------------------------------------------------
    def signal(self, name: str, value: object = True) -> bool:
        fut = self._signals.get(name)
        if fut and not fut.done():
            fut.set_result(value)
            return True
        self._early[name] = value   # the user may act just before we start waiting
        return False

    async def wait_signal(self, name: str, timeout: int = HUMAN_WAIT_SECONDS):
        if name in self._early:
            return self._early.pop(name)
        fut = asyncio.get_running_loop().create_future()
        self._signals[name] = fut
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise RunFailed("Timed out waiting for your response (30 minutes).")
        finally:
            self._signals.pop(name, None)

    # ---- live-view input (the user takes over the streamed browser) -----------------------------
    async def handle_input(self, msg: dict) -> None:
        page = self.page
        if not page or self.status in TERMINAL:
            return
        try:
            t = msg.get("type")
            if t == "click":
                await page.mouse.click(float(msg["x"]), float(msg["y"]))
            elif t == "key":
                await page.keyboard.press(str(msg["key"])[:30])
            elif t == "text":
                await page.keyboard.type(str(msg["text"])[:500])
            elif t == "scroll":
                await page.mouse.wheel(0, float(msg.get("dy", 0)))
        except Exception as e:
            self.emit("warn", f"live-view input failed: {type(e).__name__}")

    # ---- data loading ---------------------------------------------------------------------
    def _load_user_data(self) -> tuple[Path, dict]:
        row = db.one("SELECT data FROM profiles WHERE user_id = ?", self.user_id)
        self.profile = json.loads(row["data"]) if row else {}
        from app.profile_schema import merge, DEFAULT_PROFILE
        self.profile = merge(DEFAULT_PROFILE, self.profile)
        srow = db.one("SELECT data FROM user_settings WHERE user_id = ?", self.user_id)
        settings = json.loads(srow["data"]) if srow else {}
        self.bank = db.rows("SELECT question, norm_question, answer FROM answer_bank WHERE user_id = ?", self.user_id)
        res = db.one("SELECT filename, content FROM resumes WHERE user_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1",
                     self.user_id)
        if not res:
            raise RunFailed("Upload your resume in the Profile page first - Workday requires one.")
        self.dir.mkdir(parents=True, exist_ok=True)
        ext = Path(res["filename"]).suffix.lower() or ".pdf"
        path = self.dir / f"resume{ext}"
        path.write_bytes(res["content"])
        p = self.profile
        if not (p["personal"]["first_name"] and p["personal"]["last_name"] and p["contact"]["email"]):
            raise RunFailed("Fill in at least your first name, last name and email in the Profile page.")
        return path, settings

    def _fetch_metadata(self) -> dict:
        """Plain HTTP (no browser): Workday publishes posting JSON. Failures are not fatal."""
        try:
            r = requests.get(self.ref.cxs_url, headers={"Accept": "application/json"}, timeout=20)
            if r.status_code == 404:
                return {"closed": True}
            if r.ok:
                d = r.json()
                info = d.get("jobPostingInfo", {})
                return {"title": info.get("title"), "location": info.get("location"), "req": info.get("jobReqId"),
                        "can_apply": info.get("canApply", True),
                        "company": (d.get("hiringOrganization") or {}).get("name")}
        except Exception:
            pass
        return {}

    # ---- main --------------------------------------------------------------------------------
    async def run(self) -> None:
        try:
            async with self.sem:
                await self._run()
        except asyncio.CancelledError:
            self.emit("warn", "Run cancelled.")
            self.set_status("cancelled")
        except RunFailed as e:
            self.emit("error", str(e))
            await self._snapshot("failed")
            self.set_status("failed", error=str(e))
        except Exception as e:  # unexpected: surface it, keep a screenshot for diagnosis
            self.emit("error", f"Unexpected error: {type(e).__name__}: {str(e)[:300]}")
            await self._snapshot("failed")
            self.set_status("failed", error=f"{type(e).__name__}: {str(e)[:300]}")
        finally:
            db.execute("UPDATE pending_questions SET status = 'cancelled' WHERE application_id = ? AND status = 'open'", self.id)
            self.hub.event({"type": "end", "status": self.status})

    async def _snapshot(self, name: str) -> None:
        if self.page:
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
                await self.page.screenshot(path=str(self.dir / f"{name}.png"), timeout=8000)
            except Exception:
                pass

    async def _run(self) -> None:
        self.set_status("running")
        resume_path, settings = self._load_user_data()
        meta = await asyncio.to_thread(self._fetch_metadata)
        if meta.get("closed") or meta.get("can_apply") is False:
            raise RunFailed("This posting is closed or no longer accepting applications.")
        company = meta.get("company") or self.ref.tenant.replace("-", " ").title()
        self.company = company
        db.execute("UPDATE applications SET company=?, tenant=?, job_title=?, location=?, job_req_id=? WHERE id=?",
                   company, self.ref.tenant, meta.get("title"), meta.get("location"), meta.get("req"), self.id)
        self.say(f"Applying to {meta.get('title') or 'the posting'} at {company}"
                 f"{' (' + meta['location'] + ')' if meta.get('location') else ''}.")
        self.say("Starting a private headless browser; you can watch it live below.")

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                major = browser.version.split(".")[0]
                ctx = await browser.new_context(
                    viewport=VIEWPORT, locale="en-US",
                    user_agent=f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                               f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36")
                self.page = page = await ctx.new_page()
                page.set_default_timeout(30000)
                cast = Screencast(page, self.hub.frame)
                await cast.start()
                try:
                    await self._apply_flow(page, settings, resume_path)
                finally:
                    await cast.stop()
            finally:
                await browser.close()

    # ---- navigation + auth ---------------------------------------------------------------------
    async def _reach_auth_or_wizard(self, page: Page) -> str:
        """Job page -> Apply -> Apply Manually. Returns 'wizard' (guest) or 'auth'."""
        sel = lambda *ids: ", ".join(f"[data-automation-id='{i}']" for i in ids)
        last = None
        for attempt in range(3):
            try:
                await page.goto(self.ref.url, wait_until="domcontentloaded", timeout=60000)
                await page.wait_for_selector(sel("jobPostingHeader", "adventureButton", "errorMessage"),
                                             state="attached", timeout=60000)
                break
            except Exception as e:
                last = e
                title = (await page.title()).lower()
                wait = 60 * (attempt + 1) if "unavailable" in title else 15
                self.emit("warn", f"Workday page did not load ({title or type(e).__name__}); retrying in {wait}s.")
                await asyncio.sleep(wait)
        else:
            raise RunFailed(f"Could not load the job page: {type(last).__name__}")
        try:
            await page.locator(sel("legalNoticeAcceptButton")).first.click(timeout=2000)
        except Exception:
            pass
        apply_btn = page.locator(sel("adventureButton")).first
        if not await apply_btn.count():
            raise RunFailed("There is no Apply button on this posting (it may be closed or use an external site).")
        await apply_btn.click()
        await page.wait_for_selector(sel("applyManually", "autofillWithResume", "useMyLastApplication", "signInContent",
                                         "createAccountSubmitButton", "pageFooterNextButton"), state="visible", timeout=30000)
        if await page.locator(sel("applyManually")).count():
            await page.locator(sel("applyManually")).first.click()
        await page.wait_for_selector(sel("signInContent", "createAccountSubmitButton", "signInSubmitButton",
                                         "SignInWithEmailButton", "pageFooterNextButton"), state="visible", timeout=30000)
        m = await wauth.markers(page)
        return "wizard" if "pageFooterNextButton" in m and not any(x in m for x in wauth.AUTH_MARKERS) else "auth"

    async def _authenticate(self, page: Page, settings: dict) -> None:
        email = self.profile["contact"]["email"]
        tenant = self.ref.tenant
        acct = db.one("SELECT * FROM workday_accounts WHERE user_id = ? AND tenant = ?", self.user_id, tenant)
        if acct:
            self.say(f"You already have a {tenant} Workday account; signing in.")
            pw = security.decrypt_secret(acct["password_enc"])
            state, detail = await wauth.sign_in(page, acct["email"], pw)
            if state == "verify_email" and not acct["verified"]:
                # a previous run created the account and stopped before the email was confirmed: finish that
                self.say("That account was created earlier but never verified; verifying it now.")
                since = datetime.now(timezone.utc) - timedelta(hours=6)   # the earlier mail is still usable
                for attempt in range(3):
                    await self._verification(page, settings, since, auto=(attempt == 0))
                    await self._reach_auth_or_wizard(page)
                    state, detail = await wauth.sign_in(page, acct["email"], pw)
                    if state != "verify_email":
                        break
            if state != "wizard":
                raise RunFailed(f"Signing in to {tenant} failed ({state}: {detail[:160]}). "
                                "If you changed the password on Workday, reset it there and remove the saved account.")
            db.execute("UPDATE workday_accounts SET verified = 1 WHERE id = ?", acct["id"])
            return
        password = wauth.generate_password()
        # store BEFORE creating: a crash after account creation must never lose the password
        db.execute("INSERT INTO workday_accounts(user_id, tenant, host, email, password_enc, verified, created_at) "
                   "VALUES (?,?,?,?,?,0,?)", self.user_id, tenant, self.ref.host, email,
                   security.encrypt_secret(password), db.now())
        self.say(f"No {tenant} account yet; creating one with your email (password saved encrypted).")
        since = datetime.now(timezone.utc) - timedelta(minutes=2)
        state, detail = await wauth.create_account(page, email, password)
        if state == "error" and "already" in detail.lower():
            db.execute("DELETE FROM workday_accounts WHERE user_id = ? AND tenant = ?", self.user_id, tenant)
            raise RunFailed(f"{tenant} says this email already has an account there, but no password is saved here. "
                            "Use 'Forgot password' on that company's Workday page if you don't know it, then save it under "
                            "Profile > Workday accounts and start this application again.")
        if state in ("verify_email", "still_auth"):
            # 'still_auth': Workday gave no explicit message (some tenants bounce back to the sign-in
            # page); the account is normally created and waiting for email verification
            self.say("Workday should have sent a verification email." if state == "still_auth"
                     else "Workday sent a verification email.")
            for attempt in range(3):
                await self._verification(page, settings, since, auto=(attempt == 0))
                await self._reach_auth_or_wizard(page)
                state, detail = await wauth.sign_in(page, email, password)
                if state != "verify_email":
                    break
                self.emit("warn", "Workday still says the account isn't verified. Make sure you clicked the link in the "
                                  "newest verification email, then confirm again.")
        if state != "wizard":
            raise RunFailed(f"Account setup did not complete ({state}: {detail[:200]}).")
        db.execute("UPDATE workday_accounts SET verified = 1 WHERE user_id = ? AND tenant = ?", self.user_id, tenant)
        self.say("Signed in.")

    BLOCKED_RE = re.compile(r"security check|support id|access denied|request unsuccessful|too many requests|"
                            r"unusual traffic|verify (that )?you are (a )?human|captcha", re.I)

    async def _verification(self, page: Page, settings: dict, since: datetime, auto: bool = True) -> None:
        if auto and settings.get("imap_auto_verify") and settings.get("imap_user") and settings.get("imap_password_enc"):
            self.say("Looking for the verification email in your inbox (read-only, Workday senders only).")
            cfg = ImapConfig(settings.get("imap_host") or "imap.gmail.com", settings["imap_user"],
                             security.decrypt_secret(settings["imap_password_enc"]))
            try:
                mail = await asyncio.to_thread(wait_for_verification, cfg, since, self.ref.tenant, 180, 8,
                                              self.profile.get("contact", {}).get("email", ""))
            except Exception as e:
                mail = None
                self.emit("warn", f"Could not read your inbox ({type(e).__name__}); falling back to manual verification.")
            if mail:
                resp = await page.goto(mail.links[0], wait_until="domcontentloaded", timeout=60000)
                await page.wait_for_timeout(3000)
                body = " ".join((await page.locator("body").inner_text()).split())[:600]
                if (resp and resp.status in (403, 429)) or self.BLOCKED_RE.search(body):
                    # bot protection on the link. A person's own browser isn't challenged, so ask them; never work around it
                    self.emit("warn", "Workday's bot protection blocked opening the verification link automatically.")
                else:
                    self.say("Email verified automatically.")
                    return
            else:
                self.emit("warn", "No verification email found automatically.")
        self.set_status("awaiting_verification")
        self.hub.event({"type": "verify_needed", "email": self.profile["contact"]["email"]})
        self.say("Open the verification email Workday just sent you, click its link, then press 'I've verified my email'.")
        await self.wait_signal("verified")
        self.set_status("running")
        self.say("Continuing after your verification.")

    # ---- the application itself -------------------------------------------------------------------
    async def _apply_flow(self, page: Page, settings: dict, resume_path: Path) -> None:
        where = await self._reach_auth_or_wizard(page)
        if where == "auth":
            await self._authenticate(page, settings)
        else:
            self.guest = True
            self.say("This company allows applying without an account.")

        noise = {"inc", "llc", "ltd", "limited", "private", "pvt", "india", "the", "of", "and", "corp", "corporation", "company"}
        words = [w for w in re.findall(r"[A-Za-z]+", self.company) if w.lower() not in noise]
        hints = [self.ref.tenant, *words[:1], "".join(words[:2])]
        resolver = self.resolver = ProfileResolver(self.profile, str(resume_path), self.bank, company_hints=hints)

        async def sink(name: str, note: str = ""):
            self.dir.mkdir(parents=True, exist_ok=True)
            try:
                await page.screenshot(path=str(self.dir / f"{name}.png"), timeout=8000)
            except Exception:
                pass

        recs = await run_wizard(page, resolver, sink, self.say, prep_step=self._prep_step, ask=self._ask,
                                on_step=self._on_step)
        last = recs[-1] if recs else None
        if not last or last.outcome != "review_reached":
            detail = f"{last.name}: {'; '.join(last.errors)[:300]}" if last else "the form never appeared"
            raise RunFailed(f"Could not complete the application form ({detail}).")

        await self._snapshot("review")
        self.say("Reached the Review page. Nothing has been submitted yet.")
        if self.dry_run:
            self.set_status("awaiting_confirmation")
            self.hub.event({"type": "confirm_needed"})
            self.say("Check the form in the live view, then confirm to submit - or discard to leave it as a saved draft.")
            decision = await self.wait_signal("decision")
        else:
            decision = "submit"
            self.say("Auto-submit is on: submitting now.")
        if decision != "submit":
            self.set_status("not_submitted")
            self.say("Not submitted. Nothing was sent to the company." if self.guest else
                     "Not submitted. The draft stays saved in your Workday account.")
            return
        ok, detail = await submit_application(page, self.say)
        await self._snapshot("submitted" if ok else "submit_failed")
        if ok:
            self.set_status("submitted")
            self.say("Application submitted.")
        else:
            raise RunFailed(f"Submit did not complete: {detail}")

    async def _on_step(self, rec: StepRecord) -> None:
        self.step = f"{rec.number}/{rec.total} {rec.name}"
        self.set_status(self.status if self.status != "awaiting_answer" else "running")
        self.say(f"Step {rec.number} of {rec.total}: {rec.name}")

    async def _prep_step(self, page: Page, rec: StepRecord, sink) -> None:
        """On My Experience, open as many work/education/... entries as the profile has."""
        if "experience" not in rec.name.lower():
            return
        p = self.profile
        websites = [u for u in p["links"].values() if u]
        for title, items in (("Work Experience", p["work_experience"]), ("Education", p["education"]),
                             ("Languages", p["languages"]), ("Certifications", p["certifications"]),
                             ("Websites", websites)):
            if items:
                await ensure_entries(page, title, len(items), self.say)

    async def _ask(self, f: FieldInfo, tried) -> object:
        """A required field has no usable answer: pause, ask the user, remember the answer."""
        page = self.page
        assert page is not None
        if f.widget == "file":
            raise RunFailed(f"This form requires a file upload I don't have ('{f.label or 'attachment'}').")
        options = None
        if f.widget in ("radio", "dropdown", "multiselect"):
            try:
                options = await collect_options(page, f)
            except Exception:
                options = f.options
        options = [o for o in (options or []) if not _PLACEHOLDER_OPTION.match(o)] or None
        try:  # inside a removable entry (an Education/Work Experience/... block)? then the user may skip the entry
            skippable = await entry_panel(page, f) is not None
        except Exception:
            skippable = False
        qid = db.execute(
            "INSERT INTO pending_questions(application_id, field_key, label, widget, options, required, status, created_at, skippable) "
            "VALUES (?,?,?,?,?,?, 'open', ?, ?)", self.id, f.key, f.label or f.key, f.widget,
            json.dumps(options) if options else None, int(f.required), db.now(), int(skippable))
        self.set_status("awaiting_answer")
        self.hub.event({"type": "question", "id": qid, "label": f.label or f.key, "widget": f.widget,
                        "options": options, "required": f.required, "skippable": skippable,
                        "hint": "That option wasn't available - please choose one." if tried else None})
        self.say(f"Question for you: {f.label or f.key}")
        answer = await self.wait_signal(f"q{qid}")
        if answer is SKIP_ENTRY:
            db.execute("UPDATE pending_questions SET status = 'answered', answer = '(skipped this entry)' WHERE id = ?", qid)
            self.set_status("running")
            section = section_of(f.key)
            if section and await remove_entry(page, f, self.say):
                self.resolver.skip_entry(section, f.occ)  # later entries move up: map them to the next profile entry
                self.say(f"Skipped: removed that {section} entry (nothing from your profile was entered for it).")
                return RESCAN
            self.say("! Could not remove that entry automatically. Use 'Take control' to delete it, or cancel the run.")
            return None
        answer = str(answer).strip()
        db.execute("UPDATE pending_questions SET status = 'answered', answer = ? WHERE id = ?", answer, qid)
        self.set_status("running")
        # dates go stale ("available to start") and are never reused automatically
        if f.label and answer and f.widget != "date" and not f.key.startswith(("legalName", "address")):
            nq = norm_question(f.label)
            db.execute("INSERT INTO answer_bank(user_id, question, norm_question, answer, source, created_at) "
                       "VALUES (?,?,?,?, 'asked', ?) ON CONFLICT(user_id, norm_question) DO UPDATE SET answer = excluded.answer",
                       self.user_id, f.label, nq, answer, db.now())
            self.bank.append({"question": f.label, "norm_question": nq, "answer": answer})
        if f.widget == "checkbox":
            return answer.lower() in ("true", "yes", "1", "on", "checked")
        if f.widget in ("radio", "dropdown", "multiselect"):
            return [answer]
        return answer
