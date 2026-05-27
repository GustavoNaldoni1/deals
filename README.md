# deals

**Game Deals CLI** — find the best prices from Steam, Epic Games, and 30+ stores.  
No API key required. Python 3.6+. Zero external dependencies for core features.

![Version](https://img.shields.io/badge/version-2.3.2-blue)
![Python](https://img.shields.io/badge/python-3.6%2B-green)
![License](https://img.shields.io/badge/license-MIT-yellow)

---

# Features

- **Smart ranking** — composite score based on discount, Metacritic, Steam reviews, and historical low price
- **Multi-store support** — Steam, Epic Games, GOG, Humble, Fanatical, GreenManGaming, and 30+ more via CheapShark
- **Free games** — current and upcoming free games from Steam and Epic
- **Price history** — all-time low and current prices across multiple stores
- **Watchlist system** — track games and receive notifications on price drops
- **Background daemon** — monitor deals continuously with system, Discord, and Telegram notifications
- **Interactive TUI** — full terminal interface powered by curses
- **Export support** — JSON, CSV, Markdown, and HTML output formats
- **Zero dependencies (core)** — uses only the Python standard library for main functionality
- **Cross-platform** — Linux, macOS, and Windows support

---

# Installation

## From Source

```bash
git clone <repo-url>
cd deals
pip install .
```

## With TUI Support (Windows)

```bash
pip install .[tui]
```

---

# Quick Start

```bash
# Smart-ranked best deals
deals best

# Top discounted games
deals top --max 10

# Free games from Steam + Epic
deals free

# Search for a game
deals search "Cyberpunk 2077"

# View price history
deals history "Hades"

# Open interactive terminal UI
deals ui
```

---

# Commands

| Command | Description |
|---------|-------------|
| `best` | Smart-ranked deals using score analysis |
| `ui` | Interactive terminal TUI |
| `free` | Free games from Steam and Epic |
| `top` | Top discounted games |
| `trending` | Steam top sellers |
| `new` | Steam new releases |
| `search` | Search across multiple stores |
| `history` | Price history and historical lows |
| `watch` | Watchlist management and alerts |
| `daemon` | Background price monitoring |
| `config` | Settings and notification configuration |
| `debug` | Diagnose API connectivity issues |

---

# Export Formats

All commands that return data support export flags.

```bash
deals best --json
deals top --csv
deals history "Portal" --md
deals best --html -o report.html
deals watch check --json
```

Supported export flags are mutually exclusive:

- `--json`
- `--csv`
- `--md`
- `--html`

Use `-o FILE` to specify a custom output path.

---

# Smart Ranking

The `best` command calculates a weighted score for each deal.

| Factor | Weight | Source |
|--------|--------|--------|
| Discount Percentage | 35% | Steam / CheapShark |
| Metacritic Score | 25% | Steam / CheapShark |
| Steam Reviews | 25% | Steam API |
| Historical Low | 15% | CheapShark |

Higher scores indicate better overall deals.

A game at its historical low with strong reviews and high Metacritic score will rank highest.

---

# Watchlist

Track games and detect price drops automatically.

```bash
# Add games
deals watch add "Hades"
deals watch add "Disco Elysium"
deals watch add "Cyberpunk 2077"

# View watchlist
deals watch list

# Check for price updates
deals watch check

# Remove a game
deals watch remove "Hades"
```

---

# Daemon (Background Monitoring)

Run continuous monitoring and receive notifications automatically.

```bash
# Install scheduled monitoring every 30 minutes
deals daemon install --interval 30

# Check daemon status
deals daemon status

# Run once in foreground
deals daemon --once

# Run continuously
deals daemon

# Uninstall daemon
deals daemon uninstall
```

## Notification Channels

| Channel | Description |
|---------|-------------|
| System | Native OS notifications |
| Discord | Webhook embeds |
| Telegram | Bot API messages |

---

# Configuration

```bash
# Show current configuration
deals config

# Enable system notifications
deals config --notify-system on

# Configure Discord webhook
deals config --discord-webhook "https://discord.com/api/webhooks/..."

# Configure Telegram
deals config --telegram-token "123456:ABC-DEF..."
deals config --telegram-chat-id "987654321"

# Test notifications
deals config --test-notify
```

Configuration is stored in:

```text
~/.deals.json
```

---

# Interactive TUI

```bash
deals ui
```

## Keybindings

| Key | Action |
|-----|--------|
| ↑ / ↓ | Navigate |
| j / k | Vim-style navigation |
| Tab | Switch view |
| 1-5 | Jump to view |
| / | Search |
| Enter | Open deal details |
| o | Open in browser |
| a | Add to watchlist |
| r | Refresh |
| q / Esc | Quit / close |

---

# API Architecture

The tool uses public APIs that do not require authentication.

## Steam

| Endpoint | Purpose |
|----------|---------|
| `store.steampowered.com/api/featuredcategories` | Featured deals, top sellers, new releases |
| `store.steampowered.com/api/storesearch` | Game search |
| `store.steampowered.com/api/appdetails` | Metadata and reviews |

## Epic Games Store

| Endpoint | Purpose |
|----------|---------|
| `freeGamesPromotions` | Free games and upcoming promotions |
| `graphql.epicgames.com/graphql` | Catalog search and pricing |

## CheapShark

| Endpoint | Purpose |
|----------|---------|
| `cheapshark.com/api/1.0` | Multi-store aggregation and price history |

---

# Fallback Strategy

- Epic GraphQL may occasionally return `404`
- The tool automatically falls back to CheapShark for Epic pricing
- Steam API categories may vary between `specials` and other keys
- Epic free games are detected even when promotion metadata is incomplete

---

# Dependencies

## Core

- Python 3.6+
- Python standard library only

## Optional

| Package | Purpose |
|---------|---------|
| `windows-curses` | TUI support on Windows |
| `certifi` | SSL certificate fixes |

Install optional dependencies:

```bash
pip install windows-curses
pip install certifi
```

---

# Project Structure

```text
deals/
├── deals.py
├── setup.py
└── README.md
```

---

# License

This project is licensed under the MIT License.

See `LICENSE` for details.