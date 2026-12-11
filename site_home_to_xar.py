"""
Generate an intranet-style site home page: banner, menu, news tiles,
recent activity, shortcuts...

The page is <ROOT_SPACE>.<root>.<site>.WebHome, written as home.xar; it is
imported after pages.xar (migrate_site.py) and replaces the plain home page
converted from default.aspx.

Blocks and their data source:
  - banner (title, subtitle, badge), menu, search box: home_config JSON
    (empty menu url = shown as text);
  - news: the latest items of the news list (config "news_list", required),
    as coloured tiles, live;
  - links panel: a titled row of links from the config ("links_panel"),
    e.g. application status pages;
  - recent activity: last modified documents of the site, live;
  - shortcuts: items of the shortcuts list (static, generated);
  - my documents: documents created by the viewer, live;
  - extra blocks (e.g. open incidents, current tasks): latest items of a
    list, optionally without some status values, live.
Colours come from the config ("colors"), with neutral defaults.
Not reproduced: carousels, audience targeting, any web part not listed above.

The page uses Velocity: its author (--author) must have script right.

Usage:
    python3 site_home_to_xar.py <root> <site> --author XWiki.<account>
Reads home_config/<root>_<site>.json (see examples/home_config.example.json);
exits quietly without it.
"""

import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import list_app_generator as lag  # noqa: E402
from site_lists_to_xar import default_view, prepare_items  # noqa: E402
from xar_generator import build_document_xml, write_xar  # noqa: E402
from site_layout import site_spaces_from_dir, space_reference  # noqa: E402
from config import OUTPUT_DIR  # noqa: E402

POC_DIR = os.path.dirname(os.path.abspath(__file__))
# Space reference of the site being generated, set in main() (nested layout).
SITE_REF = None
# Escapes for static text, applied in one pass.
ESCAPES = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
    "$": "&#36;",
    "#": "&#35;",
    "{": "&#123;",
    "}": "&#125;",
}
DEFAULT_COLORS = {
    "accent": "#3a6ea5",  # banner, headings
    "link": "#1e73be",  # links panel
    "tag": "#1e8bc3",  # library tag in recent activity
    "badge": "#c62828",  # banner badge
    "tiles": ["#1ea6dc", "#e1497b", "#f39200", "#5a9e2f"],  # news tiles
}
COLOR = re.compile(r"#[0-9A-Fa-f]{3,8}")


def colors(cfg):
    """Config colours over the defaults; exits on a value that is not #hex."""
    merged = {**DEFAULT_COLORS, **(cfg.get("colors") or {})}
    for key, value in merged.items():
        for v in value if isinstance(value, list) else [value]:
            if not COLOR.fullmatch(str(v)):
                sys.exit(f"[ERROR] home config colors.{key}: {v!r} is not #hex")
    return merged


def esc(text):
    """Static HTML text, safe inside {{html}} and Velocity."""
    return "".join(ESCAPES.get(ch, ch) for ch in str(text))


def vstr(text):
    """Velocity single-quoted string literal (not interpolated)."""
    return "'" + str(text).replace("'", "''") + "'"


def link_or_text(label, url, css=""):
    cls = f' class="{css}"' if css else ""
    if url:
        return f'<a{cls} href="{esc(url)}">{esc(label)}</a>'
    return f"<span{cls}>{esc(label)}</span>"


def load_list(site_dir, title):
    """(schema, prepared items, generated fields) exactly as site_lists_to_xar."""
    list_dir = os.path.join(site_dir, "lists", title)
    with open(os.path.join(list_dir, "_schema_columns.json"), encoding="utf-8") as f:
        schema = {c["internal_name"]: c for c in json.load(f)}
    with open(os.path.join(list_dir, "items.json"), encoding="utf-8") as f:
        raw = sorted(json.load(f), key=lambda i: i.get("ID") or 0)
    stats = {"flattened": Counter(), "bad_dates": Counter()}
    items = prepare_items(raw, schema, stats)
    fields = lag.build_fields(schema, default_view(schema, items)["fields"], items)
    return schema, raw, fields


def list_space(root, slug, title):
    return f"{SITE_REF}.{lag.slugify(title)}"


