"""Generate an XWiki application (class, sheet, template, entries, Live Data
page) from an extracted SharePoint generic list.

Same XML layout as an App Within Minutes export, except: no UIExtension
object, a {{liveData}} home page instead of #livetable, and long texts
stored as PureText.

Entry values come from items.json. Nothing is printed except names and counts.
"""

import argparse
import json
import os
import re
import sys
import unicodedata
import uuid
from collections import Counter
from datetime import datetime, timezone
from xml.sax.saxutils import escape

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import DISPLAY_TZ, OUTPUT_DIR, ROOT_SPACE  # noqa: E402
from list_view_renderer import CONFIGURED_VIEWS, _TextExtractor  # noqa: E402
from xar_generator import write_xar  # noqa: E402

# Author of generated pages (needs script right). Overridden by --author.
AUTHOR = "XWiki.Admin"
TITLE_FIELDS = {"LinkTitle", "LinkTitleNoMenu", "Title"}
DATE_FORMAT = "dd/MM/yyyy"
DATE_DISPLAYER = escape('{{include reference="AppWithinMinutes.DateDisplayer" /}}')
# Class, sheet, template, template provider, home page.
APP_PAGE_COUNT = 5


def slugify(text):
    """ASCII CamelCase name, safe as an XWiki space or page name."""
    ascii_text = (
        unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    )
    words = re.findall(r"[A-Za-z0-9]+", ascii_text)
    return "".join(word[:1].upper() + word[1:] for word in words) or "Liste"


def property_name(internal_name):
    """XWiki property name: letters, digits and underscores, starting with a letter."""
    name = re.sub(r"[^A-Za-z0-9_]", "_", internal_name)
    return name if name[:1].isalpha() else "f" + name


def reference(spaces, page):
    escaped = [part.replace("\\", "\\\\").replace(".", "\\.") for part in spaces]
    return ".".join(escaped + [page])


def millis(moment):
    return str(int(moment.timestamp() * 1000))


def xwiki_date(value):
    """SharePoint UTC date string to the XWiki stored format, in local time."""
    moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return moment.astimezone(DISPLAY_TZ).strftime("%Y-%m-%d %H:%M:%S.0")


def note_text(value):
    text = str(value)
    if not text.lstrip().startswith("<"):
        return text
    parser = _TextExtractor()
    parser.feed(text)
    parser.close()
    return "\n".join(parser.lines())


def build_fields(schema, view_fields, items):
    """Ordered field descriptors for the class, from the view columns."""
    fields = []
    for internal in view_fields:
        if internal in TITLE_FIELDS:
            continue  # shown as the entry page title (doc.title)
        column = schema.get(internal, {"title": internal, "type": "Text"})
        field = {
            "internal": internal,
            "name": property_name(internal),
            "title": column["title"],
            "sp_type": column["type"],
        }
        if column["type"] == "DateTime":
            field["kind"] = "date"
        elif column["type"] == "Note":
            field["kind"] = "textarea"
        elif column["type"] == "Choice":
            field["kind"] = "staticlist"
            labels = sorted(
                {str(item[internal]) for item in items if item.get(internal)},
                key=lambda label: (len(label), label),
            )
            field["choices"] = {str(i + 1): label for i, label in enumerate(labels)}
        else:
            field["kind"] = "string"
        fields.append(field)
    return fields


