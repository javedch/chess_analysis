import os
import subprocess
import sys
from pathlib import Path
from datetime import date, timedelta

import chess
import chess.svg
import duckdb
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from config import CHESS_COM_USERNAME
import insights
from chessboard import lichess_analysis_url, render_svg_board
import puzzles
import trends
from metrics import PATTERNS, classify_move, win_percent

# --- PAGE SETUP ---
st.set_page_config(
    page_title="Chess Pipeline Dashboard",
    page_icon="♟️",
    layout="wide",
)

APP_DIR = Path(__file__).resolve().parent
DB_FILE = "chess_pipeline.db"

SEVERITY_STYLE = {
    "blunder": dict(color="#d62728", symbol="x", size=11, icon="??"),
    "mistake": dict(color="#ff7f0e", symbol="diamond", size=9, icon="?"),
    "inaccuracy": dict(color="#e6c229", symbol="circle", size=7, icon="?!"),
}


def _has_table(con: duckdb.DuckDBPyConnection, name: str) -> bool:
    return bool(con.execute("SELECT COUNT(*) FROM duckdb_tables() WHERE table_name = ?", [name]).fetchone()[0])


def db_version() -> float:
    """Last-modified time of the DuckDB file (and its WAL). Passed to the cached loaders so
    their cache is invalidated exactly when the pipeline writes, instead of on a timer."""
    return max(
        (os.path.getmtime(f) for f in (DB_FILE, DB_FILE + ".wal") if os.path.exists(f)),
        default=0.0,
    )


def _sql_escape(value: str) -> str:
    return value.replace("'", "''")


@st.cache_data(max_entries=4)
def load_data(username: str, db_version: float):
    """Query DuckDB and normalize evaluations relative to target user, strictly filtering checkmate artifacts."""
    safe_user = _sql_escape(username.strip())
    con = duckdb.connect(DB_FILE, read_only=True)
    has_meta = _has_table(con, "game_meta")
    meta_join = "LEFT JOIN game_meta m USING (game_url)" if has_meta else ""
    meta_cols = (
        "m.time_class, m.rated, m.base_seconds, m.white_rating, m.black_rating, "
        "m.white_end, m.black_end, m.eco, m.opening_family, m.opening_variation"
        if has_meta
        else "NULL AS time_class, NULL AS rated, NULL AS base_seconds, NULL AS white_rating, "
        "NULL AS black_rating, NULL AS white_end, NULL AS black_end, NULL AS eco, "
        "NULL AS opening_family, NULL AS opening_variation"
    )

    # 1-based DuckDB array slice: moves[1:len(moves)-1] excludes ONLY the final move
    query = f"""
    WITH processed_evals AS (
        SELECT
            game_url,
            date_played,
            white,
            black,
            result,
            time_control,
            accuracy_white,
            accuracy_black,
            centipawn_scores,
            {meta_cols},
            CASE WHEN white = '{safe_user}' THEN 'white' ELSE 'black' END AS user_color,
            CASE WHEN white = '{safe_user}' THEN black ELSE white END AS opponent,
            CASE
                WHEN len(moves) > 1 THEN moves[1:len(moves)-1]
                ELSE moves
            END AS moves_excl_last
        FROM analyzed_games
        {meta_join}
        WHERE white = '{safe_user}' OR black = '{safe_user}'
    ),
    user_evals AS (
        SELECT
            *,
            ARRAY(
                SELECT
                    CASE
                        WHEN user_color = 'white' THEN CAST(m['score_after'] AS FLOAT)
                        ELSE -CAST(m['score_after'] AS FLOAT)
                    END
                FROM UNNEST(moves_excl_last) AS t(m)
                WHERE CAST(m['score_after'] AS FLOAT) != -10.0
                  AND CAST(m['score_after'] AS FLOAT) != 10.0
            ) AS user_scores_excl_last
        FROM processed_evals
    ),
    eval_bounds AS (
        SELECT
            *,
            (SELECT MAX(s) FROM UNNEST(user_scores_excl_last) AS t(s)) AS user_max_eval,
            (SELECT MIN(s) FROM UNNEST(user_scores_excl_last) AS t(s)) AS user_min_eval
        FROM user_evals
    )
    SELECT
        game_url,
        date_played,
        white,
        black,
        opponent,
        result,
        time_control,
        user_color,
        CASE
            WHEN (white = '{safe_user}' AND result = '1-0') OR (black = '{safe_user}' AND result = '0-1') THEN 'win'
            WHEN result = '1/2-1/2' THEN 'draw'
            ELSE 'loss'
        END AS user_result,
        CASE WHEN user_color = 'white' THEN accuracy_white ELSE accuracy_black END AS user_accuracy,
        CASE WHEN user_color = 'white' THEN accuracy_black ELSE accuracy_white END AS opp_accuracy,
        COALESCE(user_max_eval, 0.0) AS user_max_eval,
        COALESCE(user_min_eval, 0.0) AS user_min_eval,
        -- Evaluations from the user's perspective (mates count as +/-10)
        CASE WHEN user_color = 'white' THEN 1 ELSE -1 END * centipawn_scores[-1] AS final_eval,
        CASE WHEN len(centipawn_scores) >= 24
             THEN CASE WHEN user_color = 'white' THEN 1 ELSE -1 END * centipawn_scores[24]
        END AS eval_move12,
        time_class,
        rated,
        base_seconds,
        CASE WHEN user_color = 'white' THEN white_rating ELSE black_rating END AS user_rating,
        CASE WHEN user_color = 'white' THEN black_rating ELSE white_rating END AS opp_rating,
        CASE WHEN user_color = 'white' THEN white_end ELSE black_end END AS user_end,
        CASE WHEN user_color = 'white' THEN black_end ELSE white_end END AS opp_end,
        eco,
        opening_family,
        opening_variation
    FROM eval_bounds
    ORDER BY date_played DESC
    """
    df = con.execute(query).df()
    con.close()
    return df