def shortcuts_html(site_dir, title, slug):
    """Static links from the shortcuts list (URL column), SharePoint list
    links rewritten to the migrated item page when the list is migrated."""
    try:
        schema, raw, _ = load_list(site_dir, title)
    except OSError:
        return '<p class="sc-empty">Liste des raccourcis non trouvée.</p>'
    url_cols = [k for k, c in schema.items() if c.get("type") == "URL"]
    lists = {n.lower(): n for n in os.listdir(os.path.join(site_dir, "lists"))}
    out = []
    for item in raw:
        value = next((item.get(c) for c in url_cols if item.get(c)), None)
        url = value.get("Url") if isinstance(value, dict) else value
        label = (
            item.get("Title")
            or (value.get("Description") if isinstance(value, dict) else None)
            or url
        )
        m = re.search(
            rf"/{re.escape(slug)}/Lists/([^/]+)/DispForm\.aspx\?ID=(\d+)",
            url or "",
            re.I,
        )
        if m and m.group(1).lower() in lists:
            # Rewritten at render time to the XWiki item page.
            target = f"{lag.slugify(lists[m.group(1).lower()])}.item-{m.group(2)}"
            out.append(
                f'<li>#set($r = "${{siteSpace}}.{target}.WebHome")'
                f'<a href="$xwiki.getURL($r)">{esc(label)}</a></li>'
            )
        else:
            out.append(f"<li>{link_or_text(label, url)}</li>")
    return '<ul class="sc-links">' + "".join(out) + "</ul>"


def news_velocity(root, slug, cfg, author, tiles):
    space = list_space(root, slug, cfg["news_list"])
    colors = ", ".join(vstr(c) for c in tiles)
    return f"""
#set($colors = [{colors}])
#set($names = $services.query.xwql("where doc.space like :sp order by doc.creationDate desc").bindValue('sp', {vstr(space + '.item-%')}).setLimit({int(cfg.get('news_count', 8))}).execute())
<div class="sc-tiles">
#foreach($n in $names)
#set($d = $xwiki.getDocument($n))
#set($c = $colors.get($mathtool.mod($foreach.index, $colors.size())))
<a class="sc-tile" style="background:$c" href="$xwiki.getURL($n)">
<span class="sc-tile-date">Le $xwiki.formatDate($d.creationDate, "dd/MM 'à' HH:mm")#if($d.creator != {vstr(author)})<br/>par $escapetool.xml($xwiki.getPlainUserName($d.creatorReference))#end</span>
<span class="sc-tile-title">$escapetool.xml($d.plainTitle)</span>
</a>
#end
#if($names.isEmpty())<p class="sc-empty">Aucune annonce.</p>#end
</div>
<p class="sc-more"><a href="$xwiki.getURL({vstr(space + '.WebHome')})">+ Toutes les annonces</a></p>
"""


def recent_velocity(root, slug, count):
    docs = f"{SITE_REF}.Documents.%"
    return f"""
#set($names = $services.query.xwql("where doc.space like :sp and doc.name <> 'WebHome' and doc.name <> 'WebPreferences' order by doc.date desc").bindValue('sp', {vstr(docs)}).setLimit({int(count)}).execute())
<table class="sc-recent"><thead><tr><th>Bibliothèque</th><th>Document</th><th></th></tr></thead><tbody>
#foreach($n in $names)
#set($d = $xwiki.getDocument($n))
#set($lib = $d.documentReference.lastSpaceReference.name)
<tr><td><span class="sc-tag">$escapetool.xml($lib)</span></td>
<td><a href="$xwiki.getURL($n)">$escapetool.xml($d.plainTitle)</a></td>
<td class="sc-meta">$xwiki.formatDate($d.date, "EEEE d MMMM yyyy") par $escapetool.xml($xwiki.getPlainUserName($d.authorReference))</td></tr>
#end
</tbody></table>
"""


def my_documents_velocity(root, slug):
    docs = f"{SITE_REF}.Documents.%"
    return f"""
#if($isGuest)
<p class="sc-empty">Connectez-vous pour voir vos documents.</p>
#else
#set($names = $services.query.xwql("where doc.space like :sp and doc.creator = :u and doc.name <> 'WebHome' order by doc.date desc").bindValue('sp', {vstr(docs)}).bindValue('u', $xcontext.user).setLimit(10).execute())
#if($names.isEmpty())<p class="sc-empty">Aucun élément ne correspond à votre recherche.</p>#end
<ul class="sc-links">
#foreach($n in $names)#set($d = $xwiki.getDocument($n))<li><a href="$xwiki.getURL($n)">$escapetool.xml($d.plainTitle)</a></li>#end
</ul>
#end
"""


