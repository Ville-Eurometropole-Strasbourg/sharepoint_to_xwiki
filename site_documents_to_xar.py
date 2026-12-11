"""
Generate the document libraries of an extracted SharePoint site as XARs,
one page per file, with the SharePoint version history of each file.

Layout:
    <ROOT_SPACE>.<root>.<site>.Documents.<library>.WebHome   library index
    <ROOT_SPACE>.<root>.<site>.Documents.<library>.<file>    one page per file,
                                                         the file attached

XARs, in <out>/documents/:
    <library>_00_index.xar        the library index page
    <library>_NN.xar              file pages, packed up to --max-mb each
A file bigger than --max-mb on its own gets a XAR of its own (reported).
Sizes are planned from the bytes on disk (current file + downloaded old
versions); the real XAR size is printed after writing.

Every library and every downloaded file is included. A file whose history
cannot be read is kept with its current version only, and the reason is
counted. Version files come from download_versions.py
(<file>.history/<label><ext>).

Only library names, counts and sizes are printed.

Usage:
    python3 site_documents_to_xar.py <root> <site>
    python3 site_documents_to_xar.py <root> <site> --max-mb 200 --only "Shared Documents"
"""

import argparse
import glob
import json
import mimetypes
import os
import re
import shutil
import sys
import zipfile
from collections import Counter
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import DISPLAY_TZ, OUTPUT_DIR  # noqa: E402
from site_layout import site_spaces_from_dir  # noqa: E402
from push_doc_to_xwiki import build_attachment_names  # noqa: E402
from xar_generator import (  # noqa: E402
    build_attachment_xml,
    build_document_xml,
    build_package_xml,
    build_site_attachment,
    parse_sp_date,
    space_ref,
    xwiki_author,
)

PAGE_UNSAFE = re.compile(r"[.\\/:]")


def library_files(library_dir):
    """(files [(relative_path, local_path)], missing count)."""
    files, missing = [], 0
    for meta_path in sorted(
        glob.glob(os.path.join(library_dir, "**", "*.meta.json"), recursive=True)
    ):
        local_path = meta_path[: -len(".meta.json")]
        if not os.path.exists(local_path):
            missing += 1
            continue
        files.append((os.path.relpath(local_path, library_dir), local_path))
    return files, missing


def disk_size(local_path):
    """Current file + downloaded old versions, in bytes."""
    size = os.path.getsize(local_path)
    history = local_path + ".history"
    if os.path.isdir(history):
        size += sum(
            os.path.getsize(os.path.join(history, n)) for n in os.listdir(history)
        )
    return size


def page_names(entries):
    """Unique XWiki page name per attachment ('.' and separators -> '_')."""
    taken, names = set(), {}
    for attachment_name, _, _ in sorted(entries):
        base = PAGE_UNSAFE.sub("_", attachment_name) or "fichier"
        name, n = base, 2
        while name.lower() in taken or name == "WebHome":
            name, n = f"{base}_{n}", n + 1
        taken.add(name.lower())
        names[attachment_name] = name
    return names


def history_reason(exc):
    if isinstance(exc, FileNotFoundError) and ".history" in str(exc.filename or ""):
        return "old version binary not downloaded"
    if isinstance(exc, KeyError):
        return f"versions.json without key {exc}"
    return type(exc).__name__


