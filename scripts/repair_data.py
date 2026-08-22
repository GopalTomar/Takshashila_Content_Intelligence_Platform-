#!/usr/bin/env python3
"""Repair a database built by an earlier version, without re-crawling.

Two problems are fixed in place:

* Mojibake — text whose UTF-8 bytes were decoded as Latin-1, so an em-dash reads as
  "\u00e2\u20ac\u201d". Titles, summaries, bodies and author fields are repaired.
* Author pollution — the author columns and the knowledge-base filter contained emails,
  job titles and 'Admin'. Values that are not plausibly a person's name are cleared.

Run:  python scripts/repair_data.py            (apply)
      python scripts/repair_data.py --dry-run  (report only)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from crawler.extractor import _looks_like_person, _split_authors  # noqa: E402
from database import db  # noqa: E402
from utils.text import MOJIBAKE_MARKERS, fix_mojibake, sanitise_text  # noqa: E402


def _has_mojibake(value) -> bool:
    return isinstance(value, str) and any(marker in value for marker in MOJIBAKE_MARKERS)


def repair(dry_run: bool = False) -> dict:
    db.init_db()
    report = {"documents_text_fixed": 0, "pages_text_fixed": 0, "authors_cleared": 0, "authors_kept": 0, "news_fixed": 0}

    # ---- documents: title, summary, body, author ----
    for row in db.query("SELECT uuid, title, summary, body, author FROM documents"):
        updates = {}
        for column in ("title", "summary", "body"):
            value = row[column]
            if _has_mojibake(value):
                updates[column] = fix_mojibake(value)
        author = row["author"]
        if author:
            candidate = fix_mojibake(author) if _has_mojibake(author) else author
            names = _split_authors(candidate)
            cleaned_author = names[0] if names else None
            if cleaned_author != author:
                updates["author"] = cleaned_author
                if cleaned_author:
                    report["authors_kept"] += 1
                else:
                    report["authors_cleared"] += 1
        if updates:
            report["documents_text_fixed"] += 1
            if not dry_run:
                sets = ", ".join(f"{key} = ?" for key in updates)
                db.execute(f"UPDATE documents SET {sets} WHERE uuid = ?", (*updates.values(), row["uuid"]))

    # ---- pages: title, meta_description, body, author, authors ----
    for row in db.query("SELECT url, title, meta_description, body, author, authors FROM pages"):
        updates = {}
        for column in ("title", "meta_description", "body"):
            value = row[column]
            if _has_mojibake(value):
                updates[column] = fix_mojibake(value)
        if row["author"]:
            names = _split_authors(fix_mojibake(row["author"]))
            new_author = names[0] if names else None
            if new_author != row["author"]:
                updates["author"] = new_author
        authors_list = db.loads(row["authors"], [])
        cleaned_list = [name for name in (_split_authors(", ".join(authors_list)) if authors_list else []) if _looks_like_person(name)]
        if cleaned_list != authors_list:
            updates["authors"] = db.dumps(cleaned_list)
        if updates:
            report["pages_text_fixed"] += 1
            if not dry_run:
                sets = ", ".join(f"{key} = ?" for key in updates)
                db.execute(f"UPDATE pages SET {sets} WHERE url = ?", (*updates.values(), row["url"]))

    # ---- news: headline, summary, body ----
    for row in db.query("SELECT id, headline, summary, body FROM news_articles"):
        updates = {column: fix_mojibake(row[column]) for column in ("headline", "summary", "body") if _has_mojibake(row[column])}
        if updates:
            report["news_fixed"] += 1
            if not dry_run:
                sets = ", ".join(f"{key} = ?" for key in updates)
                db.execute(f"UPDATE news_articles SET {sets} WHERE id = ?", (*updates.values(), row["id"]))

    # ---- chunks carry a copy of the text used for retrieval ----
    chunk_fixed = 0
    for row in db.query("SELECT chunk_id, text FROM chunks WHERE text LIKE '%\u00e2%'"):
        if _has_mojibake(row["text"]):
            chunk_fixed += 1
            if not dry_run:
                db.execute("UPDATE chunks SET text = ? WHERE chunk_id = ?", (fix_mojibake(row["text"]), row["chunk_id"]))
    report["chunks_fixed"] = chunk_fixed

    # ---- linkedin_posts: strip HTML fragments leaking into titles ----
    linkedin_fixed = 0
    for row in db.query("SELECT post_key, title FROM linkedin_posts WHERE title IS NOT NULL"):
        cleaned = sanitise_text(row["title"])
        if cleaned != (row["title"] or ""):
            linkedin_fixed += 1
            if not dry_run:
                db.execute("UPDATE linkedin_posts SET title = ? WHERE post_key = ?", (cleaned, row["post_key"]))
                db.execute("UPDATE documents SET title = ? WHERE uuid = ?", (cleaned, f"linkedin::{row['post_key']}"))
    report["linkedin_titles_fixed"] = linkedin_fixed

    report["dry_run"] = dry_run
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Repair mojibake and author pollution in place")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    import json

    result = repair(dry_run=args.dry_run)
    print(json.dumps(result, indent=2))
    if args.dry_run:
        print("\nThis was a preview. Re-run without --dry-run to apply.")
    elif result.get("chunks_fixed"):
        print("\nChunk text changed. If you want the vector index to match exactly, run: python scripts/manage.py build-kb")
    else:
        print("\nDone.")