def block_velocity(site_dir, root, slug, block):
    title = block["list"]
    _, _, fields = load_list(site_dir, title)
    space = list_space(root, slug, title)
    status = next((f for f in fields if f["kind"] == "staticlist"), None)
    labels, excluded = "{}", "[]"
    if status:
        labels = (
            "{"
            + ", ".join(f"{vstr(k)}: {vstr(v)}" for k, v in status["choices"].items())
            + "}"
        )
        keys = [
            k
            for k, v in status["choices"].items()
            if v in block.get("exclude_status", [])
        ]
        excluded = "[" + ", ".join(vstr(k) for k in keys) + "]"
    prop = vstr(status["name"]) if status else "''"
    col = esc(status["title"]) if status else ""
    return f"""
#set($labels = {labels})
#set($excluded = {excluded})
#set($names = $services.query.xwql("where doc.space like :sp order by doc.creationDate desc").bindValue('sp', {vstr(space + '.item-%')}).execute())
#set($shown = 0)
<table class="sc-recent"><thead><tr><th>Titre</th><th>{col}</th><th>Créé le</th></tr></thead><tbody>
#foreach($n in $names)
#if($shown < {int(block.get('count', 5))})
#set($d = $xwiki.getDocument($n))
#set($s = "$!d.getValue({prop})")
#if(!$excluded.contains($s))
#set($shown = $shown + 1)
<tr><td><a href="$xwiki.getURL($n)">$escapetool.xml($d.plainTitle)</a></td><td>$escapetool.xml($!labels.get($s))</td><td class="sc-meta">$xwiki.formatDate($d.creationDate, "dd/MM/yyyy")</td></tr>
#end
#end
#end
</tbody></table>
<p class="sc-more"><a href="$xwiki.getURL({vstr(space + '.WebHome')})">Voir toute la liste</a></p>
"""


CSS = """
.sc-home{font-family:Arial,Helvetica,sans-serif;color:#333}
.sc-banner{background:@accent@;color:#fff;display:flex;align-items:center;gap:18px;padding:10px 20px;position:relative;overflow:hidden}
.sc-title{font-size:44px;letter-spacing:1px;font-weight:300}
.sc-sub{font-size:11px;line-height:1.05;text-transform:uppercase;font-weight:bold;opacity:.95}
.sc-search{margin-left:auto;display:flex;background:#fff;border-radius:20px;padding:4px 12px}
.sc-search input{border:0;outline:0;width:260px;font-size:14px}
.sc-badge{position:absolute;right:-30px;top:18px;transform:rotate(-20deg);background:@badge@;color:#fff;font-weight:bold;padding:4px 40px;font-size:15px}
.sc-nav{display:flex;flex-wrap:wrap;gap:6px 38px;padding:16px 26px;border-bottom:1px solid #ddd;background:#fff}
.sc-nav a,.sc-nav span{color:#555;text-transform:uppercase;font-weight:bold;font-size:15px;text-decoration:none}
.sc-cols{display:flex;gap:24px;margin-top:22px;align-items:flex-start}
.sc-main{flex:1;min-width:0}.sc-side{width:330px}
.sc-h{color:@accent@;text-transform:uppercase;font-size:22px;font-weight:bold;margin:8px 0 12px}
.sc-side .sc-h{color:#333}
.sc-tiles{display:flex;gap:10px;overflow-x:auto;scroll-snap-type:x mandatory;padding-bottom:8px}
.sc-tile{flex:0 0 172px;height:172px;color:#fff !important;text-decoration:none !important;padding:12px;display:flex;flex-direction:column;justify-content:space-between;scroll-snap-align:start;box-sizing:border-box}
.sc-tile-date{font-size:13px;font-style:italic;text-align:right}
.sc-tile-title{font-weight:bold;font-size:17px;line-height:1.3;max-height:5.2em;overflow:hidden}
.sc-panel{background:#fff;padding:14px 20px;margin:16px 0}
.sc-linkpanel a,.sc-linkpanel span{display:inline-block;font-size:21px;margin:4px 40px 4px 0;color:@link@}
.sc-linkpanel .sc-linkpanel-title{display:block}
.sc-recent{width:100%;border-collapse:collapse}
.sc-recent th{text-align:left;color:#777;font-size:13px;text-transform:uppercase;border-bottom:2px solid #eee;padding:6px}
.sc-recent td{padding:8px 6px;border-bottom:1px solid #eee;vertical-align:top}
.sc-tag{background:@tag@;color:#fff;font-weight:bold;padding:2px 6px;font-size:12px;text-transform:uppercase}
.sc-meta{color:#888;font-size:13px;white-space:nowrap;text-align:right}
.sc-links{list-style:none;padding:0;margin:0}.sc-links li{padding:5px 0 5px 14px;position:relative}
.sc-links li:before{content:"·";color:@accent@;position:absolute;left:2px;font-weight:bold}
.sc-more{text-align:right;font-style:italic;margin:4px 0 0}.sc-empty{color:#888}
@media (max-width:900px){.sc-cols{flex-direction:column}.sc-side{width:100%}.sc-search input{width:140px}}
"""


