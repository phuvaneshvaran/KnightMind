"""A small educational chess engine (not a replacement for Stockfish)."""
from time import monotonic
import chess

MATE_SCORE = 100_000
INF = 1_000_000
VALUES = {chess.PAWN: 100, chess.KNIGHT: 320, chess.BISHOP: 335,
          chess.ROOK: 500, chess.QUEEN: 900, chess.KING: 0}


class SearchTimeout(Exception):
    pass


class CustomChessEngine:
    """Negamax + alpha-beta, iterative deepening, TT, move ordering and quiescence."""
    def __init__(self):
        self.tt = {}
        self.nodes = 0
        self.deadline = 0.0
        self.killers = {}
        self.history = {}
        self.best_completed_depth = 0

    def choose_move(self, board, max_depth=5, time_limit=4.0):
        if board.is_game_over(claim_draw=True):
            return None, 0
        self.tt.clear()
        self.killers.clear()
        self.history.clear()
        self.nodes = 0
        self.deadline = monotonic() + max(0.1, float(time_limit))
        self.best_completed_depth = 0
        best_move = next(iter(board.legal_moves), None)
        for depth in range(1, max(1, int(max_depth)) + 1):
            try:
                score, move = self._root(board, depth)
                if move is not None:
                    best_move = move
                    self.best_completed_depth = depth
            except SearchTimeout:
                break
        return best_move, self.nodes

    def _check_time(self):
        if monotonic() >= self.deadline:
            raise SearchTimeout

    def _root(self, board, depth):
        self._check_time()
        alpha, beta = -INF, INF
        best, best_move = -INF, None
        moves = self._ordered_moves(board, 0)
        for move in moves:
            self._check_time()
            board.push(move)
            score = -self._negamax(board, depth - 1, -beta, -alpha, 1)
            board.pop()
            if score > best:
                best, best_move = score, move
            alpha = max(alpha, score)
        return best, best_move

    def _negamax(self, board, depth, alpha, beta, ply):
        self.nodes += 1
        if self.nodes % 256 == 0:
            self._check_time()
        if board.is_checkmate():
            return -MATE_SCORE + ply
        if board.is_stalemate() or board.is_insufficient_material() or board.can_claim_draw():
            return 0
        if depth <= 0:
            return self._quiescence(board, alpha, beta, ply)

        original_alpha, original_beta = alpha, beta
        key = (board._transposition_key(), board.halfmove_clock)
        entry = self.tt.get(key)
        if entry and entry[0] >= depth:
            _, value, flag, _ = entry
            if flag == "EXACT":
                return value
            if flag == "LOWER":
                alpha = max(alpha, value)
            elif flag == "UPPER":
                beta = min(beta, value)
            if alpha >= beta:
                return value

        best = -INF
        best_move = None
        tt_move = entry[3] if entry else None
        for move in self._ordered_moves(board, ply, tt_move):
            board.push(move)
            score = -self._negamax(board, depth - 1, -beta, -alpha, ply + 1)
            board.pop()
            if score > best:
                best = score
                best_move = move
            if score > alpha:
                alpha = score
            if alpha >= beta:
                if not board.is_capture(move):
                    killers = self.killers.setdefault(ply, [])
                    if move not in killers:
                        killers.insert(0, move)
                        del killers[2:]
                    hist_key = (board.turn, move.from_square, move.to_square)
                    self.history[hist_key] = self.history.get(hist_key, 0) + depth * depth
                break
        flag = "UPPER" if best <= original_alpha else "LOWER" if best >= original_beta else "EXACT"
        self.tt[key] = (depth, best, flag, best_move)
        return best

    def _quiescence(self, board, alpha, beta, ply):
        self.nodes += 1
        if ply >= 32:
            return self._evaluate(board)
        if self.nodes % 256 == 0:
            self._check_time()
        if board.is_checkmate():
            return -MATE_SCORE + ply
        if board.is_stalemate() or board.is_insufficient_material() or board.can_claim_draw():
            return 0
        in_check = board.is_check()
        if not in_check:
            stand_pat = self._evaluate(board)
            if stand_pat >= beta:
                return beta
            alpha = max(alpha, stand_pat)
            moves = [m for m in self._ordered_moves(board, ply) if board.is_capture(m) or m.promotion]
        else:
            # In check, every legal evasion must be considered; stand-pat is illegal.
            moves = self._ordered_moves(board, ply)
        for move in moves:
            self._check_time()
            board.push(move)
            score = -self._quiescence(board, -beta, -alpha, ply + 1)
            board.pop()
            if score >= beta:
                return beta
            alpha = max(alpha, score)
        return alpha

    def _ordered_moves(self, board, ply, tt_move=None):
        moves = list(board.legal_moves)
        killers = self.killers.get(ply, [])
        def score(move):
            if move == tt_move:
                return 10_000_000
            value = 0
            if board.is_capture(move):
                victim = board.piece_at(move.to_square)
                if board.is_en_passant(move):
                    victim_value = VALUES[chess.PAWN]
                else:
                    victim_value = VALUES[victim.piece_type] if victim else 0
                attacker = board.piece_at(move.from_square)
                attacker_value = VALUES[attacker.piece_type] if attacker else 0
                value += 1_000_000 + 10 * victim_value - attacker_value
            if move.promotion:
                value += 900_000 + VALUES[move.promotion]
            if move in killers:
                value += 800_000 - killers.index(move) * 100
            value += self.history.get((board.turn, move.from_square, move.to_square), 0)
            return value
        return sorted(moves, key=score, reverse=True)

    def _evaluate(self, board):
        if board.is_checkmate():
            return -MATE_SCORE
        score = 0
        for square, piece in board.piece_map().items():
            value = VALUES[piece.piece_type]
            file_idx, rank_idx = chess.square_file(square), chess.square_rank(square)
            relative_rank = rank_idx if piece.color == chess.WHITE else 7 - rank_idx
            center = abs(3.5 - file_idx) + abs(3.5 - rank_idx)
            positional = 0
            if piece.piece_type in (chess.KNIGHT, chess.BISHOP):
                positional += int(14 - center * 3)
            elif piece.piece_type == chess.PAWN:
                positional += relative_rank * 7
            elif piece.piece_type == chess.KING and board.fullmove_number < 30:
                positional -= int(center * 2)
            score += (value + positional) * (1 if piece.color == chess.WHITE else -1)
        return score if board.turn == chess.WHITE else -score
