"""
Generate XARs for every list of an extracted SharePoint site, with
list_app_generator.build_list_app, under <ROOT_SPACE>.<root>.<site>.<slugify(list)>.

Every list is generated, empty or technical lists included. Per list:
    <out>/<slug(list)>_app.xar              class, sheet, template, home page
    <out>/<slug(list)>_entries_NN.xar       entries, --chunk pages per XAR

Differences with list_app_generator.py's main():
  - Default view built from the data: Title first, then every column that
    has at least one value in items.json, in schema order, minus
    SYSTEM_FIELDS. The view is recorded in <out>/views.json.
  - Dict values (person, lookup, URL...) become their display text (keys
    tried: DISPLAY_KEYS), lists are joined with "; ". Every flattening is
    counted.
  - Dates not in the "%Y-%m-%dT%H:%M:%SZ" format are dropped from the entry
    and counted.
  - Item attachments found as lists/<list>/attachments/<ID>/<file> are added
    to the entry page (current version only, author XWiki.Admin, date of the
    item's last modification). Other files under attachments/ are counted as
    not placed.

Only list names and counts are printed, never values.

Usage:
    python3 site_lists_to_xar.py <root> <site>
    python3 site_lists_to_xar.py <root> <site> --chunk 300 --only "Tâches"
"""

import argparse
import json
import mimetypes
import os
import sys
from collections import Counter
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import OUTPUT_DIR  # noqa: E402
from site_layout import site_spaces_from_dir  # noqa: E402
import list_app_generator as lag  # noqa: E402
from xar_generator import build_attachment_xml, write_xar  # noqa: E402

SP_DATE = "%Y-%m-%dT%H:%M:%SZ"
SYSTEM_FIELDS = {
    "ID",
    "ContentType",
    "ContentTypeId",
    "Attachments",
    "Edit",
    "DocIcon",
    "SelectTitle",
    "FolderChildCount",
    "ItemChildCount",
    "AppAuthor",
    "AppEditor",
    "GUID",
    "UniqueId",
    "FileRef",
    "FileDirRef",
    "FSObjType",
    "PermMask",
    "WorkflowVersion",
    "WorkflowInstanceID",
    "_UIVersionString",
    "_UIVersion",
    "_ModerationStatus",
    "_ModerationComments",
    "owshiddenversion",
    "ServerRedirectedEmbedUri",
    "ServerRedirectedEmbedUrl",
    "OData__UIVersionString",
    "EditorId",
    "AuthorId",
}
DISPLAY_KEYS = ("Title", "title", "LookupValue", "lookup_value", "Description", "Url")


def flatten(value, stats, column):
    if isinstance(value, dict):
        stats["flattened"][column] += 1
        url = value.get("Url")
        if url:
            # Hyperlink column: keep the target, not only the description.
            label = value.get("Description")
            return f"{label} ({url})" if label and label != url else str(url)
        for key in DISPLAY_KEYS:
            if value.get(key):
                return str(value[key])
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        stats["flattened"][column] += 1
        return "; ".join(
            str(flatten(v, stats, column)) for v in value if v not in (None, "")
        )
    return value


def prepare_items(items, schema, stats):
    """Copy of items with flattened values and invalid dates removed."""
    prepared = []
    for item in items:
        clean = {}
        for key, value in item.items():
            value = flatten(value, stats, key)
            if (
                schema.get(key, {}).get("type") == "DateTime"
                and value not in (None, "")
                and key not in ("Created", "Modified")
            ):
                try:
                    datetime.strptime(str(value), SP_DATE)
                except ValueError:
                    stats["bad_dates"][key] += 1
                    continue
            clean[key] = value
        prepared.append(clean)
    return prepared


def default_view(schema, items):
    used = {k for item in items for k, v in item.items() if v not in (None, "")}
    fields = ["LinkTitle"] if "Title" in schema else []
    for internal in schema:
        if internal in lag.TITLE_FIELDS or internal in SYSTEM_FIELDS:
            continue
        if internal.startswith("_") or internal.startswith("OData_"):
            continue
        if internal in used:
            fields.append(internal)
    return {"fields": fields, "row_limit": 50}


def item_attachments(list_dir, stats):
    """{item ID (str): [(filename, path)]} from attachments/<ID>/<file>."""
    root = os.path.join(list_dir, "attachments")
    found = {}
    if not os.path.isdir(root):
        return found
    for dirpath, _, filenames in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        for name in filenames:
            parts = rel.split(os.sep)
            if len(parts) == 1 and parts[0].isdigit():
                found.setdefault(parts[0], []).append(
                    (name, os.path.join(dirpath, name))
                )
            else:
                stats["attachments_not_placed"] += 1
    return found


def attachment_dict(filename, path, date):
    with open(path, "rb") as f:
        content = f.read()
    return {
        "filename": filename,
        "mimetype": mimetypes.guess_type(path)[0] or "application/octet-stream",
        "revisions": [
            {
                "version": "1.1",
                "author": lag.AUTHOR,
                "date": date,
                "comment": "Pièce jointe SharePoint (version courante)",
                "content": content,
            }
        ],
    }


