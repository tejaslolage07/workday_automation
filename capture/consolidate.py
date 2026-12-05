"""Merge every artifacts/<NN_company>/fields_index.json into one field map.

    .venv/bin/python -m capture.consolidate

Writes artifacts/fields_index.json:
  {"tenants": {slug: {"status": ..., "steps": [{"name":..., "keys":[...]}]}},
   "fields": {key: {"label", "widget", "required_in", "seen_in", "options" (union, capped), "custom": bool}}}
Custom Application Questions have 32-hex ids, so they're grouped by label instead of by key.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict

from .common import ARTIFACTS

HEX32 = re.compile(r"^[0-9a-f]{32}$")
OPTION_CAP = 60


def _statuses() -> dict[str, str]:
    out: dict[str, str] = {}
    for name in ("wizard_capture_report.json", "account_capture_report.json"):
        path = ARTIFACTS / name
        if path.exists():
            for r in json.loads(path.read_text()):
                out[f"{r['idx']:02d}"] = r.get("status") or "?"
    return out


def build() -> dict:
    statuses = _statuses()
    tenants: dict[str, dict] = {}
    fields: dict[str, dict] = defaultdict(lambda: {"labels": set(), "widgets": set(), "required_in": set(),
                                                    "seen_in": set(), "options": {}, "custom": False})
    for path in sorted(ARTIFACTS.glob("*/fields_index.json")):
        slug = path.parent.name
        steps_out = []
        for step in json.loads(path.read_text()):
            keys = []
            groups = [step.get("fields") or []] + [v for v in (step.get("sections") or {}).values()
                                                    if isinstance(v, list)]
            for group in groups:
                for f in group:
                    if not isinstance(f, dict):
                        continue
                    key = f.get("key") or f"_unkeyed_{f.get('widget') or 'field'}"
                    custom = bool(HEX32.match(key))
                    gkey = f"q:{re.sub(r'\s+', ' ', (f.get('label') or '')).strip().lower()}" if custom else key
                    rec = fields[gkey]
                    rec["custom"] = custom
                    rec["labels"].add(f.get("label") or "")
                    rec["widgets"].add(f.get("widget") or "")
                    rec["seen_in"].add(slug)
                    if f.get("required"):
                        rec["required_in"].add(slug)
                    for o in f.get("options") or []:
                        rec["options"][o] = True
                    keys.append(gkey)
            steps_out.append({"name": step.get("name"), "outcome": step.get("outcome"), "keys": sorted(set(keys))})
        tenants[slug] = {"status": statuses.get(slug[:2], "?"), "steps": steps_out}

    flat = {}
    for k, r in sorted(fields.items()):
        flat[k] = {
            "label": sorted(r["labels"], key=len)[0] if r["labels"] else "",
            "widgets": sorted(r["widgets"]),
            "custom": r["custom"],
            "seen_in": len(r["seen_in"]),
            "required_in": len(r["required_in"]),
            "options": list(r["options"])[:OPTION_CAP],
        }
    return {"tenants": tenants, "fields": flat}


def main() -> None:
    data = build()
    (ARTIFACTS / "fields_index.json").write_text(json.dumps(data, indent=2))
    fields = data["fields"]
    print(f"{len(data['tenants'])} tenants, {len(fields)} distinct fields "
          f"({sum(1 for f in fields.values() if f['custom'])} custom questions)")
    common = sorted(((f["seen_in"], k) for k, f in fields.items() if not f["custom"]), reverse=True)[:25]
    for n, k in common:
        print(f"  {n:>2}x {k:<34} {'/'.join(fields[k]['widgets'])}")


if __name__ == "__main__":
    main()
