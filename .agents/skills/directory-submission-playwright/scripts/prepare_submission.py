#!/usr/bin/env python3
"""Validate a local directory listing and prepare a reviewable plan; no network calls."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def canonical_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise ValueError("Expected an absolute HTTP(S) URL without embedded credentials")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query, ""))


def prepare(listing: dict, ledger: list[dict], workspace: Path) -> dict:
    directory = canonical_url(listing["directory_url"])
    product = canonical_url(listing["product_url"])
    fields = listing.get("fields")
    if not isinstance(fields, dict) or any(not isinstance(fields.get(k), str) or not fields[k].strip() for k in ("name", "category", "short_description")):
        raise ValueError("Nonempty name, category and short_description fields are required")
    for asset in listing.get("assets", []):
        if not (workspace / asset).is_file():
            raise ValueError(f"Missing listing asset: {asset}")
    duplicates = [row for row in ledger if canonical_url(row["directory_url"]) == directory
                  and canonical_url(row["product_url"]) == product
                  and row.get("status") in {"submitted", "pending_review", "published", "unknown"}]
    return {"schema_version": "directory-submission-plan/v1", "generated_at": datetime.now(timezone.utc).isoformat(),
            "directory_url": directory, "product_url": product, "fields": fields, "assets": listing.get("assets", []),
            "status": "duplicate_review_required" if duplicates else "ready_for_owner_review",
            "duplicates": duplicates, "external_action_performed": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("listing", type=Path)
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    ledger = json.loads(args.ledger.read_text()) if args.ledger and args.ledger.exists() else []
    plan = prepare(json.loads(args.listing.read_text()), ledger, Path.cwd())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(plan, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    return 2 if plan["duplicates"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
