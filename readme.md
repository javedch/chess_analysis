# Chess Analysis Pipeline & Dashboard

Downloads your Chess.com games, analyses every move locally with Stockfish, stores the results in DuckDB, and launches an interactive Streamlit dashboard.

---

## Quick Start (Windows)

1. Download or clone this folder.
2. Double-click **`start.bat`**.

On first run, `start.bat` automatically:
- Checks for Python 3.10+ (and offers to install Python 3.12 via `winget` if missing).
- Creates `.venv` and installs all packages from `requirements.txt`.
- Downloads the latest Windows Stockfish binary into `stockfish/`.
- Prompts for your Chess.com username and generates `config.py`.
- Lets you download & analyse your games (all new games, or just the current month) and opens the Streamlit dashboard in your browser.

---

## Manual Setup (macOS / Linux / Windows)

```bash
# 1. Create a virtual environment
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Create your config file
cp config_example.py config.py
```

### Configuration (`config.py`)

Edit `config.py`:

```python
CHESS_COM_USERNAME = "your_chess_com_username"
STOCKFISH_PATH     = "/path/to/your/stockfish"   # leave "" to auto-detect from PATH
STOCKFISH_DEPTH    = 12    # higher = slower but more accurate
```

To install or locate Stockfish:
- **macOS (Homebrew):** `brew install stockfish` (usually `/opt/homebrew/bin/stockfish`, or leave `STOCKFISH_PATH = ""` to auto-detect)
- **Ubuntu / Debian:** `sudo apt install stockfish` (or download from [stockfishchess.org/download](https://stockfishchess.org/download/))
- **Windows:** run `start.bat`, or download from [stockfishchess.org/download](https://stockfishchess.org/download/) and set `STOCKFISH_PATH` to `stockfish.exe`

---

## Usage

### Run the analysis pipeline

```bash
# Full run: download new games, analyse with Stockfish, and sync to DuckDB
python run.py

# Skip download (re-analyse from existing data/)
python run.py --no-download

# Only process a specific month
python run.py --month 2026-04
```

On macOS/Linux you can also use `./run_chess.sh` (which activates `.venv` and forwards all arguments to `run.py`).

### Launch the dashboard

```bash
streamlit run dashboard.py
```

Then open `http://localhost:8501` in your browser.

---

## Output & Database

Each analysed game is written to `output/YYYY-MM/<game_id>.json`:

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
      "side": "white",
      "fen_before": "rnbqkbnr/pppppppp/...",
      "move": "e2e4",
      "engine_best_move": "e2e4",
      "score_before": 0.0,
      "score_after": 0.33,
      "penalty": 0.0,
      "move_accuracy": 100.0
    }
  ],
  "accuracy": {
    "white": 90.5,
    "black": 84.2
  },
  "centipawn_scores": [0.33, 0.45, ...]
}
```

`run.py` automatically syncs analysed JSON files into `chess_pipeline.db` (DuckDB), which powers `dashboard.py`.

### Score convention

- Scores are in **pawns** (`1.0` = 1 pawn advantage) from **White's perspective** (positive = White is better, negative = Black is better); the dashboard normalizes evaluations to the selected player's perspective.
- `penalty` = how much worse the played move was than the engine's best move (`0.0` = best move played).

## Incremental runs

The pipeline tracks already-analysed games by their `game_url`. Re-running `run.py` (or choosing option `1` in `start.bat`) only downloads the current month + new months and analyses games not yet in `output/`.

## Project structure

```text
chess/
├── start.bat          # Windows one-click setup & launcher
├── run_chess.sh       # Linux/macOS pipeline wrapper
├── config_example.py  # Template for config.py
├── fetch.py           # Chess.com API downloader
├── analyse.py         # Stockfish analysis logic
├── db.py              # Syncs output JSONs into DuckDB
├── run.py             # Pipeline orchestrator
├── dashboard.py       # Streamlit interactive dashboard (game review + tabs below)
├── insights.py        # Openings, time management, endings, rating tabs
├── trends.py          # Mistake patterns, game phases, trends over time
├── puzzles.py         # Spaced-repetition puzzles from your own mistakes
├── metrics.py         # Win-chance maths and blunder-pattern detection
├── chessboard.py      # SVG board rendering
├── requirements.txt
├── stockfish/         # Downloaded Stockfish binary (Windows setup)
├── data/              # Raw game JSON from Chess.com (auto-created)
├── output/            # Per-game analysis JSON (auto-created)
├── chess_pipeline.db  # DuckDB database for dashboard (auto-created)
└── training.sqlite3   # Your puzzle progress (auto-created, not rebuilt by the pipeline)
```
