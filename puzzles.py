"""
puzzles.py — "Puzzles" tab: practise the positions where you went wrong.

Each puzzle is the position before one of your own mistakes or blunders; the
task is to find a better move. Answers are checked with Stockfish, so any move
that keeps (almost) as much winning chance as the engine's move counts.

Progress uses a simple spaced-repetition scheme (Leitner boxes) stored in
training.sqlite3: solve a puzzle and it comes back later and later; miss it and
it comes back in 10 minutes.
"""
import sqlite3
import time
from datetime import datetime

import chess
import chess.engine
import chess.svg
import duckdb
import pandas as pd
import streamlit as st

from chessboard import lichess_analysis_url, render_svg_board
from config import STOCKFISH_DEPTH
from insights import format_time_control
from metrics import MATE_PAWNS, PATTERNS, win_percent

TRAINING_DB = "training.sqlite3"
BOX_INTERVAL_DAYS = [0, 1, 3, 7, 16, 35, 90]  # days until the next review, by box
RELEARN_SECONDS = 600  # a missed puzzle comes back after 10 minutes
MASTERED_BOX = 4
ACCEPT_WIN_LOSS = 5.0  # an answer within 5% win chance of the engine's move counts as solved

HINTS = {
    "Missed mate": "There is a forced checkmate.",
    "Missed winning material": "One of your opponent's pieces can be won.",
    "Missed check/capture": "Look at every check and capture.",
    "Ignored a threat": "One of your pieces is under attack.",
    "Hung a piece": "Before you move, check what your opponent can take afterwards.",
    "Allowed mate": "Your king is in danger. Look at your opponent's checks.",
    "Other": "Compare your candidate moves carefully. The answer may be a quiet move.",
}


# ── Progress storage ─────────────────────────────────────────────────────────

def _progress_db() -> sqlite3.Connection:
    con = sqlite3.connect(TRAINING_DB)
    con.execute("""
        CREATE TABLE IF NOT EXISTS puzzle_progress (
            game_url TEXT NOT NULL,
            ply INTEGER NOT NULL,
            box INTEGER NOT NULL DEFAULT 0,
            due_ts REAL NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            solved INTEGER NOT NULL DEFAULT 0,
            last_ts REAL,
            last_correct INTEGER,
            PRIMARY KEY (game_url, ply)
        )
    """)
    return con


def _load_progress() -> pd.DataFrame:
    with _progress_db() as con:
        return pd.read_sql("SELECT * FROM puzzle_progress", con)


def _record_attempt(game_url: str, ply: int, correct: bool, used_hint: bool):
    now = time.time()
    with _progress_db() as con:
        row = con.execute(
            "SELECT box FROM puzzle_progress WHERE game_url = ? AND ply = ?", (game_url, ply)
        ).fetchone()
        box = row[0] if row else 0
        if not correct:
            box, due = 0, now + RELEARN_SECONDS
        else:
            if not used_hint:  # solving with a hint doesn't promote the puzzle
                box = min(box + 1, len(BOX_INTERVAL_DAYS) - 1)
            due = now + max(BOX_INTERVAL_DAYS[box], 1) * 86400
        con.execute(
            """
            INSERT INTO puzzle_progress (game_url, ply, box, due_ts, attempts, solved, last_ts, last_correct)
            VALUES (?, ?, ?, ?, 1, ?, ?, ?)
            ON CONFLICT (game_url, ply) DO UPDATE SET
                box = excluded.box, due_ts = excluded.due_ts, attempts = attempts + 1,
                solved = solved + excluded.solved, last_ts = excluded.last_ts,
                last_correct = excluded.last_correct
            """,
            (game_url, ply, box, due, int(correct), now, int(correct)),
        )


# ── Engine ───────────────────────────────────────────────────────────────────

def _analyse(board: chess.Board) -> dict | None:
    """Run Stockfish on one position, or return None if it isn't available.
    The engine is started per call (a fraction of a second) and always shut down,
    so no Stockfish process outlives the dashboard."""
    try:
        from analyse import open_engine

        engine = open_engine()
    except Exception:
        return None
    try:
        return engine.analyse(board, chess.engine.Limit(depth=STOCKFISH_DEPTH))
    finally:
        engine.quit()