@st.cache_data(max_entries=4, show_spinner="Loading move-level data …")
def load_user_moves(username: str, db_version: float) -> pd.DataFrame:
    """One row per move the user played: win-chance lost, error flags, phase, pattern and clock data."""
    con = duckdb.connect(DB_FILE, read_only=True)
    user = username.strip()
    has_errors = _has_table(con, "move_errors")
    pattern_join = "LEFT JOIN move_errors e USING (game_url, ply)" if has_errors else ""
    pattern_col = "e.pattern" if has_errors else "NULL"
    df = con.execute(
        f"""
        WITH games AS (
            SELECT a.game_url, a.moves, m.clocks, m.base_seconds, m.increment,
                   CASE WHEN a.white = $user THEN 'white' ELSE 'black' END AS user_color
            FROM analyzed_games a
            JOIN game_meta m USING (game_url)
            WHERE a.white = $user OR a.black = $user
        ),
        plies AS (
            SELECT game_url, user_color, clocks, base_seconds, increment,
                   UNNEST(moves) AS mv,
                   UNNEST(range(1, len(moves) + 1)) AS ply
            FROM games
        )
        SELECT
            game_url,
            ply,
            mv.side AS side,
            mv.move = mv.engine_best_move AS is_best,
            mv.score_before AS score_before,
            mv.score_after AS score_after,
            mv.move_accuracy AS move_accuracy,
            -- Phase: endgame once 6 or fewer queens/rooks/minors remain, opening = first 10 moves
            CASE
                WHEN length(regexp_replace(split_part(mv.fen_before, ' ', 1), '[^qrbnQRBN]', '', 'g')) <= 6
                    THEN 'Endgame'
                WHEN ply <= 20 THEN 'Opening'
                ELSE 'Middlegame'
            END AS phase,
            {pattern_col} AS pattern,
            base_seconds,
            -- Clock when the user started thinking, and after the move (incl. increment)
            CASE WHEN ply <= 2 THEN base_seconds ELSE clocks[ply - 2] END AS clock_before,
            clocks[ply] AS clock_after,
            increment
        FROM plies
        {pattern_join}
        WHERE mv.side = user_color
        """,
        {"user": user},
    ).df()
    con.close()

    sign = np.where(df["side"] == "white", 1.0, -1.0)
    win_loss = np.maximum(
        0.0, win_percent(sign * df["score_before"]) - win_percent(sign * df["score_after"])
    )
    df["win_loss"] = np.where(df["is_best"], 0.0, win_loss)
    df["is_blunder"] = df["win_loss"] >= 30
    df["is_error"] = df["win_loss"] >= 20  # mistake or blunder
    df["think_time"] = (df["clock_before"] + df["increment"] - df["clock_after"]).clip(lower=0)
    # Daily games have no real-time clock
    df.loc[df["base_seconds"].isna(), ["clock_before", "clock_after", "think_time"]] = np.nan
    return df.drop(columns=["score_before", "score_after", "is_best", "increment"])


