"""Walk Workday's multi-step apply wizard (My Information -> ... -> Review).

``resolve(field)`` supplies the value for a field (or None). The walker is mode-agnostic:
capture mode passes a resolver that also invents defaults for unknown required fields;
production passes one that pauses for the user instead.

SAFETY: this module never submits an application. The footer button is only ever clicked
when its text is "Next"/"Save and Continue"; on the Review step it stops.
"""
from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from playwright.async_api import Page

from .forms import FieldInfo, Log, _loc, fill_field, scan_fields

STEP_RE = re.compile(r"current step (\d+) of (\d+)\s*(.*)", re.I)
NEXT_BTN = "[data-automation-id='pageFooterNextButton']"
SAFE_NEXT = re.compile(r"^(next|save and continue|continue|save & continue)$", re.I)
Resolver = Callable[[FieldInfo], object]          # may be sync or async
Asker = Callable[[FieldInfo, object], Awaitable[object]]  # (field, value_that_failed) -> new value
# An Asker returns this after it changed the page's structure (it removed an entry): the fields scanned so
# far are stale, and later entries have moved up, so the sweep ends and the caller scans again.
RESCAN = object()
Sink = Callable[[str, str], Awaitable[object]]


@dataclass
class StepRecord:
    number: int
    total: int
    name: str
    fields: list[dict] = field(default_factory=list)
    attempts: int = 0
    outcome: str = "pending"      # advanced | review_reached | stuck | blocked
    errors: list[str] = field(default_factory=list)
    unresolved_required: list[str] = field(default_factory=list)
    sections: dict = field(default_factory=dict)   # repeatable sections opened via 'Add' (work experience, education, ...)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "step"


async def current_step(page: Page) -> tuple[int, int, str] | None:
    loc = page.locator("[data-automation-id='progressBarActiveStep']").first
    try:
        text = " ".join((await loc.inner_text(timeout=2500)).split())
    except Exception:
        return None
    m = STEP_RE.search(text)
    return (int(m.group(1)), int(m.group(2)), m.group(3).strip()) if m else None


async def footer_label(page: Page) -> str:
    try:
        return " ".join((await page.locator(NEXT_BTN).first.inner_text(timeout=2500)).split())
    except Exception:
        return ""


async def _maybe_await(x):
    return await x if inspect.isawaitable(x) else x


async def still_visible(page: Page, f: FieldInfo) -> bool:
    """Is this field still on the page? The list of fields is scanned once per sweep, but answering one
    field can hide or remove another (ticking "I currently work here" hides "To"): such a field must
    be neither filled nor asked about."""
    try:
        loc = _loc(page, f)
        return await loc.count() > 0 and await loc.is_visible()
    except Exception:
        return False


async def fill_visible_fields(page: Page, resolve: Resolver, log: Log, rec: StepRecord,
                              only_invalid: bool = False, ask: Asker | None = None,
                              skip: set | None = None) -> int:
    """Fill every field on the page. ``ask`` (production) is called for a REQUIRED field we
    have no value for, or could not set, so the user can answer and the run continues.

    ``skip`` collects (fid, occ) of fields we already asked about or failed on; passing the same
    set to repeated passes means the user is never asked the same question twice in one sweep.
    Returns how many fields were worked on (0 = nothing left to do)."""
    skip = skip if skip is not None else set()
    fields = await scan_fields(page)
    known = {(d["fid"], d["occ"]) for d in rec.fields}
    for f in fields:  # keep every field ever seen on the step, incl. follow-up questions revealed later
        if (f.fid, f.occ) not in known and not only_invalid:
            rec.fields.append(f.as_dict())
    rec.unresolved_required = []
    worked = 0
    for f in fields:
        key = (f.fid, f.occ)
        if only_invalid and not f.invalid:
            continue
        if f.widget == "unknown":
            continue
        if key in skip:  # asked or failed earlier in this sweep: not again, but still unresolved if empty
            if f.required and not f.has_value:
                rec.unresolved_required.append(f.key)
            continue
        if f.has_value and not only_invalid:
            continue  # already has a value (Workday keeps drafts); don't clobber
        if worked and not await still_visible(page, f):
            continue  # an earlier answer in this sweep hid it
        value = await _maybe_await(resolve(f))
        if value is None or value == "":
            if f.required and ask:
                skip.add(key)
                value = await ask(f, None)
                if value is RESCAN:
                    skip.clear()  # field positions changed: what was asked/failed before no longer lines up
                    return worked + 1
            if value is None or value == "":
                if f.required:
                    rec.unresolved_required.append(f.key)
                continue
        ok = await fill_field(page, f, value, log)
        if not ok and f.required and ask:
            skip.add(key)
            value = await ask(f, value)  # value was unusable (e.g. not among the options)
            if value is RESCAN:
                skip.clear()
                return worked + 1
            ok = bool(value) and await fill_field(page, f, value, log)
        if not ok:
            skip.add(key)
        worked += 1
        log(f"    {'✓' if ok else '✗'} {f.key} [{f.widget}{'*' if f.required else ''}] "
            f"-> {value if not isinstance(value, list) else value[0]!r}")
        if not ok and f.required:
            rec.unresolved_required.append(f.key)
        if ok and f.widget == "checkbox" and value:
            return worked  # a tick can show or hide other fields: scan again before going on
    if rec.fields:  # refresh options discovered while filling
        by_key = {(f.fid, f.occ): f for f in fields}
        for d in rec.fields:
            src = by_key.get((d["fid"], d["occ"]))
            if src and src.options:
                d["options"] = src.options
    return worked