def build_home(site_dir, root, slug, cfg, author):
    nav = "".join(link_or_text(n["label"], n.get("url")) for n in cfg.get("nav", []))
    palette = colors(cfg)
    css = CSS
    for key in ("accent", "link", "tag", "badge"):
        css = css.replace(f"@{key}@", palette[key])
    panel = cfg.get("links_panel") or {}
    panel_html = ""
    if panel:
        panel_html = (
            '<div class="sc-panel sc-linkpanel">'
            + f'<span class="sc-linkpanel-title">{esc(panel.get("title", ""))}</span>'
            + "".join(
                link_or_text(l["label"], l.get("url")) for l in panel.get("links", [])
            )
            + "</div>"
        )
    blocks = "".join(
        f'<div class="sc-panel"><div class="sc-h">{esc(b["title"])}</div>'
        + block_velocity(site_dir, root, slug, b)
        + "</div>"
        for b in cfg.get("blocks", [])
    )
    subtitle = "<br/>".join(esc(s) for s in cfg.get("subtitle", []))
    return f"""{{{{velocity}}}}
#set($siteSpace = {vstr(SITE_REF)})
{{{{html clean="false"}}}}
<style>#[[{css}]]#</style>
<div class="sc-home">
<div class="sc-banner">
<div class="sc-title">{esc(cfg.get('title', slug))}</div><div class="sc-sub">{subtitle}</div>
<form class="sc-search" action="$xwiki.getURL('Main.Search')" method="get"><input type="text" name="text" placeholder="Rechercher dans Tout"/></form>
{f'<div class="sc-badge">{esc(cfg["badge"])}</div>' if cfg.get('badge') else ''}
</div>
<nav class="sc-nav">{nav}</nav>
<div class="sc-cols"><div class="sc-main">
<div class="sc-h">A la une</div>
{news_velocity(root, slug, cfg, author, palette['tiles'])}
{panel_html}
<div class="sc-panel"><div class="sc-h">Activités récentes</div>
{recent_velocity(root, slug, cfg.get('recent_count', 10))}
</div>
{blocks}
</div><div class="sc-side">
<div class="sc-panel"><div class="sc-h">&#9734; Mes raccourcis</div>
{shortcuts_html(site_dir, cfg['shortcuts_list'], slug) if cfg.get('shortcuts_list') else ''}
</div>
<div class="sc-panel"><div class="sc-h">Mes documents</div>
{my_documents_velocity(root, slug)}
</div>
</div></div>
</div>
{{{{/html}}}}
{{{{/velocity}}}}"""


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root_name")
    parser.add_argument("site_slug")
    parser.add_argument("--author", default="XWiki.Admin")
    args = parser.parse_args()

    cfg_path = os.path.join(
        POC_DIR, "home_config", f"{args.root_name}_{args.site_slug}.json"
    )
    if not os.path.exists(cfg_path):
        print(f"No home config ({cfg_path}): home page left as converted.")
        return
    with open(cfg_path, encoding="utf-8") as f:
        cfg = json.load(f)

    output_dir = OUTPUT_DIR
    site_dir = os.path.join(output_dir, "extraction", args.root_name, args.site_slug)
    with open(os.path.join(site_dir, "site_metadata.json"), encoding="utf-8") as f:
        site_title = json.load(f).get("Title") or args.site_slug

    global SITE_REF
    SITE_REF = space_reference(site_spaces_from_dir(site_dir))
    content = build_home(site_dir, args.root_name, args.site_slug, cfg, args.author)
    spaces = site_spaces_from_dir(site_dir)
    doc = build_document_xml(
        spaces,
        "WebHome",
        site_title,
        content,
        [],
        creator=args.author,
        author=args.author,
        created=datetime.now(timezone.utc),
    )
    out_dir = os.path.join(POC_DIR, "out", f"{args.root_name}_{args.site_slug}")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "home.xar")
    write_xar(
        out,
        f"SharePoint {args.root_name}/{args.site_slug} home",
        [(spaces, "WebHome", doc)],
    )
    print(f"Home page generated: {out}")


if __name__ == "__main__":
    main()
