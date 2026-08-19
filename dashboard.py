import streamlit as st
import duckdb
import pandas as pd
import plotly.graph_objects as go
import chess
import chess.svg
import base64
from config import CHESS_COM_USERNAME

# --- PAGE SETUP ---
st.set_page_config(
    page_title="Chess Pipeline Dashboard",
    page_icon="♟️",
    layout="wide"
)

DB_FILE = "chess_pipeline.db"

@st.cache_data(ttl=60)
def load_data(username: str):
    """Query DuckDB and normalize evaluations relative to target user."""
    con = duckdb.connect(DB_FILE, read_only=True)
    
    query = f"""
    SELECT 
        game_url,
        date_played,
        white,
        black,
        result,
        time_control,
        CASE WHEN white = '{username}' THEN 'white' ELSE 'black' END AS user_color,
        CASE 
            WHEN (white = '{username}' AND result = '1-0') OR (black = '{username}' AND result = '0-1') THEN 'win'
            WHEN result = '1/2-1/2' THEN 'draw'
            ELSE 'loss'
        END AS user_result,
        CASE WHEN white = '{username}' THEN accuracy_white ELSE accuracy_black END AS user_accuracy,
        CASE WHEN white = '{username}' THEN accuracy_black ELSE accuracy_white END AS opp_accuracy,
        CASE WHEN white = '{username}' THEN max_eval ELSE -min_eval END AS user_max_eval,
        CASE WHEN white = '{username}' THEN min_eval ELSE -max_eval END AS user_min_eval
    FROM analyzed_games
    WHERE white = '{username}' OR black = '{username}'
    ORDER BY date_played DESC
    """
    df = con.execute(query).df()
    con.close()
    return df


@st.cache_data(ttl=60)
def load_game_moves(game_url: str, username: str):
    """Fetch move-by-move analysis and reconstruct board states using python-chess."""
    con = duckdb.connect(DB_FILE, read_only=True)
    query = f"""
    SELECT white, black, result, moves
    FROM analyzed_games
    WHERE game_url = '{game_url}'
    """
    res = con.execute(query).fetchone()
    con.close()

    if not res or not res[3]:
        return None, None

    white, black, result, moves = res
    user_color = 'white' if white == username else 'black'

    board = chess.Board()
    move_data = [{
        "half_move": 0,
        "move_label": "Start Position",
        "side": "none",
        "is_user": False,
        "move": "Start",
        "score_raw": 0.0,
        "score_clamped": 0.0,
        "penalty": 0.0,
        "accuracy": 100.0,
        "is_blunder": False,
        "fen": board.fen(),
        "last_move": None
    }]

    for idx, m in enumerate(moves, 1):
        move_num = (idx + 1) // 2
        is_white = (m['side'] == 'white')
        label = f"{move_num}. {m['move']}" if is_white else f"{move_num}... {m['move']}"
        
        # Apply move to board
        parsed_move = board.push_san(m['move'])
        
        raw_score = m.get('score_after', 0.0)
        user_score = raw_score if user_color == 'white' else -raw_score
        clamped_score = max(min(user_score, 10.0), -10.0)
        penalty = m.get('penalty', 0.0)

        move_data.append({
            "half_move": idx,
            "move_label": label,
            "side": m['side'],
            "is_user": m['side'] == user_color,
            "move": m['move'],
            "score_raw": user_score,
            "score_clamped": clamped_score,
            "penalty": penalty,
            "accuracy": m.get('move_accuracy', 100.0),
            "is_blunder": penalty >= 1.0,
            "fen": board.fen(),
            "last_move": parsed_move
        })

    df_moves = pd.DataFrame(move_data)
    meta = {"white": white, "black": black, "result": result, "user_color": user_color}
    return meta, df_moves


def render_svg_board(fen: str, orientation: str = "white", last_move: chess.Move = None) -> str:
    """Render a clean SVG chessboard from FEN notation."""
    board = chess.Board(fen)
    flipped = (orientation == "black")
    svg_data = chess.svg.board(
        board=board,
        flipped=flipped,
        lastmove=last_move,
        size=400
    )
    b64 = base64.b64encode(svg_data.encode('utf-8')).decode('utf-8')
    return f'<img src="data:image/svg+xml;base64,{b64}" style="width:100%; max-width:400px; display:block; margin:auto;" />'


# --- MAIN DASHBOARD ---
st.title("♟️ Personal Chess Insights")

# 1. Sidebar Filters
st.sidebar.header("Pipeline Settings")
username = st.sidebar.text_input("User", value=CHESS_COM_USERNAME)

