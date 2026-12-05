"""Workday form-field engine: scan what is on the page, then fill each field by widget type.

Design notes (learned from the captured artifacts):
  * ``data-automation-id="formField-<key>"`` keys are stable across tenants, but labels,
    required flags, presence and even widget type vary per tenant. So we always scan the
    live DOM and decide per field; we never replay a fixed script.
  * Workday draws an invisible ``click_filter`` overlay and a ``beecatcher`` honeypot input
    on auth forms. We only use real pointer clicks and never touch honeypot fields.
"""
from __future__ import annotations

import re
from collections import Counter
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Callable

from playwright.async_api import Locator, Page

from . import pw

Log = Callable[[str], None]

SCAN_JS = r"""
() => {
  const vis = el => !!el && (el.offsetParent !== null || getComputedStyle(el).position === 'fixed');
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const all = [...document.querySelectorAll('[data-automation-id^="formField-"]')];
  const seen = {};
  const out = [];
  for (const ff of all) {
    const fid = ff.getAttribute('data-automation-id');
    const occ = (seen[fid] = (seen[fid] ?? -1) + 1);
    if (!vis(ff)) continue;
    // a formField nested inside another formField is just a sub-part of it
    if (ff.parentElement && ff.parentElement.closest('[data-automation-id^="formField-"]')) continue;
    const lab = ff.querySelector('legend, label');
    const labelText = clean(lab ? lab.innerText : '');
    let widget = 'unknown';
    if (ff.querySelector('input[type=radio]')) widget = 'radio';
    else if (ff.querySelector('input[type=checkbox]')) widget = 'checkbox';
    else if (ff.querySelector('[data-automation-id="multiSelectContainer"],[data-automation-id="multiselectInputContainer"]')) widget = 'multiselect';
    else if (ff.querySelector('button[aria-haspopup="listbox"]')) widget = 'dropdown';
    else if (ff.querySelector('textarea')) widget = 'textarea';
    else if (ff.querySelector('input[type=file]')) widget = 'file';
    else if (ff.querySelector('[data-automation-id^="dateSection"],[data-automation-id^="dateInput"]')) widget = 'date';
    else if (ff.querySelector('input')) widget = 'text';
    const required = /\*\s*$/.test(labelText) || !!ff.querySelector('[aria-required="true"],[required]');
    let value = '';
    if (widget === 'text' || widget === 'textarea') value = (ff.querySelector('input,textarea') || {}).value || '';
    else if (widget === 'dropdown') value = clean((ff.querySelector('button[aria-haspopup="listbox"]') || {}).innerText);
    else if (widget === 'multiselect') value = [...ff.querySelectorAll('[data-automation-id="selectedItem"]')].map(e => clean(e.innerText)).join(' | ');
    else if (widget === 'radio') { const c = ff.querySelector('input[type=radio]:checked'); value = c ? (c.value || 'checked') : ''; }
    else if (widget === 'checkbox') value = ff.querySelector('input[type=checkbox]').checked ? 'true' : 'false';
    else if (widget === 'date') { const v = [...ff.querySelectorAll('input')].map(i => i.value).join('/'); value = /\d/.test(v) ? v : ''; }
    else if (widget === 'file') value = ff.querySelector('[data-automation-id^="file-upload-item"],[data-automation-id="file-upload-successful"]') ? 'uploaded' : '';
    const radios = widget === 'radio'
      ? [...ff.querySelectorAll('input[type=radio]')].map(r => clean((r.closest('div')?.parentElement || r.parentElement).innerText)) : null;
    out.push({
      fid, key: fid.replace('formField-', ''), occ, label: labelText.replace(/\s*\*$/, ''),
      widget, required, value, radios,
      invalid: !!ff.querySelector('[aria-invalid="true"]'),
      error: clean((ff.querySelector('[data-automation-id="errorMessage"],[role="alert"]') || {}).innerText),
    });
  }
  return out;
}
"""


