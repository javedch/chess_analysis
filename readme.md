# Chess Analysis Pipeline

Downloads your Chess.com games and analyses every move with local Stockfish,
producing per-game JSON files matching the schema in your desired output.

## Setup

```bash
# 1. Create a virtual environment
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt
```

## Configuration

Edit `config.py`:

```python
CHESS_COM_USERNAME = "your_chess_com_username"
STOCKFISH_PATH     = "/path/to/your/stockfish"   # e.g. /usr/local/bin/stockfish
STOCKFISH_DEPTH    = 18    # higher = slower but more accurate
```

To find your Stockfish binary path:
- **Mac (downloaded)**: wherever you unzipped it, e.g. `~/Downloads/stockfish/stockfish-macos`
- **Mac (Homebrew)**: `which stockfish` → usually `/opt/homebrew/bin/stockfish`
- **Windows**: full path to `stockfish.exe`

## Usage

```bash
# Full run: download all new games + analyse
python run.py

# Skip download (re-analyse from existing data/)
python run.py --no-download

# Only process a specific month
python run.py --month 2026-04
```

## Output

Each analysed game is written to `output/YYYY-MM_<game_id>.json`:

```json
{
  "game_url": "https://www.chess.com/game/live/...",
  "date_played": "2026-05-10",
  "white": "PlayerA",
  "black": "PlayerB",
  "result": "1-0",
  "time_control": "600",
  "moves": [
    {
      "fen_before": "rnbqkbnr/pppppppp/...",
      "move": "e2e4",
      "engine_best_move": "e2e4",
      "score_before": 0.0,
      "score_after": 0.33,
      "penalty": 0.0
    }
  ],
  "accuracy": {
    "avg_penalty": 0.28,
    "accuracy_percentage": 90.5
  },
  "centipawn_scores": [0.33, 0.45, ...]
}
```

### Score convention

- Scores are in **pawns** (1.0 = 1 pawn advantage)
- Always from the perspective of **the player who just moved**
- Positive = that player is better
- `penalty` = how much worse than the engine's best move (0 = best move played)

## Incremental runs

The pipeline tracks already-analysed games by their `game_url`. Re-running
`python run.py` will only process new games downloaded since the last run.
The current month's archive is always re-fetched (it's incomplete mid-month).

## Project structure

```
chess_pipeline/
├── config.py        # ← edit this
├── fetch.py         # Chess.com API downloader
├── analyse.py       # Stockfish analysis logic
├── run.py           # Pipeline orchestrator
├── requirements.txt
├── data/            # Raw game JSON from Chess.com (auto-created)
└── output/          # Per-game analysis JSON (auto-created)
```