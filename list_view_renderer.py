"""Render a SharePoint list view web part as a static XHTML table.

The table reproduces the header and first page of the view: column titles
and order, rows ordered by ID, and the view row limit. Values come from
items.json, or are generated placeholders when placeholders=True.
"""

import json
import os
from datetime import date, datetime, timedelta, timezone
from html import escape
from html.parser import HTMLParser

from config import DISPLAY_TZ

# List views to render as static tables, keyed by web part title, used by
# xar_generator.py (home page) and list_app_generator.py. Empty by default:
# site_pages_to_xar.py builds a default view for any web part titled like a
# list of the site. Entry format:
#   "Requests": {
#       "list_dir": os.path.join("lists", "Requests"),
#       "row_limit": 100,
#       "fields": ["LinkTitle", "Status", "Created"],  # internal names
#   },
CONFIGURED_VIEWS = {}

# Computed title columns display the item's Title value.
COMPUTED_SOURCES = {"LinkTitle": "Title", "LinkTitleNoMenu": "Title"}
BLOCK_TAGS = {"br", "p", "div", "li", "tr"}
PLACEHOLDER_START = date(2020, 3, 16)


class _TextExtractor(HTMLParser):
    """Rich text to plain text, keeping block boundaries as line breaks."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)

    def lines(self):
        text = "".join(self.parts).replace("​", "").replace("\xa0", " ")
        return [line.strip() for line in text.split("\n") if line.strip()]


def load_schema(list_path):
    with open(
        os.path.join(list_path, "_schema_columns.json"), encoding="utf-8"
    ) as handle:
        return {column["internal_name"]: column for column in json.load(handle)}


def load_items(list_path):
    path = os.path.join(list_path, "items.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        items = json.load(handle)
    return sorted(items, key=lambda item: item.get("ID") or 0)


def format_date(value):
    moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return moment.astimezone(DISPLAY_TZ).strftime("%d/%m/%Y")


def cell_html(column_type, value):
    """XHTML content of one cell; text is always escaped."""
    if value is None or value == "":
        return ""
    if column_type == "DateTime":
        return escape(format_date(value))
    text = str(value)
    if column_type == "Note" and text.lstrip().startswith("<"):
        parser = _TextExtractor()
        parser.feed(text)
        parser.close()
        return "<br/>".join(escape(line) for line in parser.lines())
    return escape(text)


def item_value(item, name):
    return item.get(COMPUTED_SOURCES.get(name, name))


def placeholder_value(column_type, row):
    """Deterministic fake value for a column type; row is 1-based."""
    if column_type == "DateTime":
        return (PLACEHOLDER_START + timedelta(days=row - 1)).strftime("%d/%m/%Y")
    if column_type == "Computed":
        return f"Élément fictif {row}"
    if column_type == "Choice":
        return f"Choix fictif {row % 3 + 1}"
    if column_type == "Note":
        return "Commentaire fictif."
    return f"Valeur fictive {row}"


def render_view(schema, fields, row_limit, items, placeholders=False):
    total = None if items is None else len(items)
    header = "".join(
        f"<th>{escape(schema[name]['title'] if name in schema else name)}</th>"
        for name in fields
    )
    types = {name: schema.get(name, {}).get("type") for name in fields}
    if placeholders or items is None:
        shown = row_limit if total is None else min(row_limit, total)
        body = [
            [escape(placeholder_value(types[name], row)) for name in fields]
            for row in range(1, shown + 1)
        ]
        note = " (données fictives, POC)"
    else:
        shown = min(row_limit, total)
        body = [
            [cell_html(types[name], item_value(item, name)) for name in fields]
            for item in items[:shown]
        ]
        note = ""
    rows = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"
        for cells in body
    )
    total_text = "?" if total is None else f"{total:,}".replace(",", " ")
    return (
        '<div class="sp-list-view" style="overflow-x: auto">'
        f'<table class="sp-list-view-table"><thead><tr>{header}</tr></thead>'
        f"<tbody>{rows}</tbody></table>"
        f'<p class="sp-list-view-footer">1 - {shown} sur {total_text}{note}</p>'
        "</div>"
    )


def render_configured_views(site_dir, web_part_titles, placeholders=False):
    """Map web part title to rendered XHTML for the views of CONFIGURED_VIEWS."""
    rendered = {}
    for title in web_part_titles:
        view = CONFIGURED_VIEWS.get(title)
        if view is None:
            continue
        list_path = os.path.join(site_dir, view["list_dir"])
        if not os.path.exists(os.path.join(list_path, "_schema_columns.json")):
            continue
        rendered[title] = render_view(
            load_schema(list_path),
            view["fields"],
            view["row_limit"],
            load_items(list_path),
            placeholders,
        )
    return rendered