async def run_wizard(page: Page, resolve: Resolver, sink: Sink, log: Log = print,
                     max_steps: int = 10, prep_step: Callable[[Page, StepRecord, Sink], Awaitable[None]] | None = None,
                     ask: Asker | None = None, on_step: Callable[[StepRecord], Awaitable[None]] | None = None,
                     stop_at_review: bool = True) -> list[StepRecord]:
    records: list[StepRecord] = []
    for _ in range(max_steps):
        st = await current_step(page)
        if st is None:
            log("  ! could not read the progress bar; stopping")
            break
        num, total, name = st
        rec = StepRecord(num, total, name)
        records.append(rec)
        tag = f"1{num}_{slug(name)}"
        log(f"== step {num}/{total}: {name}")
        if on_step:
            await on_step(rec)
        if not (re.search(r"review", name, re.I) or num == total):
            try:  # the progress bar renders before the form body does
                await page.wait_for_selector("[data-automation-id^='formField-']", state="visible", timeout=25000)
            except Exception:
                log("  ! no form fields rendered within 25s")
        await page.wait_for_timeout(1200)
        await sink(f"{tag}_empty", f"step {num}/{total} {name} (as first shown)")

        if re.search(r"review", name, re.I) or num == total:
            rec.outcome = "review_reached"
            log("  reached Review - stopping before Submit")
            break

        if prep_step:
            await prep_step(page, rec, sink)
        skip: set = set()

        async def settle(max_passes: int = 10) -> None:
            """Answers can reveal follow-up questions (sometimes a whole chain of them, one per answer)
            or re-render earlier ones: keep filling until a pass finds nothing left to do."""
            for _ in range(max_passes):
                await page.wait_for_timeout(600)
                if not await fill_visible_fields(page, resolve, log, rec, ask=ask, skip=skip):
                    break

        await fill_visible_fields(page, resolve, log, rec, ask=ask, skip=skip)
        await settle()
        await sink(f"{tag}_filled", f"after filling; unresolved_required={rec.unresolved_required}")

        for attempt in range(1, 5):
            rec.attempts = attempt
            label = await footer_label(page)
            if not SAFE_NEXT.match(label):
                rec.outcome = "blocked"
                rec.errors.append(f"refusing to click footer button labelled {label!r}")
                log(f"  ! {rec.errors[-1]}")
                return records
            await page.locator(NEXT_BTN).first.click()
            advanced = False
            for _ in range(24):  # up to ~12s for the next step (or errors) to render
                await page.wait_for_timeout(500)
                now = await current_step(page)
                if now and now[0] != num:
                    advanced = True
                    break
                if await page.locator("[aria-invalid='true'], [data-automation-id='errorHeading']").count():
                    break
            if advanced:
                rec.outcome = "advanced"
                break
            errs = [f"{f.key}: {f.error or 'invalid'}" for f in await scan_fields(page) if f.invalid]
            banner = [" ".join(t.split()) for t in await page.locator("[data-automation-id='errorHeading']").all_inner_texts()]
            rec.errors = errs or banner or ["no step change and no error shown"]
            log(f"  validation errors (attempt {attempt}): {rec.errors}")
            await sink(f"{tag}_errors_try{attempt}", "; ".join(rec.errors)[:300])
            await fill_visible_fields(page, resolve, log, rec, only_invalid=True, ask=ask)
            await settle()
        else:
            rec.outcome = "stuck"
            log(f"  ! stuck on step {num} {name}")
            return records
    return records
