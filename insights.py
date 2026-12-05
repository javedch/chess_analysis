"""
insights.py — Aggregate views for the dashboard: openings, time management,
game endings, and rating/opponent analysis.

Each render_* function takes the already-filtered games dataframe (one row per
game, from dashboard.load_data) and draws one tab.
"""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

# Categorical slots (fixed order) and diverging pair, from the reference palette
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"]
SIDE_COLORS = {"white": SERIES[0], "black": SERIES[1]}
POSITION_COLORS = {"Winning": "#257de0", "Equal": "#a3a3a3", "Losing": "#ec4647"}
ERROR_COLORS = {"Blunders": "#d62728", "Mistakes": "#ff7f0e"}  # same as move inspector
TIME_CLASS_ORDER = ["bullet", "blitz", "rapid", "daily"]

POINTS = {"win": 1.0, "draw": 0.5, "loss": 0.0}
END_LABELS = {
    "checkmated": "Checkmate",
    "resigned": "Resignation",
    "timeout": "Timeout",
    "abandoned": "Abandoned",
    "agreed": "Agreement",
    "repetition": "Repetition",
    "stalemate": "Stalemate",
    "insufficient": "Insufficient material",
    "timevsinsufficient": "Timeout vs insufficient material",
    "50move": "50-move rule",
}
WINNING, LOSING = 2.0, -2.0  # eval thresholds (pawns, user's perspective)


def _tc_parts(tc: str) -> tuple[str, float, float]:
    """'180+2' -> ('Blitz', 180, 2). Class uses Chess.com's rule: base + 40 × increment."""
    if not tc or not isinstance(tc, str):
        return "Unknown", float("inf"), 0.0
    if "/" in tc:  # daily: "1/86400" = seconds per move
        return "Daily", float(tc.split("/")[1]), 0.0
    base_s, _, inc_s = tc.partition("+")
    try:
        base, inc = float(base_s), float(inc_s or 0)
    except ValueError:
        return "Unknown", float("inf"), 0.0
    estimate = base + 40 * inc
    cls = "Bullet" if estimate < 180 else "Blitz" if estimate < 600 else "Rapid"
    return cls, base, inc


def format_time_control(tc: str) -> str:
    """Readable label, e.g. 'Blitz · 3 min', 'Bullet · 1 min + 1s', 'Daily · 3 days/move'."""
    cls, base, inc = _tc_parts(tc)
    if cls == "Unknown":
        return str(tc) if tc else "Unknown"
    if cls == "Daily":
        days = base / 86400
        return f"Daily · {days:g} day{'s' if days != 1 else ''}/move"
    clock = f"{base:g}s" if base < 60 else f"{base / 60:g} min"
    return f"{cls} · {clock}" + (f" + {inc:g}s" if inc else "")


def time_control_sort_key(tc: str) -> tuple:
    cls, base, inc = _tc_parts(tc)
    order = ["Bullet", "Blitz", "Rapid", "Daily", "Unknown"]
    return order.index(cls), base, inc


def _layout(fig: go.Figure, title: str, height: int = 360, **kwargs) -> go.Figure:
    fig.update_layout(
        title=title,
        height=height,
        margin=dict(l=20, r=20, t=50, b=20),
        legend=dict(orientation="h", yanchor="bottom", y=1.0, xanchor="right", x=1),
        **kwargs,
    )
    return fig


def _with_outcomes(games: pd.DataFrame) -> pd.DataFrame:
    """Add points, Elo-expected score and position-at-end columns."""
    g = games.copy()
    g["points"] = g["user_result"].map(POINTS)
    diff = g["opp_rating"] - g["user_rating"]
    g["expected"] = 1.0 / (1.0 + 10.0 ** (diff / 400.0))
    g["rating_gap"] = diff
    g["end_position"] = np.select(
        [g["final_eval"] >= WINNING, g["final_eval"] <= LOSING], ["Winning", "Losing"], "Equal"
    )
    code = np.where(g["user_result"] == "win", g["opp_end"], g["user_end"])
    g["end_type"] = pd.Series(code, index=g.index).map(lambda c: END_LABELS.get(c, str(c).title()))
    return g


