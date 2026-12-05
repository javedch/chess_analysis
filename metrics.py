"""
metrics.py — Shared move-quality maths and blunder-pattern detection.

Used by db.py (to precompute error tags) and dashboard.py (for display).
Scores are in pawns; mate scores are stored as +/-10 by analyse.py.
"""
import chess
import numpy as np

MATE_PAWNS = 10.0

# Move classification by drop in win probability (same thresholds as Lichess)
SEVERITY_THRESHOLDS = [("blunder", 30.0), ("mistake", 20.0), ("inaccuracy", 10.0)]

PIECE_VALUES = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 100}

# Blunder patterns, most specific first. Descriptions are shown in the dashboard.
PATTERNS = {
    "Allowed mate": "After your move the opponent had a forced mate.",
    "Missed mate": "You had a forced mate and played something else.",
    "Hung a piece": "Your move left a piece (knight or bigger) where it could be taken for free or by a cheaper piece.",
    "Ignored a threat": "A piece of yours was already under attack, and your move didn't save it.",
    "Missed winning material": "The best move won a piece that was free to take.",
    "Missed check/capture": "The best move was a forcing check or capture that you didn't play.",
    "Other": "A quieter or deeper mistake: positional, or a tactic several moves deep.",
}


def win_percent(pawns):
    """Winning chances (0-100) for the side whose perspective `pawns` is in (Lichess model).
    Works on scalars and numpy arrays."""
    cp = np.clip(np.asarray(pawns, dtype=float) * 100.0, -1000.0, 1000.0)
    return 50.0 + 50.0 * (2.0 / (1.0 + np.exp(-0.00368208 * cp)) - 1.0)


def classify_move(win_loss: float) -> str | None:
    for label, threshold in SEVERITY_THRESHOLDS:
        if win_loss >= threshold:
            return label
    return None


def _en_prise(board: chess.Board, square: chess.Square) -> bool:
    """True if the piece on `square` can be won: attacked and undefended, or attacked by a cheaper piece."""
    piece = board.piece_at(square)
    if piece is None:
        return False
    attackers = board.attackers(not piece.color, square)
    if not attackers:
        return False
    if not board.attackers(piece.color, square):
        return True
    cheapest = min(PIECE_VALUES[board.piece_type_at(sq)] for sq in attackers)
    return cheapest < PIECE_VALUES[piece.piece_type]


def _hanging_pieces(board: chess.Board, color: chess.Color) -> set[chess.Square]:
    """Squares of `color`'s pieces worth 3+ that are en prise."""
    return {
        sq
        for sq, piece in board.piece_map().items()
        if piece.color == color and 3 <= PIECE_VALUES[piece.piece_type] < 100 and _en_prise(board, sq)
    }


def tag_error(fen_before: str, move_uci: str, best_uci: str | None, mover_before: float, mover_after: float) -> str:
    """
    Label a mistake with a simple, explainable pattern.
    mover_before / mover_after: evals (pawns) from the moving side's perspective.
    """
    if mover_after <= -MATE_PAWNS:
        return "Allowed mate"
    if mover_before >= MATE_PAWNS and mover_after < MATE_PAWNS:
        return "Missed mate"

    board = chess.Board(fen_before)
    me = board.turn
    move = chess.Move.from_uci(move_uci)
    hanging_before = _hanging_pieces(board, me)

    after = board.copy(stack=False)
    after.push(move)
    hanging_after = _hanging_pieces(after, me)
    if hanging_after:
        if move.to_square not in hanging_after and hanging_after & hanging_before:
            return "Ignored a threat"  # it was already attacked and still is
        return "Hung a piece"  # moved onto an attacked square, or removed a defender

    if best_uci:
        best = chess.Move.from_uci(best_uci)
        if board.is_legal(best):
            if board.is_capture(best):
                target = board.piece_at(best.to_square)
                if target and PIECE_VALUES[target.piece_type] >= 3 and _en_prise(board, best.to_square):
                    return "Missed winning material"
            if board.is_capture(best) or board.gives_check(best):
                return "Missed check/capture"
    return "Other"
