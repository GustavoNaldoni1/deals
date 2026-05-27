#!/usr/bin/env python3
"""
deals — Game Deals CLI v2.3.2

Find the best game deals from Steam, Epic Games, and 30+ stores.

Commands:
  best     Smart ranking (discount + metacritic + reviews + history)
  ui       Interactive terminal TUI
  free     Free games from Steam + Epic
  top      Top discounted games
  trending Trending / top sellers
  new      New releases
  search   Search both stores
  history  Price history from 30+ stores
  watch    Price watchlist with alerts
  daemon   Background price monitoring + notifications
  config   Settings, notification channels
  debug    Diagnose API connectivity

Export: --json, --csv, --md, --html
No external dependencies for core features.
Python 3.6+  |  No Steam API key needed (all APIs are public)
"""

import argparse
import csv
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import webbrowser
from datetime import datetime
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus

try:
    import curses
    HAS_CURSES = True
except ImportError:
    HAS_CURSES = False


# ════════════════════════════════════════════════════════════════
#  CONSTANTS
# ════════════════════════════════════════════════════════════════

## Path to the user configuration file (JSON).
## Stores watchlist, API keys, and notification settings.
CONFIG_FILE = os.path.expanduser("~/.deals.json")

## Current CLI version.
VERSION = "2.3.2"

## Steam Store public API base URL.
## No API key required — these endpoints are public.
STEAM_STORE_API = "https://store.steampowered.com/api"

## Steam featured categories endpoint.
## Returns featured games, deals, specials, top sellers, new releases.
STEAM_FEATURED_URL = f"{STEAM_STORE_API}/featuredcategories/?cc=US&l=english"

## CheapShark API base URL.
## Aggregates prices from 30+ digital game stores.
CHEAPSHARK_API = "https://www.cheapshark.com/api/1.0"

## Epic Games free games promotions endpoint (REST).
## Returns current and upcoming free promotional games.
EPIC_FREE_API = (
    "https://store-site-backend-static-ipv4.ak.epicgames.com/"
    "freeGamesPromotions"
)

## Epic Games GraphQL endpoint.
## Used for search and paid deals queries.
## Note: may return 404 intermittently — code falls back to CheapShark.
EPIC_GRAPHQL = "https://graphql.epicgames.com/graphql"

## Default interval (in minutes) for the background price-check daemon.
DEFAULT_CHECK_INTERVAL = 30

## Path to the daemon PID file (used for foreground daemon tracking).
DAEMON_PID_FILE = os.path.expanduser("~/.deals-daemon.pid")

## Name used for OS-level scheduled tasks (Windows Task Scheduler,
## Linux crontab, macOS launchd).
TASK_NAME = "deals-price-check"

## Browser-like User-Agent string for all HTTP requests.
## Prevents blocking by servers that reject bot-like user agents.
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

## In-memory request cache. Maps cache_key -> (timestamp, data).
_cache = {}

## Default cache TTL in seconds (2 minutes).
CACHE_TTL = 120

## Cache for Steam App ID lookups (game name -> appid).
_steam_id_cache = {}


# ════════════════════════════════════════════════════════════════
#  TERMINAL COLORS
# ════════════════════════════════════════════════════════════════

class C:
    """ANSI color codes for terminal output."""
    R = "\033[0m"      # Reset
    B = "\033[1m"      # Bold
    D = "\033[2m"      # Dim
    RED = "\033[91m"
    GRN = "\033[92m"
    YLW = "\033[93m"
    BLU = "\033[94m"
    MAG = "\033[95m"
    CYN = "\033[96m"
    WHT = "\033[97m"


# ════════════════════════════════════════════════════════════════
#  OUTPUT HELPERS
# ════════════════════════════════════════════════════════════════

def ok(msg):
    """Print a success message."""
    print(f"  {C.GRN}[OK]{C.R} {msg}")

def err(msg):
    """Print an error message to stderr."""
    print(f"  {C.RED}[ERRO]{C.R} {msg}", file=sys.stderr)

def info(msg):
    """Print an informational message."""
    print(f"  {C.BLU}[i]{C.R} {msg}")

def warn(msg):
    """Print a warning message."""
    print(f"  {C.YLW}[!]{C.R} {msg}")

def field(label, value):
    """Print a labeled field (key: value format)."""
    print(f"  {C.WHT}{label}:{C.R} {value}")

def divider():
    """Print a horizontal divider line."""
    print(f"  {C.D}{'─' * 65}{C.R}")

def section(title):
    """Print a section header with divider."""
    print()
    print(f"  {C.CYN}{C.B}{title}{C.R}")
    divider()

def banner():
    """Print the application banner."""
    print()
    print(f"  {C.CYN}+==================================================+{C.R}")
    print(f"  {C.CYN}|{C.R}  {C.WHT}{C.B}deals{C.R} {C.D}v{VERSION}{C.R}  —  Game Deals Finder             {C.CYN}|{C.R}")
    print(f"  {C.CYN}|{C.R}  {C.D}Steam, Epic Games + 30 more stores{C.R}          {C.CYN}|{C.R}")
    print(f"  {C.CYN}+==================================================+{C.R}")
    print()


# ════════════════════════════════════════════════════════════════
#  STORE BADGE COLORS
# ════════════════════════════════════════════════════════════════

## Maps store names to terminal color codes for consistent badge display.
STORE_COLORS = {
    "Steam": C.BLU,
    "Epic": C.MAG,
    "Epic Games Store": C.MAG,
    "GOG": C.CYN,
    "Humble Store": C.YLW,
    "GreenManGaming": C.GRN,
    "Fanatical": C.RED,
    "GamersGate": C.YLW,
    "Origin": C.RED,
    "Uplay": C.BLU,
    "Battle.net": C.CYN,
    "Blizzard": C.CYN,
    "itch.io": C.MAG,
    "Gamesplanet": C.GRN,
    "WinGameStore": C.YLW,
    "GameBillet": C.CYN,
    "DreamGame": C.RED,
}


def store_badge(source):
    """Return a color-coded bracketed store name for terminal display.

    Args:
        source: Store name string (e.g. "Steam", "Epic", "GOG").

    Returns:
        ANSI-colored string like "[Steam]" or "[Epic]".
    """
    color = STORE_COLORS.get(source, C.YLW)
    return f"{color}[{source}]{C.R}"


# ════════════════════════════════════════════════════════════════
#  EXPORT SYSTEM
# ════════════════════════════════════════════════════════════════

## Field definitions for each export type.
## Each tuple is (internal_key, column_label).

EXPORT_FIELDS = [
    ("source", "Source"), ("name", "Name"),
    ("discount_percent", "Discount (%)"), ("original_str", "Original Price"),
    ("final_str", "Final Price"), ("url", "URL"),
]

BEST_FIELDS = [
    ("source", "Source"), ("name", "Name"), ("score", "Score"),
    ("discount_percent", "Discount (%)"), ("original_str", "Original"),
    ("final_str", "Final"), ("metacritic", "Metacritic"),
    ("review_pct", "Reviews (%)"), ("hist_low", "Hist. Low ($)"),
    ("url", "URL"),
]

HISTORY_FIELDS = [
    ("store", "Store"), ("price_str", "Price"), ("retail_str", "Retail"),
    ("savings_str", "Discount"), ("rating_str", "Rating"),
]

WATCHLIST_FIELDS = [
    ("name", "Game"), ("added_price", "Tracked Price"),
    ("added_store", "Store"), ("added_date", "Since"),
    ("lowest_price", "All-Time Low"), ("lowest_store", "Lowest Store"),
    ("lowest_date", "Lowest Date"),
]

WATCHCHECK_FIELDS = [
    ("name", "Game"), ("old_price", "Was"), ("new_price", "Now"),
    ("change", "Change"), ("change_pct", "Change %"),
    ("store", "Store"), ("status", "Status"),
]


def get_output_mode(args):
    """Determine the export format from CLI arguments.

    Returns:
        One of "json", "csv", "md", "html", or None (terminal mode).
    """
    for attr, mode in [("json", "json"), ("csv", "csv"),
                       ("md", "md"), ("html", "html")]:
        if getattr(args, attr, False):
            return mode
    return None


def _add_output_flags(parser):
    """Add mutually exclusive export format flags to an argparse parser."""
    fmt = parser.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--csv", action="store_true")
    fmt.add_argument("--md", action="store_true")
    fmt.add_argument("--html", action="store_true")
    parser.add_argument("-o", "--output", default=None)


def _sanitize_filename(s):
    """Sanitize a string for use as a filename component."""
    return re.sub(r'[^\w\-.]', '_', s).strip('_')


def _auto_filename(fmt, command, args=None):
    """Generate a timestamped filename for exports.

    Args:
        fmt: Export format extension (json/csv/md/html).
        command: CLI command name (e.g. "best", "top").
        args: Parsed CLI arguments (used for query in filename).

    Returns:
        Filename string like "deals_best_20260526_153000.html".
    """
    ext = {"json": "json", "csv": "csv", "md": "md", "html": "html"}[fmt]
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    qp = ""
    if args and hasattr(args, "query") and args.query:
        qp = "_" + _sanitize_filename("_".join(args.query))[:40]
    return f"deals_{command}{qp}_{ts}.{ext}"


def _resolve_output_path(args, fmt, command):
    """Resolve the output file path for exports.

    Uses the user-specified --output path if given, otherwise
    generates an auto-named file in the current directory.
    """
    custom = getattr(args, "output", None)
    if custom:
        return os.path.abspath(custom)
    return os.path.join(os.getcwd(), _auto_filename(fmt, command, args))


def _write_file(content, filepath):
    """Write content to a file, creating parent directories if needed."""
    parent = os.path.dirname(filepath)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"  {C.GRN}[SAVED]{C.R} {filepath}", file=sys.stderr)


# ── Generic export functions ──

def export_json(items, title="Results"):
    """Export items as formatted JSON."""
    return json.dumps({"title": title, "count": len(items),
                       "items": items}, indent=2, ensure_ascii=False)

def export_csv(items, title="Results", fields=None):
    """Export items as CSV with labeled headers."""
    fields = fields or EXPORT_FIELDS
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([label for _, label in fields])
    for item in items:
        w.writerow([str(item.get(k, "") or "") for k, _ in fields])
    return buf.getvalue()

def export_md(items, title="Results", fields=None):
    """Export items as a Markdown table."""
    fields = fields or EXPORT_FIELDS
    headers = [label for _, label in fields]
    lines = [f"## {title}\n",
             f"*{datetime.now().strftime('%Y-%m-%d %H:%M')}*",
             f"*{len(items)} items*\n",
             "| " + " | ".join(headers) + " |",
             "| " + " | ".join("---" for _ in headers) + " |"]
    for item in items:
        lines.append("| " + " | ".join(
            str(item.get(k, "") or "").replace("|", "\\|")
            for k, _ in fields) + " |")
    return "\n".join(lines) + "\n"

