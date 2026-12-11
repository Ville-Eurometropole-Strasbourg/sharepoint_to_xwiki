"""
Generate one XAR with every web page of an extracted SharePoint site.

Reads pages/content/<page>.aspx.<field>.html (WikiField or
PublishingPageContent, whichever exists), plus pages/pages_inventory.json
(web part titles) and pages/history/<page>.aspx/history.json (creator / last
author and dates) when present.

Layout:
  - default.aspx (or Accueil.aspx when there is no default.aspx) becomes the
    site home <ROOT_SPACE>.<root>.<site>.WebHome;
  - every other page becomes <ROOT_SPACE>.<root>.<site>.Pages.<page name>,
    under a <ROOT_SPACE>.<root>.<site>.Pages.WebHome index page.

A web part titled like a list of the site is rendered as a static table
(list_view_renderer.render_view) with the default view of
site_lists_to_xar.py; the others get the "Vue de liste SharePoint non migrée"
marker.

A page whose HTML cannot be made well-formed is created with a notice, and
the original HTML is attached to it. SharePoint URLs in images and links are
kept as they are.

Only page names and counts are printed, never content.

Usage:
    python3 site_pages_to_xar.py <root> <site>
"""

import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import OUTPUT_DIR  # noqa: E402
from site_layout import site_spaces_from_dir, space_reference  # noqa: E402
from list_app_generator import slugify  # noqa: E402
from list_view_renderer import load_schema, render_view  # noqa: E402
from page_converter import convert_wikifield  # noqa: E402
from site_lists_to_xar import default_view, prepare_items  # noqa: E402
from xar_generator import (  # noqa: E402
    build_document_xml,
    parse_sp_date,
    write_xar,
    xwiki_author,
)

CONTENT_FILE = re.compile(r"^(?P<page>.+\.aspx)\.(?P<field>[A-Za-z]+)\.html$")
FIELD_PRIORITY = ("WikiField", "PublishingPageContent")
HOME_CANDIDATES = ("default.aspx", "Accueil.aspx")


def page_bodies(content_dir):
    """{page name: (field, path)}, one content field per page."""
    found = {}
    for name in sorted(os.listdir(content_dir)):
        m = CONTENT_FILE.match(name)
        if not m:
            continue
        page, field = m.group("page"), m.group("field")
        current = found.get(page)
        rank = FIELD_PRIORITY.index(field) if field in FIELD_PRIORITY else 99
        if current is None or rank < current[0]:
            found[page] = (rank, field, os.path.join(content_dir, name))
    return {page: (field, path) for page, (_, field, path) in found.items()}