def property_xml(field, number, indent):
    pad = " " * indent
    common_end = (
        f"{pad}  <unmodifiable>0</unmodifiable>\n"
        f"{pad}  <validationMessage/>\n"
        f"{pad}  <validationRegExp/>\n"
    )
    name = escape(field["name"])
    pretty = escape(field["title"])
    if field["kind"] == "date":
        body = (
            f"{pad}  <customDisplay>{DATE_DISPLAYER}</customDisplay>\n"
            f"{pad}  <dateFormat>{DATE_FORMAT}</dateFormat>\n"
            f"{pad}  <disabled>0</disabled>\n"
            f"{pad}  <emptyIsToday>0</emptyIsToday>\n"
            f"{pad}  <hint/>\n"
            f"{pad}  <name>{name}</name>\n"
            f"{pad}  <number>{number}</number>\n"
            f"{pad}  <picker>1</picker>\n"
            f"{pad}  <prettyName>{pretty}</prettyName>\n"
            f"{pad}  <size>20</size>\n"
            + common_end
            + f"{pad}  <classType>com.xpn.xwiki.objects.classes.DateClass</classType>\n"
        )
    elif field["kind"] == "textarea":
        body = (
            f"{pad}  <contenttype>PureText</contenttype>\n"
            f"{pad}  <customDisplay/>\n"
            f"{pad}  <disabled>0</disabled>\n"
            f"{pad}  <editor>PureText</editor>\n"
            f"{pad}  <hint/>\n"
            f"{pad}  <name>{name}</name>\n"
            f"{pad}  <number>{number}</number>\n"
            f"{pad}  <picker>0</picker>\n"
            f"{pad}  <prettyName>{pretty}</prettyName>\n"
            f"{pad}  <rows>5</rows>\n"
            f"{pad}  <size>40</size>\n"
            + common_end
            + f"{pad}  <classType>com.xpn.xwiki.objects.classes.TextAreaClass</classType>\n"
        )
    elif field["kind"] == "staticlist":
        values = "|".join(
            f"{key}={label.replace('|', '/').replace('=', '-')}"
            for key, label in field["choices"].items()
        )
        body = (
            f"{pad}  <cache>0</cache>\n"
            f"{pad}  <customDisplay/>\n"
            f"{pad}  <defaultValue/>\n"
            f"{pad}  <disabled>0</disabled>\n"
            f"{pad}  <displayType>select</displayType>\n"
            f"{pad}  <freeText/>\n"
            f"{pad}  <hint/>\n"
            f"{pad}  <multiSelect>0</multiSelect>\n"
            f"{pad}  <name>{name}</name>\n"
            f"{pad}  <number>{number}</number>\n"
            f"{pad}  <picker>0</picker>\n"
            f"{pad}  <prettyName>{pretty}</prettyName>\n"
            f"{pad}  <relationalStorage>1</relationalStorage>\n"
            f"{pad}  <separator> </separator>\n"
            f"{pad}  <separators> ,|</separators>\n"
            f"{pad}  <size>1</size>\n"
            f"{pad}  <sort>id</sort>\n"
            + common_end
            + f"{pad}  <values>{escape(values)}</values>\n"
            f"{pad}  <classType>com.xpn.xwiki.objects.classes.StaticListClass</classType>\n"
        )
    else:
        body = (
            f"{pad}  <customDisplay/>\n"
            f"{pad}  <disabled>0</disabled>\n"
            f"{pad}  <hint/>\n"
            f"{pad}  <name>{name}</name>\n"
            f"{pad}  <number>{number}</number>\n"
            f"{pad}  <picker>0</picker>\n"
            f"{pad}  <prettyName>{pretty}</prettyName>\n"
            f"{pad}  <size>30</size>\n"
            + common_end
            + f"{pad}  <classType>com.xpn.xwiki.objects.classes.StringClass</classType>\n"
        )
    return f"{pad}<{name}>\n{body}{pad}</{name}>\n"


def class_xml(class_ref, fields, indent):
    pad = " " * indent
    header = (
        f"{pad}<class>\n"
        f"{pad}  <name>{escape(class_ref)}</name>\n"
        f"{pad}  <customClass/>\n"
        f"{pad}  <customMapping/>\n"
        f"{pad}  <defaultViewSheet/>\n"
        f"{pad}  <defaultEditSheet/>\n"
        f"{pad}  <defaultWeb/>\n"
        f"{pad}  <nameField/>\n"
        f"{pad}  <validationScript/>\n"
    )
    props = "".join(
        property_xml(field, number, indent + 2)
        for number, field in enumerate(fields, start=1)
    )
    return f"{header}{props}{pad}</class>\n"


