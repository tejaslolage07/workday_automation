# Workday Auto-Apply

Paste a Workday job link, and a headless browser fills the application from your stored profile.
You watch it live on the dashboard, answer anything it can't know, and decide whether to submit.

## Run it (local)

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
# open http://127.0.0.1:8000, create an account, fill the Profile tabs, upload a resume
```

The dashboard is a violet, sidebar-style UI (dark by default; the sun/moon button in the header switches to
light and the choice is remembered per browser). Its look follows the `job_search_agent` project.

Only `127.0.0.1` is served. If you put it on a network, put TLS in front and set
`APP_ENCRYPTION_KEY` (see Secrets).

## How a run works

1. **Home → paste a job URL → Start.** Accepts `https://<tenant>.wd<N>.myworkdayjobs.com/<site>/job/...`.
2. The job page is opened in headless Chromium and streamed to the dashboard (frames over a WebSocket).
   "Take control" forwards your clicks/keys to that browser if you need to step in.
3. **Account.** Tenants that need one get an account created with your profile email and a generated
   password, stored encrypted per company (Profile → Workday accounts; revealing one needs your
   dashboard password). Tenants that allow guest applying skip this.
4. **Email verification.** Default: the run pauses, you click the link in your inbox, then press
   *I've verified*. Opt-in (Profile → Settings): the app reads **only** Workday verification mail
   over IMAP with an app password.
5. **The wizard.** Each step's fields are filled from your profile (work experience, education, skills,
   resume, application questions, voluntary disclosures). A question it can't map **pauses the run and
   asks you**; your answer is saved to the Answer bank and reused next time.
6. **Review.** By default it stops here with a screenshot and waits: *Submit* or *Don't submit*.
   Turn on *auto-submit* in Settings (or per run) to skip the wait.

Statuses: `queued → running → awaiting_verification / awaiting_answer / awaiting_confirmation →
submitted | not_submitted | failed | cancelled`. At most two runs execute at once; the rest queue.

## Layout

| Path | What |
| --- | --- |
| `app/` | FastAPI app, SQLite schema, auth/session/crypto, REST + WebSocket API, vanilla-JS dashboard (`app/static`) |
| `automation/` | `ApplyRun` (the run state machine), `RunManager`, field `ProfileResolver`, CDP screencast, pub/sub hub |
| `workday/` | Reusable Workday engine: URL parsing, auth, widgets (`forms.py`), wizard walker, repeatable sections, IMAP mail check |
| `capture/` | One-off tooling that inspected the 30 listings in `testing_job_urls.csv` into `artifacts/` |
| `scripts/e2e_dry_run.py` | End-to-end check through the real API with a **fake persona** |

## Secrets and data

* `data/app.db` — users (argon2 hashes), profiles, resumes, answer bank, per-company Workday
  passwords (Fernet-encrypted), run history.
* `.secrets/app.key` — encryption key (mode 600), generated on first start; or set `APP_ENCRYPTION_KEY`.
  **Lose it and stored Workday/IMAP passwords can't be recovered.**
* `.env` — optional; copy `.env.example` to `.env`. The app reads `APP_ENCRYPTION_KEY` / `APP_DB_PATH` from it,
  and the capture/test tooling reads `TESTING_EMAIL_ADDRESS`, `TESTING_EMAIL_IMAP_PASSWORD` (and `TESTING_EMAIL_IMAP_HOST`).
  Nothing writes it. All of these paths are in `.gitignore`.

## Testing without touching real data

Never test with your own identity. The end-to-end scripts register a throwaway dashboard user, fill a fake
"Test Candidate" profile (contact email = the test inbox from `.env`, or a `+tag` variant of it), upload a
generated resume, and stop at Review. Nothing in any of them ever submits.

| Script (server must be running) | Covers |
| --- | --- |
| `scripts/e2e_dry_run.py <url> [--plus TAG] [--verify imap\|manual]` | one full run, incl. account creation and either verification path |
| `scripts/e2e_extras.py <guest-url>` | duplicate-start refusal, cancel, live-view input, answer-bank reuse |
| `scripts/e2e_resume_verify.py <url> --plus TAG` | a run stopped before verification, then resumed by the next run |
| `scripts/e2e_existing_account.py <url>` | signing in with a login the user saved themselves |
| `scripts/check_school_search.py` | the searchable-list picker on Cisco's real School list: absent names refused, present names found |
| `scripts/e2e_skip_entry.py <url>` | a school missing from the company's list: ask, skip the entry, next entry still correct |

Run the scripts and browser tests against a throwaway server, not your real one, once the app holds real data:
`APP_DATA_DIR=/tmp/wd-test .venv/bin/uvicorn app.main:app --port 8001`, then `--base http://127.0.0.1:8001`
(`APP_BASE=http://127.0.0.1:8001/` for the `tests/test_ui_*.py` checks).

Offline checks, no network needed: `tests/test_option_matching.py`, `tests/test_resolver.py`,
`tests/test_auth_helpers.py`, `tests/test_wizard_stale_field.py`. Browser checks (server running): `tests/test_ui_questions.py`, `tests/test_ui_accounts.py`.

`capture/` ran the whole `testing_job_urls.csv` the same way; `python -m capture.consolidate` merges what it saw
into `artifacts/fields_index.json`. Of the 30 listings, 28 were walked to the Review page (see Known limits for the other two).

## How answers are decided

Standard fields (name, address, phone, education, skills...) come straight from the profile. For tenant-specific
questions, wording rules answer only plain, unambiguous ones (sponsorship, work authorisation, age, notice
period, salary, relocation, "have you worked here"). **Anything long, compound, or about relatives, officials,
agreements, terminations or a follow-up ("if yes, explain") is asked, never guessed**, and your answer is
remembered. The four legal yes/no questions in your profile start as "Ask me when it comes up"; nothing
is answered on your behalf until you choose.

Searchable lists (School, Skills, ...) are matched by whole words: an entry is picked only if it names every word you
gave (so "Mount Carmel University" can never become "Arkansas State University, Mountain Home"). If nothing in the
company's list qualifies you are asked, and a pick that doesn't qualify is undone.

## Known limits

* Workday tenants differ; an unrecognised required widget pauses the run for you rather than guessing.
* Company lists (School, Degree, ...) can lack your entry: Cisco's School list has no IIT Goa and no Mount Carmel, and
  no "Other". The run asks you; for a block like Education or Work Experience you can **Skip this entry**, which removes
  it from the form (Cisco, for one, accepts Education left empty, and your résumé still carries it). Nothing is entered in
  its place, and a skip is never saved to the answer bank. Whether a section may be left empty is the company's rule: if
  Workday insists, the run stops and tells you.
* Submitting is implemented but has only been exercised up to the Review page (no real applications were sent while building this).
* If Workday throttles ("currently unavailable" / HTTP 429) the run backs off and retries; it does not try to evade limits.
* Some tenants put bot protection on the emailed verification link (Motorola Solutions in the test set). Automatic
  (IMAP) verification is written to detect a block page (HTTP 403/429 or "Security Check" text) and ask you to click the
  link yourself; that branch is covered by reading the code only, since I stopped probing Motorola's link on purpose.
  Manual verification (you click the link) is tested end to end. Those tenants can't be captured unattended.
* Some tenants force a password reset on new accounts (Thomson Reuters in the test set). The run stops with
  Workday's own message; reset the password on their site, save it under Profile > Workday accounts, and apply again.
* If you already have a login at a company, save it under Profile > Workday accounts first, or Workday refuses the
  duplicate registration.
* CAPTCHAs and SSO-only tenants are not handled (none seen in the 30 test listings).