def _mover_pawns(score: chess.engine.PovScore, mover: chess.Color) -> float:
    pov = score.pov(mover)
    if pov.is_mate():
        return MATE_PAWNS if pov.mate() > 0 else -MATE_PAWNS
    return pov.score() / 100.0


@st.cache_data(show_spinner=False)
def _best_line(fen: str, plies: int = 8) -> str | None:
    board = chess.Board(fen)
    info = _analyse(board)
    if info is None:
        return None
    pv = info.get("pv", [])[:plies]
    return board.variation_san(pv) if pv else None


def _evaluate_answer(fen: str, answer: chess.Move) -> float | None:
    """Eval (pawns, mover's perspective) after the answer, or None without an engine."""
    board = chess.Board(fen)
    mover = board.turn
    board.push(answer)
    if board.is_checkmate():  # the engine's "mate 0" has no sign; the mover has won
        return MATE_PAWNS
    info = _analyse(board)
    return None if info is None else _mover_pawns(info["score"], mover)


# ── Data ─────────────────────────────────────────────────────────────────────

@st.cache_data(ttl=600, show_spinner=False)
def _puzzle_details(db_file: str, game_url: str, ply: int) -> dict | None:
    con = duckdb.connect(db_file, read_only=True)
    row = con.execute(
        """
        SELECT fen_before, move, best_move, prev_move, mover_before, mover_after, win_loss, severity, pattern
        FROM move_errors WHERE game_url = ? AND ply = ?
        """,
        [game_url, ply],
    ).fetchone()
    con.close()
    if not row:
        return None
    keys = ["fen", "move", "best_move", "prev_move", "mover_before", "mover_after", "win_loss", "severity", "pattern"]
    return dict(zip(keys, row))


def _parse_move(board: chess.Board, text: str) -> chess.Move | None:
    """Accept SAN (Nf3, exd5, O-O, 0-0) or UCI (g1f3, e7e8q), forgiving lowercase pieces."""
    t = text.strip().replace("0-0-0", "O-O-O").replace("0-0", "O-O")
    if not t:
        return None
    candidates = [t]
    if t[0] in "nrqk":
        candidates.append(t[0].upper() + t[1:])
    if t[0] == "b" and len(t) >= 3:  # "bc4" = bishop; "bxc3" may be a pawn, so try SAN as typed first
        candidates.append("B" + t[1:])
    for cand in candidates:
        try:
            return board.parse_san(cand)
        except ValueError:
            pass
    try:
        move = chess.Move.from_uci(t.lower())
        return move if move in board.legal_moves else None
    except ValueError:
        return None


def _situation(pawns: float) -> str:
    if pawns >= 2:
        return "You're winning"
    if pawns >= 0.5:
        return "You're slightly better"
    if pawns > -0.5:
        return "The position is about equal"
    if pawns > -2:
        return "You're slightly worse"
    return "You're losing, so look for the best defence"


# ── UI ───────────────────────────────────────────────────────────────────────

def _key_args(key: tuple) -> tuple[str, int]:
    return key[0], int(key[1])


def render_puzzles(games: pd.DataFrame, moves: pd.DataFrame, db_file: str):
    st.subheader("🧩 Puzzles from your own mistakes")
    if moves["pattern"].isna().all():
        st.info("Puzzles need tagged mistakes. Run `python db.py` (or the pipeline) first.")
        return

    c1, c2, c3, c4 = st.columns([1.3, 2, 2, 1.2])
    severity = c1.radio("Puzzles from", ["Blunders", "Mistakes + blunders"], key="pz_severity")
    patterns = c2.multiselect("Pattern", list(PATTERNS), placeholder="All patterns", key="pz_patterns")
    phases = c3.multiselect("Phase", ["Opening", "Middlegame", "Endgame"], placeholder="All phases", key="pz_phases")
    order = c4.radio("New puzzles", ["Newest first", "Random"], key="pz_order")

    pool = moves[moves["is_blunder"] if severity == "Blunders" else moves["is_error"]]
    pool = pool[pool["pattern"].notna()]
    if patterns:
        pool = pool[pool["pattern"].isin(patterns)]
    if phases:
        pool = pool[pool["phase"].isin(phases)]
    info = games.set_index("game_url")[["date_played", "opponent", "user_color", "time_control"]]
    pool = pool[["game_url", "ply", "pattern", "phase"]].join(info, on="game_url")
    if pool.empty:
        st.info("No puzzles match these filters.")
        return
    _trainer(pool, db_file, order)


