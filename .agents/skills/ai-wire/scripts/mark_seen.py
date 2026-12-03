#!/usr/bin/env python3
"""
ai-wire: Two-phase commit for seen_cache.json.
Merges items from state/last_fetch.json into state/seen_cache.json and prunes
entries older than --keep-days (default: 7 days).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

UTC = timezone.utc


def get_skill_dir() -> Path:
    # scripts/ -> ai-wire/ (portable across Antigravity, Claude Code, Codex)
    return Path(__file__).resolve().parents[1]


def resolve_state_dir(skill_dir: Path, explicit: str | None) -> Path:
    if explicit:
        target = Path(explicit).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        return target
    preferred = skill_dir / "state"
    fallback = Path.cwd() / ".ai-wire-state"
    # If fallback was used by fetch_intel.py in a read-only global skill dir, prefer it when newer/present
    if (fallback / "last_fetch.json").exists() and not (preferred / "last_fetch.json").exists():
        return fallback
    try:
        preferred.mkdir(parents=True, exist_ok=True)
        probe = preferred / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return preferred
    except OSError:
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def parse_iso(val: str | None) -> datetime | None:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="ai-wire: commit last_fetch items into seen_cache.json.")
    parser.add_argument("--keep-days", type=int, default=7, help="Retention days for seen cache.")
    parser.add_argument("--reset", action="store_true", help="Clear seen_cache.json completely.")
    parser.add_argument(
        "--state-dir",
        type=str,
        default=None,
        help="Optional state directory (defaults to <skill_dir>/state).",
    )
    args = parser.parse_args()

    skill_dir = get_skill_dir()
    state_dir = resolve_state_dir(skill_dir, args.state_dir)
    seen_path = state_dir / "seen_cache.json"
    last_fetch_path = state_dir / "last_fetch.json"

    if args.reset:
        seen_path.write_text(
            json.dumps({"updated_at_utc": datetime.now(tz=UTC).isoformat(), "entries": []}, indent=2),
            encoding="utf-8",
        )
        print(json.dumps({"status": "reset", "total_entries": 0}, ensure_ascii=False))
        return 0

    if not last_fetch_path.exists():
        print(json.dumps({"status": "no_last_fetch", "added": 0}, ensure_ascii=False))
        return 0

    last_fetch = json.loads(last_fetch_path.read_text(encoding="utf-8"))
    new_items = last_fetch.get("items") or []

    existing: list[dict] = []
    if seen_path.exists():
        try:
            data = json.loads(seen_path.read_text(encoding="utf-8"))
            existing = data.get("entries") or []
        except Exception:
            existing = []

    now_utc = datetime.now(tz=UTC)
    cutoff = now_utc - timedelta(days=args.keep_days)

    by_id: dict[str, dict] = {}
    pruned = 0
    for entry in existing:
        dt = parse_iso(entry.get("seen_at_utc"))
        if dt is not None and dt < cutoff:
            pruned += 1
            continue
        eid = entry.get("id")
        if eid:
            by_id[eid] = entry

    added = 0
    for item in new_items:
        eid = item.get("id")
        if not eid:
            continue
        prev = by_id.get(eid)
        if prev is None:
            added += 1
            by_id[eid] = item
        else:
            # Union publishers and preserve escalation history across re-runs
            merged_pubs: list[str] = []
            seen_pub_lower: set[str] = set()
            for src in (prev.get("publishers") or [prev.get("publisher") or ""]) + (
                item.get("publishers") or [item.get("publisher") or ""]
            ):
                s = str(src).strip()
                if s and s.lower() not in seen_pub_lower:
                    merged_pubs.append(s)
                    seen_pub_lower.add(s.lower())
            merged_item = dict(item)
            merged_item["publishers"] = merged_pubs
            merged_item["had_escalation"] = bool(prev.get("had_escalation")) or bool(
                item.get("had_escalation")
            )
            by_id[eid] = merged_item

    payload = {
        "updated_at_utc": now_utc.isoformat(),
        "entries": list(by_id.values()),
    }
    seen_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": "committed",
                "mode": last_fetch.get("mode"),
                "added": added,
                "pruned": pruned,
                "total_entries": len(by_id),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
