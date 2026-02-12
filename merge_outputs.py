from __future__ import annotations

import argparse
import json
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Merge base + delta jsonl outputs by pageid")
    parser.add_argument("--base", required=True, help="Base full output JSONL")
    parser.add_argument("--delta", required=True, help="Update delta JSONL")
    parser.add_argument("--output", required=True, help="Merged output JSONL")
    return parser.parse_args()


def _int_or_none(v):
    try:
        if v in (None, ""):
            return None
        return int(v)
    except Exception:
        return None


def should_prefer_delta(old: dict, new: dict) -> bool:
    old_status = old.get("status")
    new_status = new.get("status")

    if old_status == "success" and new_status == "failed":
        return False

    if new_status == "success":
        return True
    if old_status != "success" and new_status == "failed":
        return True

    old_rev = _int_or_none(old.get("rev_id"))
    new_rev = _int_or_none(new.get("rev_id"))
    if old_rev is not None and new_rev is not None and new_rev > old_rev:
        return True

    return False


def merge_record(old: dict, new: dict) -> dict:
    if should_prefer_delta(old, new):
        return new

    # Guardrail: old success should not be downgraded by new failed.
    merged = dict(old)

    # But still allow filling missing birth_place from delta.
    old_bp = old.get("birth_place")
    new_bp = new.get("birth_place")
    if old_bp in (None, "") and new_bp not in (None, ""):
        merged["birth_place"] = new_bp
        merged["birth_place_source"] = new.get("birth_place_source")
        merged["birth_place_evidence"] = new.get("birth_place_evidence")

    # Keep the newer rev_id/wiki/title metadata if available.
    for key in ("wiki", "title", "rev_id", "updated_at"):
        if new.get(key) not in (None, ""):
            merged[key] = new.get(key)

    return merged


def load_jsonl(path: Path) -> tuple[list[dict], int]:
    rows: list[dict] = []
    bad = 0
    if not path.exists():
        return rows, bad

    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                bad += 1
    return rows, bad


def main() -> None:
    args = parse_args()
    base_path = Path(args.base)
    delta_path = Path(args.delta)
    out_path = Path(args.output)

    base_rows, bad_base = load_jsonl(base_path)
    delta_rows, bad_delta = load_jsonl(delta_path)

    order: list[str] = []
    by_pageid: dict[str, dict] = {}
    passthrough: list[dict] = []

    for row in base_rows:
        pageid = str(row.get("pageid") or "").strip()
        if not pageid:
            passthrough.append(row)
            continue
        if pageid not in by_pageid:
            order.append(pageid)
        by_pageid[pageid] = row

    added = 0
    updated = 0
    protected = 0

    for row in delta_rows:
        pageid = str(row.get("pageid") or "").strip()
        if not pageid:
            passthrough.append(row)
            continue

        if pageid not in by_pageid:
            by_pageid[pageid] = row
            order.append(pageid)
            added += 1
            continue

        old = by_pageid[pageid]
        merged = merge_record(old, row)
        if merged is old:
            protected += 1
        else:
            updated += 1
        by_pageid[pageid] = merged

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as out:
        for row in passthrough:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
        for pageid in order:
            out.write(json.dumps(by_pageid[pageid], ensure_ascii=False) + "\n")

    summary = {
        "base": str(base_path),
        "delta": str(delta_path),
        "output": str(out_path),
        "base_rows": len(base_rows),
        "delta_rows": len(delta_rows),
        "bad_base_lines": bad_base,
        "bad_delta_lines": bad_delta,
        "added": added,
        "updated": updated,
        "protected_old_success": protected,
        "final_rows": len(passthrough) + len(order),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