@dataclass
class FieldInfo:
    fid: str
    key: str
    occ: int
    label: str
    widget: str
    required: bool
    value: str
    radios: list[str] | None = None
    invalid: bool = False
    error: str = ""
    options: list[str] | None = None  # filled in when we open a dropdown/multiselect

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def has_value(self) -> bool:
        v = (self.value or "").strip()
        if self.widget == "checkbox":
            return v == "true"
        return bool(v) and not _PLACEHOLDER_RE.match(v)

    @property
    def is_custom_question(self) -> bool:
        """Tenant-specific Application Questions use opaque ids (long hex / uuid-like)."""
        return bool(re.fullmatch(r"[0-9a-fA-F-]{20,}", self.key))


@dataclass
class Multi:
    """Several values for one multiselect (e.g. the Skills field takes many)."""
    values: list[str]


ANY = "__any__"  # sentinel: "pick the first real option" (capture mode only)
_PLACEHOLDER_RE = re.compile(r"^(select one|select|--.*|choose.*|none selected)$", re.I)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


_STOP_WORDS = {"of", "the", "and", "at", "in", "for", "de", "la"}


def tokens(s: str) -> set[str]:
    """The distinguishing words of a name: lower-case, no accents/punctuation, parentheticals and filler dropped."""
    return {t for t in re.findall(r"[a-z0-9]+", norm(re.sub(r"\(.*?\)", " ", s or ""))) if t not in _STOP_WORDS}


def covers(label: str, wanted: str) -> bool:
    """True if ``label`` names everything ``wanted`` does (it may add words: 'Python' -> 'Python (Programming
    Language)'). Whole words, never substrings: 'SQL' is not 'MySQL' and 'Indian Institute of Technology Goa' is
    not 'Indian Institute of Information Technology'. A wrong pick on a real application is worse than asking."""
    w = tokens(wanted)
    return bool(w) and w <= tokens(label)


async def scan_fields(page: Page) -> list[FieldInfo]:
    raw = await pw.evaluate(page, SCAN_JS)
    return [FieldInfo(**{k: v for k, v in d.items() if k in FieldInfo.__dataclass_fields__}) for d in raw]


def _loc(page: Page, f: FieldInfo) -> Locator:
    return page.locator(f"[data-automation-id='{f.fid}']").nth(f.occ)


# ---- option helpers -----------------------------------------------------------

OPTION_SEL = (
    "[role='listbox'] [role='option'], li[role='option'], "
    "[data-automation-id='activeListContainer'] [data-automation-id='menuItem'], "
    "[data-automation-id='promptOption']"
)


async def _opt_loc(page: Page, scope: str | None) -> Locator:
    """Options of the dropdown that is open. A list left rendered by an earlier field (School,
    Field of Study...) still matches OPTION_SEL, so prefer the list the button points at."""
    if scope:
        scoped = page.locator(f"[id='{scope}'] [role='option'], [id='{scope}'][role='option']")
        if await scoped.count():
            return scoped
    return page.locator(OPTION_SEL)


def ck(s: str) -> str:
    """Punctuation-blind key: 'B.S.' == 'BS', "Bachelor's" == 'Bachelors'."""
    return re.sub(r"[^a-z0-9]", "", norm(s))


async def _visible_options(page: Page, scope: str | None = None) -> list[str]:
    loc = await _opt_loc(page, scope)
    texts = []
    for i in range(await loc.count()):
        el = loc.nth(i)
        if await el.is_visible():
            t = " ".join((await el.inner_text()).split())
            if t:
                texts.append(t)
    return list(dict.fromkeys(texts))