def current_only_attachment(attachment_name, local_path, now):
    """Current version only; author/date from versions.json when readable."""
    author, date = "XWiki.Admin", now
    try:
        with open(local_path + ".versions.json", encoding="utf-8") as f:
            current = json.load(f)["current"]
        author = xwiki_author(current.get("author"))
        date = parse_sp_date(current["modified"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    with open(local_path, "rb") as f:
        content = f.read()
    return {
        "filename": attachment_name,
        "mimetype": mimetypes.guess_type(local_path)[0] or "application/octet-stream",
        "revisions": [
            {
                "version": "1.0",
                "author": author,
                "date": date,
                "comment": "Import SharePoint (historique non repris)",
                "content": content,
            }
        ],
    }


def sp_datetime(value):
    """SharePoint REST date ('2014-08-29T10:00:00Z') to an aware datetime."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def file_meta(local_path):
    """Created/Modified/Author/Editor added by enrich_file_meta.py, if any."""
    try:
        with open(local_path + ".meta.json", encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        return {}

    def who(key):
        value = meta.get(key) or {}
        if value.get("login_name") or value.get("title"):
            return xwiki_author(value)
        return None

    return {
        "created": sp_datetime(meta.get("Created")),
        "modified": sp_datetime(meta.get("Modified")),
        "author": who("Author"),
        "editor": who("Editor"),
    }


def person_names(local_path):
    """{XWiki user reference: display name} from .meta.json and .versions.json."""
    names = {}

    def add(person):
        if isinstance(person, dict) and person.get("title"):
            names[xwiki_author(person)] = person["title"]

    for suffix in (".meta.json", ".versions.json"):
        try:
            with open(local_path + suffix, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        add(data.get("Author"))
        add(data.get("Editor"))
        for h in data.get("history") or []:
            add(h.get("author"))
        add((data.get("current") or {}).get("author"))
    return names


def verbatim(text):
    """Inline XWiki 2.1 verbatim."""
    return "{{{" + str(text).replace("}}}", "} } }") + "}}}"


def local_time(dt):
    return dt.astimezone(DISPLAY_TZ).strftime("%d/%m/%Y %H:%M")


def file_page_content(attachment_name, location, created, modified, n_versions):
    """Download link + origin table, XWiki 2.1 syntax."""
    ref = attachment_name.replace("\\", "\\\\").replace("@", "\\@")
    (created_by, created_at), (modified_by, modified_at) = created, modified
    return "\n".join(
        [
            f"[[Télécharger {verbatim(attachment_name)}>>attach:{ref}]]",
            "",
            f"|=Emplacement d'origine (SharePoint)|{verbatim(location)}",
            f"|=Créé par|{verbatim(created_by)}, le {local_time(created_at)}",
            f"|=Modifié par|{verbatim(modified_by)}, le {local_time(modified_at)}",
            f"|=Versions|{n_versions} (historique : onglet Pièces jointes)",
        ]
    )


def plan_chunks(items, max_bytes):
    """Greedy packing of (size, ...) items, in order, into lists <= max_bytes."""
    chunks, current, total = [], [], 0
    for item in items:
        size = item[0]
        if current and total + size > max_bytes:
            chunks.append(current)
            current, total = [], 0
        current.append(item)
        total += size
    if current:
        chunks.append(current)
    return chunks


def write_file_pages_xar(out_path, name, lib_spaces, chunk, relpaths, now, stats):
    """One XAR with one page per file; XML streamed page by page."""
    refs = [f"{space_ref(lib_spaces)}.{page}" for _, _, page, _ in chunk]
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        zf.writestr("package.xml", build_package_xml(name, refs))
        for _, attachment_name, page, local_path in chunk:
            try:
                att = build_site_attachment(attachment_name, local_path, now)
            except (OSError, ValueError, KeyError) as exc:
                stats["history_dropped"][history_reason(exc)] += 1
                att = current_only_attachment(attachment_name, local_path, now)
            meta = file_meta(local_path)
            if not os.path.exists(local_path + ".versions.json"):
                # No history: author/date from .meta.json, else XWiki.Admin and now.
                rev = att["revisions"][-1]
                if meta.get("editor") and meta.get("modified"):
                    rev["author"], rev["date"] = meta["editor"], meta["modified"]
                    rev["comment"] = "Import SharePoint"
                    stats["dates_from_meta"] += 1
                else:
                    stats["no_author_date"] += 1
            dates = [r["date"] for r in att["revisions"]]
            creator = meta.get("author") or att["revisions"][0]["author"]
            created = meta.get("created") or min(dates)
            names = person_names(local_path)
            last = att["revisions"][-1]

            def shown(ref):  # display name, else the login without "XWiki."
                return names.get(ref) or ref.split(".", 1)[-1]

            content = file_page_content(
                attachment_name,
                f"{lib_spaces[-1]} / {relpaths[attachment_name]}",
                (shown(creator), min(created, min(dates))),
                (shown(last["author"]), last["date"]),
                len(att["revisions"]),
            )
            doc = build_document_xml(
                lib_spaces,
                page,
                attachment_name,
                content,
                [],
                creator=creator,
                author=att["revisions"][-1]["author"],
                created=min(created, min(dates)),
                modified=max(dates),
            )
            head, tail = doc.rsplit("</xwikidoc>", 1)
            with zf.open(
                "/".join(lib_spaces + [page]) + ".xml", "w", force_zip64=True
            ) as f:
                f.write(head.encode("utf-8"))
                f.write(build_attachment_xml(att).encode("utf-8"))
                f.write(("\n</xwikidoc>" + tail).encode("utf-8"))
            stats["files"] += 1


def write_index_xar(out_path, lib_spaces, library, site_title, root, slug, pages, now):
    links = "\n".join(
        f"* [[{title}>>{space_ref(lib_spaces)}.{page}]]" for title, page in pages
    )
    content = (
        f"Bibliothèque **{library}** du site SharePoint **{site_title}** "
        f"({root}/{slug}) : {len(pages)} fichier(s), une page par fichier.\n\n" + links
    )
    doc = build_document_xml(lib_spaces, "WebHome", library, content, [], created=now)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "package.xml",
            build_package_xml(
                f"SharePoint {root}/{slug} {library} index",
                [f"{space_ref(lib_spaces)}.WebHome"],
            ),
        )
        zf.writestr("/".join(lib_spaces + ["WebHome"]) + ".xml", doc)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root_name")
    parser.add_argument("site_slug")
    parser.add_argument("--only", nargs="*", help="library titles to generate")
    parser.add_argument("--max-mb", type=float, default=100.0)
    args = parser.parse_args()

    output_dir = OUTPUT_DIR
    site_dir = os.path.join(output_dir, "extraction", args.root_name, args.site_slug)
    documents_dir = os.path.join(site_dir, "documents")
    if not os.path.isdir(documents_dir):
        print(f"No documents/ in {site_dir}: no document XAR.")
        return
    with open(os.path.join(site_dir, "site_metadata.json"), encoding="utf-8") as f:
        site_title = json.load(f).get("Title") or args.site_slug

    out_dir = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "out",
        f"{args.root_name}_{args.site_slug}",
        "documents",
    )
    libraries = sorted(
        d
        for d in os.listdir(documents_dir)
        if os.path.isdir(os.path.join(documents_dir, d))
    )
    if args.only:
        libraries = [lib for lib in libraries if lib in set(args.only)]
        os.makedirs(out_dir, exist_ok=True)
        for lib in libraries:  # remove only the regenerated libraries' XARs
            for old in glob.glob(os.path.join(out_dir, glob.escape(lib) + "_*.xar")):
                os.remove(old)
    else:
        shutil.rmtree(out_dir, ignore_errors=True)
        os.makedirs(out_dir)

    now = datetime.now(timezone.utc)
    max_bytes = int(args.max_mb * 1e6)
    stats = {
        "files": 0,
        "history_dropped": Counter(),
        "dates_from_meta": 0,
        "no_author_date": 0,
    }
    total_missing, oversized, n_xars = 0, [], 0

    for library in libraries:
        files, missing = library_files(os.path.join(documents_dir, library))
        total_missing += missing
        if not files:
            print(f"{library}: no downloaded file ({missing} missing), no XAR")
            continue
        entries = build_attachment_names(files)
        names = page_names(entries)
        relpaths = {a: r for a, r, _ in entries}
        lib_spaces = site_spaces_from_dir(site_dir) + ["Documents", library]

        items = [
            (disk_size(local), attachment, names[attachment], local)
            for attachment, _, local in sorted(entries)
        ]
        oversized += [(library, a) for size, a, _, _ in items if size > max_bytes]
        chunks = plan_chunks(items, max_bytes)

        write_index_xar(
            os.path.join(out_dir, f"{library}_00_index.xar"),
            lib_spaces,
            library,
            site_title,
            args.root_name,
            args.site_slug,
            [(a, names[a]) for _, a, _, _ in items],
            now,
        )
        sizes = []
        for number, chunk in enumerate(chunks, start=1):
            path = os.path.join(out_dir, f"{library}_{number:02d}.xar")
            write_file_pages_xar(
                path,
                f"SharePoint {args.root_name}/{args.site_slug} {library} {number}",
                lib_spaces,
                chunk,
                relpaths,
                now,
                stats,
            )
            sizes.append(os.path.getsize(path) / 1e6)
        n_xars += 1 + len(chunks)
        print(
            f"{library}: {len(files)} file(s), {missing} not downloaded, "
            f"{len(chunks)} XAR(s) + index, largest {max(sizes):.1f} MB"
        )

    print(
        f"\n{stats['files']} file page(s), {n_xars} XAR(s) in {out_dir}, "
        f"{total_missing} not downloaded"
    )
    print(
        f"  files without history: {stats['dates_from_meta']} with author/date "
        f"from .meta.json, {stats['no_author_date']} left as XWiki.Admin / now "
        f"(run enrich_file_meta.py)"
    )
    for reason, c in stats["history_dropped"].most_common():
        print(f"  history dropped ({reason}): {c}")
    for library, attachment in oversized:
        print(f"  alone above {args.max_mb:.0f} MB: {library} / {attachment}")


if __name__ == "__main__":
    main()