# Definitions of system classes, copied from the reference export.
PAGE_CLASS_SHEET_PROPERTY = """      <sheet>
        <cache>0</cache>
        <classname/>
        <customDisplay/>
        <disabled>0</disabled>
        <displayType>input</displayType>
        <hint/>
        <idField/>
        <multiSelect>0</multiSelect>
        <name>sheet</name>
        <number>1</number>
        <picker>1</picker>
        <prettyName>Sheet</prettyName>
        <relationalStorage>0</relationalStorage>
        <separator> </separator>
        <separators/>
        <size>30</size>
        <sort>none</sort>
        <sql/>
        <unmodifiable>0</unmodifiable>
        <validationMessage/>
        <validationRegExp/>
        <valueField/>
        <classType>com.xpn.xwiki.objects.classes.PageClass</classType>
      </sheet>
"""

TEMPLATE_PROVIDER_CLASS = """    <class>
      <name>XWiki.TemplateProviderClass</name>
      <customClass/>
      <customMapping/>
      <defaultViewSheet/>
      <defaultEditSheet/>
      <defaultWeb/>
      <nameField/>
      <validationScript/>
      <action>
        <cache>0</cache>
        <customDisplay/>
        <disabled>0</disabled>
        <displayType>select</displayType>
        <multiSelect>0</multiSelect>
        <name>action</name>
        <number>3</number>
        <picker>0</picker>
        <prettyName>Action on create</prettyName>
        <relationalStorage>0</relationalStorage>
        <separator> </separator>
        <separators> ,|</separators>
        <size>1</size>
        <sort>none</sort>
        <unmodifiable>0</unmodifiable>
        <validationMessage/>
        <validationRegExp/>
        <values>edit|saveandedit|saveandview</values>
        <classType>com.xpn.xwiki.objects.classes.StaticListClass</classType>
      </action>
      <creationRestrictions>
        <cache>0</cache>
        <classname/>
        <customDisplay/>
        <disabled>0</disabled>
        <displayType>input</displayType>
        <idField/>
        <multiSelect>1</multiSelect>
        <name>creationRestrictions</name>
        <number>9</number>
        <picker>1</picker>
        <prettyName>Creation Restrictions</prettyName>
        <relationalStorage>1</relationalStorage>
        <separator> ,</separator>
        <separators>,</separators>
        <size>1</size>
        <sort>none</sort>
        <sql>select distinct doc.web from XWikiDocument doc</sql>
        <unmodifiable>0</unmodifiable>
        <validationMessage/>
        <validationRegExp/>
        <valueField/>
        <classType>com.xpn.xwiki.objects.classes.DBListClass</classType>
      </creationRestrictions>
      <creationRestrictionsAreSuggestions>
        <customDisplay/>
        <defaultValue/>
        <disabled>0</disabled>
        <displayFormType>checkbox</displayFormType>
        <displayType/>
        <name>creationRestrictionsAreSuggestions</name>
        <number>10</number>
        <prettyName>Creation Restrictions Are Suggestions</prettyName>
        <unmodifiable>0</unmodifiable>
        <validationMessage/>
        <validationRegExp/>
        <classType>com.xpn.xwiki.objects.classes.BooleanClass</classType>
      </creationRestrictionsAreSuggestions>
      <description>
        <customDisplay/>
        <disabled>0</disabled>
        <name>description</name>
        <number>4</number>
        <picker>0</picker>
        <prettyName>description</prettyName>
        <size>30</size>
        <unmodifiable>0</unmodifiable>
        <validationMessage/>
        <validationRegExp/>
        <classType>com.xpn.xwiki.objects.classes.StringClass</classType>
      </description>
      <icon>
        <customDisplay/>
        <disabled>0</disabled>
        <name>icon</name>
        <number>6</number>
        <picker>0</picker>
        <prettyName>icon</prettyName>
        <size>30</size>
        <unmodifiable>0</unmodifiable>
        <validationMessage/>
        <validationRegExp/>
        <classType>com.xpn.xwiki.objects.classes.StringClass</classType>
      </icon>
      <name>
        <customDisplay/>
        <disabled>0</disabled>
        <name>name</name>
        <number>1</number>
        <picker>0</picker>
        <prettyName>name</prettyName>
        <size>30</size>
        <unmodifiable>0</unmodifiable>
        <validationMessage/>
        <validationRegExp/>
        <classType>com.xpn.xwiki.objects.classes.StringClass</classType>
      </name>
      <spaces>
        <cache>0</cache>
        <classname/>
        <customDisplay/>
        <disabled>0</disabled>
        <displayType>checkbox</displayType>
        <idField/>
        <multiSelect>1</multiSelect>
        <name>spaces</name>
        <number>7</number>
        <picker>0</picker>
        <prettyName>spaces</prettyName>
        <relationalStorage>0</relationalStorage>
        <separator>,</separator>
        <separators>,</separators>
        <size>10</size>
        <sort>none</sort>
        <sql>select distinct doc.web from XWikiDocument doc order by doc.web</sql>
        <unmodifiable>0</unmodifiable>
        <validationMessage/>
        <validationRegExp/>
        <valueField/>
        <classType>com.xpn.xwiki.objects.classes.DBListClass</classType>
      </spaces>
      <template>
        <cache>0</cache>
        <classname/>
        <customDisplay/>
        <disabled>0</disabled>
        <displayType>input</displayType>
        <hint/>
        <idField/>
        <multiSelect>0</multiSelect>
        <name>template</name>
        <number>2</number>
        <picker>1</picker>
        <prettyName>template</prettyName>
        <relationalStorage>0</relationalStorage>
        <separator> </separator>
        <separators/>
        <size>30</size>
        <sort>none</sort>
        <sql/>
        <unmodifiable>0</unmodifiable>
        <validationMessage/>
        <validationRegExp/>
        <valueField/>
        <classType>com.xpn.xwiki.objects.classes.PageClass</classType>
      </template>
      <terminal>
        <customDisplay/>
        <defaultValue/>
        <disabled>0</disabled>
        <displayFormType>select</displayFormType>
        <displayType/>
        <name>terminal</name>
        <number>5</number>
        <prettyName>terminal</prettyName>
        <unmodifiable>0</unmodifiable>
        <validationMessage/>
        <validationRegExp/>
        <classType>com.xpn.xwiki.objects.classes.BooleanClass</classType>
      </terminal>
      <visibilityRestrictions>
        <cache>0</cache>
        <classname/>
        <customDisplay/>
        <disabled>0</disabled>
        <displayType>input</displayType>
        <idField/>
        <multiSelect>1</multiSelect>
        <name>visibilityRestrictions</name>
        <number>8</number>
        <picker>0</picker>
        <prettyName>Visibility Restrictions</prettyName>
        <relationalStorage>1</relationalStorage>
        <separator> ,</separator>
        <separators>,</separators>
        <size>1</size>
        <sort>none</sort>
        <sql>select distinct doc.web from XWikiDocument doc order by doc.web</sql>
        <unmodifiable>0</unmodifiable>
        <validationMessage/>
        <validationRegExp/>
        <valueField/>
        <classType>com.xpn.xwiki.objects.classes.DBListClass</classType>
      </visibilityRestrictions>
    </class>
"""


