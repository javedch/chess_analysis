"""
trends.py — "Mistakes & Trends" tab: what kind of mistakes you make, in which
phase of the game, and whether that is improving over time.
"""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from insights import ERROR_COLORS, SERIES, _layout
from metrics import PATTERNS

PHASES = ["Opening", "Middlegame", "Endgame"]
PHASE_COLORS = dict(zip(PHASES, SERIES[:3]))
# Fixed colour per pattern (colour follows the pattern, never its rank)
PATTERN_COLORS = {
    "Hung a piece": "#257de0",
    "Ignored a threat": "#f47230",
    "Missed check/capture": "#00b894",
    "Missed winning material": "#f2a600",
    "Allowed mate": "#ee7fac",
    "Missed mate": "#008a17",
    "Other": "#a3a3a3",
}
MIN_MOVES_PER_PERIOD = 300


def render_trends(games: pd.DataFrame, moves: pd.DataFrame):
    if moves.empty:
        st.info("No moves in the current filter.")
        return
    if moves["pattern"].isna().all() and moves["is_error"].any():
        st.info("Mistake patterns not found. Run `python db.py` (or the pipeline) to tag them.")
        return

    errors = moves[moves["is_error"]]
    n_games = moves["game_url"].nunique()
    _render_patterns(errors, n_games)
    st.markdown("---")
    _render_phases(moves)
    st.markdown("---")
    _render_over_time(games, moves)


# ── Patterns ──────────────────────────────────────────────────────────────────

def _render_patterns(errors: pd.DataFrame, n_games: int):
    st.subheader("🧠 What kind of mistakes you make")
    st.caption(
        "Every mistake and blunder you made, grouped by a simple pattern detected from the position. "
        "The first four are things you can catch with a quick check before each move. "
        "Practise any of them in the 🧩 Puzzles tab."
    )
    if errors.empty:
        st.info("No mistakes or blunders in the current filter.")
        return

    counts = errors.groupby(["pattern", "phase"]).size().unstack(fill_value=0).reindex(columns=PHASES, fill_value=0)
    totals = counts.sum(axis=1)
    order = [p for p in totals.sort_values().index if p != "Other"]
    if "Other" in totals.index:
        order = ["Other"] + order  # "Other" at the bottom of a horizontal bar chart
    counts, totals = counts.loc[order], totals.loc[order]
    share = totals / totals.sum() * 100

    top = totals.drop("Other", errors="ignore").idxmax() if len(totals.drop("Other", errors="ignore")) else None
    if top:
        st.markdown(
            f"Your most common pattern is **{top}**: {share[top]:.0f}% of your mistakes and blunders, "
            f"about **{totals[top] / n_games * 10:.1f} every 10 games**. _{PATTERNS[top]}_"
        )

    c1, c2 = st.columns([3, 2])
    with c1:
        fig = go.Figure()
        for phase in PHASES:
            fig.add_trace(
                go.Bar(
                    y=order,
                    x=counts[phase],
                    name=phase,
                    orientation="h",
                    marker=dict(color=PHASE_COLORS[phase], line=dict(width=1, color="white")),
                    customdata=np.stack([totals, share], axis=1),
                    hovertemplate=(
                        f"<b>%{{y}}</b><br>{phase}: %{{x:,}}<br>"
                        "All phases: %{customdata[0]:,} (%{customdata[1]:.0f}% of errors)<extra></extra>"
                    ),
                )
            )
        st.plotly_chart(
            _layout(fig, "Mistakes + blunders by pattern and phase", height=380, barmode="stack", xaxis_title="Errors"),
            width="stretch",
        )
    with c2:
        blunders = errors[errors["is_blunder"]].groupby("pattern").size().reindex(order, fill_value=0)
        table = pd.DataFrame(
            {
                "pattern": order,
                "errors": totals.values,
                "share": share.values,
                "per10": totals.values / n_games * 10,
                "blunder_pct": np.where(totals.values > 0, blunders.values / totals.values * 100, 0),
                "what": [PATTERNS[p] for p in order],
            }
        ).iloc[::-1]
        st.dataframe(
            table,
            column_config={
                "pattern": st.column_config.TextColumn("Pattern"),
                "errors": st.column_config.NumberColumn("Errors", format="%d"),
                "share": st.column_config.NumberColumn("Share", format="%.0f%%"),
                "per10": st.column_config.NumberColumn("Per 10 games", format="%.1f"),
                "blunder_pct": st.column_config.NumberColumn("Blunders", format="%.0f%%", help="Share that were blunders (vs mistakes)"),
                "what": st.column_config.TextColumn("What it means", width="large"),
            },
            hide_index=True,
            width="stretch",
            height=380,
        )


# ── Phases ────────────────────────────────────────────────────────────────────

def _render_phases(moves: pd.DataFrame):
    st.subheader("Where in the game you go wrong")
    st.caption(
        "Opening = your first 10 moves. Endgame = 6 or fewer queens, rooks, bishops and knights left on the board. "
        "Everything in between is the middlegame."
    )
    by_phase = (
        moves.groupby("phase")
        .agg(
            n=("ply", "size"),
            accuracy=("move_accuracy", "mean"),
            errors=("is_error", "mean"),
            blunders=("is_blunder", "mean"),
            games=("game_url", "nunique"),
        )
        .reindex(PHASES)
        .dropna(subset=["n"])
    )
    overall = moves["is_error"].mean() * 100
    cols = st.columns(len(by_phase))
    for col, (phase, r) in zip(cols, by_phase.iterrows()):
        col.metric(
            f"{phase}: errors per 100 moves",
            f"{r['errors'] * 100:.1f}",
            delta=f"{r['errors'] * 100 - overall:+.1f} vs all moves",
            delta_color="inverse",
            help=f"{int(r['n']):,} moves in {int(r['games']):,} games. "
            f"Average move accuracy {r['accuracy']:.1f}%, blunders {r['blunders'] * 100:.1f} per 100 moves.",
        )
        col.caption(f"Move accuracy {r['accuracy']:.1f}% · {int(r['n']):,} moves")


