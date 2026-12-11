"""
Convert a SharePoint wiki page body (WikiField) to well-formed XHTML for an
XWiki document using the xhtml/1.0 syntax.

The body is re-serialized, then checked with an XML parser. A body that
still fails raises ValueError. Page content is never printed.
"""

import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from xml.sax.saxutils import escape, quoteattr

VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}
WRAPPER_CLASS = re.compile(r"^ExternalClass[0-9A-Fa-f]{32}$")


class _Normalizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.stack = []

    @staticmethod
    def _attrs(attrs):
        # Drop prefixed attributes (unbound namespaces) and duplicates.
        clean = {}
        for key, value in attrs:
            if ":" in key or key in clean:
                continue
            clean[key] = value if value is not None else key
        return "".join(f" {k}={quoteattr(v)}" for k, v in clean.items())

    def handle_starttag(self, tag, attrs):
        if ":" in tag:  # e.g. Word <o:p>: drop the tag, keep its content
            return
        if tag in VOID_TAGS:
            self.out.append(f"<{tag}{self._attrs(attrs)}/>")
        else:
            self.out.append(f"<{tag}{self._attrs(attrs)}>")
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if ":" in tag:
            return
        self.out.append(f"<{tag}{self._attrs(attrs)}/>")

    def handle_endtag(self, tag):
        if tag in VOID_TAGS or tag not in self.stack:
            return  # unmatched end tag: dropped
        while self.stack:
            top = self.stack.pop()
            self.out.append(f"</{top}>")
            if top == tag:
                break

    def handle_data(self, data):
        self.out.append(escape(data))

    def result(self):
        self.close()
        while self.stack:
            self.out.append(f"</{self.stack.pop()}>")
        return "".join(self.out)


def _unwrap(xhtml):
    """Remove the SharePoint ExternalClass<hex> div, only if it wraps everything."""
    root = ET.fromstring(f"<r>{xhtml}</r>")
    children = list(root)
    if (
        len(children) == 1
        and children[0].tag == "div"
        and WRAPPER_CLASS.match(children[0].get("class", ""))
        and not (root.text or "").strip()
        and not (children[0].tail or "").strip()
    ):
        inner = children[0]
        return (inner.text or "") + "".join(
            ET.tostring(c, encoding="unicode") for c in inner
        )
    return xhtml


WEB_PART_SLOT_CLASS = "ms-rte-wpbox"


def _place_web_parts(xhtml, blocks):
    """Put each block at its web part slot in the body, or return None.

    Slots and web parts are paired by order of appearance, only when their
    counts match.
    """
    root = ET.fromstring(f"<r>{xhtml}</r>")
    parents = {child: parent for parent in root.iter() for child in parent}
    slots = [
        element
        for element in root.iter()
        if WEB_PART_SLOT_CLASS in (element.get("class") or "").split()
    ]
    if not slots or len(slots) != len(blocks):
        return None
    for slot, block in zip(slots, blocks):
        parent = parents[slot]
        replacement = ET.fromstring(block)
        replacement.tail = slot.tail
        parent[list(parent).index(slot)] = replacement
    return (root.text or "") + "".join(
        ET.tostring(child, encoding="unicode") for child in root
    )


def convert_wikifield(html, web_part_titles=(), rendered_views=None):
    parser = _Normalizer()
    parser.feed(html)
    xhtml = parser.result()
    try:
        xhtml = _unwrap(xhtml)
    except ET.ParseError as e:
        raise ValueError(f"body is not well-formed after normalization: {e}")
    rendered_views = rendered_views or {}
    blocks = [
        rendered_views.get(title)
        or (
            '<div class="sp-missing-webpart"><p>'
            "<strong>Vue de liste SharePoint non migrée</strong> : "
            f"{escape(title)}</p></div>"
        )
        for title in web_part_titles
    ]
    placed = _place_web_parts(xhtml, blocks) if blocks else None
    if placed is None:
        notes = "".join(blocks)
    else:
        xhtml, notes = placed, ""
    result = f'<div class="sp-page">{xhtml}{notes}</div>'
    try:
        ET.fromstring(result)
    except ET.ParseError as e:
        raise ValueError(f"final body is not a single well-formed root: {e}")
    return result
