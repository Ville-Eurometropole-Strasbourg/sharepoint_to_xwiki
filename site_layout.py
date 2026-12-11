"""
Where a SharePoint site goes in XWiki: nested under its parent site.

    /teams/hr                   -> <ROOT_SPACE>.<root>.hr
    /teams/hr/Projects          -> <ROOT_SPACE>.<root>.hr.Projects
    /teams/hr/Projects/P01      -> <ROOT_SPACE>.<root>.hr.Projects.P01

<ROOT_SPACE> is XWIKI_ROOT_SPACE (default "SharePoint"), <root> the root name
given to the extractor (SPX_ROOT_NAME).

A top-level site (no parent among the extracted sites of the root) keeps its
folder name as space name. A sub-site takes the URL segments that follow its
parent's URL (usually one). The parent is the longest extracted site URL
that prefixes it, the same rule as the extractor's
check_subweb_name_conflicts.py.

A sub-site whose name clashes with the parent's own content (a list, the
Documents or Pages space...) gets the suffix "-site" (and a number if still
taken).

All generators and push_rights_to_xwiki.py call site_spaces().
"""

import json
import os
import re
import unicodedata
from functools import lru_cache

from config import OUTPUT_DIR, ROOT_SPACE

RESERVED = {"documents", "pages", "code", "webhome", "webpreferences"}


def _slugify(text):
    """Same rule as list_app_generator.slugify (list space names)."""
    ascii_text = (
        unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    )
    words = re.findall(r"[A-Za-z0-9]+", ascii_text)
    return "".join(w[:1].upper() + w[1:] for w in words) or "Liste"


@lru_cache(maxsize=None)
def _root_sites(root_dir):
    """{slug: (url_lower, url_original)} for every site of a root."""
    sites = {}
    for slug in os.listdir(root_dir):
        path = os.path.join(root_dir, slug, "site_metadata.json")
        try:
            with open(path, encoding="utf-8") as f:
                url = (json.load(f).get("ServerRelativeUrl") or "").rstrip("/")
        except (OSError, ValueError):
            continue
        if url:
            sites[slug] = (url.lower(), url)
    return sites


@lru_cache(maxsize=None)
def _by_url(root_dir):
    return {low: s for s, (low, _) in _root_sites(root_dir).items()}


@lru_cache(maxsize=None)
def _parent(root_dir, slug):
    sites = _root_sites(root_dir)
    by_url = _by_url(root_dir)
    low = sites[slug][0]
    parts = low.split("/")
    for i in range(len(parts) - 1, 0, -1):
        candidate = "/".join(parts[:i])
        if candidate in by_url and by_url[candidate] != slug:
            return by_url[candidate]
    return None


def _taken_names(root_dir, slug):
    """Lower-case names already used inside a site's own space."""
    site_dir = os.path.join(root_dir, slug)
    taken = set(RESERVED)
    lists_dir = os.path.join(site_dir, "lists")
    if os.path.isdir(lists_dir):
        taken |= {_slugify(t).lower() for t in os.listdir(lists_dir)}
    return taken


@lru_cache(maxsize=None)
def _relative_spaces(root_dir, slug):
    """Spaces of a site below <ROOT_SPACE>.<root>."""
    sites = _root_sites(root_dir)
    if slug not in sites:
        return (slug,)
    parent = _parent(root_dir, slug)
    if parent is None:
        return (slug,)
    parent_url = sites[parent][1]
    rest = sites[slug][1][len(parent_url) :].strip("/").split("/")
    rest = [segment for segment in rest if segment]
    # Clash check on the first segment, the one that lands in the parent space.
    taken = set(_taken_names(root_dir, parent))
    for sibling in sites:
        if sibling != slug and _parent(root_dir, sibling) == parent:
            other = sites[sibling][1][len(parent_url) :].strip("/").split("/")[0]
            if sorted([sibling, slug])[0] == sibling:
                taken.add(other.lower())  # first slug keeps the name
    first, n = rest[0], 1
    name = first
    while name.lower() in taken:
        name = f"{first}-site" if n == 1 else f"{first}-site{n}"
        n += 1
    return _relative_spaces(root_dir, parent) + (name,) + tuple(rest[1:])


def site_spaces(output_dir, root, slug):
    """[ROOT_SPACE, root, ...] XWiki space path of a site (nested layout)."""
    root_dir = os.path.abspath(os.path.join(output_dir, "extraction", root))
    return [ROOT_SPACE, root] + list(_relative_spaces(root_dir, slug))


def site_spaces_from_dir(site_dir):
    """site_spaces() from an extracted site folder <out>/extraction/<root>/<slug>."""
    site_dir = os.path.abspath(site_dir)
    root_dir = os.path.dirname(site_dir)
    root = os.path.basename(root_dir)
    return [ROOT_SPACE, root] + list(
        _relative_spaces(root_dir, os.path.basename(site_dir))
    )


def space_reference(spaces):
    """Serialized space reference: '.' and '\\' in names escaped."""
    return ".".join(s.replace("\\", "\\\\").replace(".", "\\.") for s in spaces)


if __name__ == "__main__":
    import sys

    out = OUTPUT_DIR
    root = sys.argv[1]
    slugs = sys.argv[2:] or sorted(
        _root_sites(os.path.abspath(os.path.join(out, "extraction", root)))
    )
    for s in slugs:
        print(f"{s} -> {space_reference(site_spaces(out, root, s))}")
