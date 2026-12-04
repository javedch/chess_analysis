"""
run.py — Orchestrates the full chess analysis pipeline.

Usage:
    python run.py                    # download + analyse all new games
    python run.py --no-download      # skip download, analyse from existing data
    python run.py --month 2026-04    # only process a specific month
"""
import argparse
import json
import os

import chess.engine

from config import CHESS_COM_USERNAME, DATA_DIR, OUTPUT_DIR, INCREMENTAL, GAME_PAUSE_SECONDS
from fetch import download_all, load_all_games
from analyse import analyse_game, open_engine
from db import sync_duckdb
import time


def already_analysed_urls() -> set[str]:
    """
    Walk OUTPUT_DIR recursively and collect every game_url already written.
    Handles the YYYY-MM subfolder structure.
    """
    urls = set()
    if not os.path.isdir(OUTPUT_DIR):
        return urls
    for root, _dirs, files in os.walk(OUTPUT_DIR):
        for fname in files:
            if not fname.endswith(".json"):
                continue
            path = os.path.join(root, fname)
            try:
                with open(path) as f:
                    data = json.load(f)
                if isinstance(data, list):
                    for g in data:
                        if g.get("game_url"):
                            urls.add(g["game_url"])
                elif data.get("game_url"):
                    urls.add(data["game_url"])
            except Exception:
                pass
    return urls


def output_path_for_game(game: dict) -> str:
    """Derive output JSON path nested in output/YYYY-MM/<game_id>.json."""
    date = game.get("date_played", "unknown").replace(".", "-")[:7]  # YYYY-MM
    folder = os.path.join(OUTPUT_DIR, date)
    os.makedirs(folder, exist_ok=True)
    url_slug = (game.get("game_url", "") or "").rstrip("/").split("/")[-1]
    return os.path.join(folder, f"{url_slug}.json")


def run(download: bool = True, month_filter: str | None = None):
    print(f"Chess pipeline — user: {CHESS_COM_USERNAME}")
    print("=" * 60)

    # ── 1. Download ──────────────────────────────────────────────
    if download:
        print("\n[1/3] Downloading games from Chess.com …")
        download_all(incremental=INCREMENTAL)
    else:
        print("\n[1/3] Skipping download (--no-download)")

    # ── 2. Load games ────────────────────────────────────────────
    print("\n[2/3] Loading saved games …")
    all_games = load_all_games()

    if month_filter:
        all_games = [
            g for g in all_games
            if g.get("end_time") and _ts_to_ym(g["end_time"]) == month_filter
        ]
        print(f"  Filtered to {month_filter}: {len(all_games)} games")
    else:
        print(f"  Total games available: {len(all_games)}")

    # ── 3. Analyse ───────────────────────────────────────────────
    print("\n[3/3] Analysing with Stockfish …")
    analysed_urls = already_analysed_urls() if INCREMENTAL else set()
    print(f"  Already analysed: {len(analysed_urls)} games")

    to_analyse = [
        g for g in all_games
        if g.get("pgn") and g.get("url", "") not in analysed_urls
    ]
    print(f"  To analyse: {len(to_analyse)}  |  Skipping: {len(all_games) - len(to_analyse)}")

    if not to_analyse:
        print("  Nothing new to analyse. Done.")
        sync_duckdb()
        return

    engine = open_engine()
    succeeded = 0
    failed = 0

    try:
        for i, game_data in enumerate(to_analyse, 1):
            url = game_data.get("url", f"game_{i}")
            print(f"  [{i}/{len(to_analyse)}] {url} … ", end="", flush=True)
            try:
                result = analyse_game(game_data["pgn"], engine)
                result["game_url"] = url  # ensure Chess.com URL is used
                out_path = output_path_for_game(result)
                with open(out_path, "w") as f:
                    json.dump(result, f, indent=2)
                    # after writing the output file...
                    if GAME_PAUSE_SECONDS > 0:
                        time.sleep(GAME_PAUSE_SECONDS)
                acc = result["accuracy"]
                print(f"✓  (W: {acc['white']}% / B: {acc['black']}%)")
                succeeded += 1
            except Exception as e:
                print(f"✗  {e}")
                failed += 1
    finally:
        engine.quit()

    print(f"\nDone. {succeeded} analysed, {failed} failed.")
    print(f"Output in: {os.path.abspath(OUTPUT_DIR)}/")
    
    # ── 4. Sync to Database ──────────────────────────────────────
    sync_duckdb()


def _ts_to_ym(ts: int) -> str:
    """Convert Unix timestamp to 'YYYY-MM' string."""
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Chess.com analysis pipeline")
    parser.add_argument(
        "--no-download", action="store_true",
        help="Skip the Chess.com download step"
    )
    parser.add_argument(
        "--month", type=str, default=None,
        help="Only analyse games from this month, e.g. 2026-04"
    )
    args = parser.parse_args()

    run(download=not args.no_download, month_filter=args.month)