def _game_link_config() -> dict:
    return {
        "date_played": st.column_config.DateColumn("Date"),
        "opponent": st.column_config.TextColumn("Opponent"),
        "user_color": st.column_config.TextColumn("Side"),
        "game_url": st.column_config.LinkColumn("Game Link", display_text="Chess.com"),
    }


# ── 📖 Openings ──────────────────────────────────────────────────────────────

def render_openings(games: pd.DataFrame):
    st.subheader("📖 Opening Report")
    st.caption(
        "How each opening works out for you. **Eval @ move 12** is the engine's verdict after "
        "12 moves from your side: negative means the opening left you worse. **vs Expected** "
        "compares your score with what the rating difference predicts."
    )

    c1, c2 = st.columns([2, 3])
    level = c1.radio("Group by", ["Opening family", "Variation"], horizontal=True, key="op_level")
    col = "opening_family" if level == "Opening family" else "opening_variation"
    min_games = c2.slider("Minimum games", 5, 200, 30 if level == "Opening family" else 15, key="op_min")

    g = _with_outcomes(games)
    g = g[g[col].notna() & (g[col] != "Unknown")]
    if g.empty:
        st.info("No games with opening data in the current filter.")
        return

    agg = (
        g.groupby([col, "user_color"])
        .agg(
            games=("game_url", "size"),
            wins=("user_result", lambda s: (s == "win").mean() * 100),
            draws=("user_result", lambda s: (s == "draw").mean() * 100),
            losses=("user_result", lambda s: (s == "loss").mean() * 100),
            score=("points", "mean"),
            expected=("expected", "mean"),
            accuracy=("user_accuracy", "mean"),
            eval12=("eval_move12", "mean"),
        )
        .reset_index()
        .rename(columns={col: "opening"})
    )
    agg["score"] *= 100
    agg["vs_expected"] = agg["score"] - agg["expected"] * 100
    agg = agg[agg["games"] >= min_games].sort_values("games", ascending=False)

    if agg.empty:
        st.info(f"No opening has {min_games}+ games in the current filter. Lower the minimum.")
        return

    # Takeaways: weakest and strongest lines by score vs expectation
    ranked = agg.sort_values("vs_expected")
    t1, t2 = st.columns(2)
    with t1:
        st.markdown("**Weakest** (score vs expected)")
        for _, r in ranked.head(3).iterrows():
            st.markdown(
                f"- {r['opening']} as {r['user_color'].title()}: **{r['vs_expected']:+.0f} pts**, "
                f"{r['score']:.0f}% over {r['games']} games, eval @12 {r['eval12']:+.2f}"
            )
    with t2:
        st.markdown("**Strongest** (score vs expected)")
        for _, r in ranked.tail(3).iloc[::-1].iterrows():
            st.markdown(
                f"- {r['opening']} as {r['user_color'].title()}: **{r['vs_expected']:+.0f} pts**, "
                f"{r['score']:.0f}% over {r['games']} games, eval @12 {r['eval12']:+.2f}"
            )

    # Scatter: opening quality (x) vs results (y)
    fig = go.Figure()
    max_games = agg["games"].max()
    for side in ("white", "black"):
        d = agg[agg["user_color"] == side]
        if d.empty:
            continue
        top = set(d.nlargest(6, "games")["opening"])  # direct-label only the most played
        fig.add_trace(
            go.Scatter(
                x=d["eval12"],
                y=d["score"],
                mode="markers+text",
                name=f"As {side.title()}",
                text=[o if o in top else "" for o in d["opening"]],
                textposition="top center",
                textfont=dict(size=11),
                marker=dict(
                    color=SIDE_COLORS[side],
                    size=8 + 32 * np.sqrt(d["games"] / max_games),
                    opacity=0.75,
                    line=dict(width=2, color="white"),
                ),
                customdata=np.stack([d["opening"], d["games"], d["vs_expected"], d["accuracy"]], axis=1),
                hovertemplate=(
                    "<b>%{customdata[0]}</b><br>%{customdata[1]} games<br>"
                    "Score: %{y:.0f}% (%{customdata[2]:+.0f} vs expected)<br>"
                    "Eval @ move 12: %{x:+.2f}<br>Accuracy: %{customdata[3]:.1f}%<extra></extra>"
                ),
            )
        )
    fig.add_hline(y=50, line_dash="dot", line_color="gray")
    fig.add_vline(x=0, line_dash="dot", line_color="gray")
    _layout(
        fig,
        "Opening quality vs results (bubble size = games)",
        height=480,
        xaxis_title="Average eval after move 12 (+ you / − opponent)",
        yaxis_title="Score %",
    )
    st.plotly_chart(fig, width="stretch")
    st.caption(
        "Bottom-left: the opening leaves you worse **and** you lose, so study it or replace it. "
        "Bottom-right: you come out of the opening fine but don't convert, so the problem is later in the game."
    )

    st.dataframe(
        agg[["opening", "user_color", "games", "wins", "draws", "losses", "score", "vs_expected", "accuracy", "eval12"]],
        column_config={
            "opening": st.column_config.TextColumn("Opening"),
            "user_color": st.column_config.TextColumn("Side"),
            "games": st.column_config.NumberColumn("Games"),
            "wins": st.column_config.NumberColumn("Win %", format="%.0f%%"),
            "draws": st.column_config.NumberColumn("Draw %", format="%.0f%%"),
            "losses": st.column_config.NumberColumn("Loss %", format="%.0f%%"),
            "score": st.column_config.ProgressColumn("Score", format="%.0f%%", min_value=0, max_value=100),
            "vs_expected": st.column_config.NumberColumn("vs Expected", format="%+.1f"),
            "accuracy": st.column_config.NumberColumn("Accuracy", format="%.1f%%"),
            "eval12": st.column_config.NumberColumn("Eval @ move 12", format="%+.2f"),
        },
        hide_index=True,
        width="stretch",
    )