def add_attachments(entry_pages, attachments, items, stats):
    by_id = {str(item.get("ID")): item for item in items}
    out = []
    for spaces, page, xml in entry_pages:
        item_id = spaces[-1][len("item-") :]
        files = attachments.get(item_id)
        if files:
            modified = lag.parse_sp_datetime(by_id[item_id].get("Modified"))
            date = modified or datetime.now(timezone.utc)
            extra = "\n".join(
                build_attachment_xml(attachment_dict(n, p, date)) for n, p in files
            )
            xml = xml.replace("</xwikidoc>\n", f"{extra}\n</xwikidoc>\n")
            stats["attachments_placed"] += len(files)
        out.append((spaces, page, xml))
    return out


def run_list(site_dir, root, slug, list_title, out_dir, chunk, views_log):
    list_dir = os.path.join(site_dir, "lists", list_title)
    stats = {
        "flattened": Counter(),
        "bad_dates": Counter(),
        "attachments_placed": 0,
        "attachments_not_placed": 0,
    }
    schema = lag_load_schema(list_dir)
    with open(os.path.join(list_dir, "items.json"), encoding="utf-8") as f:
        raw_items = sorted(json.load(f), key=lambda i: i.get("ID") or 0)
    items = prepare_items(raw_items, schema, stats)
    view = default_view(schema, items)
    views_log[list_title] = view

    app = lag.slugify(list_title)
    spaces = site_spaces_from_dir(site_dir) + [app]
    pages, fields = lag.build_list_app(spaces, list_title, schema, items, view)
    app_pages = pages[: lag.APP_PAGE_COUNT]
    entry_pages = add_attachments(
        pages[lag.APP_PAGE_COUNT :], item_attachments(list_dir, stats), items, stats
    )

    write_xar(
        os.path.join(out_dir, f"{app}_app.xar"), f"{slug} {list_title} app", app_pages
    )
    n_xars = 1
    for start in range(0, len(entry_pages), chunk):
        number = start // chunk + 1
        write_xar(
            os.path.join(out_dir, f"{app}_entries_{number:02d}.xar"),
            f"{slug} {list_title} {number}",
            entry_pages[start : start + chunk],
        )
        n_xars += 1

    kinds = Counter(field["kind"] for field in fields)
    print(
        f"{list_title} -> {'.'.join(spaces)}: {len(raw_items)} items, "
        f"{len(view['fields'])} columns {dict(kinds)}, {n_xars} XAR(s), "
        f"attachments {stats['attachments_placed']} placed / "
        f"{stats['attachments_not_placed']} not placed"
    )
    for column, c in stats["flattened"].most_common():
        print(f"    flattened {column}: {c}")
    for column, c in stats["bad_dates"].most_common():
        print(f"    date dropped (unexpected format) {column}: {c}")
    return len(raw_items), stats


def lag_load_schema(list_dir):
    with open(os.path.join(list_dir, "_schema_columns.json"), encoding="utf-8") as f:
        return {column["internal_name"]: column for column in json.load(f)}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root_name")
    parser.add_argument("site_slug")
    parser.add_argument("--chunk", type=int, default=500, help="entry pages per XAR")
    parser.add_argument("--only", nargs="*", help="list titles to generate")
    parser.add_argument("--author", default=lag.AUTHOR)
    args = parser.parse_args()
    lag.AUTHOR = args.author

    output_dir = OUTPUT_DIR
    site_dir = os.path.join(output_dir, "extraction", args.root_name, args.site_slug)
    lists_root = os.path.join(site_dir, "lists")
    if not os.path.isdir(lists_root):
        print(f"No lists/ in {site_dir}: no list XAR.")
        return
    out_dir = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "out",
        f"{args.root_name}_{args.site_slug}",
        "lists",
    )
    os.makedirs(out_dir, exist_ok=True)

    titles = sorted(
        d for d in os.listdir(lists_root) if os.path.isdir(os.path.join(lists_root, d))
    )
    if args.only:
        titles = [t for t in titles if t in set(args.only)]

    slugs = Counter(lag.slugify(t) for t in titles)
    clashes = [s for s, c in slugs.items() if c > 1]
    if clashes:
        sys.exit(f"[ERROR] several lists share the same XWiki name: {clashes}")

    views_log, total_items, failed = {}, 0, []
    for title in titles:
        try:
            n, _ = run_list(
                site_dir,
                args.root_name,
                args.site_slug,
                title,
                out_dir,
                args.chunk,
                views_log,
            )
            total_items += n
        except Exception as exc:  # report and keep going with the other lists
            failed.append(title)
            print(f"{title}: FAILED ({type(exc).__name__}: {exc})")

    with open(os.path.join(out_dir, "views.json"), "w", encoding="utf-8") as f:
        json.dump(views_log, f, ensure_ascii=False, indent=2)
    print(
        f"\n{len(titles) - len(failed)}/{len(titles)} lists generated, "
        f"{total_items} items, XARs in {out_dir}"
    )
    if failed:
        print(f"Failed: {failed}")
        sys.exit(1)


if __name__ == "__main__":
    main()
