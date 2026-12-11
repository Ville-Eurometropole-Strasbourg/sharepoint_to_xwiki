#!/usr/bin/env python3
"""
Build an XWiki .xar package that keeps the attachment version history
(author, date and content of each revision), which the REST API cannot set.

Modes:
  - test: 1 page, 1 attachment, 3 synthetic revisions.
  - site: an extracted site, from .meta.json, .versions.json, current files
    and old version binaries (<file>.history/<label><ext>).

Site mode:
  - Author = XWiki.<AD login>, or XWiki.Inconnu_<display name> without one.
  - SharePoint dates are read as UTC.
  - The home page is the current version only; configured list views are
    rendered, other web parts become a marker.

Usage:
    python3 xar_generator.py test
    python3 xar_generator.py site <root> <site>
"""

import argparse
import base64
import glob
import json
import mimetypes
import os
import sys
import zipfile
from datetime import datetime, timezone

POC_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, POC_DIR)
from config import OUTPUT_DIR, ROOT_SPACE  # noqa: E402
from push_doc_to_xwiki import (  # noqa: E402
    DEFAULT_SKIP_LIBRARIES,
    build_attachment_names,
)
from page_converter import convert_wikifield  # noqa: E402
from list_view_renderer import render_configured_views  # noqa: E402

TEST_SPACE = "TestVersioning"
TEST_PAGE = "PageTest3"

TEST_REVISIONS = [
    {
        "version": "1.1",
        "author": "XWiki.Admin",
        "date": datetime(2022, 3, 10, 9, 15, 0, tzinfo=timezone.utc),
        "comment": "Version initiale (simulation import SharePoint v1)",
        "content": b"Contenu de la version 1.1 - document initial SharePoint.\n",
    },
    {
        "version": "1.2",
        "author": "XWiki.UtilisateurInconnuTest",  # not an XWiki user
        "date": datetime(2023, 6, 2, 14, 30, 0, tzinfo=timezone.utc),
        "comment": "Revision intermediaire (auteur sans fiche XWiki, test expres)",
        "content": b"Contenu de la version 1.2 - modification intermediaire.\n",
    },
    {
        "version": "1.3",
        "author": "XWiki.AuteurActuelTest",
        "date": datetime(2024, 11, 20, 8, 0, 0, tzinfo=timezone.utc),
        "comment": "Version finale (etat actuel au moment de la migration) - test 2, auteur different",
        "content": b"Contenu de la version 1.3 - version finale - test 2.\n",
    },
]


def epoch_millis(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def xml_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def space_ref(spaces: list) -> str:
    return ".".join(s.replace("\\", "\\\\").replace(".", "\\.") for s in spaces)


def build_revision_xml(rev: dict, is_current: bool) -> str:
    """The current revision uses <contentAlias/>; past revisions carry their
    full content in base64."""
    if is_current:
        content_el = "<contentAlias/>"
    else:
        b64 = base64.b64encode(rev["content"]).decode("ascii")
        content_el = f"<content>{b64}</content>"

    return f"""      <revision>
        <author>{xml_escape(rev['author'])}</author>
        <date>{epoch_millis(rev['date'])}</date>
        <version>{rev['version']}</version>
        <comment>{xml_escape(rev['comment'])}</comment>
        {content_el}
      </revision>"""


def build_attachment_xml(att: dict) -> str:
    """att = {filename, mimetype, revisions}, revisions oldest first, the last
    one current; a revision = {version, author, date, comment, content}."""
    current = att["revisions"][-1]
    current_b64 = base64.b64encode(current["content"]).decode("ascii")
    revisions_xml = "\n".join(
        build_revision_xml(rev, is_current=(rev is current)) for rev in att["revisions"]
    )
    return f"""  <attachment>
    <filename>{xml_escape(att['filename'])}</filename>
    <mimetype>{att['mimetype']}</mimetype>
    <author>{xml_escape(current['author'])}</author>
    <date>{epoch_millis(current['date'])}</date>
    <version>{current['version']}</version>
    <comment>{xml_escape(current['comment'])}</comment>
    <content>{current_b64}</content>
    <filesize>{len(current['content'])}</filesize>
    <revisions>
{revisions_xml}
    </revisions>
  </attachment>"""


def build_document_xml(
    spaces: list,
    page: str,
    title: str,
    content: str,
    attachments: list,
    syntax: str = "xwiki/2.1",
    creator: str = "XWiki.Admin",
    author: str = "XWiki.Admin",
    created: datetime = None,
    modified: datetime = None,
) -> str:
    dates = [rev["date"] for att in attachments for rev in att["revisions"]]
    if created is None:
        created = min(dates) if dates else datetime.now(timezone.utc)
    if modified is None:
        modified = created
    creation_date = epoch_millis(created)
    modification_date = epoch_millis(modified)
    attachments_xml = "\n".join(build_attachment_xml(att) for att in attachments)
    web = space_ref(spaces)

    return f"""<?xml version='1.1' encoding='UTF-8'?>
<xwikidoc version="1.5" reference="{xml_escape(web)}.{xml_escape(page)}" locale="">
  <web>{xml_escape(web)}</web>
  <name>{xml_escape(page)}</name>
  <language/>
  <defaultLanguage>fr</defaultLanguage>
  <translation>0</translation>
  <creator>{xml_escape(creator)}</creator>
  <creationDate>{creation_date}</creationDate>
  <parent/>
  <author>{xml_escape(author)}</author>
  <customClass/>
  <contentAuthor>{xml_escape(author)}</contentAuthor>
  <date>{modification_date}</date>
  <contentUpdateDate>{modification_date}</contentUpdateDate>
  <version>1.1</version>
  <title>{xml_escape(title)}</title>
  <defaultTemplate/>
  <comment>Page generee par xar_generator.py</comment>
  <minorEdit>false</minorEdit>
  <syntaxId>{syntax}</syntaxId>
  <hidden>false</hidden>
  <content>{xml_escape(content)}</content>
{attachments_xml}
</xwikidoc>
"""


def build_package_xml(name: str, page_refs: list) -> str:
    # preserveVersion + backupPack: keep the provided history and authors.
    files_xml = "\n".join(
        f'    <file defaultAction="0" language="">{xml_escape(ref)}</file>'
        for ref in page_refs
    )
    return f"""<?xml version='1.0' encoding='UTF-8'?>
<package>
  <infos>
    <name>{xml_escape(name)}</name>
    <description>XAR genere par xar_generator.py (historique des pieces jointes avec auteur/date par revision)</description>
    <licence></licence>
    <author>XWiki.Admin</author>
    <version>1.0</version>
    <backupPack>true</backupPack>
    <preserveVersion>true</preserveVersion>
  </infos>
  <files>
{files_xml}
  </files>
</package>
"""


def write_xar(out_path: str, name: str, pages: list):
    """pages: list of (spaces, page, document_xml)."""
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "package.xml",
            build_package_xml(name, [f"{space_ref(s)}.{p}" for s, p, _ in pages]),
        )
        for spaces, page, document_xml in pages:
            zf.writestr("/".join(spaces + [page]) + ".xml", document_xml)


