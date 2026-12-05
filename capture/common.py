"""Shared helpers for the one-time Workday page-capture activity.

Everything here is test tooling: it reads testing_job_urls.csv, drives Playwright,
and writes HTML/screenshots to ``artifacts/<NN_company>/``.
"""
from __future__ import annotations

import csv
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

from playwright.async_api import Page

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts"
CSV_PATH = ROOT / "testing_job_urls.csv"

def user_agent(browser_version: str) -> str:
    """Playwright's headless UA says 'HeadlessChrome'; present the same Chromium build
    as an ordinary Chrome so the page renders its normal desktop flow."""
    major = browser_version.split(".")[0]
    return (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )
_LOCALE_RE = re.compile(r"^[a-z]{2}-[A-Z]{2}$")


@dataclass(frozen=True)
class Listing:
    idx: int
    company: str
    role: str
    location: str
    url: str
    host: str      # jll.wd1.myworkdayjobs.com
    tenant: str    # jll
    site: str      # jllcareers  (the "career site" name inside the tenant)
    locale: str | None
    job_path: str  # everything after /job/, e.g. Bengaluru-KA/Senior-Software-Engineer_REQ535153

    @property
    def slug(self) -> str:
        company = re.sub(r"[^a-z0-9]+", "-", self.company.lower()).strip("-")
        return f"{self.idx:02d}_{company}"

    @property
    def dir(self) -> Path:
        return ARTIFACTS / self.slug

    @property
    def cxs_url(self) -> str:
        """Workday's public JSON endpoint for a posting (no login needed)."""
        return f"https://{self.host}/wday/cxs/{self.tenant}/{self.site}/job/{self.job_path}"


def parse_url(url: str) -> tuple[str, str, str, str | None, str]:
    p = urlparse(url.strip())
    parts = [x for x in p.path.split("/") if x]
    locale = parts[0] if parts and _LOCALE_RE.match(parts[0]) else None
    rest = parts[1:] if locale else parts
    site = rest[0]
    if "job" not in rest:
        raise ValueError(f"not a job-posting URL: {url}")
    job_i = rest.index("job")
    job_parts = rest[job_i + 1 :]
    if job_parts and job_parts[-1] == "apply":  # tolerate links that already point at /apply
        job_parts = job_parts[:-1]
    return p.netloc, p.netloc.split(".")[0], site, locale, "/".join(job_parts)


def load_listings(only: Iterable[int] | None = None) -> list[Listing]:
    wanted = set(only) if only else None
    out: list[Listing] = []
    with open(CSV_PATH, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            idx = int(row["#"])
            if wanted and idx not in wanted:
                continue
            host, tenant, site, locale, job_path = parse_url(row["Job URL"])
            out.append(
                Listing(
                    idx=idx,
                    company=row["Company"].strip(),
                    role=row["Role"].strip(),
                    location=row["Location"].strip(),
                    url=row["Job URL"].strip(),
                    host=host,
                    tenant=tenant,
                    site=site,
                    locale=locale,
                    job_path=job_path,
                )
            )
    return out


# --- saving -----------------------------------------------------------------

def _manifest_path(listing: Listing) -> Path:
    return listing.dir / "manifest.json"


def read_manifest(listing: Listing) -> list[dict]:
    p = _manifest_path(listing)
    return json.loads(p.read_text()) if p.exists() else []


async def save_page(page: Page, listing: Listing, name: str, note: str = "") -> dict:
    """Persist the *rendered* DOM (Workday is a React SPA, so the raw response is an
    empty shell) plus a screenshot, and record both in the listing's manifest."""
    listing.dir.mkdir(parents=True, exist_ok=True)
    html = await page.content()
    (listing.dir / f"{name}.html").write_text(html, encoding="utf-8")
    try:
        await page.screenshot(path=str(listing.dir / f"{name}.png"), timeout=15000)
    except Exception:  # screenshots are a convenience, never fail the capture on them
        pass
    entry = {
        "name": name,
        "url": page.url,
        "title": await page.title(),
        "bytes": len(html.encode("utf-8")),
        "note": note,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    manifest = [e for e in read_manifest(listing) if e["name"] != name] + [entry]
    _manifest_path(listing).write_text(json.dumps(manifest, indent=2))
    return entry


# --- page-state detection -----------------------------------------------------

# data-automation-ids that identify what Workday is currently showing.
KNOWN_MARKERS = [
    "jobPostingHeader", "adventureButton", "errorMessage",
    "applyManually", "autofillWithResume", "useMyLastApplication",
    "signInContent", "createAccountLink", "signInLink", "createAccountSubmitButton",
    "signInSubmitButton", "email", "password", "verifyPassword", "createAccountCheckbox",
    "legalNoticeAcceptButton", "cookieBanner", "progressBar", "progressBarActiveStep",
    "pageFooterNextButton", "applyFlowPage", "applyFlowMyInfoPage", "noCaptchaWrapper",
    "SignInWithEmailButton",
]
AUTH_MARKERS = ("signInContent", "createAccountSubmitButton", "signInSubmitButton", "SignInWithEmailButton")


async def visible_markers(page: Page) -> list[str]:
    return await page.evaluate(
        """(ids) => ids.filter(id => {
            const el = document.querySelector(`[data-automation-id="${id}"]`);
            return !!el && (el.offsetParent !== null || getComputedStyle(el).position === 'fixed');
        })""",
        KNOWN_MARKERS,
    )


def log(listing: Listing, msg: str) -> None:
    print(f"[{listing.slug:<24}] {msg}", flush=True)


async def active_step(page: Page) -> str | None:
    """Text of Workday's progress bar, e.g. 'current step 1 of 5 My Information'."""
    loc = page.locator("[data-automation-id='progressBarActiveStep']").first
    try:
        return " ".join((await loc.inner_text(timeout=1500)).split())
    except Exception:
        return None


UNAVAILABLE_TITLES = ("currently unavailable", "service unavailable", "too many requests", "access denied")


async def open_listing(page: Page, listing: Listing, ready_selector: str, attempts: int = 3,
                       say=print) -> None:
    """goto the job page and wait for it to render. On a slow load or Workday's 'currently
    unavailable' / throttling page, back off and retry instead of hammering it."""
    import asyncio
    for i in range(attempts):
        try:
            await page.goto(listing.url, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_selector(ready_selector, state="attached", timeout=60000)
            return
        except Exception as e:
            if i == attempts - 1:
                raise
            title = ""
            try:
                title = (await page.title()).lower()
            except Exception:
                pass
            wait = 60 * 2 ** i if any(t in title for t in UNAVAILABLE_TITLES) else 15
            say(f"page did not render ({type(e).__name__}, title={title!r}); retrying in {wait}s ({i + 1}/{attempts})")
            await asyncio.sleep(wait)