def export_html(items, title="Results", fields=None):
    """Export items as a styled HTML page with dark theme.

    Features:
    - GitHub-inspired dark color scheme
    - Score bars with color-coded fills
    - Discount highlighting
    - Free game badges
    - Source color coding (Steam blue, Epic purple)
    """
    fields = fields or EXPORT_FIELDS
    labels = [label for _, label in fields]
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    rows = []
    for item in items:
        cells = []
        for key, _ in fields:
            v = item.get(key, "")
            if key == "source":
                cls = "source-steam" if v == "Steam" else "source-epic"
                cells.append(f'<td><span class="{cls}">{v}</span></td>')
            elif key == "name":
                cells.append(f"<td><strong>{v}</strong></td>")
            elif key == "discount_percent":
                cells.append(f'<td class="discount">-{v}%</td>'
                             if v and int(v) > 0 else "<td>—</td>")
            elif key == "original_str":
                cells.append(f'<td class="price-old">{v}</td>')
            elif key == "final_str":
                if str(v).upper() in ("FREE", "$0.00", "0"):
                    cells.append('<td><span class="free">FREE</span></td>')
                else:
                    cells.append(f'<td class="price-new">{v}</td>')
            elif key == "url":
                cells.append(
                    f'<td><a href="{v}" target="_blank">Link</a></td>'
                    if v else "<td>—</td>")
            elif key == "score":
                sc = float(v) if v else 0
                c = ("#3fb950" if sc >= 80 else "#58a6ff" if sc >= 60
                     else "#d29922" if sc >= 40 else "#8b949e")
                pct = min(sc, 100)
                cells.append(
                    f'<td><div class="sc"><div class="sb">'
                    f'<div class="sf" style="width:{pct}%;'
                    f'background:{c}"></div></div>'
                    f'<span class="sn" style="color:{c}">'
                    f'{sc:.1f}</span></div></td>')
            else:
                cells.append(f"<td>{v if v is not None else '—'}</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    th = "\n".join(f"  <th>{l}</th>" for l in labels)
    return f"""<!DOCTYPE html><html><head><meta charset="UTF-8">
<title>{title} — deals</title>
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
body{{font-family:system-ui,sans-serif;background:#0d1117;color:#c9d1d9;padding:2rem}}
h1{{color:#58a6ff;font-size:1.5rem;margin-bottom:.25rem}}
.meta{{color:#8b949e;font-size:.85rem;margin-bottom:1.5rem}}
table{{width:100%;border-collapse:collapse;background:#161b22;border-radius:6px;overflow:hidden}}
th{{background:#21262d;color:#58a6ff;text-align:left;padding:.75rem 1rem;font-size:.85rem;text-transform:uppercase}}
td{{padding:.65rem 1rem;border-top:1px solid #21262d}}
tr:hover td{{background:#1c2128}}
.discount{{color:#3fb950;font-weight:600}}
.price-old{{color:#f85149;text-decoration:line-through;opacity:.7}}
.price-new{{color:#3fb950;font-weight:600}}
.free{{background:#238636;color:#fff;padding:2px 8px;border-radius:12px;font-size:.8rem;font-weight:600}}
a{{color:#58a6ff;text-decoration:none}}
.source-steam{{color:#66c0f4}}.source-epic{{color:#d4a4ff}}
.sc{{display:flex;align-items:center;gap:.5rem}}
.sb{{width:80px;height:10px;background:#21262d;border-radius:5px;overflow:hidden}}
.sf{{height:100%;border-radius:5px}}
.sn{{font-weight:700;font-size:.85rem}}
</style></head><body>
<h1>{title}</h1>
<p class="meta">{now} | {len(items)} items | deals v{VERSION}</p>
<table><thead><tr>{th}</tr></thead>
<tbody>{"".join(rows)}</tbody></table></body></html>"""


def output_result(content, args, fmt, command):
    """Write exported content to the resolved file path."""
    _write_file(content, _resolve_output_path(args, fmt, command))


def output_items(items, title, mode, args, command):
    """Output items in the specified format, or display in terminal.

    Args:
        items: List of deal/game dicts.
        title: Display/export title.
        mode: Export format ("json"/"csv"/"md"/"html") or None.
        args: Parsed CLI arguments.
        command: CLI command name for filename generation.
    """
    if mode:
        exp = {"json": export_json, "csv": export_csv,
               "md": export_md, "html": export_html}
        output_result(exp[mode](items, title), args, mode, command)
    else:
        display_game_list(items, title)


# ── History export functions ──

def export_history_json(d):
    """Export price history as JSON."""
    return json.dumps(d, indent=2, ensure_ascii=False)

def export_history_csv(d):
    """Export price history as CSV."""
    buf = io.StringIO()
    csv.writer(buf).writerow([l for _, l in HISTORY_FIELDS])
    for deal in d.get("deals", []):
        csv.writer(buf).writerow(
            [str(deal.get(k, "")) for k, _ in HISTORY_FIELDS])
    return buf.getvalue()

def export_history_md(d):
    """Export price history as Markdown."""
    name = d.get("name", "")
    deals = d.get("deals", [])
    at = d.get("all_time_low")
    best = d.get("best_deal")
    lines = [f"## Price History: {name}\n"]
    if at:
        lines.append(f"**All-time low:** ${at['price']:.2f} "
                     f"on {at['store']} ({at.get('date', '')})\n")
    if not deals:
        lines.append("*No current deals.*\n")
        return "\n".join(lines)
    labels = [l for _, l in HISTORY_FIELDS]
    lines += ["| " + " | ".join(labels) + " |",
              "| " + " | ".join("---" for _ in labels) + " |"]
    for deal in deals:
        lines.append("| " + " | ".join(
            str(deal.get(k, "")).replace("|", "\\|")
            for k, _ in HISTORY_FIELDS) + " |")
    if best:
        lines.append(f"\n**Best:** ${best['price']:.2f} on {best['store']}")
    return "\n".join(lines)

def export_history_html(d):
    """Export price history as styled HTML."""
    name = d.get("name", "")
    deals = d.get("deals", [])
    at = d.get("all_time_low")
    best = d.get("best_deal")
    labels = [l for _, l in HISTORY_FIELDS]
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    th = "\n".join(f"  <th>{l}</th>" for l in labels)
    tbody = "\n".join(
        "<tr>" + "".join(f"<td>{deal.get(k, '')}</td>"
                         for k, _ in HISTORY_FIELDS) + "</tr>"
        for deal in deals)
    low = (f'<div class="hl">All-time low: <strong>${at["price"]:.2f}'
           f'</strong> on {at["store"]}</div>' if at else "")
    bhl = (f'<div class="hl">Best: <strong>${best["price"]:.2f}'
           f'</strong> on {best["store"]}</div>' if best else "")
    return f"""<!DOCTYPE html><html><head><meta charset="UTF-8">
<title>History: {name}</title>
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
body{{font-family:system-ui;background:#0d1117;color:#c9d1d9;padding:2rem}}
h1{{color:#58a6ff}}
.hl{{background:#161b22;border-left:4px solid #3fb950;padding:1rem;margin:1rem 0}}
.hl strong{{color:#3fb950}}
table{{width:100%;border-collapse:collapse;background:#161b22;border-radius:6px;overflow:hidden}}
th{{background:#21262d;color:#58a6ff;text-align:left;padding:.75rem 1rem;font-size:.85rem;text-transform:uppercase}}
td{{padding:.65rem 1rem;border-top:1px solid #21262d}}
</style></head><body>
<h1>History: {name}</h1>
<p style="color:#8b949e;font-size:.85rem">{now}</p>
{low}{bhl}
<table><thead><tr>{th}</tr></thead><tbody>{tbody}</tbody></table>
</body></html>"""


# ── Watchlist export functions ──

def _wld(e):
    """Extract watchlist fields from an entry dict."""
    return {k: e.get(k) for k, _ in WATCHLIST_FIELDS}

def export_watch_json(wl):
    """Export watchlist as JSON."""
    return json.dumps({"title": "Watchlist", "count": len(wl),
                       "items": [_wld(e) for e in wl]}, indent=2)

def export_watch_csv(wl):
    """Export watchlist as CSV."""
    buf = io.StringIO()
    csv.writer(buf).writerow([l for _, l in WATCHLIST_FIELDS])
    for e in wl:
        csv.writer(buf).writerow(
            [str(e.get(k, "")) for k, _ in WATCHLIST_FIELDS])
    return buf.getvalue()

def export_watch_md(wl):
    """Export watchlist as Markdown table."""
    labels = [l for _, l in WATCHLIST_FIELDS]
    lines = ["## Watchlist\n",
             "| " + " | ".join(labels) + " |",
             "| " + " | ".join("---" for _ in labels) + " |"]
    for e in wl:
        lines.append("| " + " | ".join(
            str(e.get(k, "") or "").replace("|", "\\|")
            for k, _ in WATCHLIST_FIELDS) + " |")
    return "\n".join(lines) + "\n"

def export_watch_html(wl):
    """Export watchlist as styled HTML."""
    labels = [l for _, l in WATCHLIST_FIELDS]
    th = "\n".join(f"  <th>{l}</th>" for l in labels)
    rows = "".join(
        "<tr>" + "".join(f"<td>{e.get(k, '') or ''}</td>"
                         for k, _ in WATCHLIST_FIELDS) + "</tr>"
        for e in wl)
    return f"""<!DOCTYPE html><html><head><meta charset="UTF-8">
<title>Watchlist</title>
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
body{{font-family:system-ui;background:#0d1117;color:#c9d1d9;padding:2rem}}
h1{{color:#58a6ff}}
table{{width:100%;border-collapse:collapse;background:#161b22;border-radius:6px}}
th{{background:#21262d;color:#58a6ff;padding:.75rem 1rem;font-size:.85rem;text-transform:uppercase}}
td{{padding:.65rem 1rem;border-top:1px solid #21262d}}
</style></head><body>
<h1>Watchlist</h1>
<p style="color:#8b949e;font-size:.85rem">{datetime.now().strftime("%Y-%m-%d %H:%M")} | {len(wl)}</p>
<table><thead><tr>{th}</tr></thead><tbody>{rows}</tbody></table></body></html>"""


# ── Price check export functions ──

def export_check_json(r):
    """Export price check results as JSON."""
    return json.dumps({"title": "Price Check",
                       "count": len(r), "items": r}, indent=2)

def export_check_csv(r):
    """Export price check results as CSV."""
    buf = io.StringIO()
    csv.writer(buf).writerow([l for _, l in WATCHCHECK_FIELDS])
    for x in r:
        csv.writer(buf).writerow(
            [str(x.get(k, "")) for k, _ in WATCHCHECK_FIELDS])
    return buf.getvalue()

def export_check_md(r):
    """Export price check results as Markdown."""
    labels = [l for _, l in WATCHCHECK_FIELDS]
    lines = ["## Price Check\n",
             "| " + " | ".join(labels) + " |",
             "| " + " | ".join("---" for _ in labels) + " |"]
    for x in r:
        lines.append("| " + " | ".join(
            str(x.get(k, "")).replace("|", "\\|")
            for k, _ in WATCHCHECK_FIELDS) + " |")
    return "\n".join(lines) + "\n"

def export_check_html(r):
    """Export price check results as styled HTML with color-coded status."""
    labels = [l for _, l in WATCHCHECK_FIELDS]
    th = "\n".join(f"  <th>{l}</th>" for l in labels)
    rows = []
    for x in r:
        cls = {"dropped": "dropped",
               "increased": "up"}.get(x.get("status", ""), "")
        cells = "".join(
            f'<td class="{cls}">{x.get(k, "")}</td>'
            if k == "status" and cls else
            f"<td>{x.get(k, '')}</td>"
            for k, _ in WATCHCHECK_FIELDS)
        rows.append(f"<tr>{cells}</tr>")
    return f"""<!DOCTYPE html><html><head><meta charset="UTF-8">
<title>Price Check</title>
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
body{{font-family:system-ui;background:#0d1117;color:#c9d1d9;padding:2rem}}
h1{{color:#58a6ff}}
table{{width:100%;border-collapse:collapse;background:#161b22;border-radius:6px}}
th{{background:#21262d;color:#58a6ff;padding:.75rem 1rem;font-size:.85rem;text-transform:uppercase}}
td{{padding:.65rem 1rem;border-top:1px solid #21262d}}
.dropped{{color:#3fb950;font-weight:600}}.up{{color:#f85149}}
</style></head><body>
<h1>Price Check</h1>
<p style="color:#8b949e;font-size:.85rem">{datetime.now().strftime("%Y-%m-%d %H:%M")} | {len(r)}</p>
<table><thead><tr>{th}</tr></thead><tbody>{"".join(rows)}</tbody></table>
</body></html>"""


# ════════════════════════════════════════════════════════════════
#  NOTIFICATION SYSTEM
# ════════════════════════════════════════════════════════════════

def _notify_system(title, message):
    """Send a native OS notification.

    Supports Windows (Toast/MessageBox), macOS (osascript),
    and Linux (notify-send).

    Returns:
        True if notification was sent successfully.
    """
    if os.name == "nt":
        try:
            s_t = title.replace('"', '`"')
            s_m = message.replace('"', '`"')
            ps = (
                f'[Windows.UI.Notifications.ToastNotificationManager,'
                f'Windows.UI.Notifications,ContentType=WindowsRuntime]'
                f'|Out-Null\n'
                f'$t=[Windows.UI.Notifications.ToastNotificationManager]'
                f'::GetTemplateContent([Windows.UI.Notifications'
                f'.ToastTemplateType]::ToastText02)\n'
                f'$n=$t.GetElementsByTagName("text")\n'
                f'$n.Item(0).AppendChild($t.CreateTextNode'
                f'("{s_t}"))|Out-Null\n'
                f'$n.Item(1).AppendChild($t.CreateTextNode'
                f'("{s_m}"))|Out-Null\n'
                f'$x=[Windows.UI.Notifications.ToastNotification]'
                f'::new($t)\n'
                f'[Windows.UI.Notifications.ToastNotificationManager]'
                f'::CreateToastNotifier("deals").Show($x)')
            subprocess.run(
                ["powershell", "-ExecutionPolicy", "Bypass",
                 "-Command", ps],
                capture_output=True, timeout=10)
            return True
        except Exception:
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0, message, f"deals — {title}", 0x40)
                return True
            except Exception:
                return False
    elif sys.platform == "darwin":
        try:
            subprocess.run(
                ["osascript", "-e",
                 f'display notification "{message}" '
                 f'with title "deals" subtitle "{title}"'],
                capture_output=True, timeout=10)
            return True
        except Exception:
            return False
    else:
        try:
            subprocess.run(
                ["notify-send", f"deals — {title}", message],
                capture_output=True, timeout=10)
            return True
        except FileNotFoundError:
            return False


def _notify_discord(title, message, color=0x3FB950):
    """Send a notification to a Discord channel via webhook.

    Uses embeds with colored sidebar for price drop alerts.

    Returns:
        True if the webhook responded with 200/204.
    """
    url = load_cfg().get("discord_webhook", "")
    if not url:
        return False
    try:
        data = json.dumps({
            "username": "deals",
            "embeds": [{"title": title, "description": message,
                        "color": color,
                        "footer": {"text": f"deals v{VERSION}"}}]
        }).encode()
        req = Request(url, data=data, headers={
            "Content-Type": "application/json",
            "User-Agent": BROWSER_UA}, method="POST")
        with urlopen(req, timeout=15) as resp:
            return resp.status in (200, 204)
    except Exception:
        return False


def _notify_telegram(title, message):
    """Send a notification via Telegram Bot API.

    Requires telegram_token and telegram_chat_id in config.

    Returns:
        True if the Telegram API responded with ok=true.
    """
    cfg = load_cfg()
    token = cfg.get("telegram_token", "")
    chat = cfg.get("telegram_chat_id", "")
    if not token or not chat:
        return False
    try:
        data = json.dumps(
            {"chat_id": chat, "text": f"{title}\n\n{message}"}
        ).encode()
        req = Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=data,
            headers={"Content-Type": "application/json",
                     "User-Agent": BROWSER_UA},
            method="POST")
        with urlopen(req, timeout=15) as resp:
            return json.loads(resp.read()).get("ok", False)
    except Exception:
        return False


def send_notification(title, message, color=0x3FB950):
    """Send a notification through all configured channels.

    Channels are read from the user config file. Channels not
    configured are silently skipped.

    Returns:
        Dict mapping channel name -> success boolean.
    """
    cfg = load_cfg()
    results = {}
    if cfg.get("notify_system"):
        results["system"] = _notify_system(title, message)
    if cfg.get("discord_webhook"):
        results["discord"] = _notify_discord(title, message, color)
    if cfg.get("telegram_token") and cfg.get("telegram_chat_id"):
        results["telegram"] = _notify_telegram(title, message)
    return results


def _daemon_print(msg, level="info"):
    """Print a timestamped daemon log message.

    Args:
        msg: Message text.
        level: One of "info", "ok", "warn", "err", "alert".
    """
    ts = datetime.now().strftime("%H:%M:%S")
    pfx = {"info": f"{C.D}[{ts}]{C.R}", "ok": f"{C.GRN}[{ts}]{C.R}",
           "warn": f"{C.YLW}[{ts}]{C.R}", "err": f"{C.RED}[{ts}]{C.R}",
           "alert": f"{C.GRN}{C.B}[{ts}]{C.R}"
           }.get(level, f"{C.D}[{ts}]{C.R}")
    print(f"  {pfx} {msg}")


# ════════════════════════════════════════════════════════════════
#  CONFIGURATION & WATCHLIST
# ════════════════════════════════════════════════════════════════

def load_cfg():
    """Load the user configuration from ~/.deals.json.

    Returns:
        Dict with config values, or empty dict if file doesn't exist.
    """
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_cfg(cfg):
    """Save the user configuration to ~/.deals.json."""
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)

def get_watchlist():
    """Retrieve the watchlist from the config file.

    Returns:
        List of watchlist entry dicts.
    """
    return load_cfg().get("watchlist", [])

def save_watchlist(wl):
    """Save the watchlist to the config file."""
    cfg = load_cfg()
    cfg["watchlist"] = wl
    save_cfg(cfg)


# ════════════════════════════════════════════════════════════════
#  HTTP / CACHING
# ════════════════════════════════════════════════════════════════

def _http_get(url, headers=None, cache_key=None, ttl=None):
    """Perform an HTTP GET request with caching.

    Uses a browser-like User-Agent to avoid bot detection.
    Responses are cached in memory for the specified TTL.

    Args:
        url: Full URL to fetch.
        headers: Optional dict of HTTP headers.
        cache_key: Cache key (defaults to URL).
        ttl: Cache TTL in seconds (defaults to CACHE_TTL).

    Returns:
        Parsed JSON data, or None on failure.
    """
    key = cache_key or url
    ttl = ttl or CACHE_TTL
    if key in _cache:
        ts, data = _cache[key]
        if time.time() - ts < ttl:
            return data
    h = headers or {}
    h.setdefault("User-Agent", BROWSER_UA)
    h.setdefault("Accept", "application/json")
    h.setdefault("Accept-Language", "en-US,en;q=0.9")
    try:
        req = Request(url, headers=h)
        with urlopen(req, timeout=20) as resp:
            raw = resp.read()
            text = raw.decode("utf-8")
            ct = resp.headers.get("Content-Type", "")
            if ("json" not in ct
                    and not text.lstrip().startswith(("{", "["))):
                return None
            data = json.loads(text)
            _cache[key] = (time.time(), data)
            return data
    except Exception as e:
        if os.environ.get("DEALS_DEBUG"):
            print(f"  [DEBUG] GET {url} -> {e}", file=sys.stderr)
        return None


def _http_post(url, body, headers=None):
    """Perform an HTTP POST request with JSON body.

    Args:
        url: Full URL to post to.
        body: Dict to serialize as JSON request body.
        headers: Optional dict of HTTP headers.

    Returns:
        Parsed JSON response, or None on failure.
    """
    h = headers or {}
    h.setdefault("User-Agent", BROWSER_UA)
    h.setdefault("Accept", "application/json")
    h["Content-Type"] = "application/json"
    try:
        data = json.dumps(body).encode("utf-8")
        req = Request(url, data=data, headers=h, method="POST")
        with urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        if os.environ.get("DEALS_DEBUG"):
            print(f"  [DEBUG] POST {url} -> {e}", file=sys.stderr)
        return None


# ════════════════════════════════════════════════════════════════
#  UTILITY
# ════════════════════════════════════════════════════════════════

def format_price(cents):
    """Format a price in cents to a dollar string (e.g. 2999 -> '$29.99')."""
    c = int(cents or 0)
    return "Free" if c == 0 else f"${c / 100:.2f}"

def format_price_float(amount):
    """Format a price in dollars to a string (e.g. 29.99 -> '$29.99')."""
    return "Free" if not amount else f"${amount:.2f}"

def truncate(text, maxlen=80):
    """Truncate text to maxlen characters, appending '...' if needed."""
    if not text:
        return ""
    text = text.replace("\n", " ").replace("\r", "")
    return text[:maxlen - 3] + "..." if len(text) > maxlen else text

def now_iso():
    """Return the current UTC time as an ISO 8601 string."""
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


# ════════════════════════════════════════════════════════════════
#  STEAM STORE API  (public, no API key needed)
# ════════════════════════════════════════════════════════════════

def _si(data, key):
    """Safely extract the 'items' list from a Steam featured category.

    Args:
        data: Full featured categories response dict.
        key: Category key (e.g. "top_sellers", "new_releases").

    Returns:
        List of item dicts, or empty list.
    """
    return ((data or {}).get(key) or {}).get("items") or []


def _sd(item):
    """Normalize a Steam featured item into a standardized deal dict.

    Args:
        item: Raw item from Steam's featuredcategories API.

    Returns:
        Dict with keys: source, name, appid, discount_percent,
        original_price, final_price, original_str, final_str,
        header_image, windows, mac, linux, url.
    """
    aid = item.get("id")
    return {
        "source": "Steam",
        "name": item.get("name") or "Unknown",
        "appid": aid,
        "discount_percent": int(item.get("discount_percent") or 0),
        "original_price": int(item.get("original_price") or 0),
        "final_price": int(item.get("final_price") or 0),
        "original_str": format_price(item.get("original_price") or 0),
        "final_str": format_price(item.get("final_price") or 0),
        "header_image": item.get("header_image") or "",
        "windows": item.get("windows", False),
        "mac": item.get("mac", False),
        "linux": item.get("linux", False),
        "url": f"https://store.steampowered.com/app/{aid or ''}",
    }