@st.fragment
def _trainer(pool: pd.DataFrame, db_file: str, order: str):
    """Runs as a fragment so answering a puzzle doesn't rerun the whole dashboard."""
    ss = st.session_state
    ss.setdefault("pz_key", None)
    ss.setdefault("pz_state", "asking")
    ss.setdefault("pz_hint", 0)
    ss.setdefault("pz_skipped", set())
    ss.setdefault("pz_result", None)

    now = time.time()
    progress = _load_progress()
    keyed = pool.set_index(["game_url", "ply"])
    in_pool = progress.set_index(["game_url", "ply"]).reindex(keyed.index).dropna(subset=["box"])
    due = in_pool[in_pool["due_ts"] <= now].sort_values("due_ts")
    seen = set(in_pool.index)
    fresh = keyed[~keyed.index.isin(seen)]

    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    attempted = progress[progress["attempts"] > 0]
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("Due for review", len(due))
    k2.metric("New puzzles", f"{len(fresh):,}")
    k3.metric("Practised today", int((progress["last_ts"] >= today).sum()))
    k4.metric(
        "Success rate",
        f"{attempted['solved'].sum() / attempted['attempts'].sum() * 100:.0f}%" if not attempted.empty else "–",
        help="Across all your attempts",
    )
    k5.metric("Mastered", int((in_pool["box"] >= MASTERED_BOX).sum()), help="Solved 4+ times in a row, spaced out")

    def pick_next():
        skipped = ss.pz_skipped
        for key in due.index:
            if key not in skipped and key != ss.pz_key:
                return key
        exclude = skipped | ({ss.pz_key} if ss.pz_key else set())
        candidates = fresh[~fresh.index.isin(exclude)] if exclude else fresh
        if candidates.empty:
            return None
        if order == "Random":
            return candidates.sample(1).index[0]
        return candidates.sort_values(["date_played", "game_url", "ply"], ascending=False).index[0]

    def go_next(skip: bool = False):
        if skip and ss.pz_key:
            ss.pz_skipped.add(ss.pz_key)
        ss.pz_key = pick_next()
        ss.pz_is_new = ss.pz_key is not None and ss.pz_key not in seen
        ss.pz_state, ss.pz_hint, ss.pz_result = "asking", 0, None

    if ss.pz_key is None or ss.pz_key not in keyed.index:
        go_next()
    if ss.pz_key is None:
        st.success("Nothing left to practise with these filters. Come back when reviews are due.")
        return

    p = _puzzle_details(db_file, *_key_args(ss.pz_key))
    while p is None or not p["best_move"]:  # defensive: skip rows without a usable answer
        go_next(skip=True)
        if ss.pz_key is None:
            st.success("Nothing left to practise with these filters.")
            return
        p = _puzzle_details(db_file, *_key_args(ss.pz_key))
    game_url, ply = ss.pz_key
    meta = keyed.loc[ss.pz_key]
    board = chess.Board(p["fen"])
    color = "white" if board.turn == chess.WHITE else "black"
    played = chess.Move.from_uci(p["move"])
    best = chess.Move.from_uci(p["best_move"])
    prev = chess.Move.from_uci(p["prev_move"]) if p["prev_move"] else None

    board_col, side_col = st.columns([1, 1])

    with side_col:
        review = "🆕 New" if ss.get("pz_is_new", ss.pz_key not in seen) else "🔁 Review"
        st.markdown(
            f"**{review} puzzle** · {meta['date_played']} vs **{meta['opponent']}** · "
            f"{format_time_control(meta['time_control'])} · move {(int(ply) + 1) // 2} · {meta['phase']}"
        )
        st.markdown(f"### {color.title()} to move. Find the best move.")
        st.caption(f"{_situation(p['mover_before'])}.")

        def add_hint():
            ss.pz_hint += 1

        def check_answer(give_up: bool = False):
            text = ss.get("pz_answer", "")
            answer = None if give_up else _parse_move(board, text)
            if not give_up and answer is None:
                ss.pz_error = f"“{text}” isn't a legal move here. Try notation like Nf3 or g1f3."
                return
            result = {"answer": answer, "gave_up": give_up}
            if answer is None:
                correct = False
            elif answer == best:
                correct, result["loss"] = True, 0.0
            elif answer == played:
                correct = False
            else:
                answer_eval = _evaluate_answer(p["fen"], answer)
                if answer_eval is None:
                    correct, result["no_engine"] = False, True
                else:
                    loss = max(0.0, float(win_percent(p["mover_before"]) - win_percent(answer_eval)))
                    correct, result["loss"] = loss <= ACCEPT_WIN_LOSS, loss
            result["correct"] = correct
            _record_attempt(game_url, int(ply), correct, used_hint=ss.pz_hint > 0)
            ss.pz_state, ss.pz_result = "answered", result

        if ss.pz_state == "asking":
            if ss.pz_hint >= 1:
                st.info(f"💡 {HINTS.get(p['pattern'], HINTS['Other'])}")
            if ss.pz_hint >= 2:
                st.info(f"💡 Move the piece on **{chess.square_name(best.from_square)}** (highlighted).")

            # Buttons use callbacks: they run before the (fragment-only) rerun
            with st.form("pz_form", clear_on_submit=True, border=False):
                st.text_input("Your move", placeholder="e.g. Nf3, exd5, O-O, or g1f3", key="pz_answer")
                st.form_submit_button("Check", type="primary", on_click=check_answer)
            if ss.get("pz_error"):
                st.error(ss.pop("pz_error"))

            b1, b2, b3 = st.columns(3)
            b1.button("💡 Hint", disabled=ss.pz_hint >= 2, on_click=add_hint, width="stretch")
            b2.button("🏳️ Show answer", on_click=check_answer, kwargs={"give_up": True}, width="stretch")
            b3.button("⏭ Skip", on_click=go_next, kwargs={"skip": True}, width="stretch")

        else:
            r = ss.pz_result
            best_san, played_san = board.san(best), board.san(played)
            if r["correct"]:
                if r["answer"] == best:
                    st.success(f"✅ **{best_san}** is the engine's move. Well found!")
                else:
                    st.success(
                        f"✅ **{board.san(r['answer'])}** works too: within {r['loss']:.0f}% win chance "
                        f"of the engine's **{best_san}**."
                    )
            elif r["gave_up"]:
                st.warning(f"The best move was **{best_san}**.")
            elif r["answer"] == played:
                st.error(f"❌ **{played_san}** is the move you played in the game, and it was a {p['severity']}.")
            elif r.get("no_engine"):
                st.error(f"❌ The engine's move was **{best_san}**. (Stockfish isn't available to check alternatives.)")
            else:
                st.error(
                    f"❌ **{board.san(r['answer'])}** loses {r['loss']:.0f}% win chance. "
                    f"The best move was **{best_san}**."
                )
            if ss.pz_hint and r["correct"]:
                st.caption("Solved with a hint, so this puzzle stays at its current level.")

            line = _best_line(p["fen"])
            if line:
                st.markdown(f"**Engine line:** {line}")
            st.markdown(
                f"**In the game** you played **{played_san}** ({p['severity']}, "
                f"−{p['win_loss']:.0f}% win chance). Pattern: **{p['pattern']}**: {PATTERNS.get(p['pattern'], '')}"
            )
            st.caption("🟩 best move · 🟥 your game move · 🟦 your answer")

            n1, n2, n3 = st.columns(3)
            n1.button("Next puzzle ▶", type="primary", on_click=go_next, width="stretch")
            n2.link_button("🔬 Analyse on Lichess", lichess_analysis_url(p["fen"], color), width="stretch")
            n3.link_button("Open game on Chess.com", game_url, width="stretch")

    with board_col:
        if ss.pz_state == "asking":
            fill = {best.from_square: "#f2a60099"} if ss.pz_hint >= 2 else None
            st.markdown(
                render_svg_board(p["fen"], orientation=color, last_move=prev, fill=fill),
                unsafe_allow_html=True,
            )
        else:
            arrows = [
                chess.svg.Arrow(played.from_square, played.to_square, color="#d62728cc"),
                chess.svg.Arrow(best.from_square, best.to_square, color="#2ca02ccc"),
            ]
            answer = ss.pz_result.get("answer")
            if answer is not None and answer not in (best, played):
                arrows.append(chess.svg.Arrow(answer.from_square, answer.to_square, color="#257de0cc"))
            st.markdown(
                render_svg_board(p["fen"], orientation=color, last_move=prev, arrows=arrows),
                unsafe_allow_html=True,
            )