async def _click_option(page: Page, wanted: list[str], scope: str | None = None) -> str | None:
    """Click the first visible option matching any of ``wanted`` (exact, then substring)."""
    loc = await _opt_loc(page, scope)
    n = await loc.count()
    items = []
    for i in range(n):
        el = loc.nth(i)
        if await el.is_visible():
            items.append((norm(await el.inner_text()), el))
    for w in wanted:  # exact match first
        for t, el in items:
            if t == norm(w):
                await el.click()
                return t
    for w in wanted:  # same text ignoring punctuation/case: 'B.S.' for 'BS'
        if w == ANY or not ck(w):
            continue
        for t, el in items:
            if ck(t) == ck(w):
                await el.click()
                return t
    for w in wanted:  # whole-word match, so 'No' never matches 'Not declared'
        pat = re.compile(rf"(?<!\w){re.escape(norm(w))}(?!\w)")
        for t, el in items:
            if w != ANY and pat.search(t):
                await el.click()
                return t
    if ANY in wanted:
        for t, el in items:
            if t and not _PLACEHOLDER_RE.match(t):
                await el.click()
                return t
    return None


# ---- fillers ---------------------------------------------------------------------

async def fill_text(page: Page, f: FieldInfo, value: str) -> None:
    box = _loc(page, f).locator("input:not([type=hidden]), textarea").first
    await box.fill(value)
    await box.blur()


async def fill_dropdown(page: Page, f: FieldInfo, wanted: list[str], collect: bool = True) -> str | None:
    btn = _loc(page, f).locator("button[aria-haspopup='listbox']").first
    await btn.click()
    await page.wait_for_timeout(500)
    scope = await btn.get_attribute("aria-controls")
    if collect:
        f.options = await _visible_options(page, scope)
    chosen = await _click_option(page, wanted, scope) if wanted else None
    if chosen is None:
        await page.keyboard.press("Escape")
    await page.wait_for_timeout(250)
    return chosen


_ITEM_SEL = "[data-automation-id='activeListContainer'] [data-automation-id='menuItem']"
# the newest *visible* list container only: an earlier field's list can stay in the DOM
_STATE_SUFFIX = re.compile(r"\s+(not checked|checked|selected|not selected)$", re.I)
_LIST_ITEMS_JS = """() => {
   const boxes = [...document.querySelectorAll('[data-automation-id="activeListContainer"]')]
       .filter(b => b.getClientRects().length > 0);
   const box = boxes[boxes.length - 1];
   if (!box) return [];
   return [...box.querySelectorAll('[data-automation-id="menuItem"]')]
     .map(e => ({label: (e.getAttribute('aria-label') || e.innerText || '').trim(),
                 chevron: !!e.querySelector('.wd-icon-chevron-right-small')}));
}"""


async def _list_items(page: Page) -> list[tuple[str, bool]]:
    """(label, is_category) for each rendered item of the open prompt list. Categories have
    a chevron; clicking one descends. Only a leaf click selects."""
    return [(_STATE_SUFFIX.sub("", d["label"]), d["chevron"]) for d in await pw.evaluate(page, _LIST_ITEMS_JS)]


