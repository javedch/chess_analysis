"""chessboard.py — SVG board rendering shared by the move inspector and puzzles."""
import base64

import chess
import chess.svg


def render_svg_board(
    fen: str,
    orientation: str = "white",
    last_move: chess.Move = None,
    arrows: list | None = None,
    fill: dict | None = None,
) -> str:
    """Render a clean SVG chessboard from FEN notation."""
    board = chess.Board(fen)
    flipped = orientation == "black"
    svg_data = chess.svg.board(
        board=board,
        flipped=flipped,
        lastmove=last_move,
        arrows=arrows or [],
        fill=fill or {},
        size=400,
    )
    b64 = base64.b64encode(svg_data.encode("utf-8")).decode("utf-8")
    return (
        f'<img src="data:image/svg+xml;base64,{b64}" '
        f'style="width:100%; max-width:400px; display:block; margin:auto;" />'
    )


def lichess_analysis_url(fen: str, orientation: str = "white") -> str:
    """Link that opens `fen` on the Lichess analysis board (with its engine)."""
    return f"https://lichess.org/analysis/standard/{fen.replace(' ', '_')}?color={orientation}"
