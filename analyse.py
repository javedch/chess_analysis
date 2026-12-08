"""
analyse.py — Analyse a PGN game string with local Stockfish.

Scores are always from White's perspective:
  positive = White is better, negative = Black is better.

Accuracy uses the Chess.com formula:
  move_accuracy = 103.1668 * exp(-0.04354 * centipawn_loss) - 3.1668
  clamped to [0, 100], averaged across all moves per side.
"""
import math
import shutil

import chess
import chess.engine
import chess.pgn
import io

from config import STOCKFISH_PATH, STOCKFISH_DEPTH

MAX_MATE_PAWNS = 10.0  # centipawn equivalent for mate scores


def _score_to_pawns(score: chess.engine.Score) -> float:
    """
    Convert Stockfish score to pawns, always from White's perspective.
    Positive = White better, negative = Black better.
    """
    pov = score.pov(chess.WHITE)
    if pov.is_mate():
        return MAX_MATE_PAWNS if pov.mate() > 0 else -MAX_MATE_PAWNS
    return round(pov.score() / 100.0, 4)


def _move_accuracy(centipawn_loss: float) -> float:
    """
    Chess.com's per-move accuracy formula.
    centipawn_loss is always >= 0 (how much worse than best, in centipawns).
    """
    raw = 103.1668 * math.exp(-0.04354 * centipawn_loss) - 3.1668
    return round(max(0.0, min(100.0, raw)), 4)


def analyse_game(pgn_text: str, engine: chess.engine.SimpleEngine) -> dict:
    game = chess.pgn.read_game(io.StringIO(pgn_text))
    if game is None:
        raise ValueError("Could not parse PGN")

    headers = dict(game.headers)
    board = game.board()

    move_results = []
    centipawn_scores = []
    white_move_accuracies = []
    black_move_accuracies = []

    for node in game.mainline():
        move = node.move
        fen_before = board.fen()
        turn = board.turn  # side to move BEFORE this move

        # Eval BEFORE move
        info_before = engine.analyse(board, chess.engine.Limit(depth=STOCKFISH_DEPTH))
        score_before = _score_to_pawns(info_before["score"])
        best_move_uci = (
            info_before["pv"][0].uci() if info_before.get("pv") else move.uci()
        )

        board.push(move)

        # Eval AFTER move (still White's perspective — no negation)
        if board.is_checkmate():
            # Stockfish reports a mated position as "mate 0", which carries no sign and
            # would read as the mover losing. The mover just won.
            score_after = MAX_MATE_PAWNS if turn == chess.WHITE else -MAX_MATE_PAWNS
        else:
            info_after = engine.analyse(board, chess.engine.Limit(depth=STOCKFISH_DEPTH))
            score_after = _score_to_pawns(info_after["score"])

        # Penalty in pawns — always >= 0, from the moving side's perspective
        if turn == chess.WHITE:
            penalty_pawns = max(0.0, round(score_before - score_after, 4))
        else:
            penalty_pawns = max(0.0, round(score_after - score_before, 4))

        # Convert penalty to centipawns for accuracy formula
        penalty_cp = round(penalty_pawns * 100, 2)
        move_acc = _move_accuracy(penalty_cp)

        if turn == chess.WHITE:
            white_move_accuracies.append(move_acc)
        else:
            black_move_accuracies.append(move_acc)

        move_results.append({
            "side": "white" if turn == chess.WHITE else "black",
            "fen_before": fen_before,
            "move": move.uci(),
            "engine_best_move": best_move_uci,
            "score_before": score_before,
            "score_after": score_after,
            "penalty": penalty_pawns,
            "move_accuracy": move_acc,
        })
        centipawn_scores.append(score_after)

    def avg(lst):
        return round(sum(lst) / len(lst), 2) if lst else 0.0

    white_acc = avg(white_move_accuracies)
    black_acc = avg(black_move_accuracies)

    return {
        "game_url": headers.get("Link", headers.get("Site", "")),
        "date_played": headers.get("Date", "").replace(".", "-"),
        "white": headers.get("White", ""),
        "black": headers.get("Black", ""),
        "result": headers.get("Result", ""),
        "time_control": headers.get("TimeControl", ""),
        "moves": move_results,
        "accuracy": {
            "white": white_acc,
            "black": black_acc,
        },
        "centipawn_scores": centipawn_scores,
    }


def open_engine() -> chess.engine.SimpleEngine:
    path = STOCKFISH_PATH or shutil.which("stockfish")
    if not path:
        raise FileNotFoundError(
            "Stockfish binary not found. Set STOCKFISH_PATH in config.py or install Stockfish on PATH."
        )
    return chess.engine.SimpleEngine.popen_uci(path)