try:
    df = load_data(username)
except Exception as e:
    st.error(f"Could not read database. Make sure `python run.py` or `python db.py` has run. Error: {e}")
    st.stop()

if df.empty:
    st.warning(f"No analyzed games found for user '{username}'.")
    st.stop()

df['date_played'] = pd.to_datetime(df['date_played']).dt.date
min_date, max_date = df['date_played'].min(), df['date_played'].max()

st.sidebar.subheader("Interval Filter")
date_range = st.sidebar.date_input("Select Date Interval", value=(min_date, max_date), min_value=min_date, max_value=max_date)

if isinstance(date_range, tuple) and len(date_range) == 2:
    start_date, end_date = date_range
    filtered_df = df[(df['date_played'] >= start_date) & (df['date_played'] <= end_date)].copy()
else:
    filtered_df = df.copy()

color_filter = st.sidebar.multiselect("Play as Side", options=["white", "black"], default=["white", "black"])
filtered_df = filtered_df[filtered_df['user_color'].isin(color_filter)]

# 2. KPIs
st.markdown("---")
c1, c2, c3, c4, c5 = st.columns(5)
total_games = len(filtered_df)
wins = len(filtered_df[filtered_df['user_result'] == 'win'])
draws = len(filtered_df[filtered_df['user_result'] == 'draw'])
losses = len(filtered_df[filtered_df['user_result'] == 'loss'])
win_rate = (wins / total_games * 100) if total_games > 0 else 0

thrown_games = filtered_df[(filtered_df['user_max_eval'] >= 2.0) & (filtered_df['user_result'] != 'win')]
comeback_games = filtered_df[(filtered_df['user_min_eval'] <= -2.0) & (filtered_df['user_result'] == 'win')]

c1.metric("Total Games", total_games)
c2.metric("Win Rate", f"{win_rate:.1f}%", f"{wins}W / {draws}D / {losses}L")
c3.metric("Avg Accuracy", f"{filtered_df['user_accuracy'].mean():.1f}%")
c4.metric("Thrown Wins (+2.0)", len(thrown_games), delta=f"-{len(thrown_games)} games", delta_color="inverse")
c5.metric("Comebacks (-2.0)", len(comeback_games), delta=f"+{len(comeback_games)} games", delta_color="normal")

# 3. Turnaround Drill-Down Tables
st.markdown("---")
st.subheader("🔍 Turnaround Games Overview")
col_left, col_right = st.columns(2)

with col_left:
    st.error(f"🚨 Thrown Games ({len(thrown_games)})")
    if not thrown_games.empty:
        st.dataframe(
            thrown_games[['date_played', 'user_color', 'user_result', 'user_max_eval', 'user_accuracy', 'game_url']],
            column_config={
                "game_url": st.column_config.LinkColumn("Game Link", display_text="Chess.com"),
                "user_max_eval": st.column_config.NumberColumn("Peak Eval", format="+%.2f"),
                "user_accuracy": st.column_config.NumberColumn("Accuracy", format="%.1f%%")
            },
            hide_index=True, use_container_width=True
        )

with col_right:
    st.success(f"💪 Comeback Wins ({len(comeback_games)})")
    if not comeback_games.empty:
        st.dataframe(
            comeback_games[['date_played', 'user_color', 'user_min_eval', 'user_accuracy', 'game_url']],
            column_config={
                "game_url": st.column_config.LinkColumn("Game Link", display_text="Chess.com"),
                "user_min_eval": st.column_config.NumberColumn("Deepest Deficit", format="%.2f"),
                "user_accuracy": st.column_config.NumberColumn("Accuracy", format="%.1f%%")
            },
            hide_index=True, use_container_width=True
        )

# 4. DEEP-DIVE MOVE INSPECTOR WITH CHESSBOARD
st.markdown("---")
st.subheader("📊 Interactive Move-by-Move Inspector")

game_category = st.radio("Filter games list:", ["All Games", "Thrown Games Only", "Comeback Games Only"], horizontal=True)

if game_category == "Thrown Games Only":
    selectable_df = thrown_games
elif game_category == "Comeback Games Only":
    selectable_df = comeback_games
else:
    selectable_df = filtered_df

if selectable_df.empty:
    st.warning("No games match the selected filter category.")