def sheet_binding_object(doc_ref, class_name, number, sheet):
    return (
        "  <object>\n"
        f"    <name>{escape(doc_ref)}</name>\n"
        f"    <number>{number}</number>\n"
        f"    <className>{class_name}</className>\n"
        f"    <guid>{uuid.uuid4()}</guid>\n"
        "    <class>\n"
        f"      <name>{class_name}</name>\n"
        "      <customClass/>\n"
        "      <customMapping/>\n"
        "      <defaultViewSheet/>\n"
        "      <defaultEditSheet/>\n"
        "      <defaultWeb/>\n"
        "      <nameField/>\n"
        "      <validationScript/>\n" + PAGE_CLASS_SHEET_PROPERTY + "    </class>\n"
        "    <property>\n"
        f"      <sheet>{escape(sheet)}</sheet>\n"
        "    </property>\n"
        "  </object>\n"
    )


def entry_object(doc_ref, class_ref, fields, values):
    props = "".join(
        "    <property>\n"
        f"      <{field['name']}>{escape(values.get(field['name'], ''))}</{field['name']}>\n"
        "    </property>\n"
        for field in fields
        if field["name"] in values
    )
    return (
        "  <object>\n"
        f"    <name>{escape(doc_ref)}</name>\n"
        "    <number>0</number>\n"
        f"    <className>{escape(class_ref)}</className>\n"
        f"    <guid>{uuid.uuid4()}</guid>\n"
        + class_xml(class_ref, fields, 4)
        + props
        + "  </object>\n"
    )


