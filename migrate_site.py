"""
Migrate one extracted SharePoint site to XWiki in one command.

Steps (each can be run alone):
  generate   run the generators into out/<root>_<site>/ (pages.xar,
             lists/*.xar, documents/*.xar, home.xar), then write
             manifest.json: every XAR, in import order, with its size.
  import     POST each XAR of the manifest to the XWiki REST API
             (/rest/wikis/xwiki?backup=true&history=REPLACE), in order.
             import_state.json records each XAR imported; a XAR is imported
             again only if regenerated (size or mtime changed) or with
             --force. Stops at the first failure unless --keep-going.
  users      push_users_to_xwiki.py --apply: user pages for every author /
             member (existing accounts untouched).
  rights     push_rights_to_xwiki.py --apply.
  status     what is imported, failed, pending.
  all        generate + import + users + rights.

Import order: pages, list applications (*_app.xar), list entries, library
indexes, file pages, then home.xar (only if home_config/<root>_<site>.json
exists). Users and rights come last.

Settings come from the environment or .env (see .env.example).

Usage:
    python3 migrate_site.py generate <root> <site>
    python3 migrate_site.py import <root> <site> --only "lists/Tasks_*"
    python3 migrate_site.py import <root> <site>
    python3 migrate_site.py rights <root> <site>
    python3 migrate_site.py status <root> <site>
    python3 migrate_site.py all <root> <site>
"""

import argparse
import fnmatch
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime

import requests

POC_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, POC_DIR)
from config import get_xwiki_config  # noqa: E402

STATE_FILE = "import_state.json"
MANIFEST_FILE = "manifest.json"


def site_out_dir(root, slug):
    return os.path.join(POC_DIR, "out", f"{root}_{slug}")


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def run_step(script, args):
    cmd = [sys.executable, os.path.join(POC_DIR, script)] + args
    print(f"\n=== {script} {' '.join(args)} ===", flush=True)
    result = subprocess.run(cmd)
    if result.returncode != 0:
        sys.exit(f"[ERROR] {script} failed (exit {result.returncode})")


def import_order(relpath):
    """Sort key: pages, list apps, list entries, library indexes, file pages."""
    name = os.path.basename(relpath)
    if relpath == "pages.xar":
        rank = 0
    elif relpath == "home.xar":
        rank = 5
    elif relpath.startswith("lists/") and name.endswith("_app.xar"):
        rank = 1
    elif relpath.startswith("lists/"):
        rank = 2
    elif name.endswith("_00_index.xar"):
        rank = 3
    else:
        rank = 4
    return (rank, relpath)


def build_manifest(out_dir):
    paths = [
        os.path.relpath(p, out_dir).replace(os.sep, "/")
        for p in glob.glob(os.path.join(out_dir, "**", "*.xar"), recursive=True)
    ]
    manifest = []
    for rel in sorted(paths, key=import_order):
        st = os.stat(os.path.join(out_dir, rel))
        manifest.append({"path": rel, "size": st.st_size, "mtime": st.st_mtime})
    save_json(os.path.join(out_dir, MANIFEST_FILE), manifest)
    total = sum(m["size"] for m in manifest) / 1e6
    print(f"\nManifest: {len(manifest)} XAR(s), {total:.0f} MB, in import order.")
    return manifest


def check_author(author):
    """Exit if --author is not an existing XWiki account."""
    base_url, user, password = get_xwiki_config()
    space, _, name = author.partition(".")
    url = f"{base_url}/rest/wikis/xwiki/spaces/{space}/pages/{name}/objects/XWiki.XWikiUsers"
    try:
        resp = requests.get(
            url,
            auth=(user, password),
            headers={"Accept": "application/json"},
            timeout=30,
        )
    except requests.RequestException as exc:
        print(f"[WARN] could not check --author {author} ({type(exc).__name__}).")
        return
    if resp.status_code != 200 or not resp.json().get("objectSummaries"):
        sys.exit(
            f"[ERROR] --author {author} is not an existing XWiki account "
            f"(check the exact name on its profile URL .../bin/view/XWiki/<name>)."
        )


def cmd_generate(args):
    check_author(args.author)
    out_dir = site_out_dir(args.root, args.slug)
    # Remove previous XARs, keep the state.
    for sub in ("lists", "documents"):
        shutil.rmtree(os.path.join(out_dir, sub), ignore_errors=True)
    for old in glob.glob(os.path.join(out_dir, "*.xar")):
        os.remove(old)
    run_step("site_pages_to_xar.py", [args.root, args.slug])
    run_step(
        "site_lists_to_xar.py",
        [args.root, args.slug, "--chunk", str(args.chunk), "--author", args.author],
    )
    run_step(
        "site_documents_to_xar.py",
        [args.root, args.slug, "--max-mb", str(args.max_mb)],
    )
    # Intranet-style home page, only if home_config/<root>_<site>.json exists.
    run_step("site_home_to_xar.py", [args.root, args.slug, "--author", args.author])
    build_manifest(out_dir)


def is_done(entry, state):
    s = state.get(entry["path"])
    return (
        s is not None
        and s.get("status") == "ok"
        and s.get("size") == entry["size"]
        and s.get("mtime") == entry["mtime"]
    )


