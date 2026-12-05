"""End-to-end check of 'I already have a login at this company'.

Takes a TEST account created earlier by the capture tooling (our own store, never printed), saves it through
the dashboard API as a user would, then runs an application: it must sign in with it instead of registering.
Nothing is submitted.

    .venv/bin/python scripts/e2e_existing_account.py <job-url-of-a-tenant-with-a-capture-test-account>
"""
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from capture import accounts  # noqa: E402

url = sys.argv[1]
base = "http://127.0.0.1:8000"
tenant = urlparse(url).hostname.split(".")[0]
acct = accounts.get_account(tenant)
if not acct or not acct.get("password"):
    raise SystemExit(f"no capture test account stored for {tenant}")

s = requests.Session()
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{(' - ' + detail) if detail else ''}")


def j(method, path, expect=(200,), **kw):
    r = s.request(method, base + path, **kw)
    if r.status_code not in expect:
        raise SystemExit(f"{method} {path} -> {r.status_code}: {r.text[:200]}")
    return r.json()


j("POST", "/api/auth/register", json={"email": f"e2e-{uuid.uuid4().hex[:8]}@local.test", "password": uuid.uuid4().hex + "Aa1!"})
j("PUT", "/api/profile", json={
    "personal": {"first_name": "Test", "last_name": "Candidate"},
    "contact": {"email": acct["email"], "phone_number": "9000000001", "phone_type": "Mobile", "phone_country_code": "India (+91)"},
    "address": {"country": "India", "line1": "221B Test Street", "city": "Bengaluru", "state": "Karnataka", "postal_code": "560001"},
    "work_experience": [{"title": "Software Engineer", "company": "Test Company", "location": "Bengaluru", "start": "2022-01",
                         "end": "2024-06", "current": False, "description": "Built backend services (test data)."}],
    "education": [{"school": "Test Institute of Technology", "degree": "B.Tech", "field_of_study": "Computer Science",
                   "gpa": "", "start_year": "2014", "end_year": "2018"}],
    "skills": ["Python", "SQL"],
    "questions": {"work_authorized": True, "requires_sponsorship": False, "willing_to_relocate": False, "over_18": True},
})
with open(ROOT / "capture/assets/test_resume.pdf", "rb") as f:
    s.post(base + "/api/resume", files={"file": ("r.pdf", f, "application/pdf")}).raise_for_status()

# validation
bad = s.post(base + "/api/accounts", json={"company": "not a company!!", "email": acct["email"], "password": "x"})
check("a nonsense company name is rejected", bad.status_code == 400, bad.json().get("detail", "")[:60])
bad = s.post(base + "/api/accounts", json={"company": url, "email": "not-an-email", "password": "x"})
check("a bad email is rejected", bad.status_code == 400)

saved = j("POST", "/api/accounts", json={"company": url, "email": acct["email"], "password": acct["password"]})
check("the existing login is saved from a job link", saved["tenant"] == tenant, saved["tenant"])
rows = j("GET", "/api/accounts")
check("it is listed, marked not-yet-confirmed, and the password is never returned",
      len(rows) == 1 and rows[0]["verified"] == 0 and "password" not in rows[0] and "password_enc" not in rows[0])

app_id = j("POST", "/api/applications", json={"url": url})["id"]
seen, decided, t0 = set(), False, time.time()
while time.time() - t0 < 900:
    d = j("GET", f"/api/applications/{app_id}")
    st = d["status"]
    if st == "awaiting_answer" and d["question"] and d["question"]["id"] not in seen:
        q = d["question"]; seen.add(q["id"])
        opts = [o for o in (q["options"] or []) if o and o.lower() != "select one"]
        j("POST", f"/api/applications/{app_id}/questions/{q['id']}", json={"answer": opts[0] if opts else "Test"})
    elif st == "awaiting_confirmation" and not decided:
        decided = True
        j("POST", f"/api/applications/{app_id}/decision", json={"decision": "discard"})
    elif st in ("submitted", "not_submitted", "failed", "cancelled"):
        break
    time.sleep(2)
events = " | ".join(e["message"] for e in j("GET", f"/api/applications/{app_id}/events"))
check("the run signs in with the saved login instead of creating an account", "already have a" in events and "creating one" not in events)
final = j("GET", f"/api/applications/{app_id}")
check("it reaches Review and is discarded", final["status"] == "not_submitted", f"{final['status']} {(final['error'] or '')[:100]}")
check("the account is now confirmed", j("GET", "/api/accounts")[0]["verified"] == 1)
print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)