def load_inventory(pages_dir):
    path = os.path.join(pages_dir, "pages_inventory.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return {p["name"]: p for p in json.load(f).get("pages", [])}


def history_meta(pages_dir, page):
    path = os.path.join(pages_dir, "history", page, "history.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        versions = json.load(f).get("versions") or []
    if not versions:
        return {}
    first, last = versions[0], versions[-1]
    return {
        "creator": xwiki_author(first.get("author")),
        "author": xwiki_author(last.get("author")),
        "created": parse_sp_date(first["date"]),
        "modified": parse_sp_date(last["date"]),
    }


def render_list_views(site_dir, titles, stats):
    """Static table for each web part titled like a list of the site (case-insensitive)."""
    lists_root = os.path.join(site_dir, "lists")
    by_lower = {}
    if os.path.isdir(lists_root):
        by_lower = {name.lower(): name for name in os.listdir(lists_root)}
    rendered = {}
    for title in titles:
        list_name = by_lower.get(title.lower())
        if list_name is None:
            continue
        list_dir = os.path.join(lists_root, list_name)
        if not os.path.exists(os.path.join(list_dir, "_schema_columns.json")):
            continue
        schema = load_schema(list_dir)
        items_path = os.path.join(list_dir, "items.json")
        items = []
        if os.path.exists(items_path):
            with open(items_path, encoding="utf-8") as f:
                items = sorted(json.load(f), key=lambda i: i.get("ID") or 0)
        items = prepare_items(items, schema, stats)
        view = default_view(schema, items)
        rendered[title] = render_view(schema, view["fields"], view["row_limit"], items)
    return rendered


def child_sites(site_dir):
    """[(title, slug)] of the direct sub-sites of a site, from the other
    sites' site_metadata.json under the same root (parent = longest site URL
    that prefixes it)."""

    def url_title(slug_dir):
        try:
            with open(
                os.path.join(slug_dir, "site_metadata.json"), encoding="utf-8"
            ) as f:
                m = json.load(f)
        except (OSError, ValueError):
            return None, None
        url = (m.get("ServerRelativeUrl") or "").rstrip("/").lower()
        return url or None, m.get("Title")

    root_dir = os.path.dirname(os.path.abspath(site_dir))
    sites = {}
    for slug in os.listdir(root_dir):
        url, title = url_title(os.path.join(root_dir, slug))
        if url:
            sites[url] = (title or slug, slug)
    me, _ = url_title(site_dir)
    if not me:
        return []
    children = []
    for url, (title, slug) in sites.items():
        if not url.startswith(me + "/"):
            continue
        parts = url.split("/")
        parent = next(
            "/".join(parts[:i])
            for i in range(len(parts) - 1, 0, -1)
            if "/".join(parts[:i]) in sites
        )
        if parent == me:
            children.append((title, slug))
    return sorted(children, key=lambda c: c[0].lower())


def fallback_home(site_dir, root, slug, site_title):
    """WebHome listing the site's lists and libraries (XWiki 2.1 links)."""
    site_ref = space_reference(site_spaces_from_dir(site_dir))

    def names(sub):
        path = os.path.join(site_dir, sub)
        if not os.path.isdir(path):
            return []
        return sorted(
            n for n in os.listdir(path) if os.path.isdir(os.path.join(path, n))
        )

    def ref_part(name):
        return name.replace("\\", "\\\\").replace(".", "\\.")

    lines = [
        "Les pages web de ce site SharePoint n'ont pas été extraites : "
        "cette page liste son contenu migré.",
        "",
    ]
    libraries = names("documents")
    if libraries:
        lines += ["== Documents ==", ""]
        lines += [
            f"* [[{lib}>>{site_ref}.Documents.{ref_part(lib)}.WebHome]]"
            for lib in libraries
        ]
        lines.append("")
    lists = names("lists")
    if lists:
        lines += ["== Listes ==", ""]
        lines += [f"* [[{t}>>{site_ref}.{slugify(t)}.WebHome]]" for t in lists]
        lines.append("")
    children = child_sites(site_dir)
    if children:
        lines += ["== Sous-sites ==", ""]
        lines += [
            f"* [[{title}>>{space_reference(site_spaces_from_dir(os.path.join(os.path.dirname(os.path.abspath(site_dir)), child)))}.WebHome]]"
            for title, child in children
        ]
    if not (libraries or lists or children):
        lines.append("Aucun contenu extrait pour ce site.")
    spaces = site_spaces_from_dir(site_dir)
    return (
        spaces,
        "WebHome",
        build_document_xml(spaces, "WebHome", site_title, "\n".join(lines), []),
    )


def build_page(
    site_dir, pages_dir, page, field, path, inventory, spaces, name, stats, title=None
):
    with open(path, encoding="utf-8") as f:
        body = f.read()
    entry = inventory.get(page, {})
    titles = [w.get("title") or "(sans titre)" for w in entry.get("web_parts", [])]
    title = title or entry.get("title") or page[: -len(".aspx")]
    meta = history_meta(pages_dir, page)
    rendered = render_list_views(site_dir, titles, stats)
    attachments = []
    try:
        content = convert_wikifield(body, titles, rendered)
        status = "ok"
    except ValueError:
        stats["pages_not_converted"] += 1
        content = (
            '<div class="sp-page"><p><strong>Page SharePoint non convertie'
            "</strong> : le HTML d'origine est joint à cette page.</p></div>"
        )
        attachments.append(
            {
                "filename": os.path.basename(path),
                "mimetype": "text/html",
                "revisions": [
                    {
                        "version": "1.1",
                        "author": "XWiki.Admin",
                        "date": meta.get("modified") or datetime.now(timezone.utc),
                        "comment": "HTML d'origine SharePoint",
                        "content": body.encode("utf-8"),
                    }
                ],
            }
        )
        status = "NOT CONVERTED, original HTML attached"
    stats["web_parts"] += len(titles)
    stats["views_rendered"] += len(rendered)
    print(
        f"  {page} ({field}) -> {'.'.join(spaces + [name])}: {status}, "
        f"{len(titles)} web part(s), {len(rendered)} rendered, "
        f"history {'yes' if meta else 'no'}"
    )
    xml = build_document_xml(
        spaces, name, title, content, attachments, syntax="xhtml/1.0", **meta
    )
    return spaces, name, xml


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root_name")
    parser.add_argument("site_slug")
    args = parser.parse_args()

    output_dir = OUTPUT_DIR
    site_dir = os.path.join(output_dir, "extraction", args.root_name, args.site_slug)
    pages_dir = os.path.join(site_dir, "pages")
    content_dir = os.path.join(pages_dir, "content")
    with open(os.path.join(site_dir, "site_metadata.json"), encoding="utf-8") as f:
        site_title = json.load(f).get("Title") or args.site_slug
    out_dir = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "out",
        f"{args.root_name}_{args.site_slug}",
    )
    if not os.path.isdir(content_dir):
        # Pages not extracted for this site: a minimal home page listing its
        # lists and libraries.
        os.makedirs(out_dir, exist_ok=True)
        out = os.path.join(out_dir, "pages.xar")
        write_xar(
            out,
            f"SharePoint {args.root_name}/{args.site_slug} pages",
            [fallback_home(site_dir, args.root_name, args.site_slug, site_title)],
        )
        print(f"No pages/content (pages not extracted): minimal home page in {out}")
        return

    bodies = page_bodies(content_dir)
    inventory = load_inventory(pages_dir)
    home = next((p for p in HOME_CANDIDATES if p in bodies), None)
    site_space = site_spaces_from_dir(site_dir)
    pages_space = site_space + ["Pages"]
    stats = {
        "flattened": Counter(),
        "bad_dates": Counter(),
        "pages_not_converted": 0,
        "web_parts": 0,
        "views_rendered": 0,
    }

    pages = []
    for page, (field, path) in sorted(bodies.items()):
        if page == home:
            # Site title on the home page, as xar_generator does.
            spaces, name, title = site_space, "WebHome", site_title
        else:
            spaces, name, title = pages_space, page[: -len(".aspx")], None
        pages.append(
            build_page(
                site_dir,
                pages_dir,
                page,
                field,
                path,
                inventory,
                spaces,
                name,
                stats,
                title,
            )
        )

    index = "\n".join(
        f"* [[{n}>>{'.'.join(s + [n])}]]" for s, n, _ in pages if s == pages_space
    )
    pages.append(
        (
            pages_space,
            "WebHome",
            build_document_xml(
                pages_space,
                "WebHome",
                "Pages",
                "Pages migrées du site SharePoint.\n\n" + index,
                [],
            ),
        )
    )

    if home is None:  # pages extracted but none is the home page
        pages.insert(
            0, fallback_home(site_dir, args.root_name, args.site_slug, site_title)
        )
    without_content = sorted(set(inventory) - set(bodies))
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "pages.xar")
    write_xar(out, f"SharePoint {args.root_name}/{args.site_slug} pages", pages)
    print(
        f"\n{len(bodies)} page(s) with content, home: {home or 'none found'}, "
        f"{stats['pages_not_converted']} not converted, "
        f"{stats['views_rendered']}/{stats['web_parts']} web parts rendered as tables"
    )
    if without_content:
        print(f"In pages_inventory.json without a content file: {without_content}")
    print(f"Generated: {out}")


if __name__ == "__main__":
    main()
