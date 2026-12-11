# SharePoint to XWiki

Import an on-premises SharePoint site, as extracted by
[sharepoint_extractor](https://github.com/Ville-Eurometropole-Strasbourg/sharepoint_extractor),
into [XWiki](https://www.xwiki.org).

For each extracted site, it migrates:

- web pages (wiki and publishing pages), with their creator, last author and dates;
- generic lists, as XWiki applications (class, sheet, template, Live Data table), one page per item, item attachments included;
- document libraries, one page per file, with the file's **full SharePoint version history** (author, date and content of every version);
- the people who appear in the site, as XWiki user pages;
- permissions: SharePoint groups become XWiki groups, and site, list and library permissions become XWiki rights;
- optionally, an intranet-style home page (banner, menu, news, recent activity, shortcuts).

Content is written as XAR packages, imported through the XWiki REST API. A
XAR is used rather than plain REST calls because it is the only way to set
the author and date of past versions of pages and attachments.

Built during a migration study of a SharePoint Server 2019 farm, and tested
against the `xwiki:lts-postgres-tomcat` Docker image. Validate the result on
a copy of your own data before any real migration.

## Requirements

- Python 3.9 or later, and `requests` (`pip install -r requirements.txt`).
- An extraction made with sharepoint_extractor: metadata, files, past versions,
  pages and permissions of the sites to migrate (see [Input](#input)).
- An XWiki instance and an account with admin rights (the XAR import is a
  backup import). For tests, `docker compose up -d` starts one on
  <http://localhost:8090>.

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env
# fill in .env (see Configuration)

# dry runs first: nothing is written to XWiki
python3 push_users_to_xwiki.py <root> <site>
python3 push_rights_to_xwiki.py <root> <site>

# generate the XARs, import them, then create users and rights
python3 migrate_site.py all <root> <site> --author XWiki.Admin

# where it stands
python3 migrate_site.py status <root> <site>
```

`<root>` is the root name given to the extractor (`SPX_ROOT_NAME`), `<site>`
the site's folder under `extraction/<root>/`.

## Configuration

Settings are environment variables, also read from a `.env` file in the
current directory or in this folder (an environment variable always wins).

| Variable | Required | Description |
|---|---|---|
| `XWIKI_URL` | to write | XWiki base URL, without trailing slash and without `/xwiki`, e.g. `http://localhost:8090`. |
| `XWIKI_ADMIN_USER` | to write | XWiki account with admin rights. |
| `XWIKI_ADMIN_PASSWORD` | to write | Its password. |
| `SPX_OUTPUT_DIR` | no | Extractor output folder, the one that holds `extraction/`. Default `./discovery_output`. Same variable as the extractor. |
| `XWIKI_ROOT_SPACE` | no | XWiki space that holds every migrated site. Default `SharePoint`. |
| `DISPLAY_TIMEZONE` | no | IANA time zone of the dates shown in generated pages, e.g. `Europe/Paris`. Default `UTC`. SharePoint stores UTC. |

Generating XARs needs no XWiki access; only importing and the `--apply` runs do.

## Input

The extractor's layout, per site:

```
<SPX_OUTPUT_DIR>/extraction/<root>/<site>/
├── site_metadata.json                   title, ServerRelativeUrl
├── permissions.json                     site permissions, lists with broken inheritance
├── documents/<library>/
│   └── <folders>/<file>                 current version
│       <folders>/<file>.meta.json       metadata (authors and dates: enrich_file_meta.py)
│       <folders>/<file>.versions.json   version history
│       <folders>/<file>.history/<version><ext>   past versions (download_versions.py)
├── lists/<list>/
│   ├── items.json, _schema_columns.json
│   └── attachments/<item id>/<file>
└── pages/
    ├── pages_inventory.json             pages and their web parts
    ├── content/<page>.aspx.<field>.html WikiField or PublishingPageContent
    └── history/<page>.aspx/history.json
```

Anything missing is skipped and reported: a site without `pages/` gets a home
page listing its libraries, lists and sub-sites; a file without
`.versions.json` keeps its current version only.

## Result in XWiki

```
<ROOT_SPACE>.<root>.<site>.WebHome                       site home (default.aspx or Accueil.aspx)
<ROOT_SPACE>.<root>.<site>.Pages.<page>                  other web pages
<ROOT_SPACE>.<root>.<site>.<List>.WebHome                list table (Live Data)
<ROOT_SPACE>.<root>.<site>.<List>.item-<ID>.WebHome      one page per item
<ROOT_SPACE>.<root>.<site>.<List>.Code.*                 class, sheet, template
<ROOT_SPACE>.<root>.<site>.Documents.<library>.WebHome   library index
<ROOT_SPACE>.<root>.<site>.Documents.<library>.<file>    one page per file, file attached
XWiki.<login>                                            users
XWiki.SP_<root>_<group>                                  SharePoint groups
```

Sub-sites are nested in their parent site's space (`/teams/hr/projects` →
`<ROOT_SPACE>.<root>.hr.projects`). A sub-site whose name clashes with
something of its parent gets a `-site` suffix. `python3 site_layout.py <root>`
prints where each site will go.

List names become CamelCase ASCII space names (`Tâches en cours` →
`TachesEnCours`). Users are `XWiki.<login>` with the domain removed
(`i:0#.w|DOMAIN\jdoe` → `XWiki.jdoe`), or `XWiki.Inconnu_<name>` when
SharePoint has no login.

## Pipeline

`migrate_site.py` runs every step for one site:

| Step | What it does |
|---|---|
| `generate` | Writes the XARs into `out/<root>_<site>/` and a `manifest.json` in import order. Checks first that `--author` is an existing XWiki user. |
| `import` | POSTs each XAR to `/rest/wikis/xwiki?backup=true&history=REPLACE`. `import_state.json` records what is imported: a new run skips it unless the XAR was regenerated or `--force` is given. Stops at the first failure unless `--keep-going`. |
| `users` | Creates the user pages (`push_users_to_xwiki.py --apply`). |
| `rights` | Creates groups and rights (`push_rights_to_xwiki.py --apply`). |
| `status` | Imported, failed and pending XARs. |
| `all` | `generate`, `import`, `users`, `rights`. |

Useful options: `--only "lists/Tasks_*"` imports matching XARs only,
`--dry-run` lists what would be imported, `--max-mb` caps the size of a
document XAR (default 100), `--chunk` sets list items per XAR (default 500).

`--author` (default `XWiki.Admin`) is the author of the generated application
pages and home page. They contain Velocity, so this account needs script
right.

Import order matters: pages, list applications, list items, library indexes,
file pages, then the home page. Users and rights come last, once the pages
exist.

## Scripts

| Script | Role |
|---|---|
| `migrate_site.py` | Whole pipeline for one site. |
| `site_pages_to_xar.py` | Web pages → `pages.xar`. Web parts titled like a list of the site become a static table; other web parts become a marker. A page whose HTML cannot be made well-formed keeps its original HTML as an attachment. |
| `site_lists_to_xar.py` | Each list → `<List>_app.xar` + `<List>_entries_NN.xar`. The table shows the title and every column with at least one value. |
| `site_documents_to_xar.py` | Each library → an index XAR + file page XARs, packed up to `--max-mb`. |
| `site_home_to_xar.py` | Intranet-style home page, only if `home_config/<root>_<site>.json` exists (see [Home page](#home-page)). |
| `push_users_to_xwiki.py` | User pages for everyone named in the site: inactive, no password. Existing accounts are never modified. |
| `push_rights_to_xwiki.py` | Groups and rights (see [Permissions](#permissions)). |
| `import_xar.py` | Imports XAR files given on the command line, in order. |
| `push_doc_to_xwiki.py` | Simpler alternative for documents: one page per library, current versions only, plain REST calls. |
| `xar_generator.py` | XAR building blocks. `python3 xar_generator.py test` writes a one-page XAR with three attachment versions, to check that your XWiki keeps the history. |
| `list_app_generator.py` | List → XWiki application. Run alone (`<root> <site> <list> --limit 10`), it writes a test XAR under `<ROOT_SPACE>Lists`. |
| `page_converter.py`, `list_view_renderer.py`, `site_layout.py`, `config.py` | Shared code. |

`push_users_to_xwiki.py` and `push_rights_to_xwiki.py` are dry runs unless
`--apply` is given. The scripts print names of sites, lists, libraries and
pages, and counts, never item values or page content.

## Permissions

- Built-in permission levels are mapped from their type (`RoleTypeKind`), so
  the site language does not matter: Read → view; Contribute, Edit, Design →
  view, comment, edit, delete; Full Control → the same plus admin; Review →
  view, comment. Limited Access is ignored.
- Levels without a type (Approve, Restricted Read, Manage Hierarchy) are
  mapped by their English or French name.
- Custom levels need a mapping file:

  ```bash
  python3 push_rights_to_xwiki.py <root> <site> --role-map roles.json
  ```

  `roles.json` maps a level name to XWiki rights (`view`, `comment`, `edit`,
  `delete`, `admin`, `script`, `programming`); see
  `examples/role_map.example.json`. It takes precedence over the defaults.
  Levels left unmapped are listed by the dry run.
- Rights are written on `WebPreferences` of the site space, and of each list
  or library with broken inheritance. Existing rights of the same class there
  are replaced.
- Group members are added only if they are Windows users
  (`i:0#.w|DOMAIN\login`). AD security groups and other claims are skipped
  and counted: map them on the XWiki side (LDAP, SSO).

Check the dry run before `--apply`.

## Home page

`site_home_to_xar.py` builds a home page from `home_config/<root>_<site>.json`
(see `examples/home_config.example.json`):

| Key | Content |
|---|---|
| `title`, `subtitle`, `badge` | Banner text. `subtitle` is a list of lines. |
| `nav` | Menu: `{"label", "url"}`; an empty URL shows plain text. |
| `news_list` (required), `news_count` | News tiles: latest items of that list. |
| `links_panel` | `{"title", "links": [{"label", "url"}]}`, e.g. application status pages. |
| `recent_count` | Number of recently modified documents shown. |
| `shortcuts_list` | List whose URL column gives the shortcuts. Links to items of migrated lists point to their XWiki page. |
| `blocks` | Extra tables: `{"title", "list", "count", "exclude_status"}`. |
| `colors` | `accent`, `link`, `tag`, `badge` and `tiles` (a list), as `#hex`. |

News, recent activity, "my documents" and the extra blocks are queried when
the page is displayed. Shortcuts are written once, at generation.

## Limitations

- Text in generated pages (intros, table headings, markers) is in French.
- Links and images inside migrated pages still point to SharePoint URLs.
- Web parts other than list views are not migrated: a marker shows where
  they were.
- List columns become text, long text, date or single-choice fields. Person, lookup and
  URL values are flattened to their display text, and multiple values are
  joined with `; `.
- List item attachments keep their current version only.
- Users are created inactive and without a password: connect XWiki to your
  directory (LDAP, SSO) so that they can log in.
- Re-importing a XAR replaces the pages it contains, history included.

## Security

- `.env` holds the XWiki admin password: keep it out of version control
  (`.gitignore` does).
- `out/` contains the migrated content, file binaries included: treat it like
  the extraction itself.
- The `docker-compose.yml` instance uses throwaway credentials and listens on
  localhost only: do not expose it.

## License

[MIT](LICENSE)
