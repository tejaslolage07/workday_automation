"""End-to-end check of the dashboard with the TEST persona (never real user data).

Registers a throwaway dashboard user, fills the profile, uploads the fake resume, starts a run
against a job URL, answers any paused questions, watches the live WebSocket, and finally chooses
"Don't submit". Nothing is ever submitted.

    .venv/bin/python scripts/e2e_dry_run.py <job-url> [--base http://127.0.0.1:8000]
"""
import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from pathlib import Path

import requests
import websockets
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

ap = argparse.ArgumentParser()
ap.add_argument("url")
ap.add_argument("--base", default="http://127.0.0.1:8000")
ap.add_argument("--plus", help="use local+TAG@domain (same inbox, new identity to Workday) so a tenant that already has "
                               "the plain test address still creates a fresh account")
ap.add_argument("--verify", choices=("imap", "manual"), default="manual",
                help="imap: the app reads the verification mail itself; manual: this script plays the human and "
                     "opens the emailed link, then presses 'I've verified'")
args = ap.parse_args()
mailbox_addr = os.environ["TESTING_EMAIL_ADDRESS"]     # the test inbox (login for IMAP)
email = mailbox_addr                                    # Workday-facing address
if args.plus:
    local, domain = mailbox_addr.split("@", 1)
    email = f"{local.split('+')[0]}+{args.plus}@{domain}"
dash_email = f"e2e-{uuid.uuid4().hex[:8]}@local.test"  # dashboard login only; no mail is ever sent to it
dash_pw = uuid.uuid4().hex + "Aa1!"

s = requests.Session()
def call(method, path, **kw):
    r = s.request(method, args.base + path, **kw)
    if not r.ok:
        raise SystemExit(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
    return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

call("POST", "/api/auth/register", json={"email": dash_email, "password": dash_pw})
print("registered dashboard user")
profile = {
    "personal": {"first_name": "Test", "last_name": "Candidate"},
    "contact": {"email": email, "phone_number": "9000000001", "phone_type": "Mobile", "phone_country_code": "India (+91)"},
    "address": {"country": "India", "line1": "221B Test Street", "line2": "Test Layout", "line3": "Test Area", "city": "Bengaluru",
                "state": "Karnataka", "postal_code": "560001"},
    "work_experience": [{"title": "Software Engineer", "company": "Test Company", "location": "Bengaluru", "start": "2022-01",
                         "end": "2024-06", "current": False, "description": "Built backend services (test data)."}],
    "education": [{"school": "Test Institute of Technology", "degree": "B.Tech", "field_of_study": "Computer Science",
                   "gpa": "", "start_year": "2014", "end_year": "2018"}],
    "skills": ["Python", "SQL"],
    "questions": {"work_authorized": True, "requires_sponsorship": False, "willing_to_relocate": False, "over_18": True},
}
call("PUT", "/api/profile", json=profile)
if args.verify == "imap":
    call("PUT", "/api/settings", json={"auto_submit": False, "imap_auto_verify": True, "imap_host": "imap.gmail.com",
                                       "imap_user": mailbox_addr,
                                       "imap_password": os.environ["TESTING_EMAIL_IMAP_PASSWORD"]})
    print("settings: automatic email verification ON (test mailbox)")
with open(ROOT / "capture/assets/test_resume.pdf", "rb") as f:
    call("POST", "/api/resume", files={"file": ("test_resume.pdf", f, "application/pdf")})
print("profile + resume saved")

app_id = call("POST", "/api/applications", json={"url": args.url})["id"]
print("started application", app_id)

stats = {"frames": 0, "bytes": 0, "events": 0}
async def watch():
    cookie = "; ".join(f"{k}={v}" for k, v in s.cookies.items())
    host = args.base.split("//")[1]
    async with websockets.connect(f"ws://{host}/ws/applications/{app_id}", additional_headers={"Cookie": cookie, "Origin": args.base}) as ws:
        async for m in ws:
            if isinstance(m, bytes):
                stats["frames"] += 1; stats["bytes"] += len(m)
            else:
                stats["events"] += 1
                if json.loads(m).get("type") == "end":
                    return

def click_verification_link() -> bool:
    """What the human would do: find Workday's mail in the inbox and open the link in their own browser."""
    from datetime import datetime, timedelta, timezone
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    sys.path.insert(0, str(ROOT))
    from capture.mailbox import wait_for_verification
    tenant = urlparse(args.url).hostname.split(".")[0]
    mail = wait_for_verification(datetime.now(timezone.utc) - timedelta(minutes=10), tenant, timeout=150,
                                 recipient=email)
    if not mail:
        return False
    link = next((l for l in mail.links if tenant.lower() in l.lower()), mail.links[0])
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        pg = b.new_page()
        pg.goto(link, wait_until="domcontentloaded", timeout=60000)
        pg.wait_for_timeout(8000)
        b.close()
    return True

def drive():
    seen = set(); decided = False; verified = False
    t0 = time.time()
    while time.time() - t0 < 1500:
        d = call("GET", f"/api/applications/{app_id}")
        st = d["status"]
        if st == "awaiting_answer" and d["question"] and d["question"]["id"] not in seen:
            q = d["question"]; seen.add(q["id"])
            opts = [o for o in (q["options"] or []) if o and o.lower() != "select one"]
            ans = opts[0] if opts else "Test"
            print(f"  question: {q['label'][:70]!r} ({q['widget']}) -> {ans!r}")
            call("POST", f"/api/applications/{app_id}/questions/{q['id']}", json={"answer": ans})
        elif st == "awaiting_verification" and args.verify == "manual" and not verified:
            verified = True
            print("  run is waiting for email verification -> acting as the human: opening the emailed link")
            if not click_verification_link():
                print("  could not find/open the verification link"); return d
            call("POST", f"/api/applications/{app_id}/verified")
            print("  pressed 'I've verified'")
        elif st == "awaiting_confirmation" and not decided:
            decided = True
            print("  reached Review -> choosing 'Don't submit'")
            call("POST", f"/api/applications/{app_id}/decision", json={"decision": "discard"})
        elif st in ("submitted", "not_submitted", "failed", "cancelled"):
            return d
        time.sleep(2)
    call("POST", f"/api/applications/{app_id}/cancel"); return call("GET", f"/api/applications/{app_id}")

async def main():
    watcher = asyncio.create_task(watch())
    final = await asyncio.to_thread(drive)
    try:
        await asyncio.wait_for(watcher, 20)
    except Exception:
        watcher.cancel()
    return final

final = asyncio.run(main())
print("\nFINAL STATUS:", final["status"], "| step:", final["current_step"], "| error:", final["error"])
print(f"live view: {stats['frames']} frames ({stats['bytes']//1024} KB), {stats['events']} events over the WebSocket")
print("--- run log ---")
for e in call("GET", f"/api/applications/{app_id}/events"):
    print(f"  {e['ts'][11:19]} {e['level']:<5} {e['message'][:150]}")
print("--- bank ---", [(a["question"][:40], a["answer"]) for a in call("GET", "/api/answers")])
print("--- accounts ---", [(a["tenant"], a["verified"]) for a in call("GET", "/api/accounts")])
