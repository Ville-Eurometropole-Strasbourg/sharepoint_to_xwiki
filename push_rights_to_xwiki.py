"""
Push a SharePoint site's permissions into XWiki through the REST API.

Dry-run by default: prints what would be written, with counts and group
names only. --apply writes to XWiki.

What is written:
  - One XWiki group per SharePoint group of the site, named
    XWiki.SP_<root>_<group>, one XWiki.XWikiGroups object per member.
  - Site rights: XWiki.XWikiGlobalRights objects on
    <ROOT_SPACE>.<root>.<site>.WebPreferences ("Page & Children").
  - Each list with broken inheritance: XWikiGlobalRights on
    <ROOT_SPACE>.<root>.<site>.<slugify(list)>.WebPreferences.
  - Each document library with broken inheritance: XWikiGlobalRights on
    <ROOT_SPACE>.<root>.<site>.Documents.<library>.WebPreferences.
  Existing rights objects of the same class on each target are deleted first.

Run it after pages, documents and lists are imported (migrate_site.py does).

Mapping (to validate for your farm):
  - Built-in permission levels are mapped by their RoleTypeKind
    (ROLE_TYPE_LEVELS), whatever the site language. Limited Access is
    ignored.
  - Levels without a type (custom levels, Approve, Restricted Read...) are
    mapped by name: ROLE_LEVELS (English and French SharePoint names), plus
    the JSON file given with --role-map, which takes precedence (see
    examples/role_map.example.json). Unmapped levels are skipped and
    reported.
  - Users: XWiki.<AD login>, same convention as xar_generator.xwiki_author.
  - Group members: only claims of the form i:0#.w|DOMAIN\\login (AD users)
    are added; any other member is skipped and counted.
  - AD security groups (type SecurityGroup) are skipped and reported.

Usage:
    python3 push_rights_to_xwiki.py <root> <site>
    python3 push_rights_to_xwiki.py <root> <site> --apply
    python3 push_rights_to_xwiki.py <root> <site> --apply --role-map roles.json
"""

import argparse
import json
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import OUTPUT_DIR, get_xwiki_config  # noqa: E402
from push_doc_to_xwiki import build_space_url  # noqa: E402
from site_layout import site_spaces_from_dir  # noqa: E402

LIMITED_ACCESS = {"Accès limité", "Limited Access"}
PAGES_LIBRARY = "Pages"
ALL_EDIT = ["view", "comment", "edit", "delete"]
# Built-in levels by RoleTypeKind, independent of the site language.
# None: ignored.
ROLE_TYPE_LEVELS = {
    1: None,  # Limited Access
    2: ["view"],  # Read
    3: ALL_EDIT,  # Contribute
    4: ALL_EDIT,  # Design
    5: ALL_EDIT + ["admin"],  # Full Control
    6: ALL_EDIT,  # Edit
    7: ["view", "comment"],  # Review
}
# Levels by name: those with RoleTypeKind 0 (Approve, Restricted Read...),
# and every level when permissions.json has no role_types.
ROLE_LEVELS = {
    "Full Control": ALL_EDIT + ["admin"],
    "Contrôle total": ALL_EDIT + ["admin"],
    "Design": ALL_EDIT,
    "Conception": ALL_EDIT,
    "Edit": ALL_EDIT,
    "Modification": ALL_EDIT,
    "Contribute": ALL_EDIT,
    "Collaboration": ALL_EDIT,
    "Approve": ALL_EDIT,
    "Approuver": ALL_EDIT,
    "Manage Hierarchy": ALL_EDIT,
    "Gestion hiérarchique": ALL_EDIT,
    "Read": ["view"],
    "Lecture": ["view"],
    "Restricted Read": ["view"],
    "Lecture restreinte": ["view"],
}
# Custom levels, from --role-map: checked first.
EXTRA_ROLE_LEVELS = {}
VALID_LEVELS = {"view", "comment", "edit", "delete", "admin", "script", "programming"}
USER_CLAIM = re.compile(r"^i:0#\.w\|")


def slugify(text):
    """Same rule as list_app_generator.slugify."""
    ascii_text = (
        unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    )
    words = re.findall(r"[A-Za-z0-9]+", ascii_text)
    return "".join(word[:1].upper() + word[1:] for word in words) or "Liste"


def user_ref(login):
    return "XWiki." + login.split("|")[-1].split("\\")[-1]


def group_ref(root, title):
    return f"XWiki.SP_{root}_{slugify(title)}"


