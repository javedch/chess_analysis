# db.py
import os
from pathlib import Path
import duckdb
from config import OUTPUT_DIR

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
    con.close()

    print(f"  ✓ Inserted {inserted_count} new games into '{DB_FILE}' (Total: {total_count}).")

if __name__ == "__main__":
    sync_duckdb()