# ── Over time ─────────────────────────────────────────────────────────────────

def _period_rates(df: pd.DataFrame, by: str | None, flag: str = "is_error") -> pd.DataFrame:
    """Errors per 100 user moves per period (and per `by` group), dropping thin periods."""
    totals = df.groupby("period").size()
    keep = totals[totals >= MIN_MOVES_PER_PERIOD].index
    if by is None:
        rates = df.groupby("period")[flag].mean() * 100
        return rates.loc[rates.index.isin(keep)].to_frame("rate")
    if by == "pattern":  # share of ALL moves in the period that were this kind of error
        hits = df[df[flag]].groupby(["period", "pattern"]).size().unstack(fill_value=0)
        rates = hits.div(totals, axis=0).fillna(0) * 100
    else:
        rates = df.groupby(["period", by])[flag].mean().unstack() * 100
        sizes = df.groupby(["period", by]).size().unstack()
        rates = rates.where(sizes >= MIN_MOVES_PER_PERIOD / 3)  # hide noisy phase/period cells
    return rates.loc[rates.index.isin(keep)]


def _render_over_time(games: pd.DataFrame, moves: pd.DataFrame):
    st.subheader("📉 Are you improving?")
    c1, _ = st.columns([1, 3])
    period = c1.radio("Group by", ["Month", "Quarter"], horizontal=True, key="trend_period")

    dates = pd.to_datetime(games.set_index("game_url")["date_played"])
    df = moves.assign(date=moves["game_url"].map(dates))
    df["period"] = df["date"].dt.to_period("M" if period == "Month" else "Q").dt.start_time

    overall = _period_rates(df, None)
    if len(overall) < 2:
        st.info(f"Not enough data over time: each {period.lower()} needs {MIN_MOVES_PER_PERIOD}+ moves.")
        return
    st.caption(
        f"Lower is better. All charts show errors per 100 of your moves; "
        f"{period.lower()}s with fewer than {MIN_MOVES_PER_PERIOD} moves are left out."
    )

    c1, c2 = st.columns(2)
    with c1:
        fig = go.Figure()
        blunders = _period_rates(df, None, "is_blunder")
        fig.add_trace(
            go.Scatter(
                x=overall.index, y=overall["rate"], mode="lines+markers", name="Mistakes + blunders",
                line=dict(color=ERROR_COLORS["Mistakes"], width=2), marker=dict(size=6),
                hovertemplate="Mistakes + blunders: %{y:.1f}<extra></extra>",
            )
        )
        fig.add_trace(
            go.Scatter(
                x=blunders.index, y=blunders["rate"], mode="lines+markers", name="Blunders only",
                line=dict(color=ERROR_COLORS["Blunders"], width=2), marker=dict(size=6),
                hovertemplate="Blunders: %{y:.1f}<extra></extra>",
            )
        )
        st.plotly_chart(
            _layout(fig, "Overall error rate", yaxis_title="Per 100 moves", hovermode="x unified", yaxis=dict(rangemode="tozero")),
            width="stretch",
        )
    with c2:
        fig = go.Figure()
        by_phase = _period_rates(df, "phase")
        for phase in PHASES:
            if phase in by_phase:
                fig.add_trace(
                    go.Scatter(
                        x=by_phase.index, y=by_phase[phase], mode="lines+markers", name=phase,
                        line=dict(color=PHASE_COLORS[phase], width=2), marker=dict(size=6),
                        connectgaps=True,
                        hovertemplate=f"{phase}: %{{y:.1f}}<extra></extra>",
                    )
                )
        st.plotly_chart(
            _layout(fig, "Error rate by phase", yaxis_title="Errors per 100 moves", hovermode="x unified", yaxis=dict(rangemode="tozero")),
            width="stretch",
        )

    by_pattern = _period_rates(df, "pattern")
    if not by_pattern.empty:
        ranked = by_pattern.drop(columns="Other", errors="ignore").sum().sort_values(ascending=False)
        visible = set(ranked.index[:4])
        fig = go.Figure()
        for pattern in PATTERNS:
            if pattern not in by_pattern:
                continue
            fig.add_trace(
                go.Scatter(
                    x=by_pattern.index, y=by_pattern[pattern], mode="lines+markers", name=pattern,
                    line=dict(color=PATTERN_COLORS[pattern], width=2), marker=dict(size=6),
                    visible=True if pattern in visible else "legendonly",
                    hovertemplate=f"{pattern}: %{{y:.2f}}<extra></extra>",
                )
            )
        st.plotly_chart(
            _layout(
                fig, "Error rate by pattern (click the legend to show or hide patterns)", height=400,
                yaxis_title="Per 100 moves", hovermode="x unified", yaxis=dict(rangemode="tozero"),
            ),
            width="stretch",
        )
