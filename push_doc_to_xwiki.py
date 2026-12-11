"""
Push a SharePoint site's document libraries into XWiki as attachments, one
XWiki page per library, via the XWiki REST API (PUT page + PUT attachments).
Works against any XWiki, e.g. the one of docker-compose.yml.

Current versions only: each PUT is stamped with the caller and the current
time. xar_generator.py keeps the version history.

Usage:
    python push_doc_to_xwiki.py <root_name> <site_slug> [--exclude LIB ...] [--dry-run]
    e.g.: python push_doc_to_xwiki.py <root> <site>
    e.g.: python push_doc_to_xwiki.py <root> <site> --dry-run

Requires XWIKI_URL, XWIKI_ADMIN_USER, XWIKI_ADMIN_PASSWORD in .env (or the
environment). XWIKI_URL has no trailing slash and no "/xwiki" prefix.

Reads already-downloaded files from:
    <SPX_OUTPUT_DIR>/extraction/<root_name>/<site_slug>/documents/<library>/...
A .meta.json with no matching binary file on disk is skipped.

Space layout: <ROOT_SPACE> / <root_name> / <site_slug> / Documents / <library
title>, one page per library, its files as attachments. The "Pages" and
"Site Assets" libraries are excluded by default (see --exclude).

Attachment names are the original file names, "_xHHHH_" escapes decoded.
Files with the same name in different subfolders of a library are prefixed
with their subfolder path (joined with "__"). The page content table lists
each file's original SharePoint-relative path.
"""

import argparse
import mimetypes
import os
import re
import sys
from collections import defaultdict
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

import requests

from config import OUTPUT_DIR, ROOT_SPACE, get_xwiki_config

# Not migrated as attachments: "Pages" (page content) and
# "Éléments de site" / "Site Assets" (SharePoint theme files).
DEFAULT_SKIP_LIBRARIES = {"Pages", "Éléments de site", "Site Assets"}

SHAREPOINT_ESCAPE_RE = re.compile(r"_x([0-9A-Fa-f]{4})_")


def decode_sharepoint_name(name):
    """Decode SharePoint's internal '_xHHHH_' hex-escaped characters back
    to the real Unicode character (e.g. '_x0028_' -> '(')."""
    return SHAREPOINT_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), name)


def collect_library_files(library_dir):
    """(relative_path, local_binary_path) pairs for the downloaded files of a
    library; a .meta.json with no binary on disk yet is skipped."""
    files = []
    skipped_not_downloaded = 0
    for dirpath, _, filenames in os.walk(library_dir):
        for fname in sorted(filenames):
            if not fname.endswith(".meta.json"):
                continue
            binary_path = os.path.join(dirpath, fname[: -len(".meta.json")])
            if not os.path.exists(binary_path):
                skipped_not_downloaded += 1
                continue
            relative_path = os.path.relpath(binary_path, library_dir)
            files.append((relative_path, binary_path))
    return files, skipped_not_downloaded


def build_attachment_names(files):
    """Map each (relative_path, local_path) to a unique attachment name,
    decoding SharePoint's '_xHHHH_' escaping. Names that collide across
    subfolders are prefixed with their subfolder path (joined by '__')."""
    by_basename = defaultdict(list)
    for relative_path, local_path in files:
        basename = decode_sharepoint_name(os.path.basename(relative_path))
        by_basename[basename].append((relative_path, local_path))

    result = []  # (attachment_name, relative_path, local_path)
    for basename, entries in by_basename.items():
        if len(entries) == 1:
            relative_path, local_path = entries[0]
            result.append((basename, relative_path, local_path))
            continue
        # Real collision: prefix every entry with its subfolder path.
        for relative_path, local_path in entries:
            subfolder = os.path.dirname(relative_path)
            prefix = decode_sharepoint_name(subfolder).replace(os.sep, "__")
            attachment_name = f"{prefix}__{basename}" if prefix else basename
            result.append((attachment_name, relative_path, local_path))
    return result


def build_space_url(base_url, space_path):
    """space_path: list of space names, outermost first, e.g.
    ["SharePoint", "intranet", "hr", "Documents"]."""
    segments = "/spaces/".join(quote(s, safe="") for s in space_path)
    return f"{base_url}/rest/wikis/xwiki/spaces/{segments}"


def build_page_content(library_title, site_slug, entries):
    """XWiki 2.0 syntax: short intro + a table of attachment name vs.
    original SharePoint-relative path."""
    lines = [
        f"This page lists the documents migrated from SharePoint site "
        f"**{site_slug}**, library **{library_title}**. The files "
        f"themselves are attached to this page.",
        "",
        "|=Fichier (pièce jointe)|=Chemin d'origine (SharePoint)",
    ]
    for attachment_name, relative_path, _ in sorted(entries):
        lines.append(f"|{attachment_name}|{relative_path}")
    return "\n".join(lines)