# ── ⏱️ Time management ───────────────────────────────────────────────────────

def _bucket(values: pd.Series, edges: list[float], labels: list[str]) -> pd.Series:
    return pd.cut(values, bins=edges, labels=labels, right=False)


def _clock_edges(base: float) -> tuple[list[float], list[str]]:
    candidates = [5, 10, 20, 30, 45, 60, 90, 120, 180, 240, 300, 450, 600, 900, 1200, 1800]
    inner = [c for c in candidates if c < base * 0.9] or [base / 2]
    edges = [0] + inner + [np.inf]
    fmt = lambda s: f"{s // 60:.0f}m" if s >= 60 and s % 60 == 0 else f"{s:.0f}s"
    labels = [f"<{fmt(inner[0])}"] + [f"{fmt(a)}–{fmt(b)}" for a, b in zip(inner, inner[1:])] + [f"{fmt(inner[-1])}+"]
    return edges, labels


def _error_rate_chart(moves: pd.DataFrame, bucket: pd.Series, title: str, xaxis: str) -> go.Figure | None:
    grouped = (
        moves.assign(bucket=bucket)
        .groupby("bucket", observed=False)
        .agg(n=("ply", "size"), blunders=("is_blunder", "mean"), errors=("is_error", "mean"))
    )
    grouped = grouped[grouped["n"] >= 30]  # too few moves to say anything
    if grouped.empty:
        return None
    share = grouped["n"] / grouped["n"].sum() * 100
    blunders = grouped["blunders"] * 100
    mistakes = (grouped["errors"] - grouped["blunders"]) * 100
    x = grouped.index.astype(str)
    fig = go.Figure()
    for name, y in (("Blunders", blunders), ("Mistakes", mistakes)):
        fig.add_trace(
            go.Bar(
                x=x,
                y=y,
                name=name,
                marker=dict(color=ERROR_COLORS[name], line=dict(width=1, color="white")),
                customdata=np.stack([grouped["n"], share, grouped["errors"] * 100], axis=1),
                hovertemplate=(
                    f"<b>%{{x}}</b><br>{name}: %{{y:.1f}} per 100 moves<br>"
                    "All errors: %{customdata[2]:.1f} per 100<br>"
                    "%{customdata[0]:,} moves (%{customdata[1]:.0f}% of total)<extra></extra>"
                ),
            )
        )
    return _layout(fig, title, barmode="stack", xaxis_title=xaxis, yaxis_title="Errors per 100 moves")