def _steam_all_discounted(data, max_results=20, under_price=None):
    """Scan ALL Steam category keys for discounted games.

    The Steam API format changes regionally — this function handles
    "deals", "specials", numeric keys, and any future category names
    by scanning every category that contains an 'items' list.

    Args:
        data: Full featured categories response dict.
        max_results: Maximum number of results to return.
        under_price: Optional price cap in dollars.

    Returns:
        List of normalized deal dicts, sorted by discount descending.
    """
    results = []
    seen = set()
    priority = ["deals", "specials"]
    other = [k for k in data.keys() if k not in priority]
    for key in priority + other:
        val = data.get(key)
        if not isinstance(val, dict):
            continue
        items = val.get("items")
        if not isinstance(items, list):
            continue
        for item in items:
            aid = item.get("id")
            if aid in seen:
                continue
            disc = int(item.get("discount_percent") or 0)
            fp = int(item.get("final_price") or 0)
            if disc <= 0 and fp > 0:
                continue
            if under_price is not None and fp > under_price * 100:
                continue
            seen.add(aid)
            results.append(_sd(item))
            if len(results) >= max_results:
                results.sort(key=lambda x: x["discount_percent"], reverse=True)
                return results
    results.sort(key=lambda x: x["discount_percent"], reverse=True)
    return results


def steam_featured_deals(max_results=20, under_price=None):
    """Get Steam discounted games from featured categories.

    Returns:
        List of deal dicts sorted by discount percentage.
    """
    data = _http_get(STEAM_FEATURED_URL, cache_key="steam_featured")
    if not data:
        return []
    return _steam_all_discounted(data, max_results, under_price)


def steam_top_sellers(max_results=20):
    """Get Steam top sellers.

    Returns:
        List of game dicts from the top_sellers category.
    """
    data = _http_get(STEAM_FEATURED_URL, cache_key="steam_featured")
    return ([_sd(it) for it in _si(data, "top_sellers")[:max_results]]
            if data else [])


def steam_new_releases(max_results=20):
    """Get Steam new releases.

    Returns:
        List of game dicts from the new_releases category.
    """
    data = _http_get(STEAM_FEATURED_URL, cache_key="steam_featured")
    return ([_sd(it) for it in _si(data, "new_releases")[:max_results]]
            if data else [])


def steam_free_games(max_results=20):
    """Scan ALL Steam categories for free-to-play and free promotional games.

    Returns:
        List of free game dicts with final_str="FREE".
    """
    data = _http_get(STEAM_FEATURED_URL, cache_key="steam_featured")
    if not data:
        return []
    results, seen = [], set()
    for key in data:
        val = data.get(key)
        if not isinstance(val, dict):
            continue
        items = val.get("items")
        if not isinstance(items, list):
            continue
        for item in items:
            fp = int(item.get("final_price") or 0)
            op = int(item.get("original_price") or 0)
            aid = item.get("id")
            if not aid or aid in seen:
                continue
            if fp == 0:
                seen.add(aid)
                e = _sd(item)
                if op > 0:
                    e["discount_percent"] = 100
                else:
                    e["original_str"] = "Free to Play"
                e["final_str"] = "FREE"
                results.append(e)
    return results[:max_results]


def steam_search(query, max_results=10):
    """Search the Steam store for games matching a query.

    Args:
        query: Search string.
        max_results: Maximum results to return.

    Returns:
        List of game dicts with price and platform info.
    """
    data = _http_get(
        f"{STEAM_STORE_API}/storesearch/"
        f"?term={quote_plus(query)}&cc=US&l=english")
    if not data:
        return []
    results = []
    for item in (data.get("items") or [])[:max_results]:
        pi = item.get("price") or {}
        o = int(pi.get("initial") or 0)
        f = int(pi.get("final") or 0)
        d = int(pi.get("discount_percent") or 0)
        pl = item.get("platforms") or []
        if isinstance(pl, list):
            plat = [p.get("name", "") for p in pl
                    if isinstance(p, dict)]
        elif isinstance(pl, dict):
            plat = [k for k, v in pl.items() if v]
        else:
            plat = []
        results.append({
            "source": "Steam",
            "name": item.get("name") or "Unknown",
            "appid": item.get("id"),
            "discount_percent": d,
            "original_price": o,
            "final_price": f,
            "original_str": format_price_float(o / 100) if o else "N/A",
            "final_str": format_price_float(f / 100) if f else "Free",
            "header_image": item.get("tiny_image") or "",
            "platforms": plat,
            "url": (f"https://store.steampowered.com/app/"
                    f"{item.get('id') or ''}"),
        })
    return results


def steam_app_details(app_id):
    """Fetch detailed information for a Steam app by ID.

    Args:
        app_id: Steam App ID (integer or string).

    Returns:
        App data dict, or None if not found.
        Includes: name, description, genres, metacritic, price_overview, etc.
    """
    data = _http_get(
        f"{STEAM_STORE_API}/appdetails?appids={app_id}&cc=US",
        cache_key=f"appdetails:{app_id}")
    if not data:
        return None
    entry = data.get(str(app_id)) or {}
    return entry.get("data") if entry.get("success") else None


def steam_reviews(app_id):
    """Fetch review summary for a Steam app.

    Args:
        app_id: Steam App ID (integer or string).

    Returns:
        Dict with query_summary containing total_positive,
        total_negative, review_score_desc, etc.
    """
    return _http_get(
        f"https://store.steampowered.com/appreviews/{app_id}"
        f"?json=1&filter=recent&language=all&num_per_page=0",
        cache_key=f"reviews:{app_id}", ttl=600)


# ════════════════════════════════════════════════════════════════
#  EPIC GAMES API
# ════════════════════════════════════════════════════════════════

def _epic_query(body):
    """Execute a GraphQL query against the Epic Games Store.

    Args:
        body: Dict with 'query' and 'variables' keys.

    Returns:
        List of element dicts from Catalog.searchStore, or empty list
        if the endpoint is down (returns [] on 404).
    """
    resp = _http_post(EPIC_GRAPHQL, body)
    if not resp:
        return []
    return ((resp.get("data") or {})
            .get("Catalog", {})
            .get("searchStore", {})
            .get("elements", []))


def epic_free_games():
    """Get current and upcoming free games from the Epic Games Store.

    Uses the dedicated freeGamesPromotions REST endpoint. This endpoint
    ONLY returns free promotional games, so any item with price $0.00
    is confirmed free — even if promotion metadata is missing.

    No offerType filter is applied because the endpoint is already
    scoped to promotions (filtering by type caused false negatives
    for bundles and non-standard offer types).

    Returns:
        List of free game dicts with is_free_now, is_free_soon,
        free_start, free_end, thumb, url fields.
    """
    data = _http_get(
        f"{EPIC_FREE_API}?locale=en-US&country=US&allowCountries=US")
    if not data:
        return []

    elems = ((data.get("data") or {})
             .get("Catalog", {})
             .get("searchStore", {})
             .get("elements", []))
    if not elems:
        return []

    results = []
    for el in elems:
        title = el.get("title") or ""
        if not title:
            continue

        # Skip non-game content types (wallet credits, subscriptions, etc.)
        otype = (el.get("offerType") or "").upper()
        if otype in ("WALLET", "SUBSCRIPTION", "ALERT"):
            continue

        pi = (el.get("price") or {}).get("totalPrice") or {}
        op = float(pi.get("originalPrice") or 0)
        dp = float(pi.get("discountPrice") or 0)

        # Detect free status via promotional offers
        promos = el.get("promotions") or {}
        fn = fs2 = False
        fs = fe = ""

        for pg in (promos.get("promotionalOffers") or []):
            for o in (pg.get("promotionalOffers") or []):
                pct = (o.get("discountSetting") or
                       {}).get("discountPercentage")
                if pct is not None and float(pct) == 0:
                    fn = True
                    fs = (o.get("startDate") or "")[:10]
                    fe = (o.get("endDate") or "")[:10]

        for pg in (promos.get("upcomingPromotionalOffers") or []):
            for o in (pg.get("promotionalOffers") or []):
                pct = (o.get("discountSetting") or
                       {}).get("discountPercentage")
                if pct is not None and float(pct) == 0:
                    fs2 = True
                    fs = (o.get("startDate") or "")[:10]
                    fe = (o.get("endDate") or "")[:10]

        # Fallback: this endpoint only returns free promotional games.
        # If price is $0, it's free — period.
        if not fn and not fs2 and dp == 0:
            fn = True

        if not fn and not fs2:
            continue

        # Extract thumbnail image
        imgs = el.get("keyImages") or []
        thumb = ""
        for img in imgs:
            if img.get("type") in ("Thumbnail", "DieselGameBox",
                                    "OfferImageWide"):
                thumb = img.get("url") or ""
                break
        if not thumb and imgs:
            thumb = imgs[0].get("url") or ""

        # Build store URL from slug
        slug = el.get("urlSlug") or ""
        if not slug:
            maps = (el.get("catalogNs") or {}).get("mappings") or []
            if maps:
                slug = maps[0].get("pageSlug") or ""

        orig_str = f"${op / 100:.2f}" if op > 0 else "Free Game"

        results.append({
            "source": "Epic", "name": title,
            "description": el.get("description") or "",
            "original_price": op, "discount_price": dp,
            "final_price": dp,
            "discount_percent": 100 if fn else 0,
            "original_str": orig_str, "final_str": "FREE",
            "is_free_now": fn, "is_free_soon": fs2,
            "free_start": fs, "free_end": fe,
            "thumb": thumb,
            "url": (f"https://store.epicgames.com/en-US/p/{slug}"
                    if slug else ""),
        })
    return results


def epic_deals(max_results=20, under_price=None):
    """Get discounted games from the Epic Games Store.

    Tries the GraphQL endpoint first. If it's down (returns []),
    falls back to CheapShark's Epic Games store (storeID=25).

    Args:
        max_results: Maximum results to return.
        under_price: Optional price cap in dollars.

    Returns:
        List of deal dicts sorted by discount percentage.
    """
    # ── Try GraphQL first ──
    elems = _epic_query({
        "query": 'query q($c:String!,$n:Int!,$s:String,$d:String){'
                 'Catalog{searchStore(country:$c,count:$n,sortBy:$s,'
                 'sortDir:$d,category:"games/edition/base"){elements{'
                 'title description urlSlug price(country:$c){'
                 'totalPrice{discountPrice originalPrice '
                 'fmtPrice(locale:"en-US"){originalPrice '
                 'discountPrice}}}keyImages{type url}}}}}',
        "variables": {"c": "US", "n": max_results * 2,
                       "s": "effectiveDate", "d": "DESC"},
    })
    if elems:
        results = []
        for el in elems:
            title = el.get("title") or ""
            if not title:
                continue
            pi = (el.get("price") or {}).get("totalPrice") or {}
            orig = float(pi.get("originalPrice") or 0)
            disc = float(pi.get("discountPrice") or 0)
            fmt = pi.get("fmtPrice") or {}
            pct = (int((1 - disc / orig) * 100)
                   if orig > 0 and disc < orig else 0)
            if under_price is not None and disc / 100 > under_price:
                continue
            if pct == 0:
                continue
            slug = el.get("urlSlug") or ""
            thumb = ""
            for img in (el.get("keyImages") or []):
                if img.get("type") in ("Thumbnail", "DieselGameBox",
                                        "OfferImageWide"):
                    thumb = img.get("url") or ""
                    break
            results.append({
                "source": "Epic", "name": title,
                "discount_percent": pct,
                "original_price": orig, "discount_price": disc,
                "final_price": disc,
                "original_str": (fmt.get("originalPrice")
                                 or f"${orig / 100:.2f}"),
                "final_str": (fmt.get("discountPrice")
                              or f"${disc / 100:.2f}"),
                "thumb": thumb,
                "url": (f"https://store.epicgames.com/en-US/p/{slug}"
                        if slug else ""),
            })
        results.sort(
            key=lambda x: x["discount_percent"], reverse=True)
        return results[:max_results]

    # ── Fallback: CheapShark (Epic = storeID 25) ──
    return cheapshark_deals(max_results, under_price, store_id="25")


def epic_search(query, max_results=10):
    """Search the Epic Games Store.

    Args:
        query: Search string.
        max_results: Maximum results to return.

    Returns:
        List of game dicts, or empty list if GraphQL is down.
    """
    elems = _epic_query({
        "query": 'query q($c:String!,$n:Int!,$k:String!){'
                 'Catalog{searchStore(country:$c,count:$n,keywords:$k,'
                 'category:"games/edition/base"){elements{'
                 'title description urlSlug price(country:$c){'
                 'totalPrice{discountPrice originalPrice '
                 'fmtPrice(locale:"en-US"){originalPrice '
                 'discountPrice}}}keyImages{type url}}}}}',
        "variables": {"c": "US", "n": max_results, "k": query},
    })
    if not elems:
        return []

    results = []
    for el in elems:
        title = el.get("title") or ""
        if not title:
            continue
        pi = (el.get("price") or {}).get("totalPrice") or {}
        orig = float(pi.get("originalPrice") or 0)
        disc = float(pi.get("discountPrice") or 0)
        fmt = pi.get("fmtPrice") or {}
        pct = (int((1 - disc / orig) * 100)
               if orig > 0 and disc < orig else 0)
        slug = el.get("urlSlug") or ""
        thumb = ""
        for img in (el.get("keyImages") or []):
            if img.get("type") in ("Thumbnail", "DieselGameBox",
                                    "OfferImageWide"):
                thumb = img.get("url") or ""
                break
        results.append({
            "source": "Epic", "name": title,
            "description": truncate(el.get("description") or "", 100),
            "discount_percent": pct,
            "original_price": orig, "discount_price": disc,
            "final_price": disc,
            "original_str": (fmt.get("originalPrice")
                             or f"${orig / 100:.2f}"),
            "final_str": (fmt.get("discountPrice")
                          or f"${disc / 100:.2f}"),
            "thumb": thumb,
            "url": (f"https://store.epicgames.com/en-US/p/{slug}"
                    if slug else ""),
        })
    return results


# ════════════════════════════════════════════════════════════════
#  CHEAPSHARK API  (30+ stores, no key needed)
# ════════════════════════════════════════════════════════════════

def cheapshark_search(query, limit=10):
    """Search CheapShark's game database.

    Args:
        query: Game title to search for.
        limit: Maximum results.

    Returns:
        List of game dicts with gameID, external (title), steamAppID, etc.
    """
    return (_http_get(f"{CHEAPSHARK_API}/games"
                      f"?title={quote_plus(query)}&limit={limit}")
            or [])

def cheapshark_game_detail(gid):
    """Get detailed deal information for a specific game.

    Args:
        gid: CheapShark gameID.

    Returns:
        Dict with info, deals list, and cheapestPrice.
    """
    return _http_get(f"{CHEAPSHARK_API}/games?id={gid}")

def cheapshark_get_stores():
    """Get a mapping of CheapShark store IDs to store names.

    Returns:
        Dict mapping storeID string -> storeName string.
        Only includes active stores.
    """
    data = _http_get(f"{CHEAPSHARK_API}/stores", ttl=3600) or []
    return {str(s.get("storeID") or ""): s.get("storeName") or ""
            for s in data
            if s.get("storeName") and s.get("isActive", 0)}

def cheapshark_deals(max_results=20, under_price=None, store_id=None):
    """Get current deals from CheapShark across all stores (or filtered).

    CheapShark aggregates prices from 30+ digital game stores including
    Steam, Epic, GOG, Humble, Fanatical, GreenManGaming, and more.

    Args:
        max_results: Maximum number of deals to return.
        under_price: Optional price cap in dollars.
        store_id: Optional CheapShark storeID to filter by
                  (e.g. "25" for Epic Games Store).

    Returns:
        List of deal dicts sorted by discount percentage.
        Each dict includes source (store name), metacritic, and
        review_pct when available from CheapShark.
    """
    params = f"pageSize={max_results * 2}&sortBy=Metacritic&output=json"
    if store_id:
        params += f"&storeID={store_id}"
    if under_price is not None:
        params += f"&upperPrice={under_price}"
    data = _http_get(
        f"{CHEAPSHARK_API}/deals?{params}",
        cache_key=f"cs_deals:{store_id}:{under_price}")
    if not data:
        return []
    stores = cheapshark_get_stores()
    results, seen = [], set()
    for item in data:
        title = item.get("title", "")
        if not title:
            continue
        sp = float(item.get("salePrice") or 0)
        np = float(item.get("normalPrice") or 0)
        savings = float(item.get("savings") or 0)
        if savings < 1:
            continue
        gid = item.get("gameID") or ""
        if gid in seen:
            continue
        seen.add(gid)
        sid_str = str(item.get("storeID") or "")
        source = stores.get(sid_str, f"Store #{sid_str}")
        mc = int(item.get("metacriticScore") or 0)
        sr = int(item.get("steamRatingPercent") or 0)
        steam_id = item.get("steamAppID") or ""
        deal_id = item.get("dealID") or ""
        results.append({
            "source": source, "name": title,
            "discount_percent": int(savings),
            "original_price": int(np * 100),
            "discount_price": int(sp * 100),
            "final_price": int(sp * 100),
            "original_str": f"${np:.2f}",
            "final_str": f"${sp:.2f}" if sp > 0 else "FREE",
            "thumb": item.get("thumb") or "",
            "steam_app_id": steam_id if steam_id else None,
            "metacritic": mc if mc > 0 else None,
            "review_pct": sr if sr > 0 else None,
            "url": (f"https://www.cheapshark.com/redirect?"
                    f"dealID={deal_id}" if deal_id else ""),
        })
    results.sort(key=lambda x: x["discount_percent"], reverse=True)
    return results[:max_results]