def xwiki_author(author: dict) -> str:
    login = (author or {}).get("login_name")
    if login:
        return "XWiki." + login.split("|")[-1].split("\\")[-1]
    title = (author or {}).get("title")
    if title:
        return "XWiki.Inconnu_" + "".join(c for c in title if c.isalnum())
    return "XWiki.Inconnu"


def parse_sp_date(value: str) -> datetime:
    """'2021-01-15 15:40:20' (str() of a SharePoint datetime), read as UTC."""
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def build_site_attachment(attachment_name: str, local_path: str, now: datetime) -> dict:
    mimetype = mimetypes.guess_type(local_path)[0] or "application/octet-stream"
    versions_path = local_path + ".versions.json"
    if not os.path.exists(versions_path):
        # No history: .meta.json has neither author nor date.
        rev = {
            "version": "1.0",
            "author": "XWiki.Admin",
            "date": now,
            "comment": "Import SharePoint (auteur et date d'origine inconnus)",
            "content": read_bytes(local_path),
        }
        return {"filename": attachment_name, "mimetype": mimetype, "revisions": [rev]}

    with open(versions_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    ext = os.path.splitext(local_path)[1]
    revisions = []
    for h in data["history"]:
        revisions.append(
            {
                "version": h["label"],
                "author": xwiki_author(h["author"]),
                "date": parse_sp_date(h["created"]),
                "comment": h.get("comment") or "",
                "content": read_bytes(
                    os.path.join(local_path + ".history", f"{h['label']}{ext}")
                ),
            }
        )
    cur = data["current"]
    revisions.append(
        {
            "version": cur["label"],
            "author": xwiki_author(cur["author"]),
            "date": parse_sp_date(cur["modified"]),
            "comment": "",
            "content": read_bytes(local_path),
        }
    )
    return {"filename": attachment_name, "mimetype": mimetype, "revisions": revisions}


def build_home_page(site_dir: str, root_name: str, site_slug: str, site_title: str):
    """(spaces, page, document_xml) for the site home page, or None if not extracted."""
    pages_dir = os.path.join(site_dir, "pages")
    body_path = os.path.join(pages_dir, "content", "Accueil.aspx.WikiField.html")
    if not os.path.exists(body_path):
        return None
    with open(body_path, "r", encoding="utf-8") as f:
        body = f.read()

    titles = []
    inventory_path = os.path.join(pages_dir, "pages_inventory.json")
    if os.path.exists(inventory_path):
        with open(inventory_path, "r", encoding="utf-8") as f:
            inventory = json.load(f)
        for p in inventory["pages"]:
            if p["name"] == "Accueil.aspx":
                titles = [w.get("title") or "(sans titre)" for w in p["web_parts"]]

    meta = {}
    history_path = os.path.join(pages_dir, "history", "Accueil.aspx", "history.json")
    if os.path.exists(history_path):
        with open(history_path, "r", encoding="utf-8") as f:
            versions = json.load(f)["versions"]
        first, last = versions[0], versions[-1]
        meta = {
            "creator": xwiki_author(first["author"]),
            "author": xwiki_author(last["author"]),
            "created": parse_sp_date(first["date"]),
            "modified": parse_sp_date(last["date"]),
        }

    rendered = render_configured_views(site_dir, titles)
    content = convert_wikifield(body, titles, rendered)
    print(
        f"  WebHome : {len(content)} caractères, "
        f"{len(rendered)} vue(s) rendue(s), "
        f"{len(titles) - len(rendered)} web part(s) remplacée(s) par un repère"
    )
    spaces = [ROOT_SPACE, root_name, site_slug]
    xml = build_document_xml(
        spaces, "WebHome", site_title, content, [], syntax="xhtml/1.0", **meta
    )
    return spaces, "WebHome", xml


def run_site(root_name: str, site_slug: str):
    output_dir = OUTPUT_DIR
    site_dir = os.path.join(output_dir, "extraction", root_name, site_slug)
    documents_dir = os.path.join(site_dir, "documents")
    if not os.path.isdir(documents_dir):
        print(f"[ERROR] '{documents_dir}' introuvable.")
        sys.exit(1)
    with open(os.path.join(site_dir, "site_metadata.json"), "r", encoding="utf-8") as f:
        site_title = json.load(f).get("Title") or site_slug

    spaces = [ROOT_SPACE, root_name, site_slug, "Documents"]
    now = datetime.now(timezone.utc)
    pages = []
    missing = []

    for library_title in sorted(os.listdir(documents_dir)):
        library_dir = os.path.join(documents_dir, library_title)
        if not os.path.isdir(library_dir) or library_title in DEFAULT_SKIP_LIBRARIES:
            continue
        files = []
        for meta_path in sorted(
            glob.glob(os.path.join(library_dir, "**", "*.meta.json"), recursive=True)
        ):
            local_path = meta_path[: -len(".meta.json")]
            if not os.path.exists(local_path):
                missing.append(local_path)
                continue
            files.append((os.path.relpath(local_path, library_dir), local_path))
        if not files:
            continue

        attachments = []
        for attachment_name, relative_path, local_path in sorted(
            build_attachment_names(files)
        ):
            att = build_site_attachment(attachment_name, local_path, now)
            attachments.append(att)
            labels = ", ".join(
                f"{r['version']} ({r['author']})" for r in att["revisions"]
            )
            print(f"  {library_title} / {attachment_name} : {labels}")

        content = (
            f"Documents migrés du site SharePoint **{site_title}** ({root_name}/{site_slug}), "
            f"bibliothèque **{library_title}**. Les fichiers sont en pièces jointes de cette page, "
            f"avec leur historique de versions SharePoint."
        )
        pages.append(
            (
                spaces,
                library_title,
                build_document_xml(
                    spaces, library_title, library_title, content, attachments
                ),
            )
        )

    home = build_home_page(site_dir, root_name, site_slug, site_title)
    if home:
        pages.insert(0, home)

    if missing:
        print(
            f"[ERROR] {len(missing)} fichier(s) courant(s) non téléchargé(s), lancer d'abord download_files.py (extracteur) :"
        )
        for p in missing:
            print(f"  {p}")
        sys.exit(1)

    out_path = os.path.join(POC_DIR, f"{root_name}_{site_slug}.xar")
    write_xar(out_path, f"SharePoint {root_name}/{site_slug}", pages)
    print(
        f"\nGenere : {os.path.abspath(out_path)} ({os.path.getsize(out_path) / 1e6:.1f} Mo, {len(pages)} page(s))"
    )


def run_test():
    att = {
        "filename": "exemple.txt",
        "mimetype": "text/plain",
        "revisions": TEST_REVISIONS,
    }
    content = (
        "Page de test pour verifier l'import d'un historique de versions de piece jointe via XAR. "
        "Voir la piece jointe exemple.txt et son onglet Historique."
    )
    doc = build_document_xml(
        [TEST_SPACE], TEST_PAGE, "Page de test versioning XAR", content, [att]
    )
    out_path = os.path.join(POC_DIR, "test_versioning.xar")
    write_xar(out_path, "Test versioning XAR", [([TEST_SPACE], TEST_PAGE, doc)])
    print(f"Genere : {os.path.abspath(out_path)}")
    for rev in TEST_REVISIONS:
        print(
            f"  v{rev['version']} - auteur={rev['author']} - date={rev['date'].isoformat()}"
        )


def main():
    parser = argparse.ArgumentParser(
        description="Génère un XAR XWiki avec historique des pièces jointes."
    )
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("test", help="XAR synthétique de 3 révisions")
    site = sub.add_parser("site", help="XAR d'un site extrait")
    site.add_argument("root_name", help="root name given to the extractor")
    site.add_argument("site_slug", help="site folder under extraction/<root>/")
    args = parser.parse_args()

    if args.mode == "test":
        run_test()
    else:
        run_site(args.root_name, args.site_slug)
    print(
        "\nImport : import_xar.py, ou Administration > Import en cochant 'Preserver la version des documents'."
    )


if __name__ == "__main__":
    main()