def render_time(games: pd.DataFrame, moves: pd.DataFrame):
    st.subheader("⏱️ Time Management")

    clocked = games[games["base_seconds"].notna()]
    if clocked.empty:
        st.info("No games with clock data in the current filter (daily games have no clock).")
        return

    tc_counts = clocked["time_control"].value_counts()
    most_played = tc_counts.index[0]
    options = sorted(tc_counts.index, key=time_control_sort_key)
    tc = st.selectbox(
        "Time control (clock figures only make sense within one)",
        options=options,
        index=options.index(most_played),
        format_func=lambda t: f"{format_time_control(t)}  ({tc_counts[t]:,} games)",
        key="time_tc",
    )
    tc_games = clocked[clocked["time_control"] == tc]
    m = moves[moves["game_url"].isin(tc_games["game_url"]) & moves["clock_before"].notna()]
    if m.empty:
        st.info("No move-level clock data for this time control.")
        return
    base = float(tc_games["base_seconds"].iloc[0])

    overall = m["is_error"].mean() * 100
    low = m[m["clock_before"] < base * 0.1]
    fast = m[m["think_time"] < 2]
    slow = m[m["think_time"] >= 2]
    blunder_think = m.loc[m["is_blunder"], "think_time"].median()

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Errors per 100 moves", f"{overall:.1f}", help="Mistakes + blunders")
    if not low.empty:
        k2.metric(
            "…with under 10% of your clock left",
            f"{low['is_error'].mean() * 100:.1f}",
            delta=f"{low['is_error'].mean() * 100 - overall:+.1f} vs overall",
            delta_color="inverse",
            help=f"Moves started with less than {base * 0.1:.0f}s on the clock ({len(low):,} moves)",
        )
    if not fast.empty and not slow.empty:
        k3.metric(
            "…on moves played in under 2s",
            f"{fast['is_error'].mean() * 100:.1f}",
            delta=f"{fast['is_error'].mean() * 100 - slow['is_error'].mean() * 100:+.1f} vs slower moves",
            delta_color="inverse",
            help=f"{len(fast) / len(m) * 100:.0f}% of your moves take under 2 seconds",
        )
    if pd.notna(blunder_think):
        k4.metric(
            "Median think time before a blunder",
            f"{blunder_think:.1f}s",
            delta=f"{blunder_think - m['think_time'].median():+.1f}s vs all moves",
            delta_color="off",
        )

    edges, labels = _clock_edges(base)
    c1, c2 = st.columns(2)
    with c1:
        fig = _error_rate_chart(
            m, _bucket(m["clock_before"], edges, labels),
            "Error rate by time left on your clock", "Clock remaining when you started the move",
        )
        if fig:
            st.plotly_chart(fig, width="stretch")
    with c2:
        t_edges = [0, 1, 2, 3, 5, 10, 20, np.inf]
        t_labels = ["<1s", "1–2s", "2–3s", "3–5s", "5–10s", "10–20s", "20s+"]
        fig = _error_rate_chart(
            m, _bucket(m["think_time"], t_edges, t_labels),
            "Error rate by time spent on the move", "Time spent on the move",
        )
        if fig:
            st.plotly_chart(fig, width="stretch")
    st.caption(
        "A spike on the left of the first chart means time trouble is costing you: spend less time "
        "early on. A spike on the left of the second means hasty moves are: take a moment on "
        "critical moves. Buckets with fewer than 30 moves are hidden."
    )

    # Timeouts in this time control
    g = _with_outcomes(tc_games)
    timeouts = g[(g["user_result"] == "loss") & (g["user_end"] == "timeout")]
    if not timeouts.empty:
        not_lost = timeouts[timeouts["end_position"] != "Losing"]
        st.markdown(
            f"**Lost on time:** {len(timeouts)} games, **{len(not_lost)}** of them while "
            f"equal or winning on the board."
        )