async def fill_multiselect(page: Page, f: FieldInfo, wanted: list[str], collect: bool = True) -> str | None:
    """Workday prompt widget: a searchable, hierarchical list (category -> leaf).

    1. use the widget's own search box (flattens the tree, handles very long lists);
    2. otherwise descend categories, preferring ones whose name matches a wanted value;
    3. ``ANY`` = take the first leaf of the first category (capture mode).
    A selection sticks only on a *leaf* click, which also closes the list.
    """
    specific = [w for w in wanted if w != ANY]
    chips = _loc(page, f).locator("[data-automation-id='selectedItem']")

    async def selected() -> list[str]:
        return [(await chips.nth(i).inner_text()).strip() for i in range(await chips.count())]

    async def unselect(text: str) -> None:
        """Undo a pick by clicking the chip's x."""
        for i in range(await chips.count()):
            if (await chips.nth(i).inner_text()).strip() == text:
                await chips.nth(i).locator("[data-automation-id='DELETE_charm']").click()
                await page.wait_for_timeout(500)
                return

    base = await selected()  # what was already chosen: only a NEW chip counts as this call's result
    box = _loc(page, f).locator("[data-automation-id='multiselectInputContainer']").first
    await box.click()
    await page.wait_for_timeout(700)
    items = await _list_items(page)
    if collect:
        f.options = [l for l, _ in items]

    async def pick(label: str) -> bool:
        loc = page.locator("[data-automation-id='activeListContainer']").last.locator("[data-automation-id='menuItem']")
        for i in range(await loc.count()):
            if _STATE_SUFFIX.sub("", (await loc.nth(i).get_attribute("aria-label")) or "") == label:
                await loc.nth(i).click()
                await page.wait_for_timeout(700)
                return True
        return False

    async def done() -> bool:
        return len(await selected()) > len(base)

    async def attempt(query: str, *accept) -> str | None:
        """Type ``query`` into the widget's search box and take the first leaf that satisfies the
        first predicate in ``accept`` that matches anything (earlier predicates win)."""
        before = await selected()
        await page.keyboard.type(query[:24], delay=35)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(1300)
        now = await selected()
        new = list((Counter(now) - Counter(before)).elements())
        if new:  # Enter on a unique match selects it and closes the list...
            if any(pred(new[-1]) for pred in accept):
                return new[-1]
            # ...but if the previous search's results were still showing, Enter takes a stale item instead
            # (seen: "Mount Carmel University" -> "Arkansas State University, Mountain Home"). Undo, don't trust it.
            await unselect(new[-1])
        else:
            leaves = [l for l, cat in await _list_items(page) if not cat]
            hit = next((l for pred in accept for l in leaves if pred(l)), None)
            if hit and await pick(hit) and await done():
                await page.keyboard.press("Escape")
                return hit
        await page.keyboard.press("ControlOrMeta+A")
        await page.keyboard.press("Backspace")
        await page.wait_for_timeout(700)
        return None

    # 1) search: the full value first
    for w in specific[:3]:
        hit = await attempt(re.sub(r"\(.*?\)", "", w).strip(),
                            lambda l, w=w: norm(l) == norm(w), lambda l, w=w: covers(l, w))
        if hit:
            return hit

    # 1b) typeahead lists (School, Skills) only render after typing, and a long value can miss on the full text:
    # search on its leading words, but still accept only a result that covers EVERY word of the value
    for w in specific[:1]:
        words = re.sub(r"\(.*?\)", "", w).split()
        if len(words) > 1:
            for q in dict.fromkeys([" ".join(words[:2]), words[0]]):
                hit = await attempt(q, lambda l, w=w: covers(l, w))
                if hit:
                    return hit

    # 1c) capture mode: a typeahead-only list gives nothing to "take the first of", so seed it
    if ANY in wanted:
        for seed in ("a", "e", "s"):
            hit = await attempt(seed, lambda l: bool(l))
            if hit:
                return hit

    # 2/3) descend the hierarchy
    chosen = None
    for _ in range(4):
        items = await _list_items(page)
        if not items:
            break
        leaves = [l for l, cat in items if not cat]
        cats = [l for l, cat in items if cat]
        leaf = next((l for w in specific for l in leaves if norm(l) == norm(w) or re.search(rf"(?<!\\w){re.escape(norm(w))}(?!\\w)", norm(l))), None)
        if leaf is None and ANY in wanted and leaves:
            leaf = leaves[0]
        if leaf:
            if await pick(leaf) and await done():
                chosen = leaf
            break
        cat = next((c for w in specific for c in cats if norm(w) in norm(c) or norm(c) in norm(w)), None)
        if cat is None and cats:
            hint = ("job board", "website", "social", "internet", "other")
            cat = next((c for h in hint for c in cats if h in norm(c)), cats[0])
        if not cat or not await pick(cat):
            break
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(300)
    return chosen


async def fill_radio(page: Page, f: FieldInfo, wanted: list[str]) -> str | None:
    """Radios are a hidden <input> plus <label for=id>; the visible label is what React
    listens to (clicking the input or get_by_text does not register)."""
    cont = _loc(page, f)
    for w in wanted:
        lab = cont.locator("label").filter(has_text=re.compile(rf"^\s*{re.escape(w)}\s*$", re.I))
        if await lab.count():
            await lab.first.click()
            return w
    return None


