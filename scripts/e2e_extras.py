"""Second end-to-end check: duplicate protection, live-view input, cancel, and answer-bank reuse.
Uses the fake 'Test Candidate' persona on a guest tenant; nothing is ever submitted.

    .venv/bin/python scripts/e2e_extras.py <guest-job-url> [--base http://127.0.0.1:8000]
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
args = ap.parse_args()

s = requests.Session()
checks: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    checks.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{(' - ' + detail) if detail else ''}")


def call(method, path, expect=(200,), **kw):
    r = s.request(method, args.base + path, **kw)
    if r.status_code not in expect:
        raise SystemExit(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
    return r


def j(method, path, expect=(200,), **kw):
    return call(method, path, expect, **kw).json()


call("POST", "/api/auth/register", json={"email": f"e2e-{uuid.uuid4().hex[:8]}@local.test", "password": uuid.uuid4().hex + "Aa1!"})
j("PUT", "/api/profile", json={
    "personal": {"first_name": "Test", "last_name": "Candidate"},
    "contact": {"email": os.environ["TESTING_EMAIL_ADDRESS"], "phone_number": "9000000001", "phone_type": "Mobile",
                "phone_country_code": "India (+91)"},
    "address": {"country": "India", "line1": "221B Test Street", "city": "Bengaluru", "state": "Karnataka", "postal_code": "560001"},
    "work_experience": [{"title": "Software Engineer", "company": "Test Company", "location": "Bengaluru", "start": "2022-01",
                         "end": "2024-06", "current": False, "description": "Built backend services (test data)."}],
    "education": [{"school": "Test Institute of Technology", "degree": "B.Tech", "field_of_study": "Computer Science",
                   "gpa": "", "start_year": "2014", "end_year": "2018"}],
    "skills": ["Python", "SQL"],
    "questions": {"work_authorized": True, "requires_sponsorship": False, "willing_to_relocate": False, "over_18": True},
})
with open(ROOT / "capture/assets/test_resume.pdf", "rb") as f:
    call("POST", "/api/resume", files={"file": ("test_resume.pdf", f, "application/pdf")})
print("setup done")


def detail(app_id):
    return j("GET", f"/api/applications/{app_id}")


def wait_for(app_id, pred, timeout=240):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = detail(app_id)
        if pred(d):
            return d
        time.sleep(1.5)
    raise SystemExit(f"timeout waiting on application {app_id}: {detail(app_id)['status']}")


def drive_to_end(app_id, label):
    """Answer questions with the first real option, discard at Review. Returns #questions asked."""
    asked, seen, decided = 0, set(), False
    t0 = time.time()
    while time.time() - t0 < 900:
        d = detail(app_id)
        st = d["status"]
        if st == "awaiting_answer" and d["question"] and d["question"]["id"] not in seen:
            q = d["question"]; seen.add(q["id"]); asked += 1
            opts = [o for o in (q["options"] or []) if o and o.lower() != "select one"]
            j("POST", f"/api/applications/{app_id}/questions/{q['id']}", json={"answer": opts[0] if opts else "Test"})
        elif st == "awaiting_confirmation" and not decided:
            decided = True
            j("POST", f"/api/applications/{app_id}/decision", json={"decision": "discard"})
        elif st in ("submitted", "not_submitted", "failed", "cancelled"):
            print(f"  [{label}] ended {st}; questions asked: {asked}")
            return st, asked
        time.sleep(2)
    raise SystemExit(f"{label}: did not finish")


async def ws_poke(app_id):
    """Send live-view input (a click on an empty corner, a scroll); the run must survive it."""
    cookie = "; ".join(f"{k}={v}" for k, v in s.cookies.items())
    host = args.base.split("//")[1]
    got_bytes = 0
    async with websockets.connect(f"ws://{host}/ws/applications/{app_id}",
                                  additional_headers={"Cookie": cookie, "Origin": args.base}) as ws:
        await ws.send(json.dumps({"type": "scroll", "dy": 40}))
        await ws.send(json.dumps({"type": "click", "x": 2, "y": 2}))
        await ws.send("not json at all")           # malformed input must not take the server down
        try:
            for _ in range(20):
                m = await asyncio.wait_for(ws.recv(), 3)
                got_bytes += len(m) if isinstance(m, bytes) else 0
        except Exception:
            pass
    return got_bytes


# ---- run 1: duplicate protection, live-view input, cancel -----------------------------------------------------------
print("run 1: duplicate / live input / cancel")
a1 = j("POST", "/api/applications", json={"url": args.url})["id"]
wait_for(a1, lambda d: d["status"] == "running" and d["current_step"] is not None or d["status"] in ("failed", "awaiting_answer"))
dup = call("POST", "/api/applications", (409,), json={"url": args.url})
check("second start of the same job is refused while one is in progress", dup.status_code == 409, dup.json().get("detail", "")[:80])
got = asyncio.run(ws_poke(a1))
check("live view streams frames and survives click/scroll/garbage input", got > 0 and detail(a1)["status"] not in ("failed",), f"{got} bytes")
j("POST", f"/api/applications/{a1}/cancel")
d1 = wait_for(a1, lambda d: d["status"] in ("cancelled", "failed", "not_submitted", "submitted"), 60)
check("cancel ends the run", d1["status"] == "cancelled", d1["status"])
time.sleep(3)

# ---- run 2 and 3: the answer bank --------------------------------------------------------------------------------------
print("run 2: full run, answering what it asks")
a2 = j("POST", "/api/applications", json={"url": args.url})["id"]
st2, q2 = drive_to_end(a2, "run 2")
check("run 2 reaches Review and is discarded", st2 == "not_submitted", st2)
bank = j("GET", "/api/answers")
check("answers given during run 2 were saved to the answer bank", len(bank) >= q2 and q2 > 0, f"{len(bank)} saved for {q2} questions")
time.sleep(3)

print("run 3: same job again, should reuse the bank")
a3 = j("POST", "/api/applications", json={"url": args.url})["id"]
st3, q3 = drive_to_end(a3, "run 3")
check("run 3 reaches Review", st3 == "not_submitted", st3)
check("run 3 asks far fewer questions than run 2 (bank reuse)", q3 < q2 and q3 <= max(1, q2 // 4), f"{q3} vs {q2}")

apps = j("GET", "/api/applications")
check("applications list shows all three runs", len(apps) == 3 and {a["status"] for a in apps} == {"cancelled", "not_submitted"},
      str(sorted(a["status"] for a in apps)))

failed = [c for c in checks if not c[1]]
print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
sys.exit(1 if failed else 0)