# ── 🏁 Game endings ──────────────────────────────────────────────────────────

def _end_chart(g: pd.DataFrame, title: str) -> go.Figure:
    order = g["end_type"].value_counts().index.tolist()[::-1]  # most common on top
    fig = go.Figure()
    for pos in ("Winning", "Equal", "Losing"):
        counts = g[g["end_position"] == pos]["end_type"].value_counts().reindex(order, fill_value=0)
        fig.add_trace(
            go.Bar(
                y=order,
                x=counts.values,
                name=f"{pos} at the end",
                orientation="h",
                marker=dict(color=POSITION_COLORS[pos], line=dict(width=1, color="white")),
                hovertemplate=f"<b>%{{y}}</b><br>{pos} at the end: %{{x}} games<extra></extra>",
            )
        )
    return _layout(fig, title, height=320, barmode="stack", xaxis_title="Games")


def render_endings(games: pd.DataFrame):
    st.subheader("🏁 How Your Games End")
    st.caption(
        f"Position at the end = engine eval of the final position from your side: "
        f"winning ≥ {WINNING:+.0f}, losing ≤ {LOSING:+.0f}, otherwise equal."
    )
    g = _with_outcomes(games[games["user_end"].notna()])
    if g.empty:
        st.info("No games in the current filter.")
        return

    losses, wins, draws = (g[g["user_result"] == r] for r in ("loss", "win", "draw"))
    timeouts_ok = losses[(losses["end_type"] == "Timeout") & (losses["end_position"] != "Losing")]
    resigned_ok = losses[(losses["end_type"] == "Resignation") & (losses["end_position"] != "Losing")]
    drawn_won = draws[draws["end_position"] == "Winning"]
    abandoned = losses[losses["end_type"] == "Abandoned"]

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Lost on time, not losing", len(timeouts_ok), help="Timeout losses where the board was equal or winning")
    k2.metric("Resigned, not losing", len(resigned_ok), help="Resigned when the engine rated the position above −2")
    k3.metric("Drew a winning position", len(drawn_won), help="Draws (stalemate, repetition, …) from a winning final position")
    k4.metric("Abandoned", len(abandoned))

    c1, c2 = st.columns(2)
    with c1:
        if not losses.empty:
            st.plotly_chart(_end_chart(losses, f"How you lose ({len(losses)} games)"), width="stretch")
    with c2:
        if not wins.empty:
            st.plotly_chart(_end_chart(wins, f"How you win ({len(wins)} games)"), width="stretch")

    if not draws.empty:
        st.markdown(
            "**Draws:** "
            + " · ".join(f"{k} {v}" for k, v in draws["end_type"].value_counts().items())
        )

    st.markdown("##### Points left on the board")
    st.caption("Losses and draws where the final position was not lost: the cheapest points to win back.")
    wasted = pd.concat([timeouts_ok, resigned_ok, drawn_won]).sort_values("date_played", ascending=False)
    wasted["time_control"] = wasted["time_control"].map(format_time_control)
    if wasted.empty:
        st.caption("None in the current filter. 🎉")
    else:
        st.dataframe(
            wasted[["date_played", "opponent", "user_color", "user_result", "end_type", "final_eval", "time_control", "game_url"]],
            column_config={
                **_game_link_config(),
                "user_result": st.column_config.TextColumn("Result"),
                "end_type": st.column_config.TextColumn("Ended by"),
                "final_eval": st.column_config.NumberColumn("Final eval", format="%+.2f"),
                "time_control": st.column_config.TextColumn("Time control"),
            },
            hide_index=True,
            width="stretch",
            height=300,
        )


# ── 📈 Rating & opponents ────────────────────────────────────────────────────

GAP_EDGES = [-np.inf, -200, -100, -50, 50, 100, 200, np.inf]
GAP_LABELS = ["≤ −200", "−200 to −100", "−100 to −50", "±50", "+50 to +100", "+100 to +200", "≥ +200"]