def build_rules(principals, root, report, allow_admin):
    """{frozenset(levels): {"users": set, "groups": set}} for one target."""
    rules = defaultdict(lambda: {"users": set(), "groups": set()})
    for p in principals:
        kind = p.get("type")
        levels = set()
        types = p.get("role_types") or []
        for i, role in enumerate(p.get("roles") or []):
            role_type = types[i] if i < len(types) else None
            if role in EXTRA_ROLE_LEVELS:
                mapped = EXTRA_ROLE_LEVELS[role]
            elif role_type in ROLE_TYPE_LEVELS:
                mapped = ROLE_TYPE_LEVELS[role_type]
            elif role in LIMITED_ACCESS:
                mapped = None
            elif role in ROLE_LEVELS:
                mapped = ROLE_LEVELS[role]
            else:
                report["unmapped_roles"][role] += 1
                continue
            if mapped:
                levels.update(mapped)
        if not levels:
            continue
        if "admin" in levels and not allow_admin:
            levels.discard("admin")
            report["admin_dropped_on_page"] += 1
        key = frozenset(levels)
        if kind == "User":
            rules[key]["users"].add(user_ref(p["login_name"]))
        elif kind == "SharePointGroup":
            rules[key]["groups"].add(group_ref(root, p["title"]))
        else:
            report["skipped_principals"][str(kind)] += 1
    return rules


def build_plan(site_dir, root, slug):
    with open(os.path.join(site_dir, "permissions.json"), encoding="utf-8") as f:
        data = json.load(f)
    report = {
        "unmapped_roles": Counter(),
        "skipped_principals": Counter(),
        "admin_dropped_on_page": 0,
        "no_target": [],
        "skipped_members": 0,
    }
    site_space = site_spaces_from_dir(site_dir)
    targets = []

    site = data.get("site_permissions") or []
    if data.get("site_has_unique_role_assignments"):
        targets.append(
            {
                "label": f"site {slug}",
                "space": site_space,
                "page": "WebPreferences",
                "class": "XWiki.XWikiGlobalRights",
                "rules": build_rules(site, root, report, allow_admin=True),
            }
        )

    lists_dir = os.path.join(site_dir, "lists")
    docs_dir = os.path.join(site_dir, "documents")
    broken = data.get("lists_with_broken_inheritance") or {}
    for title, principals in sorted(broken.items()):
        if title == PAGES_LIBRARY:
            # Web pages go under <ROOT_SPACE>.<root>.<site>.Pages; the site
            # home page keeps the site rights.
            targets.append(
                {
                    "label": f"pages {title}",
                    "space": site_space + ["Pages"],
                    "page": "WebPreferences",
                    "class": "XWiki.XWikiGlobalRights",
                    "rules": build_rules(principals, root, report, allow_admin=True),
                }
            )
        elif os.path.isdir(os.path.join(lists_dir, title)):
            targets.append(
                {
                    "label": f"list {title}",
                    "space": site_space + [slugify(title)],
                    "page": "WebPreferences",
                    "class": "XWiki.XWikiGlobalRights",
                    "rules": build_rules(principals, root, report, allow_admin=True),
                }
            )
        elif os.path.isdir(os.path.join(docs_dir, title)):
            targets.append(
                {
                    "label": f"library {title}",
                    "space": site_space + ["Documents", title],
                    "page": "WebPreferences",
                    "class": "XWiki.XWikiGlobalRights",
                    "rules": build_rules(principals, root, report, allow_admin=True),
                }
            )
        else:
            report["no_target"].append(title)

    # Groups referenced anywhere, with their members (from any occurrence).
    groups = {}
    for principals in [site] + list(broken.values()):
        for p in principals:
            if p.get("type") != "SharePointGroup":
                continue
            ref = group_ref(root, p["title"])
            members = groups.setdefault(ref, {"title": p["title"], "members": set()})
            for m in p.get("members") or []:
                login = m.get("login_name") or ""
                if USER_CLAIM.match(login):
                    members["members"].add(user_ref(login))
                else:
                    report["skipped_members"] += 1
    return groups, targets, report


class XWiki:
    def __init__(self, base_url, auth):
        self.base_url = base_url
        self.session = requests.Session()
        self.session.auth = auth
        self.session.headers["Accept"] = "application/json"

    def page_url(self, space, page):
        return f"{build_space_url(self.base_url, space)}/pages/{quote(page, safe='')}"

    def ensure_page(self, space, page, title, hidden=False):
        url = self.page_url(space, page)
        resp = self.session.get(url, timeout=30)
        if resp.status_code == 200:
            return
        if resp.status_code != 404:
            resp.raise_for_status()
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<page xmlns="http://www.xwiki.org">'
            f"<title>{xml_escape(title)}</title>"
            f"<hidden>{'true' if hidden else 'false'}</hidden>"
            "</page>"
        )
        resp = self.session.put(
            url,
            data=body.encode("utf-8"),
            headers={"Content-Type": "application/xml; charset=utf-8"},
            timeout=30,
        )
        resp.raise_for_status()

    def delete_objects(self, space, page, class_name):
        url = f"{self.page_url(space, page)}/objects/{quote(class_name, safe='')}"
        resp = self.session.get(url, timeout=30)
        if resp.status_code == 404:
            return 0
        resp.raise_for_status()
        numbers = [o["number"] for o in resp.json().get("objectSummaries", [])]
        for number in numbers:
            self.session.delete(f"{url}/{number}", timeout=30).raise_for_status()
        return len(numbers)

    def add_object(self, space, page, class_name, properties):
        props = "".join(
            f'<property name="{xml_escape(k)}"><value>{xml_escape(str(v))}</value>'
            "</property>"
            for k, v in properties.items()
        )
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<object xmlns="http://www.xwiki.org">'
            f"<className>{xml_escape(class_name)}</className>{props}</object>"
        )
        resp = self.session.post(
            f"{self.page_url(space, page)}/objects",
            data=body.encode("utf-8"),
            headers={"Content-Type": "application/xml; charset=utf-8"},
            timeout=30,
        )
        if resp.status_code >= 400:
            raise requests.HTTPError(
                f"{resp.status_code} adding {class_name} on {'.'.join(space)}.{page}: "
                f"{resp.text[:300]!r}",
                response=resp,
            )


