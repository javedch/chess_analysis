# db.py
import os
from pathlib import Path
import json
import re

import duckdb
import numpy as np
import pandas as pd
from config import DATA_DIR, OUTPUT_DIR
from metrics import classify_move, tag_error, win_percent

DB_FILE = "chess_pipeline.db"

def sync_duckdb():
    """Reads all analyzed JSON files from OUTPUT_DIR and syncs them into DuckDB."""
    if not os.path.exists(OUTPUT_DIR) or not any(Path(OUTPUT_DIR).rglob("*.json")):
        print("No output JSON files found to sync.")
        return

    con = duckdb.connect(DB_FILE)
    
    # Use forward slashes so DuckDB's recursive wildcard works on Windows too
    json_pattern = Path(OUTPUT_DIR).as_posix().rstrip("/") + "/**/*.json"

    print("\n[4/4] Syncing JSON analysis to DuckDB …")

    # Create table if it doesn't exist yet
    con.execute(f"""
        CREATE TABLE IF NOT EXISTS analyzed_games AS 
        SELECT 
            game_url,
            CAST(date_played AS DATE) as date_played,
            white,
            black,
            result,
            time_control,
            accuracy.white AS accuracy_white,
            accuracy.black AS accuracy_black,
            list_max(centipawn_scores) AS max_eval,
            list_min(centipawn_scores) AS min_eval,
            moves,
            centipawn_scores
        FROM read_json_auto('{json_pattern}')
        WHERE 1 = 0; -- Create empty table schema
    """)

    # Insert only new games (preventing duplicates via game_url)
    result = con.execute(f"""
        INSERT INTO analyzed_games
        SELECT 
            game_url,
            CAST(date_played AS DATE) as date_played,
            white,
            black,
            result,
            time_control,
            accuracy.white AS accuracy_white,
            accuracy.black AS accuracy_black,
            list_max(centipawn_scores) AS max_eval,
            list_min(centipawn_scores) AS min_eval,
            moves,
            centipawn_scores
        FROM read_json_auto('{json_pattern}')
        WHERE game_url NOT IN (SELECT game_url FROM analyzed_games);
    """)

    inserted_count = result.fetchone()[0]
    total_count = con.execute("SELECT COUNT(*) FROM analyzed_games").fetchone()[0]
    print(f"  ✓ Inserted {inserted_count} new games into '{DB_FILE}' (Total: {total_count}).")

    sync_game_meta(con)
    sync_move_errors(con)
    con.close()


# ── Game metadata (openings, ratings, clocks, endings) from raw Chess.com JSON ──

CLK_RE = re.compile(r"\[%clk (\d+):(\d+):(\d+(?:\.\d+)?)\]")
ECO_RE = re.compile(r'\[ECO "([^"]*)"\]')
FAMILY_WORDS = {"Opening", "Game", "Defense", "Attack", "Gambit", "Countergambit", "System"}


def _opening_names(eco_url: str | None) -> tuple[str, str]:
    """Split a Chess.com ECO URL slug into (family, variation), dropping the move-sequence suffix."""
    if not eco_url:
        return "Unknown", "Unknown"
    # Cut the move list: "...-6.d4-exd4" (white move) or "...Defense...3.f4-g6" (black move)
    slug = re.split(r"\.\.\.|(?:^|-)\d+\.", eco_url.rstrip("/").split("/")[-1])[0]
    words = [w for w in slug.split("-") if w]
    if not words:
        return "Unknown", "Unknown"
    variation = " ".join(words)
    for i, word in enumerate(words):
        if word in FAMILY_WORDS:
            return " ".join(words[: i + 1]), variation
    return variation, variation


def _parse_time_control(tc: str) -> tuple[float | None, float]:
    """'180+2' -> (180, 2). Daily games ('1/86400') have no meaningful clock -> (None, 0)."""
    if not tc or "/" in tc:
        return None, 0.0
    base, _, inc = tc.partition("+")
    try:
        return float(base), float(inc or 0)
    except ValueError:
        return None, 0.0


def _meta_row(g: dict) -> dict:
    pgn = g.get("pgn", "") or ""
    base, inc = _parse_time_control(g.get("time_control", ""))
    family, variation = _opening_names(g.get("eco"))
    eco_code = ECO_RE.search(pgn)
    return {
        "game_url": g.get("url"),
        "rules": g.get("rules"),
        "time_class": g.get("time_class"),
        "rated": bool(g.get("rated")),
        "base_seconds": base,
        "increment": inc,
        "white_rating": g.get("white", {}).get("rating"),
        "black_rating": g.get("black", {}).get("rating"),
        # Each side's end code from Chess.com: win, resigned, checkmated, timeout, agreed, ...
        "white_end": g.get("white", {}).get("result"),
        "black_end": g.get("black", {}).get("result"),
        "eco": eco_code.group(1) if eco_code else None,
        "opening_family": family,
        "opening_variation": variation,
        # Clock remaining (seconds) after each half-move, aligned with the analysed moves list
        "clocks": [int(h) * 3600 + int(m) * 60 + float(s) for h, m, s in CLK_RE.findall(pgn)],
    }