def import_xar(base_url, auth, path, args):
    url = f"{base_url}/rest/wikis/{args.wiki}"
    params = {"backup": "true", "history": args.history}
    with open(path, "rb") as f:
        return requests.post(
            url,
            params=params,
            data=f,  # streamed, never loaded in memory
            headers={"Content-Type": args.content_type},
            auth=auth,
            timeout=(30, args.timeout),
        )


def cmd_import(args):
    out_dir = site_out_dir(args.root, args.slug)
    manifest = load_json(os.path.join(out_dir, MANIFEST_FILE), None)
    if manifest is None:
        sys.exit("[ERROR] no manifest.json: run 'generate' first.")
    state_path = os.path.join(out_dir, STATE_FILE)
    state = load_json(state_path, {})

    todo = [
        e
        for e in manifest
        if (not args.only or any(fnmatch.fnmatch(e["path"], p) for p in args.only))
        and (args.force or not is_done(e, state))
    ]
    total_mb = sum(e["size"] for e in todo) / 1e6
    print(f"{len(todo)} XAR(s) to import, {total_mb:.0f} MB.")
    if args.dry_run:
        for e in todo:
            print(f"  {e['path']} ({e['size'] / 1e6:.1f} MB)")
        return

    base_url, user, password = get_xwiki_config()
    auth = (user, password)
    failures = 0
    for i, e in enumerate(todo, start=1):
        size_mb = e["size"] / 1e6
        print(
            f"[{i}/{len(todo)}] {e['path']} ({size_mb:.1f} MB) ...", end=" ", flush=True
        )
        start = time.monotonic()
        try:
            resp = import_xar(base_url, auth, os.path.join(out_dir, e["path"]), args)
            ok = resp.status_code in (200, 201, 202, 204)
            detail = f"HTTP {resp.status_code}"
            if not ok:
                detail += f" {resp.text[:300]!r}"
        except requests.RequestException as exc:
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        seconds = time.monotonic() - start
        state[e["path"]] = {
            "status": "ok" if ok else "failed",
            "detail": detail,
            "size": e["size"],
            "mtime": e["mtime"],
            "seconds": round(seconds, 1),
            "at": datetime.now().isoformat(timespec="seconds"),
        }
        save_json(state_path, state)
        print(f"{'OK' if ok else 'FAILED'} in {seconds:.0f}s ({detail})")
        if not ok:
            failures += 1
            if not args.keep_going:
                sys.exit(
                    "[ERROR] stopped at the first failure. Fix it, then run "
                    "'import' again: imported XARs are skipped."
                )
    print(f"\nDone: {len(todo) - failures} imported, {failures} failed.")


def cmd_users(args):
    run_step("push_users_to_xwiki.py", [args.root, args.slug, "--apply"])


def cmd_rights(args):
    run_step("push_rights_to_xwiki.py", [args.root, args.slug, "--apply"])


def cmd_status(args):
    out_dir = site_out_dir(args.root, args.slug)
    manifest = load_json(os.path.join(out_dir, MANIFEST_FILE), [])
    state = load_json(os.path.join(out_dir, STATE_FILE), {})
    groups = {"imported": [], "failed": [], "pending": []}
    for e in manifest:
        s = state.get(e["path"], {})
        if is_done(e, state):
            groups["imported"].append(e)
        elif s.get("status") == "failed":
            groups["failed"].append(e)
        else:
            groups["pending"].append(e)
    for name, entries in groups.items():
        mb = sum(e["size"] for e in entries) / 1e6
        print(f"{name}: {len(entries)} XAR(s), {mb:.0f} MB")
    for e in groups["failed"]:
        print(f"  failed: {e['path']} -> {state[e['path']]['detail']}")
    done = [state[e["path"]] for e in groups["imported"]]
    if done:
        secs = sum(s["seconds"] for s in done)
        mb = sum(s["size"] for s in done) / 1e6
        print(f"import throughput so far: {mb / max(secs, 1):.1f} MB/s")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "step", choices=["generate", "import", "users", "rights", "status", "all"]
    )
    parser.add_argument("root", help="root name given to the extractor")
    parser.add_argument("slug", help="site folder under extraction/<root>/")
    parser.add_argument("--max-mb", type=float, default=100.0, help="document XAR cap")
    parser.add_argument("--chunk", type=int, default=500, help="list entries per XAR")
    parser.add_argument(
        "--author",
        default="XWiki.Admin",
        help="existing XWiki user with script right, author of the list app pages",
    )
    parser.add_argument(
        "--only", nargs="*", help="import only manifest paths matching these globs"
    )
    parser.add_argument(
        "--force", action="store_true", help="re-import already imported XARs"
    )
    parser.add_argument("--keep-going", action="store_true")
    parser.add_argument(
        "--dry-run", action="store_true", help="import: list what would be sent"
    )
    parser.add_argument("--wiki", default="xwiki")
    parser.add_argument(
        "--history", default="REPLACE", choices=["REPLACE", "RESET", "ADD"]
    )
    parser.add_argument("--content-type", default="application/octet-stream")
    parser.add_argument("--timeout", type=int, default=3600, help="seconds per XAR")
    args = parser.parse_args()

    if args.step in ("generate", "all"):
        cmd_generate(args)
    if args.step in ("import", "all"):
        cmd_import(args)
    if args.step in ("users", "all"):
        cmd_users(args)
    if args.step in ("rights", "all"):
        cmd_rights(args)
    if args.step == "status":
        cmd_status(args)


if __name__ == "__main__":
    main()