@st.cache_data(max_entries=200)
def load_game_moves(game_url: str, username: str, db_version: float):
    """Fetch move-by-move analysis and reconstruct board states using python-chess."""
    safe_url = _sql_escape(game_url)
    con = duckdb.connect(DB_FILE, read_only=True)
    query = f"""
    SELECT white, black, result, moves
    FROM analyzed_games
    WHERE game_url = '{safe_url}'
    """
    res = con.execute(query).fetchone()
    patterns = {}
    if _has_table(con, "move_errors"):
        patterns = dict(
            con.execute("SELECT ply, pattern FROM move_errors WHERE game_url = ?", [game_url]).fetchall()
        )
    con.close()

    if not res or not res[3]:
        return None, None

    white, black, result, moves = res
    user_color = "white" if white == username else "black"

    board = chess.Board()
    move_data = [
        {
            "half_move": 0,
            "move_label": "Start Position",
            "side": "none",
            "is_user": False,
            "move": "Start",
            "san": "",
            "best_san": None,
            "score_raw": 0.0,
            "score_clamped": 0.0,
            "penalty": 0.0,
            "win_loss": 0.0,
            "accuracy": 100.0,
            "severity": None,
            "pattern": None,
            "is_error": False,
            "is_blunder": False,
            "fen": board.fen(),
            "fen_before": None,
            "last_move": None,
            "best_move": None,
        }
    ]

    for idx, m in enumerate(moves, 1):
        move_num = (idx + 1) // 2
        is_white = m["side"] == "white"
        mover_sign = 1.0 if is_white else -1.0

        fen_before = board.fen()
        played = chess.Move.from_uci(m["move"])
        san = board.san(played)

        best_move, best_san = None, None
        best_uci = m.get("engine_best_move")
        if best_uci:
            try:
                candidate = chess.Move.from_uci(best_uci)
                if board.is_legal(candidate):
                    best_move, best_san = candidate, board.san(candidate)
            except ValueError:
                pass

        board.push(played)

        score_before = m.get("score_before", 0.0)
        raw_score = m.get("score_after", 0.0)
        user_score = raw_score if user_color == "white" else -raw_score
        clamped_score = max(min(user_score, 10.0), -10.0)
        penalty = m.get("penalty", 0.0)

        # Drop in the mover's winning chances (0-100 scale)
        win_loss = max(
            0.0,
            win_percent(mover_sign * score_before) - win_percent(mover_sign * raw_score),
        )
        # Playing the engine's own choice is never an error (eval drift is depth noise)
        severity = None if played == best_move else classify_move(win_loss)

        move_data.append(
            {
                "half_move": idx,
                "move_label": f"{move_num}. {san}" if is_white else f"{move_num}... {san}",
                "side": m["side"],
                "is_user": m["side"] == user_color,
                "move": m["move"],
                "san": san,
                "best_san": best_san,
                "score_raw": user_score,
                "score_clamped": clamped_score,
                "penalty": penalty,
                "win_loss": win_loss,
                "accuracy": m.get("move_accuracy", 100.0),
                "severity": severity,
                "pattern": patterns.get(idx) if severity in ("mistake", "blunder") else None,
                "is_error": severity in ("mistake", "blunder"),
                "is_blunder": severity == "blunder",
                "fen": board.fen(),
                "fen_before": fen_before,
                "last_move": played,
                "best_move": best_move,
            }
        )

    df_moves = pd.DataFrame(move_data)
    meta = {"white": white, "black": black, "result": result, "user_color": user_color}
    return meta, df_moves