def sync_game_meta(con: duckdb.DuckDBPyConnection):
    """Add metadata for every downloaded game not yet in game_meta. Needs no Stockfish re-run."""
    if not os.path.isdir(DATA_DIR):
        return
    con.execute("""
        CREATE TABLE IF NOT EXISTS game_meta (
            game_url VARCHAR PRIMARY KEY,
            rules VARCHAR,
            time_class VARCHAR,
            rated BOOLEAN,
            base_seconds DOUBLE,
            increment DOUBLE,
            white_rating INTEGER,
            black_rating INTEGER,
            white_end VARCHAR,
            black_end VARCHAR,
            eco VARCHAR,
            opening_family VARCHAR,
            opening_variation VARCHAR,
            clocks DOUBLE[]
        )
    """)
    known = {r[0] for r in con.execute("SELECT game_url FROM game_meta").fetchall()}

    rows, seen = [], set()
    for fname in sorted(os.listdir(DATA_DIR)):
        if not fname.endswith(".json"):
            continue
        with open(os.path.join(DATA_DIR, fname)) as f:
            for g in json.load(f):
                url = g.get("url")
                if url and url not in known and url not in seen:
                    seen.add(url)
                    rows.append(_meta_row(g))

    if rows:
        meta_df = pd.DataFrame(rows)  # noqa: F841 — referenced by name in the SQL below
        con.execute("INSERT INTO game_meta SELECT * FROM meta_df")
    total = con.execute("SELECT COUNT(*) FROM game_meta").fetchone()[0]
    print(f"  ✓ Game metadata: {len(rows)} new rows (Total: {total}).")

# ── Mistakes and blunders (both sides), tagged with a pattern, for puzzles & trends ──

def sync_move_errors(con: duckdb.DuckDBPyConnection):
    """Tag every mistake/blunder in games not scanned yet. Only reads stored analysis."""
    con.execute("""
        CREATE TABLE IF NOT EXISTS move_errors (
            game_url VARCHAR,
            ply INTEGER,
            side VARCHAR,
            severity VARCHAR,
            win_loss DOUBLE,
            pattern VARCHAR,
            fen_before VARCHAR,
            move VARCHAR,
            best_move VARCHAR,
            prev_move VARCHAR,
            mover_before DOUBLE,
            mover_after DOUBLE,
            PRIMARY KEY (game_url, ply)
        )
    """)
    con.execute("CREATE TABLE IF NOT EXISTS move_errors_scanned (game_url VARCHAR PRIMARY KEY)")

    df = con.execute("""
        WITH todo AS (
            SELECT game_url, moves FROM analyzed_games
            WHERE game_url NOT IN (SELECT game_url FROM move_errors_scanned)
        ),
        plies AS (
            SELECT game_url, moves, UNNEST(moves) AS mv, UNNEST(range(1, len(moves) + 1)) AS ply
            FROM todo
        )
        SELECT game_url, ply, mv.side AS side, mv.fen_before AS fen_before, mv.move AS move,
               mv.engine_best_move AS best_move,
               CASE WHEN ply > 1 THEN moves[ply - 1].move END AS prev_move,
               mv.score_before AS score_before, mv.score_after AS score_after
        FROM plies
    """).df()
    scanned = df["game_url"].unique()

    if not df.empty:
        sign = np.where(df["side"] == "white", 1.0, -1.0)
        df["mover_before"] = sign * df["score_before"]
        df["mover_after"] = sign * df["score_after"]
        loss = np.maximum(0.0, win_percent(df["mover_before"]) - win_percent(df["mover_after"]))
        df["win_loss"] = np.where(df["move"] == df["best_move"], 0.0, loss)
        errors = df[df["win_loss"] >= 20].copy()
        errors["severity"] = errors["win_loss"].map(classify_move)
        errors["pattern"] = [
            tag_error(r.fen_before, r.move, r.best_move, r.mover_before, r.mover_after)
            for r in errors.itertuples()
        ]
        errors = errors[[
            "game_url", "ply", "side", "severity", "win_loss", "pattern", "fen_before",
            "move", "best_move", "prev_move", "mover_before", "mover_after",
        ]]
        con.execute("INSERT INTO move_errors SELECT * FROM errors")
    else:
        errors = df

    scanned_df = pd.DataFrame({"game_url": scanned})  # noqa: F841 — referenced in SQL
    con.execute("INSERT INTO move_errors_scanned SELECT game_url FROM scanned_df")
    total = con.execute("SELECT COUNT(*) FROM move_errors").fetchone()[0]
    print(f"  ✓ Mistakes/blunders tagged: {len(errors)} new (Total: {total}).")


if __name__ == "__main__":
    sync_duckdb()