def render_rating(games: pd.DataFrame):
    st.subheader("📈 Rating & Opponents")
    g = _with_outcomes(games[games["user_rating"].notna() & games["opp_rating"].notna()])
    if g.empty:
        st.info("No rated games in the current filter.")
        return

    score = g["points"].mean() * 100
    expected = g["expected"].mean() * 100
    stronger = g[g["rating_gap"] >= 100]
    k1, k2, k3 = st.columns(3)
    k1.metric("Score", f"{score:.1f}%", delta=f"{score - expected:+.1f} vs expected", help="Expected from Elo rating differences")
    k2.metric("Avg opponent rating gap", f"{g['rating_gap'].mean():+.0f}")
    if not stronger.empty:
        k3.metric(
            "Score vs 100+ stronger",
            f"{stronger['points'].mean() * 100:.1f}%",
            delta=f"{(stronger['points'].mean() - stronger['expected'].mean()) * 100:+.1f} vs expected",
            help=f"{len(stronger)} games",
        )

    classes = [c for c in TIME_CLASS_ORDER if c in set(g["time_class"])]
    ordered = g.sort_values("date_played")
    c1, c2 = st.columns(2)
    with c1:
        fig = go.Figure()
        for i, tc in enumerate(classes):
            d = ordered[ordered["time_class"] == tc].groupby("date_played")["user_rating"].last()
            fig.add_trace(
                go.Scatter(
                    x=d.index, y=d.values, mode="lines", name=tc.title(),
                    line=dict(color=SERIES[i % len(SERIES)], width=2),
                    hovertemplate=f"{tc.title()}: %{{y:.0f}}<extra></extra>",
                )
            )
        st.plotly_chart(
            _layout(fig, "Rating over time", yaxis_title="Rating", hovermode="x unified"), width="stretch"
        )
    with c2:
        fig = go.Figure()
        for i, tc in enumerate(classes):
            d = ordered[ordered["time_class"] == tc]
            rolling = d["user_accuracy"].rolling(100, min_periods=30).mean()
            fig.add_trace(
                go.Scatter(
                    x=d["date_played"], y=rolling, mode="lines", name=tc.title(),
                    line=dict(color=SERIES[i % len(SERIES)], width=2),
                    hovertemplate=f"{tc.title()}: %{{y:.1f}}%<extra></extra>",
                )
            )
        st.plotly_chart(
            _layout(fig, "Accuracy (rolling 100-game average)", yaxis_title="Accuracy %", hovermode="x unified"),
            width="stretch",
        )

    g["gap_bucket"] = pd.cut(g["rating_gap"], bins=GAP_EDGES, labels=GAP_LABELS)
    gaps = (
        g.groupby("gap_bucket", observed=False)
        .agg(n=("points", "size"), score=("points", "mean"), expected=("expected", "mean"), accuracy=("user_accuracy", "mean"))
        .dropna()
    )
    gaps = gaps[gaps["n"] >= 10]
    if not gaps.empty:
        x = gaps.index.astype(str)
        fig = go.Figure()
        fig.add_trace(
            go.Bar(
                x=x, y=gaps["score"] * 100, name="Your score",
                marker=dict(color=SERIES[0]),
                customdata=np.stack([gaps["n"], gaps["accuracy"]], axis=1),
                hovertemplate="<b>%{x}</b><br>Score: %{y:.1f}%<br>%{customdata[0]:,} games<br>"
                "Accuracy: %{customdata[1]:.1f}%<extra></extra>",
            )
        )
        fig.add_trace(
            go.Scatter(
                x=x, y=gaps["expected"] * 100, name="Expected (Elo)", mode="markers+lines",
                marker=dict(color="#666666", size=9, symbol="diamond"),
                line=dict(color="#666666", width=2, dash="dot"),
                hovertemplate="<b>%{x}</b><br>Expected: %{y:.1f}%<extra></extra>",
            )
        )
        _layout(
            fig, "Results by opponent rating (opponent − you)",
            xaxis_title="Rating gap", yaxis_title="Score %", yaxis=dict(range=[0, 100]),
        )
        st.plotly_chart(fig, width="stretch")
        st.caption("Bars above the dotted line: you beat the rating prediction against that group.")
