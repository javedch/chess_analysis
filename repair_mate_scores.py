"""
repair_mate_scores.py — one-off fix for games analysed before the checkmate-scoring fix.

Stockfish reports a checkmated position as "mate 0", which analyse.py used to turn into
-10 (Black winning) whatever side delivered mate. So every checkmate White delivered was
stored as a blunder on the final move. This script:

  1. rewrites the final move of affected output JSON files (score, penalty, move accuracy,
     last centipawn score and the mover's game accuracy) — no Stockfish needed;
  2. removes those games from DuckDB and re-syncs them, which also re-tags their
     mistakes/blunders (dropping the false "Allowed mate" puzzles);
  3. deletes puzzle-trainer progress for puzzles that no longer exist.

Safe to run more than once: already-correct files are left alone.

Usage:
    python repair_mate_scores.py
"""
import json
import os
import sqlite3

import chess
import duckdb

from analyse import MAX_MATE_PAWNS, _move_accuracy
from config import OUTPUT_DIR
from db import DB_FILE, sync_duckdb

TRAINING_DB = "training.sqlite3"


def _fix_game(game: dict) -> bool:
    """Correct the final move of one analysed game in place. Returns True if it changed."""
    moves = game.get("moves") or []
    if not moves:
        return False
    last = moves[-1]
    board = chess.Board(last["fen_before"])
    try:
        board.push_uci(last["move"])
    except ValueError:
        return False
    if not board.is_checkmate():
        return False

    white_moved = last["side"] == "white"
    correct = MAX_MATE_PAWNS if white_moved else -MAX_MATE_PAWNS
    if last["score_after"] == correct:
        return False

    last["score_after"] = correct
    if white_moved:
        penalty = max(0.0, round(last["score_before"] - correct, 4))
    else:
        penalty = max(0.0, round(correct - last["score_before"], 4))
    last["penalty"] = penalty
    last["move_accuracy"] = _move_accuracy(round(penalty * 100, 2))

    if game.get("centipawn_scores"):
        game["centipawn_scores"][-1] = correct
    side_accs = [m["move_accuracy"] for m in moves if m["side"] == last["side"]]
    game.setdefault("accuracy", {})[last["side"]] = round(sum(side_accs) / len(side_accs), 2)
    return True


def repair_files() -> list[str]:
    fixed_urls = []
    for root, _dirs, files in os.walk(OUTPUT_DIR):
        for fname in files:
            if not fname.endswith(".json"):
                continue
            path = os.path.join(root, fname)
            with open(path) as f:
                data = json.load(f)
            games = data if isinstance(data, list) else [data]
            changed = [g for g in games if _fix_game(g)]
            if changed:
                with open(path, "w") as f:
                    json.dump(data, f, indent=2)
                fixed_urls.extend(g["game_url"] for g in changed)
    return fixed_urls


def resync(urls: list[str]) -> set[tuple[str, int]]:
    """Drop the fixed games from DuckDB and re-sync. Returns the (game_url, ply) puzzles removed."""
    con = duckdb.connect(DB_FILE)
    con.execute("CREATE TEMP TABLE fixed (game_url VARCHAR)")
    con.executemany("INSERT INTO fixed VALUES (?)", [[u] for u in urls])
    before = set(con.execute(
        "SELECT game_url, ply FROM move_errors WHERE game_url IN (SELECT game_url FROM fixed)"
    ).fetchall())
    for table in ("move_errors", "move_errors_scanned", "analyzed_games"):
        con.execute(f"DELETE FROM {table} WHERE game_url IN (SELECT game_url FROM fixed)")
    con.close()

    sync_duckdb()

    con = duckdb.connect(DB_FILE, read_only=True)
    after = set(con.execute(
        "SELECT game_url, ply FROM move_errors WHERE game_url IN (SELECT UNNEST(?))", [urls]
    ).fetchall())
    con.close()
    return before - after


def drop_progress(removed: set[tuple[str, int]]) -> int:
    if not removed or not os.path.exists(TRAINING_DB):
        return 0
    with sqlite3.connect(TRAINING_DB) as con:
        cur = con.executemany(
            "DELETE FROM puzzle_progress WHERE game_url = ? AND ply = ?", sorted(removed)
        )
        return cur.rowcount


if __name__ == "__main__":
    urls = repair_files()
    print(f"Fixed the final checkmating move in {len(urls)} games.")
    if urls:
        removed = resync(urls)
        print(f"Removed {len(removed)} false mistakes/blunders.")
        print(f"Removed puzzle-trainer progress for {drop_progress(removed)} of them.")
