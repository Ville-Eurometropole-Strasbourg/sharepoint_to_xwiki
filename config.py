"""Settings shared by every script, from the environment or a .env file.

.env is read from the current directory, then from this folder. A variable
already set in the environment is never overridden. See .env.example.
"""

import os
import sys
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))


def load_dotenv_if_present(path):
    """Minimal .env loader (KEY=VALUE per line, '#' comments)."""
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


for _path in (os.path.join(os.getcwd(), ".env"), os.path.join(HERE, ".env")):
    load_dotenv_if_present(_path)

# Output folder of the extractor (same variable as sharepoint_extractor).
OUTPUT_DIR = os.environ.get("SPX_OUTPUT_DIR", "./discovery_output")
# XWiki space under which every migrated site is created.
ROOT_SPACE = os.environ.get("XWIKI_ROOT_SPACE", "SharePoint")
# Time zone used to display dates in generated pages (SharePoint stores UTC).
DISPLAY_TZ = ZoneInfo(os.environ.get("DISPLAY_TIMEZONE", "UTC"))


def get_xwiki_config():
    """(url, user, password) of the target XWiki; exits if one is missing."""
    url = os.environ.get("XWIKI_URL")
    user = os.environ.get("XWIKI_ADMIN_USER")
    password = os.environ.get("XWIKI_ADMIN_PASSWORD")
    missing = [
        name
        for name, value in [
            ("XWIKI_URL", url),
            ("XWIKI_ADMIN_USER", user),
            ("XWIKI_ADMIN_PASSWORD", password),
        ]
        if not value
    ]
    if missing:
        print(f"[ERROR] Missing required .env variable(s): {', '.join(missing)}")
        sys.exit(1)
    return url.rstrip("/"), user, password
