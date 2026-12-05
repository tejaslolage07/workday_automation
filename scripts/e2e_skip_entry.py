"""End-to-end check of 'skip this entry': a school that is not in the company's list.

Fake persona with two schools: one the tenant's list cannot contain, then a real one. The run must (1) ask about
the missing school and offer to skip it (no 'No Items.' placeholder as a choice), (2) remove that entry when the
user skips, (3) fill the entry that moved up with the SECOND school (not the skipped one's data), (4) keep the
skip out of the answer bank, and (5) still reach Review. Uses a capture TEST account for the tenant (our own
store, never printed). Nothing is submitted.

    .venv/bin/python scripts/e2e_skip_entry.py <job-url-of-a-tenant-with-a-capture-test-account> [--base URL]

Use a tenant whose School field is a searchable list and whose Education section is optional (Cisco).
"""
import argparse
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from capture import accounts  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("url")
ap.add_argument("--base", default="http://127.0.0.1:8000")
args = ap.parse_args()
url, base = args.url, args.base
tenant = urlparse(url).hostname.split(".")[0]
acct = accounts.get_account(tenant)
if not acct or not acct.get("password"):
    raise SystemExit(f"no capture test account stored for {tenant}")

MISSING, REAL = "Fictional Institute of Nonexistent Studies", "Stanford University"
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
    "education": [{"school": MISSING, "degree": "B.Tech", "field_of_study": "Computer Science", "gpa": "", "start_year": "2014", "end_year": "2018"},
                  {"school": REAL, "degree": "M.S.", "field_of_study": "Mathematics", "gpa": "", "start_year": "2018", "end_year": "2020"}],
    "skills": ["Python", "SQL"],
    "questions": {"work_authorized": True, "requires_sponsorship": False, "willing_to_relocate": False, "over_18": True},
})
with open(ROOT / "capture/assets/test_resume.pdf", "rb") as f:
    s.post(base + "/api/resume", files={"file": ("r.pdf", f, "application/pdf")}).raise_for_status()
j("POST", "/api/accounts", json={"company": url, "email": acct["email"], "password": acct["password"]})

app_id = j("POST", "/api/applications", json={"url": url})["id"]
seen, decided, t0 = set(), False, time.time()
school_q = None
while time.time() - t0 < 900:
    d = j("GET", f"/api/applications/{app_id}")
    st = d["status"]
    if st == "awaiting_answer" and d["question"] and d["question"]["id"] not in seen:
        q = d["question"]; seen.add(q["id"])
        if q["label"].lower().startswith("school") and school_q is None:
            school_q = q
            # an answer is refused when it is empty, and a non-skippable question refuses a skip
            bad = s.post(f"{base}/api/applications/{app_id}/questions/{q['id']}", json={"answer": "  "})
            check("an empty answer is refused", bad.status_code == 400, bad.json().get("detail", ""))
            j("POST", f"/api/applications/{app_id}/questions/{q['id']}", json={"skip": True})
        else:
            opts = [o for o in (q["options"] or []) if o and o.lower() != "select one"]
            j("POST", f"/api/applications/{app_id}/questions/{q['id']}", json={"answer": opts[0] if opts else "Test"})
    elif st == "awaiting_confirmation" and not decided:
        decided = True
        j("POST", f"/api/applications/{app_id}/decision", json={"decision": "discard"})
    elif st in ("submitted", "not_submitted", "failed", "cancelled"):
        break
    time.sleep(2)

final = j("GET", f"/api/applications/{app_id}")
events = [e["message"] for e in j("GET", f"/api/applications/{app_id}/events")]
text = " | ".join(events)

check("the missing school was asked about", school_q is not None,
      (school_q or {}).get("label", "never asked - the test account's saved draft for this job may already hold an education entry "
                                    "(Workday keeps drafts and the run never overwrites a filled field); delete it there and retry"))
if school_q:
    check("the question is marked skippable", school_q.get("skippable") is True)
    check("the 'No Items.' placeholder is not offered as a choice", not any("no items" in (o or "").lower() for o in (school_q["options"] or [])),
          str(school_q["options"]))
check("the run reports the skip", "Skipped: removed that Education entry" in text)
check("the entry that moved up got the SECOND school", f"-> '{REAL}'" in text, "school -> Stanford" if f"-> '{REAL}'" in text else "not found")
check("the skipped school's data was never entered into the form", f"-> '{MISSING}'" not in text)
bank = j("GET", "/api/answers")
check("the skip did not pollute the answer bank", not any("school" in b["question"].lower() for b in bank), str([b["question"] for b in bank]))
check("the run reaches Review and is discarded", final["status"] == "not_submitted", f"{final['status']} {(final['error'] or '')[:120]}")
print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)