async def fill_file(page: Page, f: FieldInfo, path: str) -> bool:
    """Upload through the hidden <input type=file> (the drop zone just forwards to it)."""
    await _loc(page, f).locator("input[type=file]").first.set_input_files(path)
    await page.wait_for_timeout(3500)  # upload + Workday's resume parsing
    return True


async def fill_date(page: Page, f: FieldInfo, value: str) -> bool:
    """Workday's date widget is separate month / year (sometimes day) inputs. value = 'YYYY-MM',
    'YYYY-MM-DD' or just 'YYYY' (education years)."""
    parts = [x for x in str(value).replace("/", "-").split("-") if x]
    year = next((x for x in parts if len(x) == 4), None)
    rest = [x for x in parts if x != year]
    month = rest[0] if rest else None
    day = rest[1] if len(rest) > 1 else None
    cont = _loc(page, f)

    async def put(kind: str, text: str | None) -> None:
        box = cont.locator(f"[data-automation-id='dateSection{kind}-input']")
        if text and await box.count():
            # the visible 'MM'/'YYYY' text is an aria-hidden overlay that swallows pointer clicks;
            # the real input is a spinbutton, so focus it directly and type digits
            await box.first.evaluate("e => e.focus()")
            await page.keyboard.type(text.zfill(2) if kind != "Year" else text, delay=70)

    await put("Month", month)
    await put("Day", day)
    await put("Year", year)
    await page.keyboard.press("Tab")
    return True


async def fill_checkbox(page: Page, f: FieldInfo, checked: bool) -> None:
    box = _loc(page, f).locator("input[type=checkbox]").first
    if (await box.is_checked()) != checked:
        await box.click(force=True)
        if (await box.is_checked()) != checked:  # React ignored it; click the visible label instead
            await _loc(page, f).locator("label").last.click()


async def _close_popups(page: Page) -> None:
    """A prompt/dropdown list left open intercepts clicks on the fields below it."""
    for _ in range(2):
        if await page.locator("[data-automation-id='activeListContainer'], [role='listbox']").first.is_visible():
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(250)


async def fill_field(page: Page, f: FieldInfo, value, log: Log = print) -> bool:
    """Fill one field. ``value`` is a str, a list of acceptable option texts, or a bool.
    Returns True when something was set."""
    try:
        return await _fill_field(page, f, value)
    except Exception as e:  # one stubborn field must not abort the whole step
        log(f"    ! {f.key}: {type(e).__name__}: {str(e)[:120]}")
        return False
    finally:
        await _close_popups(page)


async def collect_options(page: Page, f: FieldInfo) -> list[str]:
    """Open a choice widget just to read its options (nothing is selected)."""
    if f.widget == "radio":
        return f.radios or []
    if f.widget == "dropdown":
        await fill_dropdown(page, f, [], collect=True)
    elif f.widget == "multiselect":
        await _loc(page, f).locator("[data-automation-id='multiselectInputContainer']").first.click()
        await page.wait_for_timeout(700)
        f.options = [l for l, _ in await _list_items(page)]
        await page.keyboard.press("Escape")
    return f.options or []


async def _fill_field(page: Page, f: FieldInfo, value) -> bool:
    if isinstance(value, Multi):
        done = False
        for v in value.values:
            done = bool(await fill_multiselect(page, f, [v], collect=False)) or done
        return done
    if f.widget in ("text", "textarea"):
        await fill_text(page, f, str(value))
        return True
    if f.widget == "checkbox":
        await fill_checkbox(page, f, bool(value))
        return True
    if f.widget == "file":
        return await fill_file(page, f, str(value))
    if f.widget == "date":
        return await fill_date(page, f, str(value))
    wanted = [value] if isinstance(value, str) else list(value or [])
    if f.widget == "dropdown":
        return await fill_dropdown(page, f, wanted) is not None
    if f.widget == "multiselect":
        return await fill_multiselect(page, f, wanted) is not None
    if f.widget == "radio":
        return await fill_radio(page, f, wanted) is not None
    return False