def document_xml(
    spaces,
    page,
    title,
    content,
    *,
    parent,
    syntax="xwiki/2.1",
    hidden=False,
    body_extra="",
    created=None,
    modified=None,
):
    now = datetime.now(timezone.utc)
    created = created or now
    modified = modified or created
    doc_ref = reference(spaces, page)
    web = reference(spaces[:-1], spaces[-1])
    return (
        "<?xml version='1.1' encoding='UTF-8'?>\n"
        f'<xwikidoc version="1.6" reference="{escape(doc_ref)}" locale="">\n'
        f"  <web>{escape(web)}</web>\n"
        f"  <name>{escape(page)}</name>\n"
        "  <language/>\n"
        "  <defaultLanguage/>\n"
        "  <translation>0</translation>\n"
        f"  <creator>{AUTHOR}</creator>\n"
        f"  <creationDate>{millis(created)}</creationDate>\n"
        f"  <parent>{escape(parent)}</parent>\n"
        f"  <author>{AUTHOR}</author>\n"
        f"  <originalMetadataAuthor>{AUTHOR}</originalMetadataAuthor>\n"
        f"  <contentAuthor>{AUTHOR}</contentAuthor>\n"
        f"  <date>{millis(modified)}</date>\n"
        f"  <contentUpdateDate>{millis(modified)}</contentUpdateDate>\n"
        "  <version>1.1</version>\n"
        f"  <title>{escape(title)}</title>\n"
        "  <comment/>\n"
        "  <minorEdit>false</minorEdit>\n"
        f"  <syntaxId>{syntax}</syntaxId>\n"
        f"  <hidden>{'true' if hidden else 'false'}</hidden>\n"
        + (f"  <content>{escape(content)}</content>\n" if content else "  <content/>\n")
        + body_extra
        + "</xwikidoc>\n"
    )


def sheet_content(class_ref, fields):
    """Velocity sheet, same structure as the App Within Minutes sheet."""
    blocks = []
    for field in fields:
        name = field["name"]
        blocks.append(
            f"    <dt #if (!$editing && $hasEdit)\n"
            f'        class="editableProperty"\n'
            f"        data-property=\"$escapetool.xml($services.model.serialize($object.getPropertyReference('{name}')))\"\n"
            f'        data-property-type="object"#end>\n'
            f'      <label#if ($editing) for="{class_ref}_0_{name}"#end>\n'
            f"        $escapetool.xml($doc.displayPrettyName('{name}', false, false))\n"
            f"      </label>\n"
            f"    </dt>\n"
            f"    <dd>$doc.display('{name}')</dd>\n"
        )
    return (
        "{{velocity}}\n"
        f"#set ($object = $doc.getObject('{class_ref}'))\n"
        "#if (!$object)\n"
        "  #stop\n"
        "#end\n"
        "#set ($discard = $xwiki.jsfx.use('uicomponents/edit/editableProperty.js', {\n"
        "  'forceSkinAction': true,\n"
        "  'language': $xcontext.locale\n"
        "}))\n"
        "#set ($discard = $doc.use($object))\n"
        "#set ($editing = $xcontext.action == 'edit')\n"
        '{{html wiki="true" clean="false"}}\n'
        '<div class="xform">\n'
        "  <dl>\n" + "".join(blocks) + "  </dl>\n"
        "</div>\n"
        "{{/html}}\n"
        "{{/velocity}}"
    )


def live_data_macro(macro_id, class_ref, view_fields, fields, row_limit):
    by_internal = {field["internal"]: field["name"] for field in fields}
    properties = [
        "doc.title" if internal in TITLE_FIELDS else by_internal[internal]
        for internal in view_fields
        if internal in TITLE_FIELDS or internal in by_internal
    ]
    return (
        f'{{{{liveData id="{macro_id}" source="liveTable" '
        f'sourceParameters="className={class_ref}&translationPrefix=platform.index." '
        f'properties="{",".join(properties)}" limit="{row_limit}"}}}}{{{{/liveData}}}}'
    )


