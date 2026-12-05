"""End-to-end check: a run that stops before the account is verified, then a later run that resumes it.

Run 1 creates the account and is cancelled while waiting for the email. Run 2 (same dashboard user)
finds the saved, unverified account, picks the verification up again, and goes on to Review.
Fake persona, plus-addressed test inbox, nothing is ever submitted.

    .venv/bin/python scripts/e2e_resume_verify.py <account-tenant-job-url> --plus TAG
"""
import argparse
import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

ap = argparse.ArgumentParser()
ap.add_argument("url")
ap.add_argument("--plus", required=True)
ap.add_argument("--base", default="http://127.0.0.1:8000")
args = ap.parse_args()

box = os.environ["TESTING_EMAIL_ADDRESS"]
local, domain = box.split("@", 1)
email = f"{local.split('+')[0]}+{args.plus}@{domain}"
tenant = urlparse(args.url).hostname.split(".")[0]
s = requests.Session()
results: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{(' - ' + detail) if detail else ''}")


def j(method, path, expect=(200,), **kw):
    r = s.request(method, args.base + path, **kw)
    if r.status_code not in expect:
        raise SystemExit(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
    return r.json() if r.headers.get("content-type", "").startswith("application/json") else r


def detail(i):
    return j("GET", f"/api/applications/{i}")


def wait_for(i, pred, timeout=240):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = detail(i)
        if pred(d):
            return d
        time.sleep(1.5)
    raise SystemExit(f"timeout: application {i} is {detail(i)['status']}")


def open_verification_link():
    from playwright.sync_api import sync_playwright
    from capture.mailbox import wait_for_verification
    mail = wait_for_verification(datetime.now(timezone.utc) - timedelta(hours=1), tenant, timeout=150, recipient=email)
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


j("POST", "/api/auth/register", json={"email": f"e2e-{uuid.uuid4().hex[:8]}@local.test", "password": uuid.uuid4().hex + "Aa1!"})
j("PUT", "/api/profile", json={
    "personal": {"first_name": "Test", "last_name": "Candidate"},
    "contact": {"email": email, "phone_number": "9000000001", "phone_type": "Mobile", "phone_country_code": "India (+91)"},
    "address": {"country": "India", "line1": "221B Test Street", "city": "Bengaluru", "state": "Karnataka", "postal_code": "560001"},
    "work_experience": [{"title": "Software Engineer", "company": "Test Company", "location": "Bengaluru", "start": "2022-01",
                         "end": "2024-06", "current": False, "description": "Built backend services (test data)."}],
    "education": [{"school": "Test Institute of Technology", "degree": "B.Tech", "field_of_study": "Computer Science",
                   "gpa": "", "start_year": "2014", "end_year": "2018"}],
    "skills": ["Python", "SQL"],
    "questions": {"work_authorized": True, "requires_sponsorship": False, "willing_to_relocate": False, "over_18": True},
})
with open(ROOT / "capture/assets/test_resume.pdf", "rb") as f:
    j("POST", "/api/resume", files={"file": ("test_resume.pdf", f, "application/pdf")})

print("run 1: create the account, then stop before verifying")
a1 = j("POST", "/api/applications", json={"url": args.url})["id"]
d = wait_for(a1, lambda d: d["status"] in ("awaiting_verification", "failed", "awaiting_confirmation"))
check("run 1 waits for email verification", d["status"] == "awaiting_verification", d["status"])
j("POST", f"/api/applications/{a1}/cancel")
wait_for(a1, lambda d: d["status"] in ("cancelled", "failed"), 60)
accts = j("GET", "/api/accounts")
check("the new account is saved and marked unverified", len(accts) == 1 and not accts[0]["verified"], str([(a["tenant"], a["verified"]) for a in accts]))
time.sleep(3)

print("run 2: should recognise the unverified account and finish verifying it")
a2 = j("POST", "/api/applications", json={"url": args.url})["id"]
d = wait_for(a2, lambda d: d["status"] in ("awaiting_verification", "failed", "awaiting_confirmation", "awaiting_answer"))
check("run 2 asks for verification instead of failing", d["status"] == "awaiting_verification", f"{d['status']} {(d['error'] or '')[:100]}")
if d["status"] == "awaiting_verification":
    check("the emailed link can be opened", open_verification_link())
    j("POST", f"/api/applications/{a2}/verified")

seen, decided, t0 = set(), False, time.time()
while time.time() - t0 < 900:
    d = detail(a2)
    st = d["status"]
    if st == "awaiting_answer" and d["question"] and d["question"]["id"] not in seen:
        q = d["question"]; seen.add(q["id"])
        opts = [o for o in (q["options"] or []) if o and o.lower() != "select one"]
        j("POST", f"/api/applications/{a2}/questions/{q['id']}", json={"answer": opts[0] if opts else "Test"})
    elif st == "awaiting_confirmation" and not decided:
        decided = True
        j("POST", f"/api/applications/{a2}/decision", json={"decision": "discard"})
    elif st in ("submitted", "not_submitted", "failed", "cancelled"):
        break
    time.sleep(2)
check("run 2 reaches Review and is discarded", detail(a2)["status"] == "not_submitted", f"{detail(a2)['status']} {(detail(a2)['error'] or '')[:100]}")
accts = j("GET", "/api/accounts")
check("the account is now marked verified", len(accts) == 1 and bool(accts[0]["verified"]))

bad = [r for r in results if not r[1]]
print(f"\n{len(results) - len(bad)}/{len(results)} checks passed")
sys.exit(1 if bad else 0)
