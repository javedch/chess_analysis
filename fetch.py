"""
fetch.py — Download games from Chess.com for a given month (or all months).

Chess.com public API docs: https://www.chess.com/news/view/published-data-api
"""
import json
import os
import time
from datetime import datetime

import requests

from config import CHESS_COM_USERNAME, DATA_DIR

BASE_URL = "https://api.chess.com/pub/player"
HEADERS = {"User-Agent": f"chess-pipeline/1.0 ({CHESS_COM_USERNAME})"}


def _get(url: str) -> dict:
    """GET with basic retry on rate-limit."""
    for attempt in range(3):
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code == 200:
            return r.json()
        if r.status_code == 429:
            wait = 2 ** attempt
            print(f"  Rate limited — waiting {wait}s")
            time.sleep(wait)
        else:
            r.raise_for_status()
    raise RuntimeError(f"Failed to GET {url} after 3 attempts")


def list_archive_months() -> list[str]:
    """Return list of archive URLs (one per month) for the configured user."""
    data = _get(f"{BASE_URL}/{CHESS_COM_USERNAME}/games/archives")
    return data.get("archives", [])


def fetch_month(archive_url: str) -> list[dict]:
    """Return raw game dicts for a single archive URL."""
    data = _get(archive_url)
    return data.get("games", [])


def save_month_pgn(archive_url: str, games: list[dict]) -> str:
    """
    Save PGN text for all games in a month to DATA_DIR/YYYY-MM.pgn.
    Returns the path written.
    """
    os.makedirs(DATA_DIR, exist_ok=True)
    # archive_url ends with /YYYY/MM
    parts = archive_url.rstrip("/").split("/")
    year, month = parts[-2], parts[-1]
    path = os.path.join(DATA_DIR, f"{year}-{month}.json")
    with open(path, "w") as f:
        json.dump(games, f, indent=2)
    return path


def already_fetched_months() -> set[str]:
    """Return set of 'YYYY-MM' strings that have already been saved."""
    if not os.path.isdir(DATA_DIR):
        return set()
    fetched = set()
    for fname in os.listdir(DATA_DIR):
        if fname.endswith(".json"):
            fetched.add(fname.replace(".json", ""))
    return fetched


def download_all(incremental: bool = True) -> list[str]:
    """
    Download all months for the configured user.
    If incremental=True, skips months already present in DATA_DIR
    (except the current month, which is always re-fetched as it may be incomplete).

    Returns list of saved JSON file paths.
    """
    archives = list_archive_months()
    fetched = already_fetched_months()
    current_ym = datetime.now().strftime("%Y-%m")
    saved_paths = []

    for url in archives:
        parts = url.rstrip("/").split("/")
        ym = f"{parts[-2]}-{parts[-1]}"

        if incremental and ym in fetched and ym != current_ym:
            print(f"  Skipping {ym} (already fetched)")
            continue

        print(f"  Fetching {ym} …")
        games = fetch_month(url)
        path = save_month_pgn(url, games)
        print(f"    → {len(games)} games saved to {path}")
        saved_paths.append(path)

    return saved_paths


def load_all_games() -> list[dict]:
    """Load all saved game JSON files and return flat list of game dicts."""
    games = []
    if not os.path.isdir(DATA_DIR):
        return games
    for fname in sorted(os.listdir(DATA_DIR)):
        if fname.endswith(".json"):
            with open(os.path.join(DATA_DIR, fname)) as f:
                games.extend(json.load(f))
    return games