def cheapshark_lookup_cheapest(game_name):
    """Look up the cheapest current and all-time-low price for a game.

    Searches CheapShark by name, then fetches detailed deal info
    including all current prices across 30+ stores.

    Args:
        game_name: Game title to look up.

    Returns:
        Dict with name, game_id, steam_app_id, current_price,
        current_store, all_time_low, at_low_store, at_low_date.
        Returns None if the game is not found.
    """
    results = cheapshark_search(game_name, 5)
    if not results:
        return None
    game = results[0]
    for r in results:
        if (r.get("external") or "").lower() == game_name.lower():
            game = r
            break
    gid = game.get("gameID")
    if not gid:
        return None
    detail = cheapshark_game_detail(gid)
    if not detail:
        return None
    stores = cheapshark_get_stores()
    deals = detail.get("deals") or []
    cheapest = detail.get("cheapestPrice") or {}
    inf = detail.get("info") or {}
    bp, bs = float("inf"), ""
    for d in deals:
        p = float(d.get("price") or 0)
        if 0 < p < bp:
            bp, bs = p, str(d.get("storeID") or "")
    at = float(cheapest.get("price") or 0)
    ats = str(cheapest.get("storeID") or "")
    atd = ""
    if cheapest.get("date"):
        try:
            atd = datetime.fromtimestamp(
                int(cheapest["date"])).strftime("%b %d, %Y")
        except Exception:
            pass
    return {
        "name": inf.get("title") or game.get("external") or game_name,
        "game_id": gid,
        "steam_app_id": inf.get("steamAppID"),
        "current_price": bp if bp < float("inf") else None,
        "current_store": stores.get(bs, "Unknown"),
        "all_time_low": at if at > 0 else None,
        "at_low_store": stores.get(ats, "Unknown"),
        "at_low_date": atd,
    }


# ════════════════════════════════════════════════════════════════
#  SMART RANKING ENGINE
# ════════════════════════════════════════════════════════════════

def _find_steam_id(name):
    """Resolve a game name to a Steam App ID via CheapShark.

    Results are cached to avoid redundant lookups during scoring.

    Args:
        name: Game title.

    Returns:
        Steam App ID as string, or None if not found.
    """
    key = name.lower()
    if key in _steam_id_cache:
        return _steam_id_cache[key]
    results = cheapshark_search(name, 3)
    for r in results:
        sid = r.get("steamAppID")
        if sid:
            _steam_id_cache[key] = str(sid)
            return str(sid)
    _steam_id_cache[key] = None
    return None


def calculate_score(discount_pct, metacritic, review_pct,
                    hist_low_price=None, current_price=None):
    """Calculate a composite deal quality score (0-100).

    Formula:
        35% Discount percentage
        25% Metacritic score (0-100)
        25% Steam review percentage (0-100)
        15% Historical low proximity (100 if at/below all-time low)

    Args:
        discount_pct: Current discount percentage (0-100).
        metacritic: Metacritic score (0-100), or None.
        review_pct: Steam positive review percentage (0-100), or None.
        hist_low_price: All-time low price in dollars, or None.
        current_price: Current price in dollars.

    Returns:
        Composite score from 0.0 to 100.0.
    """
    score = 0.0
    score += min(discount_pct or 0, 100) * 0.35
    if metacritic is not None:
        score += metacritic * 0.25
    if review_pct is not None:
        score += review_pct * 0.25
    if (hist_low_price is not None and current_price is not None
            and current_price > 0):
        if current_price <= hist_low_price:
            score += 100 * 0.15
        else:
            score += (hist_low_price / current_price) * 100 * 0.15
    return round(score, 1)


def enrich_deal(deal):
    """Enrich a deal dict with Metacritic, reviews, historical low, and score.

    Looks up additional data from Steam and CheapShark APIs.
    Preserves metacritic/review_pct if already present (e.g. from
    CheapShark deals endpoint) to avoid redundant API calls.

    Args:
        deal: Deal dict to enrich (modified in place).

    Returns:
        The enriched deal dict with added keys: score, metacritic,
        review_pct, hist_low.
    """
    try:
        name = deal.get("name", "")
        discount = deal.get("discount_percent", 0)
        appid = deal.get("appid")
        if not appid:
            sid = deal.get("steam_app_id") or _find_steam_id(name)
            if sid:
                appid = sid
                deal["steam_app_id"] = sid

        # Use pre-loaded values from CheapShark when available
        metacritic = deal.get("metacritic")
        if appid and metacritic is None:
            details = steam_app_details(appid)
            if details:
                mc = details.get("metacritic") or {}
                metacritic = mc.get("score")

        review_pct = deal.get("review_pct")
        if appid and review_pct is None:
            rv = steam_reviews(appid)
            if rv:
                qs = rv.get("query_summary") or {}
                pos = qs.get("total_positive", 0)
                neg = qs.get("total_negative", 0)
                total = pos + neg
                if total >= 10:
                    review_pct = int(pos / total * 100)

        hist_low = deal.get("hist_low")
        if hist_low is None:
            lk = cheapshark_lookup_cheapest(name)
            if lk:
                hl = lk.get("all_time_low")
                if hl:
                    hist_low = hl
                if not appid and lk.get("steam_app_id"):
                    appid = str(lk["steam_app_id"])
                    deal["steam_app_id"] = appid

        cp = (deal.get("final_price")
              or deal.get("discount_price") or 0) / 100
        deal["score"] = calculate_score(
            discount, metacritic, review_pct, hist_low, cp)
        deal["metacritic"] = metacritic
        deal["review_pct"] = review_pct
        deal["hist_low"] = hist_low
    except Exception:
        deal["score"] = (deal.get("discount_percent", 0) or 0) * 0.35
        deal.setdefault("metacritic", None)
        deal.setdefault("review_pct", None)
        deal.setdefault("hist_low", None)
    return deal


# ════════════════════════════════════════════════════════════════
#  TERMINAL DISPLAY
# ════════════════════════════════════════════════════════════════

def _is_free(item):
    """Determine if a deal item represents a free game.

    Checks multiple signals: is_free_now flag, final_str values,
    price=0 with original>0, and discount_price=0.

    Returns:
        True if the item is currently free.
    """
    final = str(item.get("final_str", "")).upper()
    return (
        item.get("is_free_now")
        or final in ("FREE", "$0.00", "0")
        or str(item.get("original_str", "")).upper() == "FREE TO PLAY"
        or (item.get("final_price") == 0
            and (item.get("original_price") or -1) > 0)
        or (item.get("discount_price") == 0
            and (item.get("original_price") or -1) > 0)
    )


def display_deal(item, index=None):
    """Display a single deal item in the terminal.

    Shows store badge, name, discount/free badge, price comparison,
    free period dates, description, and URL.

    Args:
        item: Deal dict to display.
        index: Optional 1-based index for numbered lists.
    """
    name = item.get("name", "Unknown")
    src = item.get("source", "?")
    disc = item.get("discount_percent", 0)
    orig = item.get("original_str", "")
    final = item.get("final_str", "")
    url = item.get("url", "")
    desc = item.get("description", "")
    badge = store_badge(src)
    free = _is_free(item)
    db = (f"{C.GRN}{C.B}FREE NOW{C.R}" if free
          else f"{C.GRN}{C.B}-%{disc}{C.R}" if disc > 0
          else f"{C.YLW}{C.B}FREE SOON{C.R}" if item.get("is_free_soon")
          else "")
    pfx = (f"  {C.WHT}{C.B}{index:>2}.{C.R}"
           if index is not None else "  ")
    print(f"{pfx} {badge} {C.WHT}{name}{C.R}  {db}")
    if free:
        if orig and orig.upper() not in ("FREE", "FREE TO PLAY"):
            print(f"      {C.D}Price:{C.R} {C.RED}{C.D}{orig}{C.R} "
                  f"\u2192 {C.GRN}{C.B}FREE{C.R}")
        else:
            print(f"      {C.D}Price:{C.R} {C.GRN}{C.B}FREE{C.R}")
    elif disc > 0 and orig != final:
        print(f"      {C.D}Price:{C.R} {C.RED}{C.D}{orig}{C.R} "
              f"\u2192 {C.GRN}{C.B}{final}{C.R}")
    elif final:
        print(f"      {C.D}Price:{C.R} {C.GRN}{final}{C.R}")
    if item.get("free_start") and item.get("free_end"):
        print(f"      {C.D}Free period:{C.R} "
              f"{item['free_start']} \u2192 {item['free_end']}")
    if desc:
        print(f"      {C.D}{truncate(desc, 90)}{C.R}")
    if url:
        print(f"      {C.BLU}{url}{C.R}")
    print()


def display_game_list(games, title="Results"):
    """Display a list of game deals with a section header.

    Args:
        games: List of deal dicts.
        title: Section title string.
    """
    if not games:
        info("No results found.")
        return
    section(title)
    for i, g in enumerate(games, 1):
        display_deal(g, index=i)
    info(f"Showing {len(games)} result(s)")


def display_best_deal(item, index):
    """Display a single deal in the 'best' ranking format.

    Shows a visual score bar, composite score, store badge,
    discount, Metacritic, reviews, historical low indicator,
    and price comparison.

    Args:
        item: Enriched deal dict with score, metacritic, etc.
        index: 1-based ranking position.
    """
    name = item.get("name", "Unknown")
    src = item.get("source", "?")
    disc = item.get("discount_percent", 0)
    score = item.get("score", 0)
    mc = item.get("metacritic")
    rv = item.get("review_pct")
    hl = item.get("hist_low")
    orig = item.get("original_str", "")
    final = item.get("final_str", "")
    url = item.get("url", "")
    bw = 20
    filled = int(min(score, 100) / 100 * bw)
    bar = "\u2588" * filled + "\u2591" * (bw - filled)
    sc = (C.GRN if score >= 80 else C.CYN if score >= 60
          else C.YLW if score >= 40 else C.WHT)
    badge = store_badge(src)
    print(f"  {C.WHT}{C.B}{index:>2}.{C.R}  {sc}{bar}{C.R}  "
          f"{sc}{C.B}{score:.1f}/100{C.R}")
    print(f"       {badge} {C.WHT}{C.B}{name}{C.R}  "
          f"{C.GRN}{C.B}-%{disc}{C.R}")
    parts = [f"Discount {C.GRN}{disc}%{C.R}"]
    mc_c = (C.GRN if mc and mc >= 80 else C.CYN if mc and mc >= 60
            else C.YLW if mc and mc >= 40 else C.RED if mc else C.D)
    parts.append(f"MC {mc_c}{mc or '\u2014'}{C.R}")
    rv_c = (C.GRN if rv and rv >= 80 else C.CYN if rv and rv >= 60
            else C.YLW if rv and rv >= 40 else C.RED if rv else C.D)
    parts.append(f"Reviews {rv_c}{f'{rv}%' if rv else '\u2014'}{C.R}")
    cp = (item.get("final_price")
          or item.get("discount_price") or 0) / 100
    if hl is not None and cp > 0:
        if cp <= hl:
            parts.append(f"{C.GRN}{C.B}\u2605 Historical Low{C.R}")
        elif cp <= hl * 1.1:
            parts.append(f"{C.YLW}Near Historical Low{C.R}")
        else:
            parts.append(f"Low: {C.D}${hl:.2f}{C.R}")
    elif hl is not None:
        parts.append(f"Low: {C.D}${hl:.2f}{C.R}")
    print(f"       {C.D} \u00b7 ".join(parts) + C.R)
    if disc > 0 and orig != final:
        print(f"       {C.RED}{C.D}{orig}{C.R} \u2192 "
              f"{C.GRN}{C.B}{final}{C.R}")
    elif final:
        print(f"       {C.GRN}{final}{C.R}")
    if url:
        print(f"       {C.BLU}{url}{C.R}")
    print()


def display_best_list(items):
    """Display a ranked list of best deals with score bars.

    Args:
        items: List of enriched deal dicts sorted by score.
    """
    if not items:
        info("No deals found.")
        return
    print()
    print(f"  {C.CYN}{C.B}Best Deals \u2014 Smart Ranking{C.R}")
    divider()
    print()
    for i, item in enumerate(items, 1):
        display_best_deal(item, i)
    info(f"Showing {len(items)} ranked deal(s)")
    print(f"  {C.D}Score = 35% Discount + 25% Metacritic + "
          f"25% Reviews + 15% Historical Low{C.R}")
    print()


# ════════════════════════════════════════════════════════════════
#  DAEMON INSTALLER
# ════════════════════════════════════════════════════════════════

def _get_exe_path():
    """Get the path to the deals executable for scheduled tasks."""
    path = shutil.which("deals")
    return path if path else sys.executable

def _daemon_install_windows(interval):
    """Install the price-check daemon on Windows via Task Scheduler.

    Tries schtasks first, falls back to PowerShell Register-ScheduledTask.

    Returns:
        (success: bool, detail: str) tuple.
    """
    exe = _get_exe_path()
    cmd = f'"{exe}" daemon --once'
    try:
        r = subprocess.run(
            ["schtasks", "/create", "/tn", TASK_NAME, "/tr", cmd,
             "/sc", "minute", "/mo", str(interval), "/f"],
            capture_output=True, text=True, timeout=15)
        if r.returncode == 0:
            return True, cmd
    except FileNotFoundError:
        pass
    try:
        ps = (f'$a=New-ScheduledTaskAction -Execute "{exe}" '
              f'-Argument "daemon --once"\n'
              f'$t=New-ScheduledTaskTrigger -Once -At (Get-Date) '
              f'-RepetitionInterval '
              f'(New-TimeSpan -Minutes {interval}) '
              f'-RepetitionDuration (New-TimeSpan -Days 9999)\n'
              f'$s=New-ScheduledTaskSettingsSet '
              f'-AllowStartIfOnBatteries '
              f'-DontStopIfGoingOnBatteries -StartWhenAvailable\n'
              f'Register-ScheduledTask -TaskName "{TASK_NAME}" '
              f'-Action $a -Trigger $t -Settings $s -Force')
        r = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-Command", ps],
            capture_output=True, text=True, timeout=15)
        return ((True, cmd) if r.returncode == 0
                else (False, r.stderr.strip()))
    except Exception as e:
        return False, str(e)

def _daemon_uninstall_windows():
    """Remove the Windows scheduled task."""
    try:
        r = subprocess.run(
            ["schtasks", "/delete", "/tn", TASK_NAME, "/f"],
            capture_output=True, text=True, timeout=15)
        if r.returncode == 0:
            return True
    except Exception:
        pass
    try:
        r = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-Command",
             f'Unregister-ScheduledTask -TaskName "{TASK_NAME}" '
             f'-Confirm:$false'],
            capture_output=True, text=True, timeout=15)
        return r.returncode == 0
    except Exception:
        return False

def _daemon_status_windows():
    """Check if the Windows scheduled task exists."""
    try:
        r = subprocess.run(
            ["schtasks", "/query", "/tn", TASK_NAME, "/fo", "LIST"],
            capture_output=True, text=True, timeout=15)
        if r.returncode == 0 and TASK_NAME.lower() in r.stdout.lower():
            for line in r.stdout.splitlines():
                if "Status:" in line:
                    return True, line.split(":", 1)[1].strip()
            return True, "installed"
    except Exception:
        pass
    return False, "not installed"

def _daemon_install_linux(interval):
    """Install the price-check daemon on Linux via crontab."""
    exe = _get_exe_path()
    log = os.path.expanduser("~/.deals-daemon.log")
    cron = f"*/{interval} * * * * {exe} daemon --once >> {log} 2>&1"
    try:
        r = subprocess.run(["crontab", "-l"],
                           capture_output=True, text=True, timeout=10)
        current = r.stdout if r.returncode == 0 else ""
        lines = [l for l in current.splitlines()
                 if TASK_NAME not in l and "deals daemon" not in l]
        lines.append(f"# {TASK_NAME}")
        lines.append(cron)
        proc = subprocess.run(
            ["crontab", "-"],
            input="\n".join(lines) + "\n",
            capture_output=True, text=True, timeout=10)
        return ((True, cron) if proc.returncode == 0
                else (False, proc.stderr.strip()))
    except Exception as e:
        return False, str(e)