@st.fragment
def render_move_inspector(selected_game_url: str, selected_row: pd.Series, username: str):
    """Eval chart + board for one game. A fragment, so stepping through moves reruns only
    this section instead of the whole app (all the other tabs took ~1s per click)."""
    meta, df_moves = load_game_moves(selected_game_url, username, db_version())

    if df_moves is not None and not df_moves.empty:
        user_moves = df_moves[df_moves["is_user"]]
        severity_counts = user_moves["severity"].value_counts()
        n_inacc = int(severity_counts.get("inaccuracy", 0))
        n_mist = int(severity_counts.get("mistake", 0))
        n_blund = int(severity_counts.get("blunder", 0))
        # Mistakes + blunders: what "Next Error" steps through and what table clicks jump to
        user_errors_df = user_moves[user_moves["is_error"]]

        st.caption(
            f"**White:** {meta['white']} | **Black:** {meta['black']} | **Result:** {meta['result']} | "
            f"**Your Accuracy:** {selected_row['user_accuracy']:.1f}% | **Opp Accuracy:** {selected_row['opp_accuracy']:.1f}% | "
            f"**Your Errors:** {n_blund} blunders · {n_mist} mistakes · {n_inacc} inaccuracies | "
            f"[Open on Chess.com]({selected_game_url})"
        )

        if "move_step" not in st.session_state:
            st.session_state.move_step = 0

        max_ply = len(df_moves) - 1

        # When arriving from a table click, jump to your costliest move (if any)
        if st.session_state.get("jump_to_turning_point"):
            st.session_state.jump_to_turning_point = False
            if not user_errors_df.empty:
                worst_idx = user_errors_df["win_loss"].idxmax()
                st.session_state.move_step = int(df_moves.loc[worst_idx, "half_move"])
            else:
                st.session_state.move_step = 0

        if st.session_state.move_step > max_ply:
            st.session_state.move_step = 0

        def step_reset():
            st.session_state.move_step = 0

        def step_prev():
            if st.session_state.move_step > 0:
                st.session_state.move_step -= 1

        def step_next():
            if st.session_state.move_step < max_ply:
                st.session_state.move_step += 1

        def step_next_error():
            future = user_errors_df[user_errors_df["half_move"] > st.session_state.move_step]
            if not future.empty:
                st.session_state.move_step = int(future.iloc[0]["half_move"])
            elif not user_errors_df.empty:
                st.session_state.move_step = int(user_errors_df.iloc[0]["half_move"])

        chart_col, board_col = st.columns([3, 2])

        with chart_col:
            btn_col1, btn_col2, btn_col3, btn_col4 = st.columns([1, 1, 1, 1.4])
            btn_col1.button("⏮ Reset", on_click=step_reset, width="stretch")
            btn_col2.button("◀ Prev", on_click=step_prev, width="stretch")
            btn_col3.button("Next ▶", on_click=step_next, width="stretch")
            btn_col4.button(
                "⚠️ Next Error",
                on_click=step_next_error,
                disabled=user_errors_df.empty,
                help="Jump to your next mistake or blunder",
                width="stretch",
            )

            st.slider(
                "Move Navigation",
                min_value=0,
                max_value=max_ply,
                key="move_step",
            )

            curr_row = df_moves.iloc[st.session_state.move_step]

            fig_eval = go.Figure()

            fig_eval.add_trace(
                go.Scatter(
                    x=df_moves["half_move"],
                    y=df_moves["score_clamped"],
                    mode="lines",
                    name="Eval",
                    line=dict(color="#2b5c8f", width=2),
                    text=df_moves["move_label"],
                    hovertemplate="<b>%{text}</b><br>Eval: %{y:+.2f}<extra></extra>",
                )
            )

            for severity in ("inaccuracy", "mistake", "blunder"):
                sev_df = user_moves[user_moves["severity"] == severity]
                if sev_df.empty:
                    continue
                style = SEVERITY_STYLE[severity]
                fig_eval.add_trace(
                    go.Scatter(
                        x=sev_df["half_move"],
                        y=sev_df["score_clamped"],
                        mode="markers",
                        name=f"{severity.capitalize()} ({style['icon']})",
                        marker=dict(color=style["color"], size=style["size"], symbol=style["symbol"]),
                        text=sev_df["move_label"] + style["icon"],
                        customdata=sev_df[["win_loss", "best_san"]].fillna("—").values,
                        hovertemplate=(
                            "<b>%{text}</b><br>Win chance lost: %{customdata[0]:.0f}%"
                            "<br>Best: %{customdata[1]}<extra></extra>"
                        ),
                    )
                )

            fig_eval.add_trace(
                go.Scatter(
                    x=[curr_row["half_move"]],
                    y=[curr_row["score_clamped"]],
                    mode="markers",
                    name="Selected Position",
                    marker=dict(color="gold", size=14, symbol="circle"),
                    showlegend=False,
                )
            )

            fig_eval.add_hline(y=0, line_dash="dash", line_color="gray")
            fig_eval.update_layout(
                title="Evaluation Curve",
                xaxis_title="Move Progress (Ply)",
                yaxis_title="Advantage (+ User / - Opponent)",
                yaxis=dict(range=[-10.5, 10.5]),
                height=380,
                margin=dict(l=20, r=20, t=40, b=20),
            )

            st.plotly_chart(fig_eval, width="stretch")

        with board_col:
            show_best = st.toggle(
                "Show best move on errors",
                value=True,
                help="For inaccuracies, mistakes and blunders, show the position before the move: "
                "red arrow = move played, green arrow = engine's choice.",
            )
            severity = curr_row["severity"]
            explain = show_best and severity is not None and curr_row["best_move"] is not None

            if explain:
                icon = SEVERITY_STYLE[severity]["icon"]
                st.markdown(f"#### Position before: **{curr_row['move_label']}{icon}**")
                svg_html = render_svg_board(
                    fen=curr_row["fen_before"],
                    orientation=meta["user_color"],
                    arrows=[
                        chess.svg.Arrow(
                            curr_row["last_move"].from_square,
                            curr_row["last_move"].to_square,
                            color="#d62728cc",
                        ),
                        chess.svg.Arrow(
                            curr_row["best_move"].from_square,
                            curr_row["best_move"].to_square,
                            color="#2ca02ccc",
                        ),
                    ],
                )
            else:
                st.markdown(f"#### Position after: **{curr_row['move_label']}**")
                svg_html = render_svg_board(
                    fen=curr_row["fen"],
                    orientation=meta["user_color"],
                    last_move=curr_row["last_move"],
                )
            st.markdown(svg_html, unsafe_allow_html=True)

            details = (
                f"**Eval:** `{curr_row['score_raw']:+.2f}` | "
                f"**Move Accuracy:** `{curr_row['accuracy']:.1f}%`"
            )
            if severity is not None:
                who = "You" if curr_row["is_user"] else "Opponent"
                details += (
                    f"\n\n**{severity.capitalize()}** ({who}): **{curr_row['san']}** cost "
                    f"`{curr_row['win_loss']:.0f}%` win chance"
                    + (f" — best was **{curr_row['best_san']}**" if curr_row["best_san"] else "")
                )
                if curr_row["pattern"]:
                    details += f"\n\n**Pattern:** {curr_row['pattern']} — {PATTERNS[curr_row['pattern']]}"
            box = {"blunder": st.error, "mistake": st.warning}.get(severity, st.info)
            box(details)
            analysis_fen = curr_row["fen_before"] if explain else curr_row["fen"]
            st.link_button(
                "🔬 Analyse this position on Lichess",
                lichess_analysis_url(analysis_fen, meta["user_color"]),
                width="stretch",
            )


