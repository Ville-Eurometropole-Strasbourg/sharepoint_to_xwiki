"""
Create in XWiki the user pages referenced by a migrated SharePoint site.
Dry-run by default; --apply writes through the REST API.

People are collected from the extracted site:
  - documents/**/*.meta.json      Author, Editor (enrich_file_meta.py)
  - documents/**/*.versions.json  author of every version
  - pages/history/*/history.json  page version authors
  - permissions.json              users and SharePoint group members
Each one becomes XWiki.<login> (same rule as xar_generator.xwiki_author,
i:0#.w|DOMAIN\\jdoe -> XWiki.jdoe), a page with one XWiki.XWikiUsers
object: first_name = SharePoint display name, active = 0, no password.

A page that already has an XWiki.XWikiUsers object is never modified.

Only counts are printed, never names or logins.

Usage:
    python3 push_users_to_xwiki.py <root> <site>
    python3 push_users_to_xwiki.py <root> <site> --apply
"""

import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import OUTPUT_DIR, get_xwiki_config  # noqa: E402
from push_rights_to_xwiki import XWiki  # noqa: E402
from xar_generator import xwiki_author  # noqa: E402


def collect_people(site_dir):
    """{XWiki user reference: display name} for everyone named in the site."""
    people = {}

    def add(person):
        if not isinstance(person, dict):
            return
        login, title = person.get("login_name"), person.get("title")
        if not login:
            return
        ref = xwiki_author(person)
        if title or ref not in people:
            people[ref] = title or ""

    def load(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    docs = os.path.join(site_dir, "documents")
    for path in glob.glob(os.path.join(docs, "**", "*.meta.json"), recursive=True):
        meta = load(path)
        add(meta.get("Author"))
        add(meta.get("Editor"))
    for path in glob.glob(os.path.join(docs, "**", "*.versions.json"), recursive=True):
        data = load(path)
        for h in data.get("history") or []:
            add(h.get("author"))
        add((data.get("current") or {}).get("author"))
    history = os.path.join(site_dir, "pages", "history")
    for path in glob.glob(os.path.join(history, "*", "history.json")):
        for v in load(path).get("versions") or []:
            add(v.get("author"))
    perms = load(os.path.join(site_dir, "permissions.json"))
    broken = perms.get("lists_with_broken_inheritance") or {}
    for principals in [perms.get("site_permissions") or []] + list(broken.values()):
        for p in principals:
            if p.get("type") == "User":
                add(p)
            for m in p.get("members") or []:
                if str(m.get("login_name", "")).startswith("i:0#.w|"):
                    add(m)
    return people


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root_name")
    parser.add_argument("site_slug")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    output_dir = OUTPUT_DIR
    site_dir = os.path.join(output_dir, "extraction", args.root_name, args.site_slug)
    people = collect_people(site_dir)
    with_name = sum(1 for t in people.values() if t)
    print(f"{len(people)} people referenced, {with_name} with a display name.")
    if not args.apply:
        print("Dry-run: nothing written. Re-run with --apply.")
        return

    base_url, user, password = get_xwiki_config()
    xwiki = XWiki(base_url, (user, password))
    created = kept = 0
    for ref, title in sorted(people.items()):
        page = ref.split(".", 1)[1]
        url = f"{xwiki.page_url(['XWiki'], page)}/objects/XWiki.XWikiUsers"
        resp = xwiki.session.get(url, timeout=30)
        if resp.status_code == 200 and resp.json().get("objectSummaries"):
            kept += 1  # existing account: never touched
            continue
        xwiki.ensure_page(["XWiki"], page, title or page)
        xwiki.add_object(
            ["XWiki"],
            page,
            "XWiki.XWikiUsers",
            {"first_name": title, "last_name": "", "active": "0"},
        )
        created += 1
    print(f"Done: {created} user page(s) created, {kept} already existing (untouched).")


if __name__ == "__main__":
    main()