else:
    selectable_df['label'] = (
        selectable_df['date_played'].astype(str) + " | vs " + 
        selectable_df.apply(lambda r: r['black'] if r['white'] == username else r['white'], axis=1) +
        " (" + selectable_df['user_result'].str.upper() + 
        ", Peak: " + selectable_df['user_max_eval'].map('{:+.2f}'.format) + ")"
    )

    selected_label = st.selectbox("Choose a game to inspect:", options=selectable_df['label'].tolist())
    selected_game_url = selectable_df[selectable_df['label'] == selected_label]['game_url'].values[0]

    meta, df_moves = load_game_moves(selected_game_url, username)

    if df_moves is not None and not df_moves.empty:
        st.caption(f"**White:** {meta['white']} | **Black:** {meta['black']} | **Result:** {meta['result']} | [Open on Chess.com]({selected_game_url})")

        # Initialize session state for move_step
        if "move_step" not in st.session_state:
            st.session_state.move_step = 0

        max_ply = len(df_moves) - 1

        # Reset or clamp step if switching between games of different lengths
        if st.session_state.move_step > max_ply:
            st.session_state.move_step = 0

        # Callback functions for seamless button state updates
        def step_prev():
            if st.session_state.move_step > 0:
                st.session_state.move_step -= 1

        def step_next():
            if st.session_state.move_step < max_ply:
                st.session_state.move_step += 1

        # Two-column layout: Left = Chart & Navigation, Right = Chessboard
        chart_col, board_col = st.columns([3, 2])

        with chart_col:
            # Navigation Buttons with Callbacks
            btn_col1, btn_col2, _ = st.columns([1, 1, 4])
            btn_col1.button("◀ Prev Move", on_click=step_prev, use_container_width=True)
            btn_col2.button("Next Move ▶", on_click=step_next, use_container_width=True)

            # Slider directly bound to 'move_step'
            st.slider(
                "Move Navigation",
                min_value=0,
                max_value=max_ply,
                key="move_step"
            )

            # Retrieve active row based on state
            curr_row = df_moves.iloc[st.session_state.move_step]

            # Centipawn Evaluation Chart
            fig_eval = go.Figure()

            # Line plot
            fig_eval.add_trace(go.Scatter(
                x=df_moves['half_move'],
                y=df_moves['score_clamped'],
                mode='lines',
                name='Eval',
                line=dict(color='#2b5c8f', width=2),
                text=df_moves['move_label'],
                hovertemplate="<b>%{text}</b><br>Eval: %{y:+.2f}<extra></extra>"
            ))

            # Red Blunder Markers
            blunders = df_moves[df_moves['is_blunder'] & df_moves['is_user']]
            if not blunders.empty:
                fig_eval.add_trace(go.Scatter(
                    x=blunders['half_move'],
                    y=blunders['score_clamped'],
                    mode='markers',
                    name='Blunders',
                    marker=dict(color='red', size=10, symbol='x'),
                    text=blunders['move_label'],
                    hovertemplate="<b>⚠️ %{text}</b><br>Penalty: -%{customdata:.2f}<extra></extra>",
                    customdata=blunders['penalty']
                ))

            # Active position marker indicator
            fig_eval.add_trace(go.Scatter(
                x=[curr_row['half_move']],
                y=[curr_row['score_clamped']],
                mode='markers',
                name='Selected Position',
                marker=dict(color='gold', size=14, symbol='circle'),
                showlegend=False
            ))

            fig_eval.add_hline(y=0, line_dash="dash", line_color="gray")
            fig_eval.update_layout(
                title="Centipawn Evaluation Curve",
                xaxis_title="Move Progress (Ply)",
                yaxis_title="Advantage (+ User / - Opponent)",
                yaxis=dict(range=[-10.5, 10.5]),
                height=380,
                margin=dict(l=20, r=20, t=40, b=20)
            )

            st.plotly_chart(fig_eval, use_container_width=True)

        # Right Column: Live Chessboard
        with board_col:
            st.markdown(f"#### Position after: **{curr_row['move_label']}**")
            
            # Render SVG Board flipped based on user color
            svg_html = render_svg_board(
                fen=curr_row['fen'],
                orientation=meta['user_color'],
                last_move=curr_row['last_move']
            )
            st.markdown(svg_html, unsafe_allow_html=True)

            # Move Info Card
            st.info(
                f"**Eval:** `{curr_row['score_raw']:+.2f}` | "
                f"**Move Accuracy:** `{curr_row['accuracy']:.1f}%` "
                + (f"| ⚠️ **Penalty:** `-{curr_row['penalty']:.2f}`" if curr_row['is_blunder'] else "")
            )