def push_page(base_url, auth, space_path, page_name, title, content, dry_run):
    url = f"{build_space_url(base_url, space_path)}/pages/{quote(page_name, safe='')}"
    if dry_run:
        print(f"  [DRY-RUN] Would PUT page: {url}")
        return True

    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<page xmlns="http://www.xwiki.org">'
        f"<title>{xml_escape(title)}</title>"
        "<syntax>xwiki/2.0</syntax>"
        f"<content>{xml_escape(content)}</content>"
        "</page>"
    )
    resp = requests.put(
        url,
        data=body.encode("utf-8"),
        headers={"Content-Type": "application/xml; charset=utf-8"},
        auth=auth,
        timeout=30,
    )
    if resp.status_code not in (200, 201, 202):
        print(
            f"  [ERROR] Failed to create/update page '{page_name}': {resp.status_code} {resp.text[:300]}"
        )
        return False
    return True


def push_attachment(
    base_url, auth, space_path, page_name, attachment_name, local_path, dry_run
):
    url = (
        f"{build_space_url(base_url, space_path)}/pages/{quote(page_name, safe='')}"
        f"/attachments/{quote(attachment_name, safe='')}"
    )
    if dry_run:
        size = os.path.getsize(local_path)
        print(f"    [DRY-RUN] Would PUT attachment ({size} bytes): {attachment_name}")
        return True

    content_type = mimetypes.guess_type(local_path)[0] or "application/octet-stream"
    with open(local_path, "rb") as f:
        resp = requests.put(
            url,
            data=f,
            headers={"Content-Type": content_type},
            auth=auth,
            timeout=120,
        )
    if resp.status_code not in (200, 201, 202):
        print(
            f"    [ERROR] Failed to upload '{attachment_name}': {resp.status_code} {resp.text[:300]}"
        )
        return False
    return True


def main():
    parser = argparse.ArgumentParser(
        description="Push a SharePoint site's document libraries into XWiki."
    )
    parser.add_argument("root_name", help="root name given to the extractor")
    parser.add_argument("site_slug", help="site folder under extraction/<root>/")
    parser.add_argument(
        "--exclude",
        nargs="*",
        default=[],
        help="Extra library titles to skip, in addition to the default system libraries.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be pushed, without calling the API.",
    )
    args = parser.parse_args()

    base_url, user, password = get_xwiki_config()
    auth = requests.auth.HTTPBasicAuth(user, password)

    output_dir = OUTPUT_DIR
    documents_dir = os.path.join(
        output_dir, "extraction", args.root_name, args.site_slug, "documents"
    )
    if not os.path.isdir(documents_dir):
        print(
            f"[ERROR] '{documents_dir}' not found. Check root_name/site_slug and that extraction has run."
        )
        sys.exit(1)

    skip_libraries = DEFAULT_SKIP_LIBRARIES | set(args.exclude)
    space_path = [ROOT_SPACE, args.root_name, args.site_slug, "Documents"]

    library_titles = sorted(
        d
        for d in os.listdir(documents_dir)
        if os.path.isdir(os.path.join(documents_dir, d))
    )

    total_uploaded = 0
    total_failed = 0
    total_skipped_not_downloaded = 0

    for library_title in library_titles:
        if library_title in skip_libraries:
            print(f"Skipping '{library_title}' (excluded).")
            continue

        library_dir = os.path.join(documents_dir, library_title)
        files, skipped_not_downloaded = collect_library_files(library_dir)
        total_skipped_not_downloaded += skipped_not_downloaded

        if not files:
            print(
                f"Skipping '{library_title}': no downloaded files yet ({skipped_not_downloaded} pending)."
            )
            continue

        entries = build_attachment_names(files)
        print(
            f"\n=== {library_title} : {len(entries)} file(s) to push, {skipped_not_downloaded} not downloaded yet ==="
        )

        content = build_page_content(library_title, args.site_slug, entries)
        page_ok = push_page(
            base_url,
            auth,
            space_path,
            library_title,
            library_title,
            content,
            args.dry_run,
        )
        if not page_ok:
            total_failed += len(entries)
            continue

        for attachment_name, relative_path, local_path in sorted(entries):
            ok = push_attachment(
                base_url,
                auth,
                space_path,
                library_title,
                attachment_name,
                local_path,
                args.dry_run,
            )
            if ok:
                total_uploaded += 1
            else:
                total_failed += 1

    print(
        f"\nDone: {total_uploaded} file(s) pushed, {total_failed} failed, "
        f"{total_skipped_not_downloaded} not downloaded yet (re-run later to catch up)."
    )


if __name__ == "__main__":
    main()