def run_pipeline(skip_download: bool) -> bool:
    """Run run.py in a subprocess, streaming its output into the page. Returns True on success."""
    cmd = [sys.executable, "-u", "run.py"]
    if skip_download:
        cmd.append("--no-download")
    with st.status("Refreshing data …", expanded=True) as status:
        log_box = st.empty()
        lines: list[str] = []
        proc = subprocess.Popen(
            cmd,
            cwd=APP_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        for line in proc.stdout:
            lines.append(line.rstrip("\n"))
            log_box.code("\n".join(lines[-40:]), language=None)
        proc.wait()
        if proc.returncode == 0:
            status.update(label="Data refreshed", state="complete", expanded=False)
            return True
        status.update(label=f"Pipeline failed (exit code {proc.returncode})", state="error")
        return False


def render_refresh_controls() -> None:
    """Sidebar controls to rerun the pipeline or just reload the cached DB queries."""
    st.sidebar.subheader("Data")
    skip_download = st.sidebar.checkbox(
        "Skip Chess.com download", value=False, help="Only analyse/sync games already in data/"
    )
    col_run, col_reload = st.sidebar.columns(2)
    if col_run.button("🔄 Refresh", help="Download new games, analyse them and sync the database"):
        if run_pipeline(skip_download):
            st.rerun()  # the DB's new mtime invalidates the cached loaders
    if col_reload.button("Reload", help="Re-read the database without running the pipeline"):
        st.cache_data.clear()
        st.rerun()


# --- MAIN DASHBOARD ---
st.title("♟️ Personal Chess Insights")

# 1. Sidebar Filters
st.sidebar.header("Pipeline Settings")
username = st.sidebar.text_input("User", value=CHESS_COM_USERNAME)
render_refresh_controls()

try:
    df = load_data(username, db_version())
except Exception as e:
    st.error(f"Could not read database. Make sure the pipeline has run. Error: {e}")
    st.stop()

if df.empty:
    st.warning(f"No analyzed games found for user '{username}'.")
    st.stop()

df["date_played"] = pd.to_datetime(df["date_played"]).dt.date
min_date, max_date = df["date_played"].min(), df["date_played"].max()

# Don't cap at the newest game: the picker rejects anything past max_value, so choosing
# today (or any day after the last sync) failed. Allow up to a week past today; filtering
# to dates with no games is harmless.
date_max_value = max(max_date, date.today()) + timedelta(days=7)

# The picker's value lives in session state so the quick-range buttons can set it.
# Clamp any stored range into the current bounds (they change when the user changes).
_stored = st.session_state.get("date_range")
if not (isinstance(_stored, tuple) and len(_stored) == 2):
    st.session_state["date_range"] = (min_date, max_date)
else:
    _start, _end = _stored
    st.session_state["date_range"] = (
        min(max(_start, min_date), date_max_value),
        min(max(_end, min_date), date_max_value),
    )


def _set_quick_range(start: date) -> None:
    st.session_state["date_range"] = (max(start, min_date), date.today())


st.sidebar.subheader("Filters")
date_range = st.sidebar.date_input(
    "Select Date Interval",
    key="date_range",
    min_value=min_date,
    max_value=date_max_value,
)

_today = date.today()
QUICK_RANGES = [
    ("7 days", _today - timedelta(days=7)),
    ("30 days", _today - timedelta(days=30)),
    ("3 months", (pd.Timestamp(_today) - pd.DateOffset(months=3)).date()),
    ("1 year", (pd.Timestamp(_today) - pd.DateOffset(years=1)).date()),
]
st.sidebar.caption("Last …")
_quick_cols = st.sidebar.columns(2)
for i, (label, start) in enumerate(QUICK_RANGES):
    _quick_cols[i % 2].button(
        label,
        key=f"quick_range_{i}",
        on_click=_set_quick_range,
        args=(start,),
        width="stretch",
    )
st.sidebar.button(
    "All time",
    key="quick_range_all",
    on_click=_set_quick_range,
    args=(min_date,),
    width="stretch",
)

filtered_df = df.copy()
if isinstance(date_range, tuple) and len(date_range) == 2:
    start_date, end_date = date_range
    filtered_df = filtered_df[
        (filtered_df["date_played"] >= start_date) & (filtered_df["date_played"] <= end_date)
    ]

color_filter = st.sidebar.multiselect(
    "Play as Side", options=["white", "black"], default=["white", "black"]
)
filtered_df = filtered_df[filtered_df["user_color"].isin(color_filter)]

tc_counts = filtered_df["time_control"].value_counts()
if not tc_counts.empty:
    selected_tc = st.sidebar.multiselect(
        "Time Control",
        options=sorted(tc_counts.index, key=insights.time_control_sort_key),
        format_func=lambda t: f"{insights.format_time_control(t)} ({tc_counts[t]:,})",
        placeholder="All time controls",
    )
    if selected_tc:
        filtered_df = filtered_df[filtered_df["time_control"].isin(selected_tc)]

has_meta = df["opening_family"].notna().any()
if has_meta:
    family_counts = filtered_df["opening_family"].value_counts()
    selected_openings = st.sidebar.multiselect(
        "Opening",
        options=family_counts.index.tolist(),
        format_func=lambda o: f"{o} ({family_counts[o]})",
        placeholder="All openings",
    )
    if selected_openings:
        filtered_df = filtered_df[filtered_df["opening_family"].isin(selected_openings)]

# 2. KPIs
st.markdown("---")
c1, c2, c3, c4, c5 = st.columns(5)
total_games = len(filtered_df)
wins = len(filtered_df[filtered_df["user_result"] == "win"])
draws = len(filtered_df[filtered_df["user_result"] == "draw"])
losses = len(filtered_df[filtered_df["user_result"] == "loss"])
win_rate = (wins / total_games * 100) if total_games > 0 else 0

thrown_games = filtered_df[
    (filtered_df["user_max_eval"] >= 2.0) & (filtered_df["user_result"] != "win")
].reset_index(drop=True)
comeback_games = filtered_df[
    (filtered_df["user_min_eval"] <= -2.0) & (filtered_df["user_result"] == "win")
].reset_index(drop=True)

c1.metric("Total Games", total_games)
c2.metric("Win Rate", f"{win_rate:.1f}%", f"{wins}W / {draws}D / {losses}L")
c3.metric("Avg Accuracy", f"{filtered_df['user_accuracy'].mean():.1f}%" if total_games > 0 else "N/A")
c4.metric("Thrown Wins (+2.0)", len(thrown_games), delta=f"-{len(thrown_games)} games", delta_color="inverse")
c5.metric("Comebacks (-2.0)", len(comeback_games), delta=f"+{len(comeback_games)} games", delta_color="normal")

# 3. Tabs
st.markdown("---")
tab_review, tab_puzzles, tab_patterns, tab_openings, tab_time, tab_endings, tab_rating = st.tabs(
    [
        "🔍 Game Review",
        "🧩 Puzzles",
        "🧠 Mistakes & Trends",
        "📖 Openings",
        "⏱️ Time Management",
        "🏁 Game Endings",
        "📈 Rating & Opponents",
    ],
    # Lazy tabs: switching tabs reruns the script and only the open tab's content is
    # built (each hidden tab cost ~0.1–0.7s on every interaction).
    key="main_tabs",
    on_change="rerun",
)

if has_meta:
    def filtered_user_moves() -> pd.DataFrame:
        user_moves_all = load_user_moves(username, db_version())
        return user_moves_all[user_moves_all["game_url"].isin(filtered_df["game_url"])]

    if tab_puzzles.open:
        with tab_puzzles:
            puzzles.render_puzzles(filtered_df, filtered_user_moves(), DB_FILE)
    if tab_patterns.open:
        with tab_patterns:
            trends.render_trends(filtered_df, filtered_user_moves())
    if tab_openings.open:
        with tab_openings:
            insights.render_openings(filtered_df)
    if tab_time.open:
        with tab_time:
            insights.render_time(filtered_df, filtered_user_moves())
    if tab_endings.open:
        with tab_endings:
            insights.render_endings(filtered_df)
    if tab_rating.open:
        with tab_rating:
            insights.render_rating(filtered_df)
else:
    for tab in (tab_puzzles, tab_patterns, tab_openings, tab_time, tab_endings, tab_rating):
        if tab.open:
            with tab:
                st.info("Game metadata not found. Run `python db.py` (or the pipeline) to build it.")

if tab_review.open:
    with tab_review:
        # 3. Turnaround Drill-Down Tables (mutually exclusive row selection)
        st.markdown("---")
        st.subheader("🔍 Turnaround Games Overview")
        st.caption("Click any row in either table below to load that game directly into the Move-by-Move Inspector.")

        if "inspected_game_url" not in st.session_state:
            st.session_state.inspected_game_url = None
        if "thrown_key_ver" not in st.session_state:
            st.session_state.thrown_key_ver = 0
        if "comeback_key_ver" not in st.session_state:
            st.session_state.comeback_key_ver = 0


        def on_select_thrown():
            key = f"thrown_table_{st.session_state.thrown_key_ver}"
            rows = st.session_state.get(key, {}).get("selection", {}).get("rows", [])
            if rows:
                row_idx = rows[0]
                if row_idx < len(thrown_games):
                    st.session_state.inspected_game_url = thrown_games.iloc[row_idx]["game_url"]
                    st.session_state.game_category = "Thrown Games Only"
                    st.session_state.jump_to_turning_point = True
                    # Deselect any active row in Comeback Wins
                    st.session_state.comeback_key_ver += 1


        def on_select_comeback():
            key = f"comeback_table_{st.session_state.comeback_key_ver}"
            rows = st.session_state.get(key, {}).get("selection", {}).get("rows", [])
            if rows:
                row_idx = rows[0]
                if row_idx < len(comeback_games):
                    st.session_state.inspected_game_url = comeback_games.iloc[row_idx]["game_url"]
                    st.session_state.game_category = "Comeback Games Only"
                    st.session_state.jump_to_turning_point = True
                    # Deselect any active row in Thrown Games
                    st.session_state.thrown_key_ver += 1


        col_left, col_right = st.columns(2)

        with col_left:
            st.error(f"🚨 Thrown Games ({len(thrown_games)})")
            if not thrown_games.empty:
                st.dataframe(
                    thrown_games[
                        [
                            "date_played",
                            "opponent",
                            "user_color",
                            "user_result",
                            "user_max_eval",
                            "user_accuracy",
                            "game_url",
                        ]
                    ],
                    column_config={
                        "date_played": st.column_config.DateColumn("Date"),
                        "opponent": st.column_config.TextColumn("Opponent"),
                        "user_color": st.column_config.TextColumn("Side"),
                        "user_result": st.column_config.TextColumn("Result"),
                        "user_max_eval": st.column_config.NumberColumn("Peak Eval", format="+%.2f"),
                        "user_accuracy": st.column_config.NumberColumn("Accuracy", format="%.1f%%"),
                        "game_url": st.column_config.LinkColumn("Game Link", display_text="Chess.com"),
                    },
                    hide_index=True,
                    width="stretch",
                    key=f"thrown_table_{st.session_state.thrown_key_ver}",
                    on_select=on_select_thrown,
                    selection_mode="single-row",
                )
            else:
                st.caption("No thrown games in the current filter.")

        with col_right:
            st.success(f"💪 Comeback Wins ({len(comeback_games)})")
            if not comeback_games.empty:
                st.dataframe(
                    comeback_games[
                        [
                            "date_played",
                            "opponent",
                            "user_color",
                            "user_min_eval",
                            "user_accuracy",
                            "game_url",
                        ]
                    ],
                    column_config={
                        "date_played": st.column_config.DateColumn("Date"),
                        "opponent": st.column_config.TextColumn("Opponent"),
                        "user_color": st.column_config.TextColumn("Side"),
                        "user_min_eval": st.column_config.NumberColumn("Deepest Deficit", format="%.2f"),
                        "user_accuracy": st.column_config.NumberColumn("Accuracy", format="%.1f%%"),
                        "game_url": st.column_config.LinkColumn("Game Link", display_text="Chess.com"),
                    },
                    hide_index=True,
                    width="stretch",
                    key=f"comeback_table_{st.session_state.comeback_key_ver}",
                    on_select=on_select_comeback,
                    selection_mode="single-row",
                )
            else:
                st.caption("No comeback wins in the current filter.")

        # 4. DEEP-DIVE MOVE INSPECTOR WITH CHESSBOARD
        st.markdown("---")
        st.subheader("📊 Interactive Move-by-Move Inspector")

        if "game_category" not in st.session_state:
            st.session_state.game_category = "All Games"

        game_category = st.radio(
            "Filter games list:",
            ["All Games", "Thrown Games Only", "Comeback Games Only"],
            horizontal=True,
            key="game_category",
        )

        if game_category == "Thrown Games Only":
            selectable_df = thrown_games.copy()
        elif game_category == "Comeback Games Only":
            selectable_df = comeback_games.copy()
        else:
            selectable_df = filtered_df.copy()

        if selectable_df.empty:
            st.warning("No games match the selected filter category.")
        else:
            selectable_df = selectable_df.reset_index(drop=True)
            selectable_df["label"] = (
                selectable_df["date_played"].astype(str)
                + " | vs "
                + selectable_df["opponent"]
                + " ("
                + selectable_df["user_result"].str.upper()
                + ", Min Deficit: "
                + selectable_df["user_min_eval"].map("{:+.2f}".format)
                + ")"
            )

            default_idx = 0
            if st.session_state.inspected_game_url in selectable_df["game_url"].values:
                default_idx = int(
                    selectable_df.index[selectable_df["game_url"] == st.session_state.inspected_game_url][0]
                )

            selected_label = st.selectbox(
                "Choose a game to inspect:",
                options=selectable_df["label"].tolist(),
                index=default_idx,
            )
            selected_row = selectable_df[selectable_df["label"] == selected_label].iloc[0]
            selected_game_url = selected_row["game_url"]
            st.session_state.inspected_game_url = selected_game_url

            render_move_inspector(selected_game_url, selected_row, username)