def apply_plan(xwiki, groups, targets):
    for ref, group in sorted(groups.items()):
        page = ref.split(".", 1)[1]
        xwiki.ensure_page(["XWiki"], page, group["title"])
        xwiki.delete_objects(["XWiki"], page, "XWiki.XWikiGroups")
        # Empty groups get one empty member object.
        for member in sorted(group["members"]) or [""]:
            xwiki.add_object(["XWiki"], page, "XWiki.XWikiGroups", {"member": member})
        print(f"  group {ref}: {len(group['members'])} member(s)")
    for t in targets:
        hidden = t["page"] == "WebPreferences"
        xwiki.ensure_page(t["space"], t["page"], t["page"], hidden=hidden)
        removed = xwiki.delete_objects(t["space"], t["page"], t["class"])
        for levels, who in t["rules"].items():
            xwiki.add_object(
                t["space"],
                t["page"],
                t["class"],
                {
                    "levels": ",".join(sorted(levels)),
                    "users": ",".join(sorted(who["users"])),
                    "groups": ",".join(sorted(who["groups"])),
                    "allow": "1",
                },
            )
        print(f"  {t['label']}: {len(t['rules'])} rule(s), {removed} old removed")


def print_plan(groups, targets, report):
    print(f"Groups to create: {len(groups)}")
    for ref, group in sorted(groups.items()):
        print(f"  {ref}: {len(group['members'])} member(s)")
    print(f"Targets: {len(targets)}")
    for t in targets:
        where = ".".join(t["space"] + [t["page"]])
        print(f"  {t['label']} -> {where} [{t['class']}]")
        for levels, who in sorted(t["rules"].items(), key=lambda kv: sorted(kv[0])):
            print(
                f"    {','.join(sorted(levels))}: "
                f"{len(who['groups'])} group(s), {len(who['users'])} user(s)"
            )
    print("Not transferred:")
    for role, c in report["unmapped_roles"].most_common():
        print(f"  role without mapping '{role}': {c}")
    for kind, c in report["skipped_principals"].most_common():
        print(f"  principal of type {kind}: {c}")
    print(f"  admin dropped on a library page: {report['admin_dropped_on_page']}")
    print(f"  group members that are not AD users: {report['skipped_members']}")
    for title in report["no_target"]:
        print(f"  broken inheritance without target on disk: {title}")


def load_role_map(path):
    """{level name: [XWiki rights]} from a JSON file, checked."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        sys.exit(f"[ERROR] {path}: expected a JSON object")
    for name, rights in data.items():
        if not isinstance(rights, list) or not set(rights) <= VALID_LEVELS:
            sys.exit(
                f"[ERROR] {path}: '{name}' must map to a list of {sorted(VALID_LEVELS)}"
            )
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root_name", help="root name given to the extractor")
    parser.add_argument("site_slug", help="site folder under extraction/<root>/")
    parser.add_argument("--apply", action="store_true", help="write to XWiki")
    parser.add_argument(
        "--role-map",
        help="JSON file {level name: [XWiki rights]} for custom permission levels",
    )
    args = parser.parse_args()
    if args.role_map:
        EXTRA_ROLE_LEVELS.update(load_role_map(args.role_map))

    output_dir = OUTPUT_DIR
    site_dir = os.path.join(output_dir, "extraction", args.root_name, args.site_slug)
    if not os.path.isfile(os.path.join(site_dir, "permissions.json")):
        sys.exit(f"[ERROR] no permissions.json in {site_dir}")

    groups, targets, report = build_plan(site_dir, args.root_name, args.site_slug)
    print_plan(groups, targets, report)
    if not args.apply:
        print("\nDry-run: nothing written. Re-run with --apply.")
        return
    base_url, user, password = get_xwiki_config()
    apply_plan(XWiki(base_url, (user, password)), groups, targets)
    print("Done.")


if __name__ == "__main__":
    main()
