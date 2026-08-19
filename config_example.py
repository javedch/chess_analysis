# ── config.py ────────────────────────────────────────────────────────────────
# Edit these values before running.

CHESS_COM_USERNAME = "xxxx"

# Path to your Stockfish binary
STOCKFISH_PATH = ""   # change to your actual path

# How many centipawns of depth to use for analysis
STOCKFISH_DEPTH = 12

# Where to store downloaded PGNs and output JSON
DATA_DIR = "data"
OUTPUT_DIR = "output"

# Incremental: skip games whose URL already appears in any output JSON
INCREMENTAL = True
GAME_PAUSE_SECONDS = 0  # sleep between games, 0 to disable