def entry_values(item, fields):
    values = {}
    for field in fields:
        raw = item.get(field["internal"])
        if raw is None or raw == "":
            continue
        if field["kind"] == "date":
            values[field["name"]] = xwiki_date(raw)
        elif field["kind"] == "textarea":
            values[field["name"]] = note_text(raw)
        elif field["kind"] == "staticlist":
            keys = {label: key for key, label in field["choices"].items()}
            values[field["name"]] = keys[str(raw)]
        else:
            values[field["name"]] = str(raw)
    return values


def parse_sp_datetime(value):
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except (TypeError, ValueError):
        return None


def build_list_app(spaces, list_title, schema, items, view, limit=None):
    """List of (spaces, page, xml) for the whole application."""
    app = slugify(list_title)
    code = spaces + ["Code"]
    class_ref = reference(code, f"{app}Class")
    template_ref = reference(code, f"{app}Template")
    home_ref = reference(spaces, "WebHome")
    fields = build_fields(schema, view["fields"], items)
    pages = []

    class_body = (
        class_xml(class_ref, fields, 2)
        + sheet_binding_object(class_ref, "XWiki.ClassSheetBinding", 0, f"{app}Sheet")
        + sheet_binding_object(
            class_ref, "XWiki.DocumentSheetBinding", 0, "XWiki.ClassSheet"
        )
    )
    pages.append(
        (
            code,
            f"{app}Class",
            document_xml(
                code,
                f"{app}Class",
                f"{list_title} Class",
                "",
                parent=home_ref,
                hidden=True,
                body_extra=class_body,
            ),
        )
    )
    pages.append(
        (
            code,
            f"{app}Sheet",
            document_xml(
                code,
                f"{app}Sheet",
                "",
                sheet_content(class_ref, fields),
                parent=class_ref,
                hidden=True,
            ),
        )
    )
    pages.append(
        (
            code,
            f"{app}Template",
            document_xml(
                code,
                f"{app}Template",
                "",
                "",
                parent=class_ref,
                hidden=True,
                body_extra=entry_object(template_ref, class_ref, fields, {}),
            ),
        )
    )
    provider_ref = reference(code, f"{app}TemplateProvider")
    provider_object = (
        "  <object>\n"
        f"    <name>{escape(provider_ref)}</name>\n"
        "    <number>0</number>\n"
        "    <className>XWiki.TemplateProviderClass</className>\n"
        f"    <guid>{uuid.uuid4()}</guid>\n"
        + TEMPLATE_PROVIDER_CLASS
        + "    <property>\n      <action>edit</action>\n    </property>\n"
        "    <property>\n      <creationRestrictions>\n"
        f"        <value>{escape(reference(spaces[:-1], spaces[-1]))}</value>\n"
        "      </creationRestrictions>\n    </property>\n"
        "    <property>\n      <creationRestrictionsAreSuggestions>1</creationRestrictionsAreSuggestions>\n    </property>\n"
        f"    <property>\n      <description>{escape(list_title)}</description>\n    </property>\n"
        "    <property>\n      <icon>application_edit</icon>\n    </property>\n"
        f"    <property>\n      <name>{escape(list_title)}</name>\n    </property>\n"
        "    <property>\n      <spaces/>\n    </property>\n"
        f"    <property>\n      <template>{escape(template_ref)}</template>\n    </property>\n"
        "    <property>\n      <terminal>0</terminal>\n    </property>\n"
        "    <property>\n      <visibilityRestrictions/>\n    </property>\n"
        "  </object>\n"
    )
    pages.append(
        (
            code,
            f"{app}TemplateProvider",
            document_xml(
                code,
                f"{app}TemplateProvider",
                f"{list_title} Template Provider",
                "",
                parent=class_ref,
                syntax="xwiki/2.0",
                hidden=True,
                body_extra=provider_object,
            ),
        )
    )

    macro = live_data_macro(
        app.lower(), class_ref, view["fields"], fields, view["row_limit"]
    )
    pages.append(
        (
            spaces,
            "WebHome",
            document_xml(spaces, "WebHome", list_title, macro, parent=""),
        )
    )

    selected = items if limit is None else items[:limit]
    title_source = "Title"
    for item in selected:
        entry_spaces = spaces + [f"item-{item['ID']}"]
        entry_ref = reference(entry_spaces, "WebHome")
        title = str(item.get(title_source) or f"Élément {item['ID']}")
        pages.append(
            (
                entry_spaces,
                "WebHome",
                document_xml(
                    entry_spaces,
                    "WebHome",
                    title,
                    "",
                    parent=home_ref,
                    body_extra=entry_object(
                        entry_ref, class_ref, fields, entry_values(item, fields)
                    ),
                    created=parse_sp_datetime(item.get("Created")),
                    modified=parse_sp_datetime(item.get("Modified")),
                ),
            )
        )

    return pages, fields