def _daemon_uninstall_linux():
    """Remove the crontab entry."""
    try:
        r = subprocess.run(["crontab", "-l"],
                           capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            return True
        lines = [l for l in r.stdout.splitlines()
                 if TASK_NAME not in l and "deals daemon" not in l]
        proc = subprocess.run(
            ["crontab", "-"],
            input=("\n".join(lines) + "\n" if lines else ""),
            capture_output=True, text=True, timeout=10)
        return proc.returncode == 0
    except Exception:
        return False

def _daemon_status_linux():
    """Check if the crontab entry exists."""
    try:
        r = subprocess.run(["crontab", "-l"],
                           capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            for line in r.stdout.splitlines():
                if "deals daemon" in line:
                    return True, "active in crontab"
    except Exception:
        pass
    return False, "not installed"

def _daemon_install_macos(interval):
    """Install the price-check daemon on macOS via launchd."""
    exe = _get_exe_path()
    plist = os.path.expanduser(
        f"~/Library/LaunchAgents/com.{TASK_NAME}.plist")
    log = os.path.expanduser("~/.deals-daemon.log")
    content = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        f'"http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
        f'<plist version="1.0"><dict>'
        f'<key>Label</key><string>com.{TASK_NAME}</string>'
        f'<key>ProgramArguments</key><array>'
        f'<string>{exe}</string><string>daemon</string>'
        f'<string>--once</string></array>'
        f'<key>StartInterval</key><integer>{interval * 60}</integer>'
        f'<key>StandardErrorPath</key><string>{log}</string>'
        f'</dict></plist>')
    try:
        os.makedirs(os.path.dirname(plist), exist_ok=True)
        with open(plist, "w") as f:
            f.write(content)
        subprocess.run(["launchctl", "unload", plist],
                       capture_output=True, timeout=10)
        r = subprocess.run(["launchctl", "load", plist],
                           capture_output=True, text=True, timeout=10)
        return ((True, plist) if r.returncode == 0
                else (False, r.stderr.strip()))
    except Exception as e:
        return False, str(e)

def _daemon_uninstall_macos():
    """Remove the launchd plist."""
    plist = os.path.expanduser(
        f"~/Library/LaunchAgents/com.{TASK_NAME}.plist")
    try:
        if os.path.exists(plist):
            subprocess.run(["launchctl", "unload", plist],
                           capture_output=True, timeout=10)
            os.remove(plist)
        return True
    except Exception:
        return False

def _daemon_status_macos():
    """Check if the launchd plist exists and is loaded."""
    plist = os.path.expanduser(
        f"~/Library/LaunchAgents/com.{TASK_NAME}.plist")
    if os.path.exists(plist):
        try:
            r = subprocess.run(
                ["launchctl", "list", f"com.{TASK_NAME}"],
                capture_output=True, text=True, timeout=10)
            return ((True, "loaded in launchd") if r.returncode == 0
                    else (True, "plist exists but not loaded"))
        except Exception:
            return True, "plist exists"
    return False, "not installed"

def daemon_install(interval):
    """Install the background daemon on the current OS.

    Dispatches to Windows Task Scheduler, Linux crontab,
    or macOS launchd based on the platform.
    """
    if os.name == "nt":
        return _daemon_install_windows(interval)
    elif sys.platform == "darwin":
        return _daemon_install_macos(interval)
    return _daemon_install_linux(interval)

def daemon_uninstall():
    """Remove the background daemon from the current OS."""
    if os.name == "nt":
        return _daemon_uninstall_windows()
    elif sys.platform == "darwin":
        return _daemon_uninstall_macos()
    return _daemon_uninstall_linux()

def daemon_status():
    """Check if the background daemon is installed on the current OS.

    Returns:
        (installed: bool, status_string: str) tuple.
    """
    if os.name == "nt":
        return _daemon_status_windows()
    elif sys.platform == "darwin":
        return _daemon_status_macos()
    return _daemon_status_linux()


# ════════════════════════════════════════════════════════════════
#  TERMINAL UI (TUI)
# ════════════════════════════════════════════════════════════════

class DealsTUI:
    """Interactive curses-based terminal UI.

    Features:
    - 5 views: Best, Top, Free, Search, Watch
    - Keyboard navigation (arrows, vim keys j/k)
    - Live search with incremental results
    - Detail popup with deal metadata
    - Browser opening and watchlist management
    - Tab switching between views
    - Color-coded store badges and score bars

    Requires the curses module (built-in on Linux/macOS,
    install windows-curses on Windows).
    """

    VIEWS = [("1", "Best"), ("2", "Top"), ("3", "Free"),
             ("4", "Search"), ("5", "Watch")]

    def __init__(self, stdscr):
        self.scr = stdscr
        self.view = 0
        self.cur = 0
        self.scroll = 0
        self.items = []
        self.cache = {}
        self.searching = False
        self.search_buf = ""
        self.detail = None
        self.loading = False
        self.msg_text = ""
        self.msg_time = 0.0

    def run(self):
        """Main TUI event loop."""
        self._init_curses()
        self._load_view(0)
        try:
            while True:
                self._draw()
                if self._handle(self.scr.getch()):
                    break
        finally:
            curses.endwin()

    def _init_curses(self):
        """Initialize curses color pairs and settings."""
        curses.curs_set(0)
        self.scr.keypad(True)
        curses.start_color()
        curses.use_default_colors()
        for cid, fg, bg in [
            (1, curses.COLOR_CYAN, -1),
            (2, curses.COLOR_GREEN, -1),
            (3, curses.COLOR_YELLOW, -1),
            (4, curses.COLOR_BLUE, -1),
            (5, curses.COLOR_MAGENTA, -1),
            (6, curses.COLOR_BLACK, curses.COLOR_CYAN),
            (7, curses.COLOR_WHITE, -1),
            (8, curses.COLOR_RED, -1),
            (9, curses.COLOR_BLACK, curses.COLOR_GREEN),
            (10, curses.COLOR_BLACK, curses.COLOR_YELLOW),
            (11, curses.COLOR_BLACK, curses.COLOR_RED),
            (12, curses.COLOR_CYAN, curses.COLOR_BLUE),
        ]:
            curses.init_pair(cid, fg, bg)

    def _load_view(self, idx):
        """Load data for a view tab. Uses cache if available."""
        self.view = idx
        self.cur = 0
        self.scroll = 0
        self.detail = None
        self.searching = False
        if idx in self.cache:
            self.items = self.cache[idx]
            return
        self.loading = True
        self._draw()
        self.scr.refresh()
        try:
            if idx == 0:
                items = steam_featured_deals(20) + cheapshark_deals(20)
                for d in items:
                    enrich_deal(d)
                items.sort(
                    key=lambda x: x.get("score", 0), reverse=True)
                self.items = items[:20]
            elif idx == 1:
                items = steam_featured_deals(15) + cheapshark_deals(15)
                items.sort(key=lambda x: x.get("discount_percent", 0),
                           reverse=True)
                self.items = items[:20]
            elif idx == 2:
                self.items = epic_free_games() + steam_free_games()
            elif idx == 3:
                if self.search_buf.strip():
                    self.items = (steam_search(self.search_buf, 10)
                                  + epic_search(self.search_buf, 10))
                else:
                    self.items = []
            elif idx == 4:
                wl = get_watchlist()
                self.items = []
                for e in wl:
                    ap = e.get("added_price")
                    lp = e.get("lowest_price")
                    self.items.append({
                        "name": e.get("name", ""),
                        "source": "Watch",
                        "added_price": ap,
                        "added_store": e.get("added_store", ""),
                        "added_date": str(
                            e.get("added_date", ""))[:10],
                        "lowest_price": lp,
                        "lowest_store": e.get("lowest_store", ""),
                        "lowest_date": e.get("lowest_date", ""),
                        "discount_percent": 0,
                        "final_str": f"${ap:.2f}"
                        if ap is not None else "\u2014",
                        "original_str": "", "url": "",
                    })
            self.cache[idx] = self.items
        except Exception as exc:
            self.items = [{"name": f"Error: {exc}", "source": ""}]
        self.loading = False

    def _refresh(self):
        """Clear cache and reload current view."""
        if self.view in self.cache:
            del self.cache[self.view]
        self._load_view(self.view)
        self._set_msg("Refreshed")

    def _safe(self, y, x, text, attr=0):
        """Safely add a string to the curses screen (no overflow)."""
        h, w = self.scr.getmaxyx()
        if y < 0 or y >= h or x >= w - 1:
            return
        text = str(text)[:max(0, w - x - 1)]
        if text:
            try:
                self.scr.addstr(y, x, text, attr)
            except curses.error:
                pass

    def _hline(self, y, attr=0):
        """Draw a horizontal line across the screen."""
        h, w = self.scr.getmaxyx()
        if y < 0 or y >= h:
            return
        for x in range(w - 1):
            try:
                self.scr.addch(y, x, curses.ACS_HLINE, attr)
            except curses.error:
                pass

    def _draw(self):
        """Render the full TUI screen."""
        self.scr.erase()
        h, w = self.scr.getmaxyx()
        if h < 8 or w < 30:
            self._safe(0, 0, "Terminal too small!", curses.color_pair(8))
            self.scr.refresh()
            return
        self._safe(0, 0, " " * (w - 1),
                   curses.color_pair(12) | curses.A_BOLD)
        self._safe(0, 1, f"deals v{VERSION}",
                   curses.color_pair(12) | curses.A_BOLD)
        tab_x = 1
        for i, (key, label) in enumerate(self.VIEWS):
            txt = f" [{key}] {label} "
            cp = (curses.color_pair(2) | curses.A_BOLD
                  if i == self.view else curses.color_pair(7))
            self._safe(1, tab_x, txt, cp)
            tab_x += len(txt)
        self._hline(2)
        top = 3
        bot = h - 2
        vis = bot - top
        if self.loading:
            self._safe(top + 1, 2, "Loading data...",
                       curses.color_pair(3) | curses.A_BOLD)
        elif self.searching:
            self._draw_search_box(top, w)
        elif self.detail is not None:
            self._draw_detail_box(top, bot, w)
        elif not self.items:
            self._safe(top + 1, 2, "No results.",
                       curses.color_pair(7))
            if self.view == 3:
                self._safe(top + 2, 2, "Press / to search",
                           curses.color_pair(7))
            elif self.view == 4:
                self._safe(top + 2, 2,
                           "Use 'deals watch add <game>' to add",
                           curses.color_pair(7))
        else:
            if self.cur < self.scroll:
                self.scroll = self.cur
            if self.cur >= self.scroll + vis:
                self.scroll = self.cur - vis + 1
            for i in range(vis):
                idx = i + self.scroll
                if idx >= len(self.items):
                    break
                self._draw_item(top + i, w, self.items[idx],
                                idx == self.cur)
        self._draw_status(h, w)
        self.scr.refresh()

    def _draw_item(self, y, w, item, selected):
        """Draw a single list item in the TUI."""
        name = item.get("name", "Unknown")
        src = item.get("source", "")
        disc = item.get("discount_percent", 0)
        final = item.get("final_str", "")
        score = item.get("score")
        if selected:
            try:
                self.scr.addstr(y, 0, " " * (w - 1),
                                curses.color_pair(6))
            except curses.error:
                pass
        self._safe(y, 1,
                   "\u25b8 " if selected else "  ",
                   (curses.color_pair(2) | curses.A_BOLD
                    if selected else curses.color_pair(7)))
        self._safe(y, 3, name[:28].ljust(28),
                   (curses.color_pair(7) | curses.A_BOLD
                    if selected else curses.color_pair(7)))
        x = 32
        if self.view == 4:
            self._safe(y, x, "Watch",
                       curses.color_pair(3) | curses.A_BOLD)
            x += 6
            self._safe(y, x, (final or "\u2014")[:10].rjust(10),
                       curses.color_pair(3))
            x += 11
            store = item.get("added_store", "")
            if store:
                self._safe(y, x, store[:14].ljust(14),
                           curses.color_pair(7))
            x += 15
            lp = item.get("lowest_price")
            if lp is not None:
                self._safe(y, x,
                           f"Low: ${lp:.2f}".ljust(14),
                           curses.color_pair(2) | curses.A_BOLD)
            x += 15
            ls = item.get("lowest_store", "")
            if ls:
                self._safe(y, x, ls[:12], curses.color_pair(7))
            return
        if src == "Steam":
            self._safe(y, x, "Steam",
                       curses.color_pair(4) | curses.A_BOLD)
        elif src == "Epic":
            self._safe(y, x, "Epic ",
                       curses.color_pair(5) | curses.A_BOLD)
        else:
            self._safe(y, x, src[:5].ljust(5),
                       curses.color_pair(3) | curses.A_BOLD)
        x += 6
        if disc and int(disc) > 0:
            self._safe(y, x, f"-{disc:>3}%",
                       curses.color_pair(2) | curses.A_BOLD)
        else:
            self._safe(y, x, "     ", 0)
        x += 6
        if final:
            self._safe(y, x, str(final)[:9].rjust(9),
                       curses.color_pair(3))
        x += 10
        if score is not None and self.view == 0:
            sc = float(score)
            bw = 12
            filled = int(min(sc, 100) / 100 * bw)
            bar = "\u2588" * filled + "\u2591" * (bw - filled)
            cp = 2 if sc >= 70 else (3 if sc >= 50 else 7)
            self._safe(y, x, bar, curses.color_pair(cp))
            x += bw + 1
            self._safe(y, x, f"{sc:5.1f}",
                       curses.color_pair(cp) | curses.A_BOLD)

    def _draw_search_box(self, content_y, w):
        """Draw the search input dialog box."""
        bw = min(52, w - 4)
        bx = max(1, (w - bw) // 2)
        by = content_y + 3
        self._safe(by, bx,
                   "\u250c" + "\u2500" * (bw - 2) + "\u2510", curses.color_pair(1))
        for r in range(1, 4):
            self._safe(by + r, bx,
                       "\u2502" + " " * (bw - 2) + "\u2502",
                       curses.color_pair(1))
        self._safe(by + 4, bx,
                   "\u2514" + "\u2500" * (bw - 2) + "\u2518", curses.color_pair(1))
        self._safe(by, bx + 2, " Search ",
                   curses.color_pair(1) | curses.A_BOLD)
        self._safe(by + 1, bx + 2, "Query:", curses.color_pair(7))
        self._safe(by + 1, bx + 9,
                   self.search_buf[:bw - 12] + "\u2588",
                   curses.color_pair(2) | curses.A_BOLD)
        self._safe(by + 2, bx + 2,
                   "Enter=Search  Esc=Cancel",
                   curses.color_pair(7) | curses.A_DIM)
        preview = self.cache.get(3, [])
        if self.search_buf.strip() and len(self.search_buf) >= 2 and preview:
            self._safe(by + 3, bx + 2,
                       f"Found {len(preview)} result(s)",
                       curses.color_pair(2))
        curses.curs_set(1)

    def _draw_detail_box(self, y_top, y_bot, w):
        """Draw the deal detail popup box."""
        if self.cur >= len(self.items):
            self.detail = None
            return
        item = self.items[self.cur]
        bw = min(56, w - 4)
        bh = min(18, y_bot - y_top)
        bx = max(1, (w - bw) // 2)
        by = y_top + 1
        self._safe(by, bx,
                   "\u250c" + "\u2500" * (bw - 2) + "\u2510", curses.color_pair(1))
        for r in range(1, bh - 1):
            self._safe(by + r, bx,
                       "\u2502" + " " * (bw - 2) + "\u2502",
                       curses.color_pair(1))
        self._safe(by + bh - 1, bx,
                   "\u2514" + "\u2500" * (bw - 2) + "\u2518", curses.color_pair(1))
        name = item.get("name", "Unknown")[:bw - 6]
        self._safe(by, bx + 2, f" {name} ",
                   curses.color_pair(1) | curses.A_BOLD)
        row = by + 2
        cx = bx + 3
        def df(label, value, cp=7):
            nonlocal row
            if row >= by + bh - 3:
                return
            self._safe(row, cx, f"{label}:",
                       curses.color_pair(7) | curses.A_DIM)
            self._safe(row, cx + 17, str(value),
                       curses.color_pair(cp) | curses.A_BOLD)
            row += 1
        src = item.get("source", "\u2014")
        df("Source", src, 4 if src == "Steam"
           else 5 if src == "Epic" else 3)
        disc = item.get("discount_percent", 0)
        if disc:
            df("Discount", f"-{disc}%", 2)
        orig = item.get("original_str", "")
        final = item.get("final_str", "")
        if orig and final:
            df("Price", f"{orig} -> {final}", 3)
        mc = item.get("metacritic")
        if mc is not None:
            df("Metacritic", str(mc),
               2 if mc >= 80 else 3 if mc >= 60 else 8)
        rv = item.get("review_pct")
        if rv is not None:
            df("Reviews", f"{rv}% positive",
               2 if rv >= 80 else 3 if rv >= 60 else 8)
        hl = item.get("hist_low")
        if hl is not None:
            df("Historical Low", f"${hl:.2f}", 3)
        sc_val = item.get("score")
        if sc_val is not None:
            df("Score", f"{sc_val:.1f} / 100",
               2 if sc_val >= 70 else 3 if sc_val >= 50 else 7)
        url = item.get("url", "")
        if url:
            df("URL", url[:bw - 22], 4)
        row += 1
        self._safe(row, cx,
                   "[o] Open  [a] Watch  [Esc] Close",
                   curses.color_pair(7) | curses.A_DIM)

    def _draw_status(self, h, w):
        """Draw the bottom status bar with keybindings."""
        y = h - 1
        self._safe(y, 0, " " * (w - 1), curses.color_pair(6))
        if self.msg_text and (time.time() - self.msg_time) < 4:
            self._safe(y, 1, self.msg_text,
                       curses.color_pair(6) | curses.A_BOLD)
        else:
            bar = (" \u2191\u2193 Nav  Tab Switch  / Search  "
                   "o Open  a Watch  Enter Detail  r Refresh  q Quit")
            self._safe(y, 1, bar[:w - 2], curses.color_pair(6))
        if self.items:
            cnt = f" {self.cur + 1}/{len(self.items)} "
            self._safe(y, w - len(cnt) - 1, cnt,
                       curses.color_pair(6) | curses.A_BOLD)

    def _set_msg(self, text):
        """Set a temporary status bar message (disappears after 4s)."""
        self.msg_text = text
        self.msg_time = time.time()

    def _handle(self, ch):
        """Handle keyboard input in normal mode."""
        if ch == -1:
            return False
        if self.searching:
            return self._handle_search(ch)
        if self.detail is not None:
            return self._handle_detail(ch)
        if ch == curses.KEY_RESIZE:
            self.scr.clear()
            return False
        if ch in (ord('q'), ord('Q'), 27):
            return True
        if ch in (curses.KEY_UP, ord('k')):
            if self.cur > 0:
                self.cur -= 1
        elif ch in (curses.KEY_DOWN, ord('j')):
            if self.cur < len(self.items) - 1:
                self.cur += 1
        elif ch == curses.KEY_PPAGE:
            self.cur = max(0, self.cur - 10)
        elif ch == curses.KEY_NPAGE:
            self.cur = min(len(self.items) - 1, self.cur + 10)
        elif ch == curses.KEY_HOME:
            self.cur = 0
        elif ch == curses.KEY_END:
            self.cur = max(0, len(self.items) - 1)
        elif ch == ord('\t'):
            self._load_view((self.view + 1) % len(self.VIEWS))
        elif ch == curses.KEY_BTAB:
            self._load_view((self.view - 1) % len(self.VIEWS))
        elif ch in (ord('1'), ord('2'), ord('3'), ord('4'), ord('5')):
            self._load_view(ch - ord('1'))
        elif ch == ord('/'):
            self.searching = True
            self.search_buf = ""
            curses.curs_set(1)
        elif ch in (curses.KEY_ENTER, 10, 13):
            if self.items and 0 <= self.cur < len(self.items):
                self.detail = self.items[self.cur]
        elif ch in (ord('o'), ord('O')):
            self._open_browser()
        elif ch in (ord('a'), ord('A')):
            self._add_to_watch()
        elif ch in (ord('r'), ord('R')):
            self._refresh()
        return False

    def _handle_search(self, ch):
        """Handle keyboard input in search mode."""
        if ch == 27:
            self.searching = False
            curses.curs_set(0)
            return False
        if ch in (curses.KEY_ENTER, 10, 13):
            self.searching = False
            curses.curs_set(0)
            if self.search_buf.strip():
                self.view = 3
                if 3 in self.cache:
                    del self.cache[3]
                self.loading = True
                self._draw()
                self.scr.refresh()
                try:
                    self.items = (
                        steam_search(self.search_buf, 10)
                        + epic_search(self.search_buf, 10))
                    self.cache[3] = self.items
                except Exception:
                    self.items = []
                self.loading = False
                self.cur = 0
                self.scroll = 0
            return False
        if ch in (curses.KEY_BACKSPACE, 127, 8, curses.KEY_DC):
            self.search_buf = self.search_buf[:-1]
            if len(self.search_buf) >= 2:
                self._live_search()
            else:
                self.items = []
            return False
        if 32 <= ch <= 126:
            self.search_buf += chr(ch)
            if len(self.search_buf) >= 2:
                self._live_search()
            return False
        return False

    def _live_search(self):
        """Perform an incremental search as the user types."""
        try:
            self.items = (steam_search(self.search_buf, 10)
                          + epic_search(self.search_buf, 10))
            self.cache[3] = self.items
            self.cur = 0
            self.scroll = 0
        except Exception:
            pass

    def _handle_detail(self, ch):
        """Handle keyboard input in detail popup mode."""
        if ch in (27, ord('q'), ord('Q'), curses.KEY_ENTER,
                  10, 13, 127, 8):
            self.detail = None
            curses.curs_set(0)
        elif ch in (ord('o'), ord('O')):
            url = self.detail.get("url", "")
            if url:
                webbrowser.open(url)
                self._set_msg("Opened in browser")
            else:
                self._set_msg("No URL available")
            self.detail = None
            curses.curs_set(0)
        elif ch in (ord('a'), ord('A')):
            name = self.detail.get("name", "")
            if name:
                self._do_add_watch(name)
            self.detail = None
            curses.curs_set(0)
        return False

    def _open_browser(self):
        """Open the selected deal's URL in the default browser."""
        if not self.items or not (0 <= self.cur < len(self.items)):
            return
        url = self.items[self.cur].get("url", "")
        if url:
            webbrowser.open(url)
            self._set_msg("Opened in browser")
        else:
            self._set_msg("No URL available")

    def _add_to_watch(self):
        """Add the selected game to the watchlist."""
        if not self.items or not (0 <= self.cur < len(self.items)):
            return
        name = self.items[self.cur].get("name", "")
        if name:
            self._do_add_watch(name)

    def _do_add_watch(self, name):
        """Execute the watchlist add operation with CheapShark lookup."""
        wl = get_watchlist()
        if any(w.get("name", "").lower() == name.lower()
               for w in wl):
            self._set_msg(f"Already watching: {name}")
            return
        self.loading = True
        self._draw()
        self.scr.refresh()
        lk = cheapshark_lookup_cheapest(name)
        self.loading = False
        if lk:
            entry = {
                "name": lk["name"],
                "game_id": lk["game_id"],
                "steam_app_id": lk.get("steam_app_id"),
                "added_price": lk.get("current_price"),
                "added_store": lk.get("current_store", ""),
                "added_date": now_iso(),
                "lowest_price": lk.get("all_time_low"),
                "lowest_store": lk.get("at_low_store", ""),
                "lowest_date": lk.get("at_low_date", ""),
            }
            wl.append(entry)
            save_watchlist(wl)
            if 4 in self.cache:
                del self.cache[4]
            self._set_msg(f"Added: {name}")
        else:
            self._set_msg(f"Could not find: {name}")


def _tui_main(stdscr):
    """Entry point for curses wrapper."""
    DealsTUI(stdscr).run()


# ════════════════════════════════════════════════════════════════
#  CLI COMMANDS
# ════════════════════════════════════════════════════════════════

def cmd_config(args):
    """Handle the 'config' command: view and modify settings."""
    if args.steamkey:
        cfg = load_cfg()
        cfg["steam_key"] = args.steamkey
        save_cfg(cfg)
        ok("Steam Web API key saved.")
    elif args.discord_webhook:
        cfg = load_cfg()
        cfg["discord_webhook"] = args.discord_webhook
        save_cfg(cfg)
        ok("Discord webhook saved.")
    elif args.telegram_token:
        cfg = load_cfg()
        cfg["telegram_token"] = args.telegram_token
        save_cfg(cfg)
        ok("Telegram bot token saved.")
    elif args.telegram_chat:
        cfg = load_cfg()
        cfg["telegram_chat_id"] = args.telegram_chat
        save_cfg(cfg)
        ok("Telegram chat ID saved.")
    elif args.notify_system is not None:
        cfg = load_cfg()
        cfg["notify_system"] = args.notify_system
        save_cfg(cfg)
        ok(f"System notifications: "
           f"{'ENABLED' if args.notify_system else 'DISABLED'}")
    elif args.notify_all is not None:
        cfg = load_cfg()
        cfg["notify_system"] = args.notify_all
        save_cfg(cfg)
        ok(f"All notifications: "
           f"{'ENABLED' if args.notify_all else 'DISABLED'}")
    elif args.test_notify:
        section("Testing Notifications")
        cfg = load_cfg()
        if (not cfg.get("notify_system")
                and not cfg.get("discord_webhook")
                and not (cfg.get("telegram_token")
                         and cfg.get("telegram_chat_id"))):
            warn("No channels configured.")
            return 0
        print(f"  {C.D}Sending...{C.R}")
        for ch, ok2 in send_notification(
                "Test", "deals notifications work!", 0x58A6FF).items():
            (ok if ok2 else err)(
                f"{ch}: {'sent' if ok2 else 'failed'}")
    else:
        cfg = load_cfg()
        section("Current Configuration")
        key = cfg.get("steam_key", "")
        if key:
            m = (key[:4] + "****" + key[-4:]
                 if len(key) > 8 else "****")
            field("Steam API Key", m)
        else:
            field("Steam API Key",
                  f"{C.D}Not set (optional){C.R}")
        field("Watchlist",
              f"{len(cfg.get('watchlist', []))} game(s)")
        print(f"\n  {C.WHT}{C.B}Notifications{C.R}")
        field("System",
              (f"{C.GRN}ON{C.R}" if cfg.get("notify_system")
               else f"{C.RED}OFF{C.R}")
              + f"  {C.D}(--notify-system on/off){C.R}")
        field("Discord",
              (f"{C.GRN}ON{C.R}" if cfg.get("discord_webhook")
               else f"{C.D}Not configured{C.R}")
              + f"  {C.D}(--discord-webhook <URL>){C.R}")
        tg = (cfg.get("telegram_token", "")
              and cfg.get("telegram_chat_id", ""))
        field("Telegram",
              (f"{C.GRN}ON{C.R}" if tg
               else f"{C.D}Not configured{C.R}")
              + f"  {C.D}(--telegram-token/--telegram-chat){C.R}")
        print()
        field("Config File", CONFIG_FILE)
    return 0


def cmd_free(args):
    """Handle the 'free' command: show free games from Epic and Steam."""
    mode = get_output_mode(args)
    if not mode:
        print(f"  {C.D}Fetching free games...{C.R}",
              end="", flush=True)
    eg = epic_free_games()
    sg = steam_free_games()
    if not mode:
        print(f"\r{' ' * 60}\r", end="")
    fn = [g for g in eg if g.get("is_free_now")] + sg
    fs = [g for g in eg
          if g.get("is_free_soon") and not g.get("is_free_now")]
    for g in fn:
        g["section"] = "Free Right Now"
    for g in fs:
        g["section"] = "Upcoming Free"
    all_g = fn + fs
    if mode:
        output_items(all_g, "Free Games", mode, args, "free")
    else:
        if fn:
            section("FREE RIGHT NOW")
            for i, g in enumerate(fn, 1):
                display_deal(g, index=i)
        if fs:
            print()
            section("UPCOMING FREE (Epic Games)")
            for i, g in enumerate(fs, 1):
                display_deal(g, index=i)
        if not all_g:
            info("No free games found right now.")
            info("Try again later or run: deals debug")
        else:
            ep = sum(1 for g in all_g if g.get("source") == "Epic")
            st = sum(1 for g in all_g if g.get("source") == "Steam")
            parts = []
            if ep:
                parts.append(f"{ep} Epic")
            if st:
                parts.append(f"{st} Steam")
            info(f"Found {len(all_g)} free game(s)"
                 f" ({', '.join(parts)})")
    return 0


def cmd_top(args):
    """Handle the 'top' command: show top deals from Steam + CheapShark."""
    mode = get_output_mode(args)
    mx = args.max or 10
    un = args.under
    if not mode:
        print(f"  {C.D}Fetching top deals...{C.R}",
              end="", flush=True)
    sd = steam_featured_deals(mx, un)
    cd = cheapshark_deals(mx * 2, un)
    if not mode:
        print(f"\r{' ' * 60}\r", end="")
    # Deduplicate: prefer Steam source for overlapping games
    steam_ids = set()
    for d in sd:
        aid = d.get("appid") or d.get("steam_app_id")
        if aid:
            steam_ids.add(str(aid))
    cd_unique = []
    for d in cd:
        sid = d.get("steam_app_id")
        if sid and str(sid) in steam_ids:
            continue
        cd_unique.append(d)
    all_d = sorted(sd + cd_unique,
                   key=lambda x: x.get("discount_percent", 0),
                   reverse=True)[:mx * 2]
    title = "Top Deals" + (f" (under ${un:.0f})" if un else "")
    if mode:
        output_items(all_d, title, mode, args, "top")
    else:
        if not all_d:
            err("No deals found.")
            info("Run: deals debug to diagnose API issues")
            return 1
        display_game_list(all_d, title)
        sources = {}
        for d in all_d:
            s = d.get("source", "?")
            sources[s] = sources.get(s, 0) + 1
        if len(sources) > 1:
            parts = [f"{n} from {s}"
                     for s, n in sorted(sources.items(),
                                        key=lambda x: -x[1])]
            info(" \u00b7 ".join(parts))
    return 0


def cmd_trending(args):
    """Handle the 'trending' command: show Steam top sellers."""
    mode = get_output_mode(args)
    if not mode:
        print(f"  {C.D}Fetching trending...{C.R}",
              end="", flush=True)
    games = steam_top_sellers(args.max or 15)
    if not mode:
        print(f"\r{' ' * 60}\r", end="")
    output_items(games, "Trending \u2014 Steam", mode, args, "trending")
    return 0


def cmd_new(args):
    """Handle the 'new' command: show Steam new releases."""
    mode = get_output_mode(args)
    if not mode:
        print(f"  {C.D}Fetching new releases...{C.R}",
              end="", flush=True)
    games = steam_new_releases(args.max or 15)
    if not mode:
        print(f"\r{' ' * 60}\r", end="")
    output_items(games, "New Releases \u2014 Steam", mode, args, "new")
    return 0


def cmd_search(args):
    """Handle the 'search' command: search both Steam and Epic."""
    mode = get_output_mode(args)
    query = " ".join(args.query)
    mx = args.max or 10
    if not mode:
        print(f"  {C.D}Searching for '{query}'...{C.R}",
              end="", flush=True)
    sr = steam_search(query, mx)
    er = epic_search(query, mx)
    if not mode:
        print(f"\r{' ' * 60}\r", end="")
    all_r = sr + er
    output_items(all_r, f"Search: {query}", mode, args, "search")
    if not mode and all_r:
        info(f"Found {len(sr)} on Steam, {len(er)} on Epic")
    return 0


def cmd_best(args):
    """Handle the 'best' command: smart ranking across all stores.

    Fetches deals from Steam and CheapShark (30+ stores), enriches
    each with Metacritic, reviews, and historical low data, then
    ranks them using the composite scoring formula.
    """
    mode = get_output_mode(args)
    mx = args.max or 10
    if not mode:
        print(f"  {C.D}Fetching deals from Steam + "
              f"CheapShark (30+ stores)...{C.R}",
              end="", flush=True)
    deals = steam_featured_deals(mx * 2)
    cd = cheapshark_deals(mx * 2)
    # Deduplicate: prefer Steam source for overlapping games
    steam_ids = set()
    for d in deals:
        aid = d.get("appid") or d.get("steam_app_id")
        if aid:
            steam_ids.add(str(aid))
    for d in cd:
        sid = d.get("steam_app_id")
        if not sid or str(sid) not in steam_ids:
            deals.append(d)
    if not mode:
        print(f"\r{' ' * 70}\r", end="")
    if not deals:
        if not mode:
            err("No deals found.")
            info("Run: deals debug to diagnose API issues")
        return 1
    total = len(deals)
    for i, deal in enumerate(deals):
        if not mode:
            nm = deal.get('name', '')[:28]
            pct = int((i + 1) / total * 100)
            print(f"\r  {C.D}[{pct:3d}%] Scoring: "
                  f"{nm}...{C.R}          ",
                  end="", flush=True)
        enrich_deal(deal)
    if not mode:
        print(f"\r{' ' * 70}\r", end="")
    deals.sort(key=lambda x: x.get("score", 0), reverse=True)
    top = deals[:mx]
    if mode:
        exp = {
            "json": lambda t: export_json(t, "Best Deals"),
            "csv": lambda t: export_csv(t, "Best Deals", BEST_FIELDS),
            "md": lambda t: export_md(t, "Best Deals", BEST_FIELDS),
            "html": lambda t: export_html(t, "Best Deals",
                                           BEST_FIELDS),
        }
        output_result(exp[mode](top), args, mode, "best")
    else:
        display_best_list(top)
    return 0


def cmd_history(args):
    """Handle the 'history' command: price history from 30+ stores."""
    mode = get_output_mode(args)
    query = " ".join(args.query)
    if not mode:
        print(f"  {C.D}Looking up '{query}'...{C.R}",
              end="", flush=True)
    results = cheapshark_search(query, 10)
    if not results:
        if not mode:
            print(f"\r{' ' * 60}\r", end="")
        err(f"No results for '{query}'.")
        return 1
    game = results[0]
    for r in results:
        if (r.get("external") or "").lower() == query.lower():
            game = r
            break
    gid = game.get("gameID")
    gname = game.get("external") or game.get("title") or query
    sid = game.get("steamAppID")
    detail = cheapshark_game_detail(gid)
    if not mode:
        print(f"\r{' ' * 60}\r", end="")
    if not detail:
        err("Failed to retrieve details.")
        return 1
    stores = cheapshark_get_stores()
    deals = detail.get("deals") or []
    cheapest = detail.get("cheapestPrice") or {}
    ed = []
    bp = float("inf")
    bd = None
    for d in deals:
        s_id = str(d.get("storeID") or "")
        sn = stores.get(s_id, f"Store #{s_id}")
        pr = float(d.get("price") or 0)
        rt = float(d.get("retailPrice") or 0)
        sv = float(d.get("savings") or 0)
        ra = d.get("dealRating")
        entry = {
            "store": sn, "price": pr,
            "price_str": f"${pr:.2f}" if pr > 0 else "Free",
            "retail": rt,
            "retail_str": f"${rt:.2f}" if rt > 0 else "\u2014",
            "savings": int(sv),
            "savings_str": f"-{int(sv)}%" if sv > 0 else "\u2014",
            "rating": float(ra) if ra else None,
            "rating_str": (f"{float(ra):.1f}/10" if ra else "\u2014"),
        }
        ed.append(entry)
        if 0 < pr < bp:
            bp = pr
            bd = {"price": pr, "store": sn,
                  "rating": entry["rating"]}
    at_low = None
    if cheapest.get("price"):
        ald = ""
        if cheapest.get("date"):
            try:
                ald = datetime.fromtimestamp(
                    int(cheapest["date"])).strftime("%b %d, %Y")
            except Exception:
                pass
        at_low = {
            "price": float(cheapest["price"]),
            "store": stores.get(
                str(cheapest.get("storeID") or ""), "Unknown"),
            "date": ald,
        }
    export_data = {
        "name": gname, "game_id": gid, "steam_app_id": sid,
        "deals": ed, "best_deal": bd, "all_time_low": at_low,
    }
    if mode:
        exp = {"json": export_history_json,
               "csv": export_history_csv,
               "md": export_history_md,
               "html": export_history_html}
        output_result(exp[mode](export_data), args, mode, "history")
        return 0
    # Terminal display
    print()
    divider()
    print(f"  {C.CYN}{C.B}Price History:{C.R} "
          f"{C.WHT}{C.B}{gname}{C.R}")
    divider()
    if sid:
        field("Steam App ID", str(sid))
        field("Store Page",
              f"{C.BLU}https://store.steampowered.com/"
              f"app/{sid}{C.R}")
    if ed:
        print()
        print(f"  {C.WHT}{C.B}CURRENT PRICES{C.R}\n")
        print(f"    {C.D}{'Store':<24}{'Price':>9}"
              f"{'Retail':>9}{'Off':>7}  {'Rating':>7}{C.R}")
        print(f"    {C.D}{'─' * 58}{C.R}")
        for e in ed:
            dc = C.GRN if e["savings"] > 0 else C.D
            print(f"    {C.WHT}{e['store']:<24}{C.R}"
                  f"{C.GRN}{e['price_str']:>9}{C.R}"
                  f"{C.D}{e['retail_str']:>9}{C.R}"
                  f"{dc}{e['savings_str']:>7}{C.R}  "
                  f"{e['rating_str']:>7}")
        if bd:
            ri = (f" (rating: {bd['rating']:.1f}/10)"
                  if bd.get("rating") else "")
            print(f"\n    {C.GRN}{C.B}\u2605 Best deal:{C.R} "
                  f"{C.GRN}{C.B}${bd['price']:.2f}{C.R} "
                  f"on {bd['store']}{C.D}{ri}{C.R}")
    else:
        print()
        info("No current deals found.")
    if at_low:
        print(f"\n  {C.WHT}{C.B}ALL-TIME LOW{C.R}\n    "
              f"{C.GRN}{C.B}${at_low['price']:.2f}{C.R} "
              f"on {C.WHT}{at_low['store']}{C.R}")
        if at_low["date"]:
            print(f"    {C.D}Recorded: {at_low['date']}{C.R}")
    if sid:
        sd = steam_app_details(sid)
        if sd:
            po = sd.get("price_overview") or {}
            if po:
                d = po.get("discount_percent") or 0
                print(f"\n  {C.WHT}{C.B}STEAM DETAILS{C.R}")
                if d > 0:
                    print(f"    {C.D}Current:{C.R} "
                          f"{C.GRN}{po.get('final_formatted', '')}"
                          f"{C.R} (-{d}%)")
                    print(f"    {C.D}Base:{C.R}    "
                          f"{C.RED}{C.D}"
                          f"{po.get('initial_formatted', '')}{C.R}")
                else:
                    print(f"    {C.D}Price:{C.R}  "
                          f"{po.get('final_formatted', 'N/A')}")
            gn = [g.get("description", "")
                  for g in (sd.get("genres") or [])
                  if g.get("description")]
            if gn:
                print(f"    {C.D}Genres:{C.R}  {', '.join(gn)}")
            rd = sd.get("release_date") or {}
            if rd.get("date"):
                print(f"    {C.D}Released:{C.R} {rd['date']}")
    if len(results) > 1:
        others = [r.get("external") or ""
                  for r in results[1:5] if r.get("external")]
        if others:
            print(f"\n  {C.D}Other matches:{C.R} "
                  f"{', '.join(others)}")
    return 0


def cmd_watch(args):
    """Handle the 'watch' command: manage the price watchlist."""
    sub = args.watch_command
    if sub == "add":
        return _watch_add(args)
    if sub == "list":
        return _watch_list(args)
    if sub == "check":
        return _watch_check(args)
    if sub == "remove":
        return _watch_remove(args)
    err("Use: deals watch add|list|check|remove")
    return 1

def _watch_add(args):
    """Add a game to the watchlist with current price baseline."""
    query = " ".join(args.game_name)
    wl = get_watchlist()
    for w in wl:
        if w.get("name", "").lower() == query.lower():
            warn(f"'{query}' already in watchlist.")
            return 0
    print(f"  {C.D}Looking up '{query}'...{C.R}",
          end="", flush=True)
    lk = cheapshark_lookup_cheapest(query)
    print(f"\r{' ' * 60}\r", end="")
    if not lk:
        err(f"Could not find '{query}'.")
        return 1
    entry = {
        "name": lk["name"], "game_id": lk["game_id"],
        "steam_app_id": lk.get("steam_app_id"),
        "added_price": lk.get("current_price"),
        "added_store": lk.get("current_store", ""),
        "added_date": now_iso(),
        "lowest_price": lk.get("all_time_low"),
        "lowest_store": lk.get("at_low_store", ""),
        "lowest_date": lk.get("at_low_date", ""),
    }
    wl.append(entry)
    save_watchlist(wl)
    ok(f"Added: {C.WHT}{C.B}{entry['name']}{C.R}")
    if entry["added_price"] is not None:
        field("Current Price", f"${entry['added_price']:.2f}")
        field("Store", entry["added_store"])
    if entry["lowest_price"]:
        field("All-Time Low", f"${entry['lowest_price']:.2f}")
    return 0

def _watch_list(args):
    """Display the current watchlist."""
    mode = get_output_mode(args)
    wl = get_watchlist()
    if not wl:
        if mode:
            empty = {"json": lambda x: export_watch_json([]),
                     "csv": lambda x: export_watch_csv([]),
                     "md": lambda x: "## Watchlist\n\n*Empty*\n",
                     "html": lambda x: export_watch_html([])}
            output_result(empty[mode]([]), args, mode, "watch_list")
        else:
            info("Watchlist empty. deals watch add <game>")
        return 0
    if mode:
        exp = {"json": export_watch_json, "csv": export_watch_csv,
               "md": export_watch_md, "html": export_watch_html}
        output_result(exp[mode](wl), args, mode, "watch_list")
    else:
        section(f"Watchlist ({len(wl)} games)")
        for i, e in enumerate(wl, 1):
            print(f"  {C.WHT}{C.B}{i:>2}.{C.R} "
                  f"{C.WHT}{e.get('name', '')}{C.R}")
            if e.get("added_price") is not None:
                print(f"      {C.D}Tracked:{C.R} "
                      f"{str(e.get('added_date', ''))[:10]} "
                      f"at {C.WHT}${e['added_price']:.2f}{C.R} "
                      f"({e.get('added_store', '')})")
            if e.get("lowest_price") is not None:
                ls = f"${e['lowest_price']:.2f}"
                if e.get("lowest_store"):
                    ls += f" on {e['lowest_store']}"
                if e.get("lowest_date"):
                    ls += f" ({e['lowest_date']})"
                print(f"      {C.D}All-time low:{C.R} "
                      f"{C.GRN}{ls}{C.R}")
            print()
        info("Run 'deals watch check' to detect price drops.")
    return 0

def _watch_check(args):
    """Check all watchlist games for price changes."""
    mode = get_output_mode(args)
    wl = get_watchlist()
    if not wl:
        if mode:
            empty = {"json": lambda x: export_check_json([]),
                     "csv": lambda x: export_check_csv([]),
                     "md": lambda x: "## Price Check\n\n*Empty*\n",
                     "html": lambda x: export_check_html([])}
            output_result(empty[mode]([]), args, mode, "watch_check")
        else:
            info("Watchlist empty.")
        return 0
    if not mode:
        section(f"Checking {len(wl)} game(s)...")
    check_results = []
    for entry in wl:
        name = entry.get("name", "Unknown")
        old = entry.get("added_price")
        if not mode:
            print(f"  {C.D}Checking: {name}...{C.R}",
                  end="", flush=True)
        lk = cheapshark_lookup_cheapest(name)
        if not mode:
            print(f"\r{' ' * 60}\r", end="")
        cp = cs = None
        if lk:
            cp = lk.get("current_price")
            cs = lk.get("current_store", "")
            al = lk.get("all_time_low")
            if al and (not entry.get("lowest_price")
                       or al < entry["lowest_price"]):
                entry["lowest_price"] = al
                entry["lowest_store"] = lk.get("at_low_store", "")
                entry["lowest_date"] = lk.get("at_low_date", "")
        status = "unknown"
        change = change_pct = None
        if cp is not None and old is not None:
            if cp < old:
                status = "dropped"
                change = old - cp
                change_pct = (int(change / old * 100)
                              if old else 0)
                entry["added_price"] = cp
                entry["added_store"] = cs
            elif cp == old:
                status = "unchanged"
                change = 0
                change_pct = 0
            else:
                status = "increased"
                change = cp - old
                change_pct = (int(change / old * 100)
                              if old else 0)
                entry["added_price"] = cp
                entry["added_store"] = cs
        elif cp is not None:
            status = "new_baseline"
            entry["added_price"] = cp
            entry["added_store"] = cs
        check_results.append({
            "name": name,
            "old_price": f"${old:.2f}" if old else "\u2014",
            "new_price": f"${cp:.2f}" if cp else "\u2014",
            "change": (f"-${change:.2f}"
                       if status == "dropped"
                       else f"+${change:.2f}"
                       if status == "increased" else "$0.00"),
            "change_pct": (f"-{change_pct}%"
                           if status == "dropped"
                           else f"+{change_pct}%"
                           if status == "increased" else "0%"),
            "store": cs or "",
            "status": status,
        })
        if not mode:
            if status == "dropped":
                print()
                print(f"  {C.GRN}{C.B}[ALERT]{C.R} "
                      f"{C.WHT}{C.B}{name}{C.R} is now "
                      f"{C.GRN}{C.B}{change_pct}% off{C.R} "
                      f"on {cs}")
                print(f"         {C.D}Was:{C.R} "
                      f"{C.RED}${old:.2f}{C.R}  "
                      f"{C.D}Now:{C.R} "
                      f"{C.GRN}{C.B}${cp:.2f}{C.R}  "
                      f"{C.D}(save ${change:.2f}){C.R}")
                print()
            elif status == "unchanged":
                print(f"  {C.WHT}{name}{C.R} \u2014 "
                      f"{C.D}no change{C.R} "
                      f"(${cp:.2f} on {cs})")
            elif status == "increased":
                print(f"  {C.WHT}{name}{C.R} \u2014 "
                      f"{C.YLW}price up{C.R} "
                      f"(${old:.2f} \u2192 ${cp:.2f} on {cs})")
            elif cp is not None:
                print(f"  {C.WHT}{name}{C.R} \u2014 "
                      f"${cp:.2f} on {cs}")
            else:
                print(f"  {C.WHT}{name}{C.R} \u2014 "
                      f"{C.D}no data{C.R}")
    save_watchlist(wl)
    if mode:
        exp = {"json": export_check_json,
               "csv": export_check_csv,
               "md": export_check_md,
               "html": export_check_html}
        output_result(exp[mode](check_results), args, mode,
                      "watch_check")
    else:
        alerts = sum(1 for r in check_results
                     if r["status"] == "dropped")
        print()
        divider()
        if alerts:
            ok(f"{alerts} price drop(s) detected!")
        else:
            info("No price drops detected.")
    return 0

def _watch_remove(args):
    """Remove a game from the watchlist by name."""
    query = " ".join(args.game_name)
    wl = get_watchlist()
    if not wl:
        info("Watchlist empty.")
        return 0
    new_wl, removed = [], None
    for e in wl:
        if e.get("name", "").lower() == query.lower():
            removed = e
        else:
            new_wl.append(e)
    if not removed:
        new_wl = []
        for e in wl:
            if query.lower() in e.get("name", "").lower():
                removed = e
            else:
                new_wl.append(e)
    if removed:
        save_watchlist(new_wl)
        ok(f"Removed: {C.WHT}{removed.get('name', query)}{C.R}")
    else:
        err(f"'{query}' not found.")
        return 1
    return 0


def cmd_ui(args):
    """Handle the 'ui' command: launch the interactive TUI."""
    if not HAS_CURSES:
        err("TUI requires curses.")
        info("Linux/macOS: built-in. "
             "Windows: pip install windows-curses")
        return 1
    try:
        curses.wrapper(_tui_main)
    except KeyboardInterrupt:
        pass
    return 0


def cmd_daemon(args):
    """Handle the 'daemon' command: background price monitoring.

    Subcommands:
        install:    Install as OS scheduled task
        uninstall:  Remove the scheduled task
        status:     Check daemon status
        (default):  Run in foreground
    """
    sub = getattr(args, "daemon_action", None) or "run"
    if sub == "install":
        interval = args.interval or DEFAULT_CHECK_INTERVAL
        cfg = load_cfg()
        chans = []
        if cfg.get("notify_system"):
            chans.append("System")
        if cfg.get("discord_webhook"):
            chans.append("Discord")
        if (cfg.get("telegram_token")
                and cfg.get("telegram_chat_id")):
            chans.append("Telegram")
        if not chans:
            warn("No notification channels configured.")
            info("  deals config --notify-system on")
            return 1
        wl = get_watchlist()
        if not wl:
            warn("Watchlist empty. deals watch add <game>")
            return 1
        plat = ("Windows Task Scheduler" if os.name == "nt"
                else "macOS launchd" if sys.platform == "darwin"
                else "Linux crontab")
        section(f"Installing daemon (every {interval} min)")
        field("Platform", plat)
        field("Interval", f"{interval} min")
        field("Games", str(len(wl)))
        print()
        success, detail = daemon_install(interval)
        if success:
            ok("Daemon installed!")
            info("To stop: deals daemon uninstall")
        else:
            err("Failed to install.")
            if os.name == "nt":
                info("Try running as Administrator.")
        return 0 if success else 1
    elif sub == "uninstall":
        section("Uninstalling daemon")
        if daemon_uninstall():
            ok("Daemon uninstalled.")
        else:
            err("Failed.")
        return 0
    elif sub == "status":
        section("Daemon Status")
        installed, st = daemon_status()
        c = C.GRN if installed else C.RED
        print(f"  {c}{C.B}\u25cf{C.R} Status: "
              f"{C.GRN if installed else C.D}{st}{C.R}")
        wl = get_watchlist()
        field("Watchlist", f"{len(wl)} game(s)")
        cfg = load_cfg()
        chans = []
        if cfg.get("notify_system"):
            chans.append("System")
        if cfg.get("discord_webhook"):
            chans.append("Discord")
        if (cfg.get("telegram_token")
                and cfg.get("telegram_chat_id")):
            chans.append("Telegram")
        field("Channels", ", ".join(chans) if chans else "none")
        print()
        info("deals daemon uninstall"
             if installed
             else "deals daemon install --interval 30")
        return 0
    # Foreground mode
    cfg = load_cfg()
    interval = args.interval or DEFAULT_CHECK_INTERVAL
    chans = []
    if cfg.get("notify_system"):
        chans.append("System")
    if cfg.get("discord_webhook"):
        chans.append("Discord")
    if (cfg.get("telegram_token")
            and cfg.get("telegram_chat_id")):
        chans.append("Telegram")
    if not chans:
        err("No notification channels configured.")
        return 1
    wl = get_watchlist()
    if not wl:
        err("Watchlist empty.")
        return 1
    print(f"\n  {C.CYN}+=="
          f"=================================================+{C.R}")
    print(f"  {C.CYN}|{C.R}  "
          f"{C.WHT}{C.B}deals daemon{C.R} {C.D}v{VERSION}{C.R}"
          f"                          {C.CYN}|{C.R}")
    print(f"  {C.CYN}+=="
          f"=================================================+{C.R}\n")
    _daemon_print(f"Monitoring {len(wl)} game(s)")
    _daemon_print(f"Interval: every {interval} min")
    _daemon_print(f"Channels: {', '.join(chans)}")
    _daemon_print("Press Ctrl+C to stop.\n")
    try:
        with open(DAEMON_PID_FILE, "w") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass
    check_count = 0
    try:
        while True:
            check_count += 1
            _daemon_print(f"Check #{check_count}...")
            alerts = _daemon_check_once(wl)
            if alerts:
                for a in alerts:
                    _daemon_print(
                        f"[ALERT] {a['name']}: "
                        f"${a['old_price']:.2f} -> "
                        f"${a['new_price']:.2f} "
                        f"(-{a['change_pct']}%) "
                        f"on {a['store']}", level="alert")
                    for ch, ok2 in send_notification(
                        f"Price Drop: {a['name']}",
                        f"{a['name']} is {a['change_pct']}% off"
                        f"\n${a['old_price']:.2f} -> "
                        f"${a['new_price']:.2f}").items():
                        _daemon_print(
                            f"  -> {ch}: "
                            f"{'sent' if ok2 else 'failed'}",
                            level="ok" if ok2 else "err")
                save_watchlist(wl)
                _daemon_print(f"{len(alerts)} alert(s) sent.",
                              level="ok")
            else:
                _daemon_print("No price changes.")
            if args.once:
                break
            _daemon_print(f"Next check in {interval} min...\n")
            time.sleep(interval * 60)
    except KeyboardInterrupt:
        print()
        _daemon_print("Daemon stopped.", level="warn")
    finally:
        try:
            os.remove(DAEMON_PID_FILE)
        except Exception:
            pass
    return 0


def _daemon_check_once(wl):
    """Run a single price check cycle for all watchlist games.

    Returns:
        List of alert dicts for games that dropped in price.
    """
    alerts = []
    for entry in wl:
        name = entry.get("name", "Unknown")
        old = entry.get("added_price")
        lk = cheapshark_lookup_cheapest(name)
        if not lk:
            continue
        cp = lk.get("current_price")
        cs = lk.get("current_store", "")
        al = lk.get("all_time_low")
        if al and (not entry.get("lowest_price")
                   or al < entry["lowest_price"]):
            entry["lowest_price"] = al
            entry["lowest_store"] = lk.get("at_low_store", "")
            entry["lowest_date"] = lk.get("at_low_date", "")
        if cp is not None and old is not None:
            if cp < old:
                pct = (int((old - cp) / old * 100)
                       if old else 0)
                alerts.append({"name": name, "old_price": old,
                               "new_price": cp, "store": cs,
                               "change_pct": pct})
                entry["added_price"] = cp
                entry["added_store"] = cs
            elif cp > old:
                entry["added_price"] = cp
                entry["added_store"] = cs
        elif cp is not None:
            entry["added_price"] = cp
            entry["added_store"] = cs
    return alerts


def cmd_debug(args):
    """Handle the 'debug' command: test each API individually.

    Tests:
        1. Basic HTTPS connectivity
        2. CheapShark API
        3. Steam Featured Categories API
        4. Epic Free Games REST API
        5. Epic GraphQL API (may be down — non-critical)
    """
    section("Network & API Diagnostics")
    field("Python", sys.version.split()[0])
    field("Platform", sys.platform)
    try:
        field("SSL", f"OK \u2014 {ssl.OPENSSL_VERSION}")
    except Exception:
        field("SSL", "OK")
    print()
    tests = []

    # Test 1: HTTPS
    print(f"  {C.D}[1/5] Basic HTTPS...{C.R}",
          end="", flush=True)
    try:
        req = Request("https://httpbin.org/get",
                      headers={"User-Agent": BROWSER_UA})
        with urlopen(req, timeout=10) as resp:
            print(f"\r  {C.GRN}\u25cf{C.R} Basic HTTPS: OK")
            tests.append(True)
    except Exception as e:
        print(f"\r  {C.RED}\u25cf{C.R} Basic HTTPS: FAILED \u2014 {e}")
        tests.append(False)

    # Test 2: CheapShark
    print(f"\n  {C.D}[2/5] CheapShark...{C.R}",
          end="", flush=True)
    try:
        req = Request(
            f"{CHEAPSHARK_API}/games?title=Hades&limit=1",
            headers={"User-Agent": BROWSER_UA,
                     "Accept": "application/json"})
        with urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data:
                print(f"\r  {C.GRN}\u25cf{C.R} CheapShark: OK \u2014 "
                      f"'{data[0].get('external', '?')}'")
                tests.append(True)
            else:
                print(f"\r  {C.YLW}\u25cf{C.R} CheapShark: empty")
                tests.append(False)
    except Exception as e:
        print(f"\r  {C.RED}\u25cf{C.R} CheapShark: FAILED \u2014 {e}")
        tests.append(False)

    # Test 3: Steam Featured
    print(f"\n  {C.D}[3/5] Steam Featured...{C.R}",
          end="", flush=True)
    try:
        req = Request(
            "https://store.steampowered.com/api/"
            "featuredcategories/?cc=US&l=english",
            headers={"User-Agent": BROWSER_UA,
                     "Accept": "application/json",
                     "Accept-Language": "en-US,en;q=0.9"})
        with urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            data = json.loads(raw)
            cats = [k for k in data.keys()
                    if isinstance(data.get(k), dict)
                    and isinstance(data[k].get("items"), list)]
            total = sum(len(data[k].get("items", []))
                        for k in cats)
            disc_count = 0
            sample = ""
            for k in cats:
                for item in data[k].get("items", []):
                    d = int(item.get("discount_percent") or 0)
                    if d > 0:
                        disc_count += 1
                        if not sample:
                            sample = (f"{item.get('name', '?')}"
                                      f" (-{d}%)")
            print(f"\r  {C.GRN}\u25cf{C.R} Steam: {total} items, "
                  f"{disc_count} discounted")
            if sample:
                print(f"      Sample: {sample}")
            print(f"      Categories: {', '.join(cats)}")
            tests.append(disc_count > 0)
    except Exception as e:
        print(f"\r  {C.RED}\u25cf{C.R} Steam: FAILED \u2014 {e}")
        tests.append(False)

    # Test 4: Epic Free
    print(f"\n  {C.D}[4/5] Epic Free Games...{C.R}",
          end="", flush=True)
    try:
        req = Request(
            f"{EPIC_FREE_API}?locale=en-US&country=US"
            f"&allowCountries=US",
            headers={"User-Agent": BROWSER_UA,
                     "Accept": "application/json"})
        with urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            elems = ((data.get("data") or {})
                     .get("Catalog", {})
                     .get("searchStore", {})
                     .get("elements", []))
            free_count = 0
            for el in elems:
                pi = ((el.get("price") or {})
                      .get("totalPrice") or {})
                dp = float(pi.get("discountPrice") or 0)
                op = float(pi.get("originalPrice") or 0)
                promos = el.get("promotions") or {}
                fn = False
                for pg in (promos.get("promotionalOffers") or []):
                    for o in (pg.get("promotionalOffers") or []):
                        pct = (o.get("discountSetting") or
                               {}).get("discountPercentage")
                        if pct is not None and float(pct) == 0:
                            fn = True
                if fn or (dp == 0):
                    free_count += 1
            print(f"\r  {C.GRN}\u25cf{C.R} Epic: {len(elems)} items, "
                  f"{free_count} free")
            tests.append(len(elems) > 0)
    except Exception as e:
        print(f"\r  {C.RED}\u25cf{C.R} Epic: FAILED \u2014 {e}")
        tests.append(False)

    # Test 5: Epic GraphQL
    print(f"\n  {C.D}[5/5] Epic GraphQL...{C.R}",
          end="", flush=True)
    try:
        body = json.dumps({
            "query": ('query q($c:String!,$n:Int!){Catalog{'
                      'searchStore(country:$c,count:$n,'
                      'category:"games/edition/base"){elements'
                      '{title price(country:$c){totalPrice{'
                      'discountPrice originalPrice}}}}}}'),
            "variables": {"c": "US", "n": 3}
        }).encode("utf-8")
        req = Request(EPIC_GRAPHQL, data=body, headers={
            "User-Agent": BROWSER_UA,
            "Content-Type": "application/json",
            "Accept": "application/json"}, method="POST")
        with urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            elems = ((data.get("data") or {})
                     .get("Catalog", {})
                     .get("searchStore", {})
                     .get("elements", []))
            if elems:
                print(f"\r  {C.GRN}\u25cf{C.R} Epic GraphQL: "
                      f"{len(elems)} results")
                tests.append(True)
            else:
                print(f"\r  {C.YLW}\u25cf{C.R} Epic GraphQL: "
                      f"empty (endpoint may be down)")
                tests.append(False)
    except Exception as e:
        print(f"\r  {C.YLW}\u25cf{C.R} Epic GraphQL: "
              f"FAILED \u2014 {e}")
        print(f"      {C.D}(Epic free games still work via "
              f"REST endpoint){C.R}")
        tests.append(False)

    # Summary
    print()
    divider()
    passed = sum(tests)
    total = len(tests)
    if passed == total:
        ok(f"All {total} tests passed!")
    elif passed == 0:
        err(f"All {total} failed. Check network/SSL.")
        info("pip install certifi")
    else:
        warn(f"{passed}/{total} passed. "
             f"Some APIs may be temporarily down.")
    return 0


def cmd_help(args):
    """Handle the 'help' command: display usage information."""
    print(f"""
  {C.CYN}{C.B}deals{C.R} {C.D}v{VERSION}{C.R}  \u2014  Game Deals Finder

  {C.WHT}{C.B}USAGE{C.R}
    deals <command> [options]

  {C.WHT}{C.B}COMMANDS{C.R}
    {C.GRN}best{C.R}     [--max N]                  Smart ranked deals
    {C.GRN}ui{C.R}                               Interactive terminal TUI
    {C.GRN}free{C.R}                              Free games (Steam + Epic)
    {C.GRN}top{C.R}     [--max N] [--under $]      Top discounted games
    {C.GRN}trending{C.R} [--max N]                 Trending / top sellers
    {C.GRN}new{C.R}     [--max N]                  New releases
    {C.GRN}search{C.R}   <query> [--max N]         Search both stores
    {C.GRN}history{C.R}  <query>                   Price history (30+ stores)
    {C.GRN}watch{C.R}    add|list|check|remove     Price watchlist
    {C.GRN}daemon{C.R}   [install|uninstall|status] Background monitor
    {C.GRN}config{C.R}                             Settings & notifications
    {C.GRN}debug{C.R}                              Diagnose API issues

  {C.WHT}{C.B}EXPORT{C.R}   --json  --csv  --md  --html  [-o FILE]
  {C.WHT}{C.B}RANKING{C.R}  35% Discount + 25% MC + 25% Reviews + 15% Hist.Low
  {C.WHT}{C.B}DATA{C.R}     Steam (public), Epic REST, CheapShark (30+ stores)
  {C.WHT}{C.B}CONFIG{C.R}   {CONFIG_FILE}
""")
    return 0


# ════════════════════════════════════════════════════════════════
#  ARGUMENT PARSER
# ════════════════════════════════════════════════════════════════

def build_parser():
    """Build the CLI argument parser with all subcommands."""
    p = argparse.ArgumentParser(
        prog="deals",
        description=f"deals v{VERSION} \u2014 Game Deals Finder",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Run 'deals help' for full docs.")
    p.add_argument("--version", action="version",
                   version=f"deals {VERSION}")
    sub = p.add_subparsers(dest="command", title="commands")

    b = sub.add_parser("best", help="Smart ranked deals")
    b.add_argument("--max", type=int, default=10)
    _add_output_flags(b)

    sub.add_parser("ui", help="Interactive TUI")

    f = sub.add_parser("free", help="Free games")
    _add_output_flags(f)

    t = sub.add_parser("top", help="Top deals")
    t.add_argument("--max", type=int, default=10)
    t.add_argument("--under", type=float)
    _add_output_flags(t)

    tr = sub.add_parser("trending", help="Trending")
    tr.add_argument("--max", type=int, default=15)
    _add_output_flags(tr)

    n = sub.add_parser("new", help="New releases")
    n.add_argument("--max", type=int, default=15)
    _add_output_flags(n)

    s = sub.add_parser("search", help="Search")
    s.add_argument("query", nargs="+")
    s.add_argument("--max", type=int, default=10)
    _add_output_flags(s)

    h = sub.add_parser("history", help="Price history")
    h.add_argument("query", nargs="+")
    _add_output_flags(h)

    w = sub.add_parser("watch", help="Watchlist")
    ws = w.add_subparsers(dest="watch_command")
    wa = ws.add_parser("add")
    wa.add_argument("game_name", nargs="+")
    wl = ws.add_parser("list")
    _add_output_flags(wl)
    wc = ws.add_parser("check")
    _add_output_flags(wc)
    wr = ws.add_parser("remove")
    wr.add_argument("game_name", nargs="+")

    cfg = sub.add_parser("config", help="Settings")
    cfg.add_argument("--steamkey")
    cfg.add_argument("--discord-webhook")
    cfg.add_argument("--telegram-token")
    cfg.add_argument("--telegram-chat")
    cfg.add_argument("--notify-system",
                     type=lambda x: x.lower()
                     in ("on", "true", "1", "yes"),
                     default=None, metavar="on|off")
    cfg.add_argument("--notify-all",
                     type=lambda x: x.lower()
                     in ("on", "true", "1", "yes"),
                     default=None, metavar="on|off")
    cfg.add_argument("--test-notify", action="store_true")

    dm = sub.add_parser("daemon", help="Price monitor")
    dm.add_argument("--interval", type=int,
                    default=DEFAULT_CHECK_INTERVAL)
    dm.add_argument("--once", action="store_true")
    da = dm.add_subparsers(dest="daemon_action")
    di = da.add_parser("install")
    di.add_argument("--interval", type=int,
                    default=DEFAULT_CHECK_INTERVAL)
    da.add_parser("uninstall")
    da.add_parser("status")

    sub.add_parser("debug", help="Diagnose API issues")
    sub.add_parser("help", help="Help")
    return p


# ════════════════════════════════════════════════════════════════
#  MAIN
# ════════════════════════════════════════════════════════════════

def main():
    """CLI entry point: parse args and dispatch to command handlers."""
    if os.name == "nt":
        os.system("")  # Enable ANSI colors on Windows
    parser = build_parser()
    args = parser.parse_args()
    if not args.command:
        banner()
        cmd_help(args)
        sys.exit(1)
    HANDLERS = {
        "best": cmd_best, "ui": cmd_ui,
        "config": cmd_config, "free": cmd_free,
        "top": cmd_top, "trending": cmd_trending,
        "new": cmd_new, "search": cmd_search,
        "history": cmd_history, "watch": cmd_watch,
        "daemon": cmd_daemon, "debug": cmd_debug,
        "help": cmd_help,
    }
    handler = HANDLERS.get(args.command)
    if not handler:
        err(f"Unknown command: {args.command}")
        sys.exit(1)
    try:
        sys.exit(handler(args) or 0)
    except KeyboardInterrupt:
        print()
        sys.exit(130)


if __name__ == "__main__":
    main()