def main():
    global AUTHOR
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root_name", help="root name given to the extractor")
    parser.add_argument("site_slug", help="site folder under extraction/<root>/")
    parser.add_argument(
        "list_title", help="list folder under lists/, or a key of CONFIGURED_VIEWS"
    )
    parser.add_argument("--limit", type=int, help="number of entries (default: all)")
    parser.add_argument(
        "--chunk",
        type=int,
        help="split into an app XAR and entry XARs of this many pages",
    )
    parser.add_argument(
        "--author", default=AUTHOR, help="existing XWiki user with script right"
    )
    args = parser.parse_args()
    AUTHOR = args.author

    # Imported here: site_lists_to_xar imports this module.
    from site_lists_to_xar import default_view, prepare_items

    view = CONFIGURED_VIEWS.get(args.list_title)
    site_dir = os.path.join(OUTPUT_DIR, "extraction", args.root_name, args.site_slug)
    list_dir = view["list_dir"] if view else os.path.join("lists", args.list_title)
    list_path = os.path.join(site_dir, list_dir)
    with open(os.path.join(list_path, "_schema_columns.json"), encoding="utf-8") as f:
        schema = {column["internal_name"]: column for column in json.load(f)}
    with open(os.path.join(list_path, "items.json"), encoding="utf-8") as f:
        items = sorted(json.load(f), key=lambda item: item.get("ID") or 0)
    items = prepare_items(items, schema, {"flattened": Counter(), "bad_dates": Counter()})
    view = view or default_view(schema, items)

    # Test space, apart from the migrated sites.
    spaces = [
        f"{ROOT_SPACE}Lists",
        args.root_name,
        args.site_slug,
        slugify(args.list_title),
    ]
    pages, fields = build_list_app(
        spaces, args.list_title, schema, items, view, args.limit
    )
    kinds = Counter(field["kind"] for field in fields)
    print(f"  Class: {len(fields)} properties {dict(kinds)}")
    for field in fields:
        if field["kind"] == "staticlist":
            print(f"  {field['name']}: {len(field['choices'])} choices")
    app_pages, entry_pages = pages[:APP_PAGE_COUNT], pages[APP_PAGE_COUNT:]
    print(f"  Entries: {len(entry_pages)} of {len(items)}")
    base = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        f"{args.root_name}_{args.site_slug}_{slugify(args.list_title)}",
    )
    if not args.chunk:
        write_xar(f"{base}.xar", f"{args.site_slug} {args.list_title}", pages)
        print(f"Generated: {base}.xar ({len(pages)} page(s))")
        return
    write_xar(f"{base}_app.xar", f"{args.site_slug} {args.list_title} app", app_pages)
    print(f"Generated: {base}_app.xar ({len(app_pages)} page(s))")
    for start in range(0, len(entry_pages), args.chunk):
        chunk = entry_pages[start : start + args.chunk]
        number = start // args.chunk + 1
        path = f"{base}_entries_{number:02d}.xar"
        write_xar(path, f"{args.site_slug} {args.list_title} {number}", chunk)
        print(f"Generated: {path} ({len(chunk)} page(s))")


if __name__ == "__main__":
    main()
