from __future__ import annotations
import html, io, json, os, re, sys, urllib.request, zipfile, queue, threading, time
from pathlib import Path

import chess
import chess.pgn
from PySide6.QtCore import Qt, QThread, Signal, QSize, QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPainterPath
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton,
    QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem, QTextEdit, QInputDialog, QCheckBox,
    QVBoxLayout, QWidget, QHeaderView, QListWidget, QSizePolicy, QFrame, QScrollArea
)

from engine import CustomChessEngine
from stockfish_engine import StockfishEngine
from opening_db import identify_opening, OPENING_CATALOG

ROOT = Path(__file__).resolve().parents[1]
CONFIG_FILE = ROOT / "config.json"
# Use the solid chess-glyph shapes for BOTH sides. Their appearance is then
# controlled entirely by the paint fill below (not by Unicode's hollow/solid
# white-vs-black glyph designs).
PIECES = {
    "K": "♚", "Q": "♛", "R": "♜", "B": "♝", "N": "♞", "P": "♟",
    "k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟",
}


def read_config():
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


class ChessBoard(QWidget):
    """Responsive, square chessboard with reliable Qt text rendering and mouse input."""
    move_played = Signal(str)
    premove_requested = Signal(str)

    # Familiar green-and-cream board palette inspired by common online chess boards.
    LIGHT = QColor("#F0D9B5")
    DARK = QColor("#B58863")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.board = chess.Board()
        self.selected = None
        self.targets = set()
        self.flipped = False
        self.input_enabled = True
        self.best_move = None
        self.last_move = None
        self.hover_square = None
        self.drag_pos = None
        self.dragging = False
        self.free_mode = False
        self.local_two_player = False
        self.human_color = chess.WHITE
        self.premove_enabled = True
        self.edit_position = False
        self.edit_piece = chess.Piece(chess.QUEEN, chess.WHITE)
        self.eval_cp = 0
        self.setMouseTracking(True)
        self.setMinimumSize(360, 360)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def sizeHint(self):
        return QSize(560, 560)

    def _geometry(self):
        # Reserve a dedicated strip on the right for the evaluation bar and
        # its score label. Without this space the bar was painted outside the
        # widget's bounds and Qt clipped it completely.
        eval_space = 24
        side = max(1, min(self.width() - eval_space, self.height()))
        group_width = side + eval_space
        left = max(0, (self.width() - group_width) / 2)
        top = (self.height() - side) / 2
        return left, top, side, side / 8

    def _square_at(self, x, y):
        left, top, side, cell = self._geometry()
        x -= left
        y -= top
        if x < 0 or y < 0 or x >= side or y >= side:
            return None
        col, row = int(x / cell), int(y / cell)
        file_idx, rank_idx = (7 - col, row) if self.flipped else (col, 7 - row)
        return chess.square(file_idx, rank_idx)

    def _legal_targets(self, square):
        if square is None:
            return set()
        if self.free_mode:
            return set(chess.SQUARES) - {square}
        piece = self.board.piece_at(square)
        if not self.local_two_player and piece and piece.color == self.human_color and self.board.turn != self.human_color and self.premove_enabled:
            return set(chess.SQUARES) - {square}
        return {m.to_square for m in self.board.legal_moves if m.from_square == square}

    def _complete_move(self, from_square, to_square):
        if from_square == to_square:
            return False
        if not self.free_mode and self.premove_enabled and self.board.turn != self.human_color:
            piece = self.board.piece_at(from_square)
            if piece and piece.color == self.human_color:
                promotion = chess.QUEEN if piece.piece_type == chess.PAWN and chess.square_rank(to_square) in (0, 7) else None
                self.premove_requested.emit(chess.Move(from_square, to_square, promotion=promotion).uci())
                self.clear_selection()
                return True
        if self.free_mode:
            piece = self.board.piece_at(from_square)
            if piece is None:
                return False
            # In free study mode, allow a piece to capture an opposing piece,
            # but never let a drag/click silently overwrite a friendly piece.
            # This protects against accidental same-colour drops.
            destination_piece = self.board.piece_at(to_square)
            if destination_piece is not None and destination_piece.color == piece.color:
                self.clear_selection()
                return False
            self.board.remove_piece_at(from_square)
            self.board.set_piece_at(to_square, piece)
            self.last_move = None
            self.board.clear_stack()
            self.clear_selection()
            return True
        candidates = [m for m in self.board.legal_moves if m.from_square == from_square and m.to_square == to_square]
        if not candidates:
            return False
        move = candidates[0]
        if move.promotion:
            choices = ["Queen", "Rook", "Bishop", "Knight"]
            choice, ok = QInputDialog.getItem(self, "Pawn promotion", "Promote pawn to:", choices, 0, False)
            if not ok:
                return False
            piece_type = {"Queen": chess.QUEEN, "Rook": chess.ROOK, "Bishop": chess.BISHOP, "Knight": chess.KNIGHT}[choice]
            move = next(m for m in candidates if m.promotion == piece_type)
        san = self.board.san(move)
        self.board.push(move)
        self.last_move = move
        self.clear_selection()
        self.move_played.emit(san)
        return True

    def mousePressEvent(self, event):
        # Position editor: left-click places the selected piece; right-click removes.
        if self.edit_position:
            square = self._square_at(event.position().x(), event.position().y())
            if square is None:
                return
            if event.button() == Qt.MouseButton.RightButton:
                self.board.remove_piece_at(square)
            elif event.button() == Qt.MouseButton.LeftButton:
                self.board.set_piece_at(square, self.edit_piece)
            else:
                return
            self.board.clear_stack()
            self.last_move = None
            self.best_move = None
            self.clear_selection()
            self.update()
            return
        if not self.free_mode and self.board.is_game_over():
            return
        if not self.free_mode and not self.local_two_player and (not self.input_enabled and self.board.turn == self.human_color):
            return
        if not self.free_mode and not self.local_two_player and self.board.turn != self.human_color and not self.premove_enabled:
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        square = self._square_at(event.position().x(), event.position().y())
        if square is None:
            return
        if self.selected is not None and (
            (self.free_mode and square != self.selected) or square in self.targets
        ):
            self._complete_move(self.selected, square)
            return
        piece = self.board.piece_at(square)
        if piece and (self.free_mode or self.local_two_player or piece.color == self.human_color):
            self.selected = square
            self.targets = set() if self.free_mode else self._legal_targets(square)
            self.drag_pos = event.position().toPoint()
            self.dragging = False
        else:
            self.clear_selection()
        self.update()

    def mouseMoveEvent(self, event):
        square = self._square_at(event.position().x(), event.position().y())
        if self.selected is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.dragging = True
            self.drag_pos = event.position().toPoint()
        elif self.selected is None:
            self.hover_square = square
            piece = self.board.piece_at(square) if square is not None else None
            allowed = piece and (self.free_mode or self.local_two_player or piece.color == self.human_color)
            self.targets = self._legal_targets(square) if allowed and self.input_enabled and not self.free_mode else set()
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.selected is None:
            return
        square = self._square_at(event.position().x(), event.position().y())
        if square is not None and (
            (self.free_mode and square != self.selected) or square in self._legal_targets(self.selected)
        ):
            self._complete_move(self.selected, square)
        else:
            self.dragging = False
            self.drag_pos = None
            self.update()

    def leaveEvent(self, event):
        self.hover_square = None
        if self.selected is None:
            self.targets = set()
        self.update()
        super().leaveEvent(event)

    def clear_selection(self):
        self.selected = None
        self.targets = set()
        self.dragging = False
        self.drag_pos = None
        self.update()

    def refresh(self):
        self.clear_selection()
        self.last_move = self.board.peek() if self.board.move_stack else None
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.fillRect(self.rect(), QColor("#080D18"))
        left, top, side, cell = self._geometry()

        # Draw all 64 squares first, so the board remains visible even if a font is missing.
        for row in range(8):
            for col in range(8):
                file_idx, rank_idx = (7 - col, row) if self.flipped else (col, 7 - row)
                square = chess.square(file_idx, rank_idx)
                rect = QRectF(left + col * cell, top + row * cell, cell + 0.5, cell + 0.5)
                painter.fillRect(rect, self.LIGHT if (row + col) % 2 == 0 else self.DARK)
                if self.last_move and square in (self.last_move.from_square, self.last_move.to_square):
                    painter.fillRect(rect, QColor(70, 145, 230, 100))
                if square == self.selected:
                    painter.fillRect(rect, QColor(246, 230, 80, 150))
                elif square in self.targets:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(20, 25, 35, 115))
                    painter.drawEllipse(QRectF(rect.center().x()-cell*.11, rect.center().y()-cell*.11, cell*.22, cell*.22))
                    painter.setBrush(Qt.BrushStyle.NoBrush)

        # Draw chess-piece glyphs as vector paths so their contrasting fill and outline
        # remain visible on both light and dark squares on Windows.
        piece_font = QFont("Segoe UI Symbol")
        piece_font.setPixelSize(max(28, int(cell * 0.82)))
        piece_font.setWeight(QFont.Weight.Bold)

        def draw_piece(piece, rect):
            glyph_path = QPainterPath()
            glyph_path.addText(0, 0, piece_font, PIECES[piece.symbol()])
            bounds = glyph_path.boundingRect()
            painter.save()
            painter.translate(rect.center().x() - bounds.center().x(),
                              rect.center().y() - bounds.center().y())
            # User-requested solid monochrome pieces: absolutely no outline.
            # Keep the glyph itself bold and large so its silhouette remains clear.
            fill = QColor("#FFFFFF") if piece.color == chess.WHITE else QColor("#000000")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawPath(glyph_path)
            painter.restore()

        for square, piece in self.board.piece_map().items():
            if self.dragging and square == self.selected:
                continue
            file_idx, rank_idx = chess.square_file(square), chess.square_rank(square)
            col, row = (7-file_idx, rank_idx) if self.flipped else (file_idx, 7-rank_idx)
            rect = QRectF(left + col*cell, top + row*cell, cell, cell)
            draw_piece(piece, rect)

        if self.dragging and self.selected is not None and self.drag_pos is not None:
            piece = self.board.piece_at(self.selected)
            if piece:
                drag_rect = QRectF(self.drag_pos.x()-cell*.5, self.drag_pos.y()-cell*.5, cell, cell)
                draw_piece(piece, drag_rect)

        # Chessboard coordinates: file letters (a-h) along the bottom and
        # rank numbers (1-8) along the left, matching the current orientation.
        # Labels sit in the square corners so they do not change board geometry.
        coord_font = QFont("Segoe UI", max(8, int(cell * 0.13)), QFont.Weight.Bold)
        painter.setFont(coord_font)
        for row in range(8):
            for col in range(8):
                file_idx, rank_idx = (7 - col, row) if self.flipped else (col, 7 - row)
                is_light = (row + col) % 2 == 0
                coord_color = QColor("#F0D9B5") if not is_light else QColor("#B58863")
                painter.setPen(coord_color)
                square_rect = QRectF(left + col * cell, top + row * cell, cell, cell)
                # Bottom edge of the displayed board: a-h (or h-a when flipped).
                if row == 7:
                    painter.drawText(
                        QRectF(square_rect.left() + 3, square_rect.bottom() - max(15, cell * .24), cell - 5, max(13, cell * .22)),
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
                        chess.FILE_NAMES[file_idx],
                    )
                # Left edge of the displayed board: 1-8 (or 8-1 when flipped).
                if col == 0:
                    painter.drawText(
                        QRectF(square_rect.left() + 3, square_rect.top() + 1, cell * .22, max(13, cell * .22)),
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                        str(rank_idx + 1),
                    )

        if self.best_move:
            def center(sq):
                f, r = chess.square_file(sq), chess.square_rank(sq)
                col, row = (7-f, r) if self.flipped else (f, 7-r)
                return QPointF(left+(col+.5)*cell, top+(row+.5)*cell)
            painter.setPen(QPen(QColor(25, 105, 210, 225), max(4, int(cell*.075)), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(center(self.best_move.from_square), center(self.best_move.to_square))
        painter.setPen(QPen(QColor("#0A1728"), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(left, top, side, side))
        # Compact evaluation bar: white advantage fills upward, black downward.
        bar_x = left + side + 6
        bar_w = 12
        bar_rect = QRectF(bar_x, top, bar_w, side)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#171B24")); painter.drawRoundedRect(bar_rect, 5, 5)
        # Map centipawns to a bounded white-win probability for display.
        import math
        white_share = 1.0 / (1.0 + math.exp(-max(-800, min(800, self.eval_cp)) / 220.0))
        white_h = side * white_share
        painter.setBrush(QColor("#F4F4F4")); painter.drawRoundedRect(QRectF(bar_x, top + side - white_h, bar_w, white_h), 5, 5)
        painter.setPen(QColor("#AFC1D8")); painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        painter.drawText(QRectF(bar_x - 8, top + side + 2, bar_w + 16, 18), Qt.AlignmentFlag.AlignHCenter, f"{self.eval_cp/100:+.1f}")
        painter.end()


class PlayWorker(QThread):
    move_ready = Signal(str, str, int)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(self, board, engine_name, depth, seconds, skill=10):
        super().__init__()
        self.position = board.copy(stack=True)
        self.engine_name = engine_name
        self.depth = depth
        self.seconds = seconds
        self.skill = skill

    def run(self):
        sf = None
        try:
            if self.engine_name == "Stockfish":
                sf = StockfishEngine(progress=self.progress.emit, skill_level=self.skill)
                move = sf.choose_move(self.position, self.seconds)
                try:
                    info = sf.analyse(self.position, 0.15)
                    score = info["score"].white().score(mate_score=10000) or 0
                except Exception:
                    score = 0
                description = "Stockfish"
            else:
                engine = CustomChessEngine()
                move, nodes = engine.choose_move(self.position, self.depth, self.seconds)
                score = 0
                description = f"KnightMind engine • depth {engine.best_completed_depth} • {nodes:,} nodes"
            if move is None:
                raise RuntimeError("The engine did not return a move. The position may already be over.")
            self.move_ready.emit(move.uci(), description, score)
        except Exception as exc:
            self.failed.emit(f"Engine could not move: {exc}")
        finally:
            if sf:
                sf.close()


class PositionAnalysisWorker(QThread):
    completed = Signal(str)
    failed = Signal(str)
    status = Signal(str)
    evaluation_ready = Signal(int)

    def __init__(self, board, seconds=1.2, analyse_worst=False):
        super().__init__()
        self.position = board.copy(stack=True)
        self.seconds = seconds
        self.analyse_worst = bool(analyse_worst)

    def run(self):
        engine = None
        try:
            if not self.position.is_valid():
                status = self.position.status()
                problems = []
                if status & chess.STATUS_NO_WHITE_KING: problems.append("missing White king")
                if status & chess.STATUS_NO_BLACK_KING: problems.append("missing Black king")
                if status & chess.STATUS_TOO_MANY_KINGS: problems.append("too many kings")
                if status & chess.STATUS_TOO_MANY_WHITE_PAWNS: problems.append("too many White pawns")
                if status & chess.STATUS_TOO_MANY_BLACK_PAWNS: problems.append("too many Black pawns")
                if status & chess.STATUS_PAWNS_ON_BACKRANK: problems.append("pawn on a back rank")
                detail = ", ".join(problems) if problems else str(status)
                raise ValueError(f"This setup is not a legal chess position ({detail}). Add one king per side and correct the piece placement before analysis.")
            self.status.emit("Stockfish is analysing the current board position…")
            engine = StockfishEngine(threads=2, hash_mb=256, skill_level=20)
            legal_count = self.position.legal_moves.count()
            # MultiPV ranks all legal root moves from best to worst for the mover.
            raw_info = engine.analyse(
                self.position, self.seconds,
                multipv=max(1, legal_count) if self.analyse_worst else 1,
            )
            if self.analyse_worst:
                if not isinstance(raw_info, list) or not raw_info:
                    raise RuntimeError("Stockfish did not return ranked candidate moves for worst-move analysis.")
                info = raw_info[0]
                worst_info = raw_info[-1]
            else:
                info = raw_info
                worst_info = None
            pv = info.get("pv", [])
            if not pv:
                raise RuntimeError("Stockfish did not return a principal variation for this position.")
            line_board = self.position.copy(stack=False)
            san_line = []
            for move in pv[:8]:
                if move not in line_board.legal_moves:
                    break
                san_line.append(line_board.san(move))
                line_board.push(move)
            best = self.position.san(pv[0])
            score_obj = info.get("score")
            score = score_obj.white().score(mate_score=10000) if score_obj else None
            if score is not None:
                # The board evaluation bar uses centipawns from White's perspective.
                self.evaluation_ready.emit(int(score))
            if score is None:
                score_text = "mate score / unavailable"
            else:
                score_text = f"{score / 100:+.2f} (White perspective)"
            depth = info.get("depth", "?")
            side = "White" if self.position.turn else "Black"
            text = (
                f"Position: {self.position.fen()}\n"
                f"Side to move: {side}\n"
                f"Stockfish top move: {best}\n"
                f"Evaluation: {score_text}\n"
                f"Depth: {depth}\n"
                f"Principal variation: {' '.join(san_line)}"
            )
            if worst_info is not None:
                worst_pv = worst_info.get("pv", [])
                if not worst_pv:
                    raise RuntimeError("Stockfish did not return a worst-ranked legal move.")
                worst_san = self.position.san(worst_pv[0])
                text += (
                    f"\nStockfish worst move: {worst_san}"
                    f"\nWorst move candidates ranked: {len(raw_info)} of {legal_count} legal moves"
                )
            self.completed.emit(text)
        except Exception as exc:
            self.failed.emit(f"Stockfish position analysis failed: {exc}")
        finally:
            if engine:
                engine.close()


class PgnWorker(QThread):
    progress = Signal(int, str)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, pgn_text, seconds):
        super().__init__()
        self.pgn_text, self.seconds = pgn_text, seconds

    @staticmethod
    def score_cp(info, pov):
        score = info["score"].pov(pov)
        return score.score(mate_score=10000)

    def run(self):
        sf = None
        try:
            game = chess.pgn.read_game(io.StringIO(self.pgn_text))
            if game is None:
                raise ValueError("No valid PGN found. Paste a complete game or load a .pgn file.")
            if game.errors:
                raise ValueError("PGN parsing issue: " + "; ".join(map(str, game.errors)))
            moves = list(game.mainline_moves())
            if not moves:
                raise ValueError("The PGN contains no moves.")
            sf = StockfishEngine(progress=lambda message: self.progress.emit(0, message))
            board = game.board()
            rows = []
            for index, move in enumerate(moves, 1):
                mover = board.turn
                san = board.san(move)
                before_info = sf.analyse(board, self.seconds)
                before = self.score_cp(before_info, mover)
                best_pv = before_info.get("pv", [])
                best_move = best_pv[0] if best_pv else None
                best_san = board.san(best_move) if best_move in board.legal_moves else "—"
                pv_board = board.copy()
                pv_san = []
                for pv_move in best_pv[:8]:
                    if pv_move not in pv_board.legal_moves:
                        break
                    pv_san.append(pv_board.san(pv_move))
                    pv_board.push(pv_move)
                best_line = " ".join(pv_san) if pv_san else "—"
                before_fen = board.fen()
                board.push(move)
                after = self.score_cp(sf.analyse(board, self.seconds), mover)
                loss = max(0, (before or 0) - (after or 0))
                moved_piece = chess.Board(before_fen).piece_at(move.from_square)
                is_sacrifice = bool(moved_piece and moved_piece.piece_type != chess.PAWN and board.is_attacked_by(not mover, move.to_square))
                if loss >= 300:
                    label = "Blunder"
                elif loss >= 100:
                    label = "Mistake"
                elif loss >= 50:
                    label = "Inaccuracy"
                elif is_sacrifice and loss <= 10:
                    label = "Brilliant? (heuristic)"
                elif loss <= 5:
                    label = "Great"
                elif loss <= 10:
                    label = "Best"
                elif loss <= 20:
                    label = "Excellent"
                else:
                    label = "Good"
                rows.append({"move": index, "side": "White" if mover else "Black", "san": san,
                             "loss": loss, "label": label, "fen": board.fen(), "before_fen": before_fen,
                             "best_move": best_san, "best_line": best_line,
                             "best_uci": best_move.uci() if best_move else "", "eval_before": before})
                self.progress.emit(int(index * 100 / len(moves)), f"Analysing {index}/{len(moves)}: {san}")
            self.completed.emit({"headers": dict(game.headers), "rows": rows, "total": len(moves)})
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if sf:
                sf.close()


class AccountWorker(QThread):
    completed = Signal(object)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(self, username, month_count):
        super().__init__()
        self.username, self.month_count = username.strip(), month_count

    @staticmethod
    def get_json(url):
        request = urllib.request.Request(url, headers={"User-Agent": "KnightMind-Chess-Coach/2.0"})
        with urllib.request.urlopen(request, timeout=25) as response:
            return json.loads(response.read().decode("utf-8"))

    def run(self):
        try:
            self.progress.emit("Fetching public Chess.com profile…")
            profile = self.get_json(f"https://api.chess.com/pub/player/{self.username}")
            archives = self.get_json(f"https://api.chess.com/pub/player/{self.username}/games/archives").get("archives", [])
            selected = archives[-self.month_count:] if self.month_count else archives
            games = []
            for index, url in enumerate(selected, 1):
                self.progress.emit(f"Reading archive {index}/{len(selected)}…")
                games.extend(self.get_json(url).get("games", []))
            wins = losses = draws = white = black = 0
            ratings = []
            uname = self.username.casefold()
            for game in games:
                w, b = game.get("white", {}), game.get("black", {})
                is_white = w.get("username", "").casefold() == uname
                is_black = b.get("username", "").casefold() == uname
                if not (is_white or is_black):
                    continue
                me = w if is_white else b
                white += int(is_white)
                black += int(is_black)
                try:
                    ratings.append(int(me.get("rating", 0)))
                except (ValueError, TypeError):
                    pass
                result = me.get("result", "")
                if result == "win":
                    wins += 1
                elif result in {"agreed", "repetition", "stalemate", "insufficient", "50move", "timevsinsufficient", "draw"}:
                    draws += 1
                elif result:
                    losses += 1
            total = wins + losses + draws
            self.completed.emit({"username": profile.get("username", self.username), "name": profile.get("name", ""),
                                 "url": profile.get("url", ""), "games": total, "wins": wins, "losses": losses,
                                 "draws": draws, "win_rate": round(wins * 100 / total, 1) if total else 0,
                                 "average_rating": round(sum(ratings) / len(ratings)) if ratings else "N/A",
                                 "white": white, "black": black, "archives": len(selected)})
        except Exception as exc:
            self.failed.emit(str(exc))


# Lightweight local gate: unrelated questions are rejected before either AI model
# is called. This is intentionally conservative and can be expanded with chess terms.
_CHESS_TOPIC_TERMS = (
    "chess", "board", "piece", "pieces", "pawn", "knight", "bishop", "rook", "queen", "king",
    "castle", "castling", "check", "checkmate", "stalemate", "draw", "mate", "promotion",
    "en passant", "fork", "pin", "skewer", "discovered attack", "double attack", "zugzwang",
    "opening", "variation", "gambit", "defence", "defense", "middlegame", "middle game", "endgame",
    "end game", "tactic", "tactics", "strategy", "positional", "sacrifice", "blunder", "mistake",
    "best move", "legal move", "move", "moves", "fen", "pgn", "notation", "elo", "rating",
    "stockfish", "lichess", "chess.com", "sicilian", "italian game", "ruy lopez", "french defence",
    "french defense", "caro-kann", "queen's gambit", "king's indian", "fianchetto", "tempo",
    "development", "center", "centre", "file", "rank", "diagonal", "square", "squares",
    "white", "black", "opponent", "attacking", "defending", "threat", "threaten", "material",
    "evaluation", "variation", "principal line", "calculate", "calculation", "checkmate pattern"
)

def is_chess_question(text: str, has_game_context: bool = False) -> bool:
    """Reject unrelated prompts, but accept short follow-ups during a recorded game."""
    q = " ".join((text or "").lower().strip().split())
    if not q:
        return False
    if any(term in q for term in _CHESS_TOPIC_TERMS):
        return True
    # Natural conversational follow-ups inherit the immediately available board context.
    # Keep this whitelist narrow so ordinary unrelated questions are still rejected.
    if has_game_context and q.rstrip("?.! ") in {
        "now", "and now", "what now", "then", "and then", "why", "is it good",
        "was that good", "what about that", "what does that mean", "explain",
        "explain that", "what next", "what should i do", "how about now"
    }:
        return True
    # SAN examples: bxc6, dxc6, Nf3, Bxe5, O-O, e8=Q, R1xd5.
    return bool(re.search(r"(?<![a-z0-9])(?:[KQRBN]?[a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?|O-O(?:-O)?)(?:[+#?!]*)?(?![a-z0-9])", text or "", re.IGNORECASE))


def question_uses_move_notation(text: str) -> bool:
    """Detect questions comparing or asking about concrete SAN moves."""
    return bool(re.search(r"(?<![a-z0-9])(?:[KQRBN]?[a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?|O-O(?:-O)?)(?:[+#?!]*)?(?![a-z0-9])", text or "", re.IGNORECASE))


_LOCAL_CHAT_MODEL = None


class ChessChatWorker(QThread):
    completed = Signal(str)
    failed = Signal(str)
    status = Signal(str)

    # Chess-specific fine-tune. This model is designed to polish verified chess facts;
    # it must be paired with deterministic board facts and Stockfish for tactical claims.
    MODEL_URL = (
        "https://huggingface.co/tirab/chess-commnet-qwen3-4b-ft/resolve/main/"
        "chess-commnet-qwen3-4b-ft-q4_k_m.gguf"
    )

    def __init__(self, messages, mode="Local AI", hf_token="", cloud_model="Qwen/Qwen2.5-7B-Instruct"):
        super().__init__()
        self.messages = messages
        self.mode = mode
        self.hf_token = hf_token.strip()
        self.cloud_model = cloud_model.strip() or "Qwen/Qwen2.5-7B-Instruct"

    def _model_path(self):
        model_dir = ROOT / "models"
        model_dir.mkdir(exist_ok=True)
        model_path = model_dir / "chess-commnet-qwen3-4b-ft-q4_k_m.gguf"
        if not model_path.exists() or model_path.stat().st_size < 2_000_000_000:
            self.status.emit("Downloading ChessCommNet-Qwen3-4B chess tutor (~2.5 GB). One-time download…")
            temp_path = model_path.with_suffix(".download")
            request = urllib.request.Request(self.MODEL_URL, headers={"User-Agent": "KnightMind/7"})
            with urllib.request.urlopen(request, timeout=60) as response, open(temp_path, "wb") as out:
                total = int(response.headers.get("Content-Length", "0") or 0)
                downloaded = 0
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if total:
                        self.status.emit(f"Downloading built-in AI model: {downloaded/total:.0%}")
            if temp_path.stat().st_size < 2_000_000_000:
                raise RuntimeError("Chess tutor model download appears incomplete (expected about 2.5 GB). Check your internet connection and retry.")
            temp_path.replace(model_path)
        return model_path

    def run(self):
        try:
            if self.mode == "Hugging Face Cloud":
                token = self.hf_token or os.environ.get("HF_TOKEN", "")
                if not token:
                    raise RuntimeError("Enter a Hugging Face access token, or set the HF_TOKEN environment variable.")
                self.status.emit(f"Connecting to Hugging Face model: {self.cloud_model}…")
                from huggingface_hub import InferenceClient
                client = InferenceClient(model=self.cloud_model, token=token, timeout=90)
                result = client.chat_completion(
                    messages=self.messages,
                    temperature=0.15,
                    top_p=0.85,
                    max_tokens=350
                )
                answer = result.choices[0].message.content or ""
            else:
                from llama_cpp import Llama
                global _LOCAL_CHAT_MODEL
                if _LOCAL_CHAT_MODEL is None:
                    model_path = self._model_path()
                    self.status.emit("Loading KnightMind's ChessCommNet chess tutor…")
                    _LOCAL_CHAT_MODEL = Llama(
                        model_path=str(model_path),
                        n_ctx=4096,
                        n_threads=max(2, (os.cpu_count() or 4) - 1),
                        verbose=False
                    )
                self.status.emit("Local AI is thinking…")
                result = _LOCAL_CHAT_MODEL.create_chat_completion(
                    messages=self.messages,
                    temperature=0.15,
                    top_p=0.85,
                    max_tokens=450
                )
                answer = result["choices"][0]["message"]["content"] or ""
            # Hide model-internal think tags if a backend emits them in its text response.
            answer = re.sub(r"<think>.*?</think>", "", answer, flags=re.IGNORECASE | re.DOTALL)
            answer = re.sub(r"</?think>", "", answer, flags=re.IGNORECASE).strip()
            if not answer:
                raise RuntimeError("The selected model returned an empty answer.")
            self.completed.emit(answer)
        except Exception as exc:
            self.failed.emit(f"{self.mode} request failed: {exc}")


class VoiceListenWorker(QThread):
    """Continuous offline speech recognition; stop() ends the microphone stream."""
    recognized = Signal(str)
    failed = Signal(str)
    status = Signal(str)

    MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
    MODEL_NAME = "vosk-model-small-en-us-0.15"

    def __init__(self):
        super().__init__()
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def _ensure_model(self):
        model_dir = ROOT / "models" / self.MODEL_NAME
        if model_dir.exists():
            return model_dir
        models_dir = ROOT / "models"
        models_dir.mkdir(exist_ok=True)
        archive = models_dir / (self.MODEL_NAME + ".zip")
        self.status.emit("Downloading offline speech model (one-time, about 40 MB)…")
        request = urllib.request.Request(self.MODEL_URL, headers={"User-Agent": "KnightMind/8.1"})
        with urllib.request.urlopen(request, timeout=90) as response, archive.open("wb") as out:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        self.status.emit("Installing offline speech model…")
        with zipfile.ZipFile(archive) as zf:
            root = models_dir.resolve()
            for item in zf.infolist():
                target = (models_dir / item.filename).resolve()
                if target != root and root not in target.parents:
                    raise RuntimeError("Unsafe path in speech-model archive; extraction cancelled.")
            zf.extractall(models_dir)
        archive.unlink(missing_ok=True)
        if not model_dir.exists():
            raise RuntimeError("Speech model download did not contain the expected folder.")
        return model_dir

    def run(self):
        try:
            import sounddevice as sd
            from vosk import Model, KaldiRecognizer
            model_path = self._ensure_model()
            model = Model(str(model_path))
            recognizer = KaldiRecognizer(model, 16000)
            self.status.emit("🎙 Listening continuously — speak naturally. Press Stop listening when finished.")
            with sd.RawInputStream(samplerate=16000, blocksize=4000, dtype="int16", channels=1) as stream:
                while not self._stop_event.is_set() and not self.isInterruptionRequested():
                    data, overflowed = stream.read(4000)
                    if recognizer.AcceptWaveform(bytes(data)):
                        result = json.loads(recognizer.Result())
                        spoken = (result.get("text") or "").strip()
                        if spoken:
                            self.recognized.emit(spoken)
            # Flush any final phrase when the user presses Stop.
            result = json.loads(recognizer.FinalResult())
            spoken = (result.get("text") or "").strip()
            if spoken:
                self.recognized.emit(spoken)
            self.status.emit("Voice listening stopped.")
        except Exception as exc:
            if not self._stop_event.is_set():
                self.failed.emit(f"Voice input failed: {exc}")


class VoiceSpeakWorker(QThread):
    failed = Signal(str)

    def __init__(self, text):
        super().__init__()
        self.text = text
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        speaker = None
        try:
            import pyttsx3
            speaker = pyttsx3.init()
            speaker.setProperty("rate", 175)
            speaker.say(self.text)
            speaker.startLoop(False)
            while speaker.isBusy() and not self._stop_event.is_set() and not self.isInterruptionRequested():
                speaker.iterate()
                time.sleep(0.01)
            if self._stop_event.is_set() or self.isInterruptionRequested():
                speaker.stop()
            speaker.endLoop()
        except Exception as exc:
            self.failed.emit(f"Voice output failed: {exc}")
        finally:
            if speaker is not None:
                try:
                    speaker.stop()
                except Exception:
                    pass


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("KnightMind — Chess")
        self.resize(1380, 900)
        self.setMinimumSize(1050, 720)
        self.config = read_config()
        self.play_worker = self.pgn_worker = self.account_worker = None
        self.chat_worker = None
        self.voice_worker = None
        self.speak_worker = None
        self.coach_play_worker = None
        self.position_analysis_worker = None
        self._pending_engine_question = None
        self._chat_position_override = None
        self._engine_context_ready = False
        self._last_engine_context = ""
        self._coach_play_active = False
        self.coach_pending_premove = None
        self._coach_premove_needs_engine = False
        self._last_chat_answer = ""
        self._speak_next_answer = False
        self.chat_messages = [{
            "role": "system",
            "content": (
                "You are KnightMind's dedicated AI CHESS TUTOR. You teach chess; you are not the chess-playing engine. "
                "Answer only questions about chess rules, openings, tactics, strategy, positional concepts, middlegames, "
                "endgames, famous games and chess improvement. Teach clearly, accurately and at the learner's level. "
                "Answer the exact question first, then give a short example only when useful. Avoid filler and do not "
                "repeat the question. The local model is ChessCommNet-Qwen3-4B, a chess-commentary fine-tune designed "
                "to explain verified chess facts. It is not a substitute for Stockfish and must not independently "
                "claim a best move, forced win, tactical sequence, evaluation or engine result. If the supplied context "
                "does not verify a tactical claim, say that Stockfish analysis is needed. Never invent piece locations, "
                "moves, opening variations, game history or evaluations. If Stockfish context is supplied, repeat "
                "the exact Stockfish top move verbatim; never substitute another move. If asked why, explain only "
                "what the supplied move and principal variation actually show, and state uncertainty when the line "
                "is short. If asked whether a position is drawn, distinguish near-equal evaluation from a proven draw. "
                "The standard starting position is not an "
                "Italian Game: it begins 1.e4 e5 2.Nf3 Nc6 3.Bc4. The Giuoco Piano continues 3...Bc5; 3...Nf6 is "
                "the Two Knights Defence. If the user asks to play an opening on the board, the application handles "
                "that command and executes only legal moves. For unrelated questions reply only: "
                "'I can help only with chess-related questions.' Use simple language and stay on the user's topic."
            )
        }]
        self.account_data = None
        self.pending_premove = None
        self.setStyleSheet("""
            QMainWindow { background:#0A101C; }
            QWidget { background:transparent; color:#E8EEF8; font-family:'Segoe UI'; font-size:13px; }
            QTabWidget::pane { background:#101A2B; border:1px solid #243650; border-radius:14px; top:-1px; }
            QTabBar { background:transparent; }
            QTabBar::tab { background:#121E30; color:#A9B8CC; padding:13px 22px; margin:5px 5px 9px 0; border:1px solid #253A56; border-radius:9px; font-weight:600; }
            QTabBar::tab:hover { background:#1A2B43; color:#FFFFFF; border-color:#42658D; }
            QTabBar::tab:selected { background:#1D5FAE; color:#FFFFFF; border:1px solid #4B9BFA; }
            QFrame#sideCard, QFrame#contentCard { background:#121E30; border:1px solid #263B57; border-radius:14px; }
            QLabel { color:#E8EEF8; }
            QLabel#brandTitle { color:#F7FAFF; font-size:25px; font-weight:800; letter-spacing:2px; }
            QLabel#brandSubtitle { color:#91A5BF; font-size:11px; letter-spacing:1px; }
            QLabel#sectionTitle { color:#72B5FF; font-size:14px; font-weight:800; letter-spacing:1px; }
            QLabel#fieldLabel { color:#9FB2CA; font-size:11px; font-weight:700; letter-spacing:1px; }
            QLabel#statusPill { background:#123A31; color:#78E0B8; border:1px solid #236B58; border-radius:10px; padding:8px 12px; font-size:11px; font-weight:700; }
            QPushButton, QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit { background:#182A42; color:#F3F7FD; border:1px solid #304A6A; border-radius:9px; padding:9px 12px; min-height:18px; selection-background-color:#256CC0; }
            QPushButton { font-weight:600; }
            QPushButton#primaryButton { background:#1D68B8; border:1px solid #4B9BFA; color:#FFFFFF; font-weight:700; }
            QPushButton#primaryButton:hover { background:#287ED5; }
            QPushButton:hover { background:#23466F; border-color:#5AA5F5; }
            QPushButton:pressed { background:#15365B; }
            QPushButton:disabled { color:#718096; background:#111B2A; border-color:#243247; }
            QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QLineEdit:hover { border-color:#4B78A8; }
            QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus, QTextEdit:focus { border:1px solid #4B9BFA; }
            QComboBox QAbstractItemView { background:#14243A; color:#F3F7FD; selection-background-color:#1D5FAE; border:1px solid #304A6A; }
            QTextEdit, QListWidget, QTableWidget { background:#0C1625; color:#E8EEF8; border:1px solid #293E5B; border-radius:9px; gridline-color:#243650; selection-background-color:#1D5FAE; padding:7px; }
            QHeaderView::section { background:#182A42; color:#BFD0E5; padding:9px; border:0; border-bottom:1px solid #304A6A; font-weight:700; }
            QProgressBar { background:#0C1625; color:#E8EEF8; border:1px solid #293E5B; border-radius:7px; text-align:center; min-height:12px; }
            QProgressBar::chunk { background:#3186E8; border-radius:6px; }
            QScrollBar:vertical { background:#0C1625; width:10px; margin:2px; }
            QScrollBar::handle:vertical { background:#385474; border-radius:5px; min-height:24px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
        """)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(8)
        header = QHBoxLayout()
        brand_stack = QVBoxLayout()
        brand = QLabel("♞  KNIGHTMIND")
        brand.setObjectName("brandTitle")
        subtitle = QLabel("YOUR PERSONAL CHESS WORKSPACE")
        subtitle.setObjectName("brandSubtitle")
        brand_stack.addWidget(brand)
        brand_stack.addWidget(subtitle)
        header.addLayout(brand_stack)
        header.addStretch(1)
        self.header_status = QLabel("●  LOCAL AI WORKSPACE")
        self.header_status.setObjectName("statusPill")
        header.addWidget(self.header_status, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setMovable(False)
        layout.addWidget(self.tabs)
        self.build_play_tab()
        self.build_coach_tab()
        self.build_analysis_tab()
        self.build_account_tab()

    def build_play_tab(self):
        tab = QWidget()
        row = QHBoxLayout(tab)
        row.setContentsMargins(18, 18, 18, 18)
        row.setSpacing(18)
        self.board = ChessBoard()
        self.board.setMinimumSize(420, 420)
        self.board.move_played.connect(self.on_human_move)
        self.board.premove_requested.connect(self.queue_premove)
        row.addWidget(self.board, 3)
        panel_card = QFrame()
        panel_card.setObjectName("sideCard")
        panel = QVBoxLayout(panel_card)
        panel.setContentsMargins(18, 18, 18, 18)
        panel.setSpacing(11)
        row.addWidget(panel_card, 2)
        panel_heading = QLabel("GAME SETTINGS")
        panel_heading.setObjectName("sectionTitle")
        panel.addWidget(panel_heading)
        play_as = QLabel("PLAY AS WHITE  ·  VS COMPUTER")
        play_as.setObjectName("fieldLabel")
        panel.addWidget(play_as)
        self.play_color = QComboBox(); self.play_color.addItems(["White", "Black"]); self.play_color.currentIndexChanged.connect(self.change_play_color)
        panel.addWidget(self.play_color)
        self.engine_choice = QComboBox()
        self.engine_choice.addItems(["Stockfish (automatic install)", "KnightMind built-in engine"])
        panel.addWidget(self.engine_choice)
        self.stockfish_level = QComboBox(); self.stockfish_level.addItems(["Beginner", "Easy", "Medium", "Hard", "Expert"]); self.stockfish_level.setCurrentIndex(2)
        strength_label = QLabel("STOCKFISH STRENGTH"); strength_label.setObjectName("fieldLabel"); panel.addWidget(strength_label); panel.addWidget(self.stockfish_level)
        self.knight_level = QComboBox(); self.knight_level.addItems(["Easy", "Medium", "Hard"]); self.knight_level.setCurrentIndex(1)
        knight_label = QLabel("KNIGHTMIND ENGINE LEVEL"); knight_label.setObjectName("fieldLabel"); panel.addWidget(knight_label); panel.addWidget(self.knight_level)
        depth_label = QLabel("ENGINE SEARCH DEPTH"); depth_label.setObjectName("fieldLabel"); panel.addWidget(depth_label)
        self.depth = QSpinBox(); self.depth.setRange(1, 10); self.depth.setValue(4); self.depth.setSuffix(" plies")
        panel.addWidget(self.depth)
        time_label = QLabel("THINKING TIME"); time_label.setObjectName("fieldLabel"); panel.addWidget(time_label)
        self.think_time = QDoubleSpinBox(); self.think_time.setRange(.2, 20); self.think_time.setValue(2.0); self.think_time.setSuffix(" seconds / move")
        panel.addWidget(self.think_time)
        self.status = QLabel("White to move — drag pieces, or queue a premove while the engine thinks.")
        self.status.setWordWrap(True); panel.addWidget(self.status)
        history_label = QLabel("MOVE HISTORY"); history_label.setObjectName("fieldLabel"); panel.addWidget(history_label)
        self.move_list = QListWidget(); panel.addWidget(self.move_list, 1)
        buttons = QHBoxLayout()
        for title, callback in (("New Game", self.new_game), ("Undo Turn", self.undo_turn), ("Flip Board", self.flip_board)):
            button = QPushButton(title); button.clicked.connect(callback); buttons.addWidget(button)
        panel.addLayout(buttons)
        self.engine_choice.currentIndexChanged.connect(self.depth.setEnabled)
        self.depth.setEnabled(False)
        self.engine_choice.currentIndexChanged.connect(lambda i: self.stockfish_level.setEnabled(i == 0))
        self.stockfish_level.setEnabled(True)
        self.tabs.addTab(tab, "♟  Play")

    def change_play_color(self, index):
        if self.play_worker and self.play_worker.isRunning():
            QMessageBox.information(self, "Game in progress", "Finish the current engine move before changing sides.")
            self.play_color.blockSignals(True); self.play_color.setCurrentIndex(0 if self.board.human_color == chess.WHITE else 1); self.play_color.blockSignals(False)
            return
        self.board.human_color = chess.WHITE if index == 0 else chess.BLACK
        self.new_game()
        self.board.flipped = (self.board.human_color == chess.BLACK)
        self.board.update()
        if self.board.human_color == chess.BLACK:
            self.status.setText("You are Black. The engine is making White's first move…")
            self.board.input_enabled = False
            self.start_engine()
        else:
            self.status.setText("You are White. Make your move.")

    def queue_premove(self, uci):
        self.pending_premove = uci
        self.status.setText(f"Premove queued: {uci[:2]} → {uci[2:4]}. It will play if legal after the engine move.")

    def on_human_move(self, san):
        board = self.board.board
        move_number = board.fullmove_number
        self.move_list.addItem(f"{move_number}. {san}")
        self.board.input_enabled = False
        self.status.setText("Your move registered. Engine is thinking…")
        self.start_engine()

    def start_engine(self):
        if self.play_worker and self.play_worker.isRunning():
            return
        engine_name = "Stockfish" if self.engine_choice.currentIndex() == 0 else "KnightMind"
        skill = [0, 4, 10, 16, 20][self.stockfish_level.currentIndex()]
        if engine_name == "KnightMind":
            self.depth.setValue([2, 4, 6][self.knight_level.currentIndex()])
            seconds = [0.5, 1.5, 4.0][self.knight_level.currentIndex()]
        else:
            seconds = self.think_time.value()
        self.play_worker = PlayWorker(self.board.board, engine_name, self.depth.value(), seconds, skill)
        self.play_worker.progress.connect(self.status.setText)
        self.play_worker.move_ready.connect(self.on_engine_move)
        self.play_worker.failed.connect(self.on_engine_error)
        self.play_worker.finished.connect(self.on_engine_finished)
        self.play_worker.start()

    def on_engine_move(self, uci, description, eval_cp):
        board = self.board.board
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            self.on_engine_error(f"Invalid move returned by engine: {uci}")
            return
        if move not in board.legal_moves:
            self.on_engine_error(f"Engine returned an illegal move: {uci}")
            return
        number = board.fullmove_number
        san = board.san(move)
        board.push(move)
        self.move_list.addItem(f"{number}… {san}" if move.from_square is not None else san)
        self.board.eval_cp = int(eval_cp)
        self.board.refresh()
        self.status.setText(f"{description} played {san}. Your turn.")
        queued = getattr(self, "pending_premove", None)
        self.pending_premove = None
        if queued and not board.is_game_over():
            try:
                pm = chess.Move.from_uci(queued)
                if pm in board.legal_moves and board.piece_at(pm.from_square).color == self.board.human_color:
                    human_san = board.san(pm); board.push(pm)
                    self.move_list.addItem(f"{board.fullmove_number - (1 if board.turn == chess.WHITE else 0)}. {human_san}")
                    self.board.refresh()
                    self.status.setText(f"Premove played: {human_san}. Engine is thinking…")
                    self.board.input_enabled = False
                    self.premove_needs_engine = True
                else:
                    self.status.setText("Premove was not legal in the new position; make your move.")
            except Exception:
                self.status.setText("Premove cancelled; make your move.")

    def on_engine_error(self, message):
        self.status.setText("Engine error — see details.")
        QMessageBox.critical(self, "KnightMind engine", message)

    def on_engine_finished(self):
        self.play_worker = None
        self.board.input_enabled = (self.board.board.turn == self.board.human_color and not self.board.board.is_game_over(claim_draw=True))
        self.board.update()
        if self.board.board.is_checkmate():
            winner = "White" if self.board.board.turn == chess.BLACK else "Black"
            self.status.setText(f"CHECKMATE — {winner} wins.")
        elif self.board.board.is_stalemate():
            self.status.setText("STALEMATE — the game is a draw.")
        elif self.board.board.is_game_over(claim_draw=True):
            self.status.setText(f"Game over — {self.board.board.result(claim_draw=True)}")
        elif self.premove_needs_engine:
            self.premove_needs_engine = False
            self.start_engine()

    def new_game(self):
        if self.play_worker and self.play_worker.isRunning():
            QMessageBox.information(self, "Please wait", "Wait for the engine to finish its move.")
            return
        self.board.board.reset(); self.board.refresh(); self.move_list.clear()
        self.pending_premove = None
        self.board.input_enabled = self.board.human_color == chess.WHITE
        if self.board.human_color == chess.BLACK:
            self.status.setText("New game — engine (White) to move.")
            self.start_engine()
        else:
            self.status.setText("New game — White to move.")

    def undo_turn(self):
        if self.play_worker and self.play_worker.isRunning():
            return
        board = self.board.board
        if board.move_stack:
            board.pop()
            if board.move_stack and board.turn == chess.BLACK:
                board.pop()
        self.rebuild_move_list(); self.board.refresh(); self.board.input_enabled = True
        self.status.setText("Move undone. White to move." if board.turn else "Move undone. Black to move.")

    def rebuild_move_list(self):
        self.move_list.clear()
        replay = chess.Board()
        for move in self.board.board.move_stack:
            number, color, san = replay.fullmove_number, replay.turn, replay.san(move)
            replay.push(move)
            self.move_list.addItem(f"{number}. {san}" if color else f"{number}… {san}")

    def flip_board(self):
        self.board.flipped = not self.board.flipped
        self.board.update()

    def build_coach_tab(self):
        """Chess-only local AI chat plus a free-placement analysis board."""
        tab = QWidget()
        layout = QHBoxLayout(tab)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(16)

        # Local two-player board: both sides take turns using legal chess moves.
        board_card = QFrame(); board_card.setObjectName("contentCard")
        board_panel = QVBoxLayout(board_card)
        board_panel.setContentsMargins(14, 14, 14, 14); board_panel.setSpacing(7)
        board_title = QLabel("LOCAL 2-PLAYER BOARD")
        board_title.setObjectName("sectionTitle")
        board_panel.addWidget(board_title)
        self.coach_board = ChessBoard()
        self.coach_board.free_mode = False
        self.coach_board.local_two_player = True
        self.coach_board.move_played.connect(self.on_coach_human_move)
        self.coach_board.premove_requested.connect(self.queue_coach_premove)
        # Keep the entire board visible in the tab viewport without requiring
        # the user to scroll to see its right/bottom edges. The previous fixed
        # 560px board exceeded the available viewport on common laptop screens.
        # A compact square preserves all 64 squares and coordinate labels.
        # Extra horizontal room keeps the evaluation bar inside the widget
        # while preserving a large, fully visible chessboard.
        self.coach_board.setFixedSize(500, 480)
        self.coach_board.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        board_panel.addWidget(self.coach_board, 0, Qt.AlignmentFlag.AlignHCenter)
        editor_row = QHBoxLayout()
        self.position_edit_toggle = QCheckBox("Edit position")
        self.position_edit_toggle.toggled.connect(self.set_position_edit_mode)
        editor_row.addWidget(self.position_edit_toggle)
        self.position_piece_picker = QComboBox()
        piece_options = [
            ("White king", chess.KING, chess.WHITE), ("White queen", chess.QUEEN, chess.WHITE),
            ("White rook", chess.ROOK, chess.WHITE), ("White bishop", chess.BISHOP, chess.WHITE),
            ("White knight", chess.KNIGHT, chess.WHITE), ("White pawn", chess.PAWN, chess.WHITE),
            ("Black king", chess.KING, chess.BLACK), ("Black queen", chess.QUEEN, chess.BLACK),
            ("Black rook", chess.ROOK, chess.BLACK), ("Black bishop", chess.BISHOP, chess.BLACK),
            ("Black knight", chess.KNIGHT, chess.BLACK), ("Black pawn", chess.PAWN, chess.BLACK),
        ]
        for label, piece_type, color in piece_options:
            self.position_piece_picker.addItem(label, (piece_type, color))
        self.position_piece_picker.currentIndexChanged.connect(self.update_editor_piece)
        # QComboBox does not emit currentIndexChanged when its first item is
        # inserted. Explicitly sync the board editor with the visible default
        # selection (White king), otherwise the board's old Queen default is used.
        self.update_editor_piece(self.position_piece_picker.currentIndex())
        self.position_piece_picker.setEnabled(False)
        editor_row.addWidget(self.position_piece_picker, 1)
        self.clear_position_button = QPushButton("Clear all pieces")
        self.clear_position_button.clicked.connect(self.clear_custom_position)
        editor_row.addWidget(self.clear_position_button)
        board_panel.addLayout(editor_row)
        fen_row = QHBoxLayout()
        self.position_fen_input = QLineEdit()
        self.position_fen_input.setPlaceholderText("Paste FEN to load a specific position (optional)")
        fen_row.addWidget(self.position_fen_input, 1)
        load_fen_button = QPushButton("Load FEN")
        load_fen_button.clicked.connect(self.load_position_fen)
        fen_row.addWidget(load_fen_button)
        board_panel.addLayout(fen_row)
        turn_row = QHBoxLayout()
        turn_row.addWidget(QLabel("Side to move"))
        self.position_turn_picker = QComboBox()
        self.position_turn_picker.addItems(["White", "Black"])
        self.position_turn_picker.currentIndexChanged.connect(self.set_position_turn)
        turn_row.addWidget(self.position_turn_picker)
        turn_row.addStretch(1)
        board_panel.addLayout(turn_row)
        board_actions = QHBoxLayout()
        reset_board = QPushButton("Reset board")
        reset_board.clicked.connect(self.reset_coach_board)
        board_actions.addWidget(reset_board)
        flip = QPushButton("Flip board")
        flip.clicked.connect(self.flip_coach_board)
        board_actions.addWidget(flip)
        self.undo_coach_button = QPushButton("↶ Undo last move")
        self.undo_coach_button.clicked.connect(self.undo_coach_move)
        board_actions.addWidget(self.undo_coach_button)
        board_panel.addLayout(board_actions)
        analysis_actions = QHBoxLayout()
        self.coach_premove_toggle = QCheckBox("Enable premoves")
        self.coach_premove_toggle.setChecked(True)
        self.coach_premove_toggle.toggled.connect(self.set_coach_premove_enabled)
        analysis_actions.addWidget(self.coach_premove_toggle)
        self.analyze_position_button = QPushButton("♟ Analyze position / top move")
        self.analyze_position_button.clicked.connect(self.analyze_coach_position)
        analysis_actions.addWidget(self.analyze_position_button)
        board_panel.addLayout(analysis_actions)
        play_controls = QHBoxLayout()
        self.coach_play_as = QComboBox()
        self.coach_play_as.addItems(["Play as White", "Play as Black"])
        play_controls.addWidget(self.coach_play_as)
        self.coach_play_button = QPushButton("Play vs Local AI")
        self.coach_play_button.setObjectName("primaryButton")
        self.coach_play_button.clicked.connect(self.toggle_coach_play_mode)
        play_controls.addWidget(self.coach_play_button)
        board_panel.addLayout(play_controls)
        hint = QLabel("Play offline with two people on the same board: White and Black take turns making legal chess moves, including captures. Use Undo move to take back the previous move. To create a custom setup, enable Edit position, choose a piece, left-click to place it, or right-click to remove it. Clear all pieces or load a FEN when needed. Play vs Local AI starts a separate Stockfish game from the current position.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#AFC1D8;font-size:11px")
        board_panel.addWidget(hint)
        board_scroll = QScrollArea()
        board_scroll.setWidgetResizable(True)
        board_scroll.setFrameShape(QFrame.Shape.NoFrame)
        # Horizontal scrolling is never needed for the board; keep it disabled.
        board_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        board_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        board_scroll.setWidget(board_card)
        layout.addWidget(board_scroll, 1)

        # Live opening panel: mirrors the Chess.com-style opening label and move-order table.
        opening_card = QFrame(); opening_card.setObjectName("contentCard")
        opening_panel = QVBoxLayout(opening_card)
        opening_panel.setContentsMargins(12, 14, 12, 14); opening_panel.setSpacing(8)
        opening_heading = QLabel("OPENING")
        opening_heading.setObjectName("sectionTitle")
        opening_panel.addWidget(opening_heading)
        self.live_opening_name = QLabel("Starting position")
        self.live_opening_name.setWordWrap(True)
        self.live_opening_name.setStyleSheet("font-size:16px;font-weight:700;color:#F2F6FC;")
        opening_panel.addWidget(self.live_opening_name)
        self.live_opening_detail = QLabel("Play moves to identify the opening.")
        self.live_opening_detail.setWordWrap(True)
        self.live_opening_detail.setStyleSheet("color:#AFC1D8;font-size:11px;")
        opening_panel.addWidget(self.live_opening_detail)
        self.opening_move_table = QTableWidget(0, 3)
        self.opening_move_table.setHorizontalHeaderLabels(["Move", "White", "Black"])
        self.opening_move_table.verticalHeader().setVisible(False)
        self.opening_move_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.opening_move_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.opening_move_table.setAlternatingRowColors(True)
        self.opening_move_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.opening_move_table.setMinimumWidth(200)
        opening_card.setMinimumWidth(210)
        opening_card.setMaximumWidth(270)
        opening_panel.addWidget(self.opening_move_table, 1)
        self.live_opening_eco = QLabel("ECO: —")
        self.live_opening_eco.setStyleSheet("color:#8FA7C4;font-size:10px;")
        opening_panel.addWidget(self.live_opening_eco)
        layout.addWidget(opening_card, 0)

        chat_card = QFrame(); chat_card.setObjectName("contentCard")
        chat_panel = QVBoxLayout(chat_card)
        chat_panel.setContentsMargins(16, 16, 16, 16); chat_panel.setSpacing(10)
        chat_title = QLabel("KNIGHTMIND CHESS ASSISTANT")
        chat_title.setObjectName("sectionTitle")
        chat_panel.addWidget(chat_title)

        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("AI mode"))
        self.chat_model_mode = QComboBox()
        self.chat_model_mode.addItems(["Local Chess Tutor"])
        model_row.addWidget(self.chat_model_mode, 1)
        chat_panel.addLayout(model_row)

        self.hf_model_input = QLineEdit("Qwen/Qwen2.5-7B-Instruct")
        self.hf_model_input.setPlaceholderText("Hugging Face model ID")
        self.hf_token_input = QLineEdit()
        self.hf_token_input.setPlaceholderText("Hugging Face access token (hf_…); not saved")
        self.hf_token_input.setEchoMode(QLineEdit.EchoMode.Password)
        chat_panel.addWidget(self.hf_model_input)
        chat_panel.addWidget(self.hf_token_input)
        self.hf_token_help = QLabel(
            'Cloud mode requires a Hugging Face access token. Create a read token at '
            '<a href="https://huggingface.co/settings/tokens">huggingface.co/settings/tokens</a>. '
            'Use a fine-grained or read token; never share it. Cloud inference may require available credits.'
        )
        self.hf_token_help.setWordWrap(True)
        self.hf_token_help.setOpenExternalLinks(True)
        self.hf_token_help.setStyleSheet('color:#AFC1D8; font-size:11px;')
        chat_panel.addWidget(self.hf_token_help)
        self.chat_model_mode.currentTextChanged.connect(self.update_chat_mode_controls)
        self.update_chat_mode_controls(self.chat_model_mode.currentText())

        self.chat_transcript = QTextEdit()
        self.chat_transcript.setReadOnly(True)
        self.chat_transcript.setHtml(
            "<p><b style='color:#55A6FF'>KnightMind:</b> Ask me anything about chess — "
            "openings, tactics, strategy, rules, or endgames. I can also consider the current "
            "study-board position when you ask. During a game, I can run Stockfish analysis and explain its top move.</p>"
        )
        chat_panel.addWidget(self.chat_transcript, 1)
        self.chat_input = QLineEdit()
        self.chat_input.setPlaceholderText("Ask a chess question…")
        self.chat_input.returnPressed.connect(self.send_chess_question)
        chat_panel.addWidget(self.chat_input)
        voice_row = QHBoxLayout()
        self.voice_button = QPushButton("🎙 Start listening")
        self.voice_button.clicked.connect(self.toggle_voice_input)
        voice_row.addWidget(self.voice_button)
        self.speak_button = QPushButton("🔊 Read last answer")
        self.speak_button.clicked.connect(self.speak_last_answer)
        voice_row.addWidget(self.speak_button)
        chat_panel.addLayout(voice_row)
        chat_buttons = QHBoxLayout()
        self.chat_status = QLabel("Local ChessCommNet chess tutor downloads once (~2.5 GB), then works offline.")
        self.chat_status.setWordWrap(True)
        chat_buttons.addWidget(self.chat_status, 1)
        self.chat_send = QPushButton("Send Message")
        self.chat_send.setObjectName("primaryButton")
        self.chat_send.clicked.connect(self.send_chess_question)
        chat_buttons.addWidget(self.chat_send)
        clear_chat = QPushButton("Clear chat")
        clear_chat.clicked.connect(self.clear_chess_chat)
        chat_buttons.addWidget(clear_chat)
        chat_panel.addLayout(chat_buttons)
        layout.addWidget(chat_card, 1)
        # Give the board more horizontal room while keeping the opening
        # reference compact and the assistant comfortably usable.
        layout.setStretch(0, 5)
        layout.setStretch(1, 2)
        layout.setStretch(2, 5)

        self.refresh_live_opening_panel()
        self.tabs.addTab(tab, "♞  Chess Assistant")

    def toggle_coach_play_mode(self):
        if self.coach_play_worker and self.coach_play_worker.isRunning():
            return
        if not self._coach_play_active:
            # Start from the exact study-board position. Never silently replace a
            # custom setup with the standard starting position.
            position = self.coach_board.board.copy(stack=True)
            if not position.is_valid():
                problems = []
                status = position.status()
                if status & chess.STATUS_NO_WHITE_KING:
                    problems.append("White king is missing")
                if status & chess.STATUS_NO_BLACK_KING:
                    problems.append("Black king is missing")
                if status & chess.STATUS_TOO_MANY_KINGS:
                    problems.append("There are too many kings")
                if status & chess.STATUS_TOO_MANY_WHITE_PAWNS:
                    problems.append("There are too many White pawns")
                if status & chess.STATUS_TOO_MANY_BLACK_PAWNS:
                    problems.append("There are too many Black pawns")
                if status & chess.STATUS_PAWNS_ON_BACKRANK:
                    problems.append("A pawn is on the first or eighth rank")
                detail = "; ".join(problems) or "The position violates chess position rules"
                QMessageBox.warning(self, "Invalid practice position",
                    f"Cannot start a game from this setup: {detail}.\n\nAdd or correct the pieces, then try again.")
                return
            self.coach_pending_premove = None
            self._coach_premove_needs_engine = False
            self.coach_board.board = position
            self.coach_board.free_mode = False
            self.coach_board.local_two_player = False
            self.coach_board.edit_position = False
            self.position_edit_toggle.blockSignals(True)
            self.position_edit_toggle.setChecked(False)
            self.position_edit_toggle.blockSignals(False)
            self.position_piece_picker.setEnabled(False)
            self.coach_board.human_color = chess.WHITE if self.coach_play_as.currentIndex() == 0 else chess.BLACK
            self.coach_board.flipped = self.coach_board.human_color == chess.BLACK
            self.coach_board.input_enabled = position.turn == self.coach_board.human_color
            self.coach_board.refresh()
            self._coach_play_active = True
            self.coach_play_button.setText("Stop game / Study mode")
            self.coach_play_as.setEnabled(False)
            if position.is_game_over(claim_draw=True):
                self.finish_coach_game()
            elif position.turn != self.coach_board.human_color:
                self.chat_status.setText("Your custom position is loaded. Stockfish moves first because it is the side to move…")
                self.start_coach_engine_move()
            else:
                self.chat_status.setText(f"Custom position loaded. You are {'White' if self.coach_board.human_color else 'Black'}. Make a legal move.")
        else:
            self._coach_play_active = False
            self.coach_pending_premove = None
            self._coach_premove_needs_engine = False
            self.coach_board.free_mode = False
            self.coach_board.local_two_player = True
            self.coach_board.edit_position = False
            self.coach_board.input_enabled = True
            self.coach_board.refresh()
            self.position_piece_picker.setEnabled(self.position_edit_toggle.isChecked())
            self.coach_play_button.setText("Play vs Local AI")
            self.coach_play_as.setEnabled(True)
            self.chat_status.setText("Local 2-player mode: White and Black take turns making legal moves. Use Undo move to take back the last move.")

    def refresh_live_opening_panel(self):
        """Refresh the opening label and SAN move-order table from the actual board history."""
        board = self.coach_board.board
        name, detail, eco = identify_opening(board)
        self.live_opening_name.setText(name)
        self.live_opening_detail.setText(detail)
        self.live_opening_eco.setText(f"ECO: {eco}")
        replay = chess.Board()
        rows = []
        for move in board.move_stack:
            number = replay.fullmove_number
            color = replay.turn
            san = replay.san(move)
            replay.push(move)
            if color == chess.WHITE:
                rows.append([str(number), san, ""])
            else:
                if rows and rows[-1][0] == str(number):
                    rows[-1][2] = san
                else:
                    rows.append([str(number), "", san])
        self.opening_move_table.setRowCount(len(rows))
        for r, values in enumerate(rows):
            for c, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.opening_move_table.setItem(r, c, item)
        if rows:
            self.opening_move_table.scrollToBottom()

    def on_coach_human_move(self, san):
        self.refresh_live_opening_panel()
        self._last_engine_context = ""
        board = self.coach_board.board
        if self._coach_play_active:
            self.coach_board.input_enabled = False
            self.chat_status.setText(f"You played {san}. Local Stockfish is thinking…")
            self.start_coach_engine_move()
            return

        # Local two-player mode has no engine turn, but still gets a fresh
        # Stockfish evaluation after every legal move.
        if board.is_checkmate() or board.is_stalemate() or board.is_game_over(claim_draw=True):
            self.finish_coach_game()
            return
        self.start_local_two_player_evaluation()

    def start_local_two_player_evaluation(self):
        if self._coach_play_active or self.coach_board.edit_position:
            return
        if self.position_analysis_worker and self.position_analysis_worker.isRunning():
            return
        self.position_analysis_worker = PositionAnalysisWorker(self.coach_board.board, seconds=0.8)
        self.position_analysis_worker.evaluation_ready.connect(self.on_coach_position_evaluation_ready)
        self.position_analysis_worker.failed.connect(lambda message: self.chat_status.setText("Evaluation unavailable: " + message))
        self.position_analysis_worker.finished.connect(self.on_local_two_player_evaluation_finished)
        self.position_analysis_worker.start()

    def on_local_two_player_evaluation_finished(self):
        self.position_analysis_worker = None
        if not self._coach_play_active and not self.coach_board.edit_position:
            self.coach_board.refresh()
            if not self.coach_board.board.is_game_over(claim_draw=True):
                side = "White" if self.coach_board.board.turn == chess.WHITE else "Black"
                self.chat_status.setText(f"Local 2-player mode — {side} to move. Evaluation updated.")

    def start_coach_engine_move(self):
        board = self.coach_board.board
        if not self._coach_play_active or board.is_game_over(claim_draw=True):
            self.finish_coach_game()
            return
        if self.coach_play_worker and self.coach_play_worker.isRunning():
            return
        self.coach_play_worker = PlayWorker(board, "Stockfish", 10, 1.5, 20)
        self.coach_play_worker.move_ready.connect(self.on_coach_engine_move)
        self.coach_play_worker.failed.connect(self.on_coach_engine_error)
        self.coach_play_worker.finished.connect(self.on_coach_engine_finished)
        self.coach_play_worker.start()

    def on_coach_engine_move(self, uci, description, eval_cp):
        if not self._coach_play_active:
            return
        board = self.coach_board.board
        try:
            move = chess.Move.from_uci(uci)
            if move not in board.legal_moves:
                raise RuntimeError(f"Stockfish returned an illegal move: {uci}")
            san = board.san(move)
            board.push(move)
            self.refresh_live_opening_panel()
            self._last_engine_context = ""
            self.coach_board.eval_cp = int(eval_cp)
            self.coach_board.refresh()
            queued = self.coach_pending_premove
            self.coach_pending_premove = None
            if queued and not board.is_game_over(claim_draw=True):
                try:
                    premove = chess.Move.from_uci(queued)
                    piece = board.piece_at(premove.from_square)
                    if premove in board.legal_moves and piece and piece.color == self.coach_board.human_color:
                        premove_san = board.san(premove)
                        board.push(premove)
                        self._coach_premove_needs_engine = True
                        self.coach_board.input_enabled = False
                        self.coach_board.refresh()
                        self.chat_status.setText(f"Premove played: {premove_san}. Stockfish is thinking…")
                    else:
                        self.chat_status.setText("Premove was not legal after Stockfish's move. Your turn.")
                except (ValueError, AssertionError):
                    self.chat_status.setText("Premove could not be applied; your turn.")
            else:
                self.chat_status.setText(f"Local Stockfish played {san}.")
        except Exception as exc:
            self.on_coach_engine_error(str(exc))

    def on_coach_engine_error(self, message):
        self.coach_pending_premove = None
        self._coach_premove_needs_engine = False
        self.chat_status.setText("Local chess engine error: " + message)
        self.coach_board.input_enabled = self.coach_board.board.turn == self.coach_board.human_color

    def on_coach_engine_finished(self):
        self.coach_play_worker = None
        if not self._coach_play_active:
            return
        self.finish_coach_game()
        if self._coach_play_active and not self.coach_board.board.is_game_over(claim_draw=True):
            if self._coach_premove_needs_engine:
                self._coach_premove_needs_engine = False
                self.coach_board.input_enabled = False
                self.start_coach_engine_move()
                return
            self.coach_board.input_enabled = self.coach_board.board.turn == self.coach_board.human_color
            if self.coach_board.input_enabled:
                self.chat_status.setText("Your turn. Make a legal move.")

    def finish_coach_game(self):
        board = self.coach_board.board
        if board.is_checkmate():
            winner = "Black" if board.turn == chess.WHITE else "White"
            self.coach_board.eval_cp = 10000 if winner == "White" else -10000
            self.coach_board.input_enabled = False
            self.chat_status.setText(f"CHECKMATE — {winner} wins.")
        elif board.is_stalemate():
            self.coach_board.input_enabled = False
            self.chat_status.setText("STALEMATE — draw.")
        elif board.is_game_over(claim_draw=True):
            self.coach_board.input_enabled = False
            self.chat_status.setText(f"Game over — {board.result(claim_draw=True)}.")
        self.coach_board.refresh()

    def toggle_voice_input(self):
        if self.voice_worker and self.voice_worker.isRunning():
            self.voice_worker.stop()
            self.voice_button.setText("🎙 Start listening")
            self.chat_status.setText("Stopping microphone…")
            return
        self.voice_button.setText("⏹ Stop listening")
        self.voice_worker = VoiceListenWorker()
        self.voice_worker.status.connect(self.chat_status.setText)
        self.voice_worker.recognized.connect(self.voice_question_received)
        self.voice_worker.failed.connect(self.voice_input_failed)
        self.voice_worker.finished.connect(lambda: self.voice_button.setText("🎙 Start listening"))
        self.voice_worker.start()

    def voice_question_received(self, text):
        self._speak_next_answer = True
        self.chat_input.setText(text)
        self.chat_status.setText("Recognized: " + text)
        self.send_chess_question()

    def voice_input_failed(self, message):
        self.chat_status.setText(message)

    def speak_last_answer(self):
        if self.speak_worker and self.speak_worker.isRunning():
            self.speak_worker.stop()
            self.speak_button.setText("🔊 Read last answer")
            self.chat_status.setText("Stopping speech…")
            return
        if not self._last_chat_answer:
            self.chat_status.setText("There is no answer to read yet.")
            return
        self.speak_button.setText("⏹ Stop reading")
        self.speak_worker = VoiceSpeakWorker(self._last_chat_answer)
        self.speak_worker.failed.connect(self.chat_status.setText)
        self.speak_worker.finished.connect(lambda: self.speak_button.setText("🔊 Read last answer"))
        self.speak_worker.start()

    def update_chat_mode_controls(self, mode):
        # V8 is intentionally local-only: the assistant is a dedicated chess tutor,
        # not a generic cloud chatbot. Keep legacy widgets hidden for compatibility.
        cloud = False
        self.hf_model_input.setVisible(False)
        self.hf_token_input.setVisible(False)
        if hasattr(self, "hf_token_help"):
            self.hf_token_help.setVisible(False)
        if hasattr(self, "chat_status"):
            self.chat_status.setText(
                "Local ChessCommNet tutor downloads once (~2.5 GB), then works offline."
            )

    def set_coach_premove_enabled(self, enabled):
        self.coach_board.premove_enabled = bool(enabled)
        if not enabled:
            self.coach_pending_premove = None
            self.chat_status.setText("Premove disabled; any queued premove was cancelled.")
        else:
            self.chat_status.setText("Premove enabled. During the engine's turn, select one of your pieces and its destination.")

    def queue_coach_premove(self, uci):
        if not self._coach_play_active or not self.coach_board.premove_enabled:
            return
        self.coach_pending_premove = uci
        try:
            move = chess.Move.from_uci(uci)
            description = f"{chess.square_name(move.from_square)} → {chess.square_name(move.to_square)}"
        except ValueError:
            description = uci
        self.chat_status.setText(f"Premove queued: {description}. It will play automatically if legal after Stockfish moves.")

    def undo_coach_move(self):
        if self.coach_play_worker and self.coach_play_worker.isRunning():
            self.chat_status.setText("Wait for Stockfish to finish before undoing a move.")
            return
        if self.position_analysis_worker and self.position_analysis_worker.isRunning():
            self.chat_status.setText("Wait for position analysis to finish before undoing a move.")
            return
        board = self.coach_board.board
        self.coach_pending_premove = None
        self._coach_premove_needs_engine = False
        if not board.move_stack:
            self.chat_status.setText("There are no recorded moves to undo.")
            return
        if self._coach_play_active:
            # Undo the last complete human/engine turn and return control to the human.
            popped = False
            while board.move_stack and (not popped or board.turn != self.coach_board.human_color):
                board.pop()
                popped = True
            self.coach_board.input_enabled = board.turn == self.coach_board.human_color
            if board.turn != self.coach_board.human_color and not board.is_game_over(claim_draw=True):
                self.chat_status.setText("Last turn undone. Stockfish will move first again.")
                self.start_coach_engine_move()
            else:
                self.chat_status.setText("Last turn undone. Your turn.")
        else:
            board.pop()
            self.chat_status.setText("Last move undone.")
        self._last_engine_context = ""
        self.coach_board.best_move = None
        self.coach_board.input_enabled = True
        self.coach_board.refresh()
        self.refresh_live_opening_panel()
        if not self._coach_play_active:
            self.start_local_two_player_evaluation()

    def reset_coach_board(self):
        if self.coach_play_worker and self.coach_play_worker.isRunning():
            self.chat_status.setText("Wait for Stockfish to finish before resetting the board.")
            return
        self.coach_pending_premove = None
        self._coach_premove_needs_engine = False
        self._last_engine_context = ""
        self.coach_board.board = chess.Board()
        self.coach_board.refresh()
        self.refresh_live_opening_panel()

    def set_position_edit_mode(self, enabled):
        if self._coach_play_active:
            self.position_edit_toggle.blockSignals(True)
            self.position_edit_toggle.setChecked(False)
            self.position_edit_toggle.blockSignals(False)
            self.chat_status.setText("Stop Play vs Local AI before editing a position.")
            return
        self.coach_board.edit_position = bool(enabled)
        self.position_piece_picker.setEnabled(bool(enabled))
        self.coach_board.clear_selection()
        self.chat_status.setText("Position editor: left-click places the selected piece; right-click removes a piece." if enabled else "Local 2-player mode: both sides make legal moves.")

    def update_editor_piece(self, index):
        data = self.position_piece_picker.itemData(index)
        if data:
            piece_type, color = data
            self.coach_board.edit_piece = chess.Piece(piece_type, color)

    def clear_custom_position(self):
        if self._coach_play_active:
            self.chat_status.setText("Stop Play vs Local AI before editing the position.")
            return
        self.coach_board.board = chess.Board(None)
        self.coach_board.board.turn = chess.WHITE
        self.coach_board.best_move = None
        self._last_engine_context = ""
        self.coach_board.refresh()
        self.refresh_live_opening_panel()
        self.position_turn_picker.setCurrentIndex(0)
        self.position_edit_toggle.setChecked(True)
        self.chat_status.setText("Board cleared. Choose pieces and click squares to build your position.")

    def set_position_turn(self, index):
        if self._coach_play_active:
            return
        self.coach_board.board.turn = chess.WHITE if index == 0 else chess.BLACK
        self.coach_board.board.clear_stack()
        self.coach_board.best_move = None
        self._last_engine_context = ""
        self.coach_board.refresh()

    def load_position_fen(self):
        if self._coach_play_active:
            self.chat_status.setText("Stop Play vs Local AI before loading a custom position.")
            return
        fen = self.position_fen_input.text().strip()
        try:
            board = chess.Board(fen)
        except Exception as exc:
            QMessageBox.warning(self, "Invalid FEN", f"Could not load this FEN:\n{exc}")
            return
        self.coach_board.board = board
        self.coach_board.best_move = None
        self._last_engine_context = ""
        self.position_turn_picker.setCurrentIndex(0 if board.turn == chess.WHITE else 1)
        self.position_edit_toggle.setChecked(False)
        self.coach_board.refresh()
        self.refresh_live_opening_panel()
        if not board.is_valid():
            self.chat_status.setText("FEN loaded, but the position is not fully legal. Correct it before Stockfish analysis.")
        else:
            self.chat_status.setText("FEN position loaded. Click Analyze position / top move for Stockfish analysis.")

    def flip_coach_board(self):
        self.coach_board.flipped = not self.coach_board.flipped
        self.coach_board.update()

    def clear_chess_chat(self):
        self.chat_messages = [self.chat_messages[0]]
        self.chat_transcript.clear()
        self.chat_transcript.append("<b style='color:#55A6FF'>KnightMind:</b> Ask me a chess question.")

    def play_italian_opening_on_board(self):
        """Set the study board to a verified Italian Game / Giuoco Piano move sequence."""
        if self._coach_play_active:
            self._coach_play_active = False
            self.coach_board.free_mode = False
            self.coach_board.local_two_player = True
            self.coach_board.input_enabled = True
            self.coach_play_as.setEnabled(True)
            self.coach_play_button.setText("Play vs Local AI")
        if self.coach_play_worker and self.coach_play_worker.isRunning():
            self.chat_status.setText("Wait for the current engine move to finish before loading an opening.")
            return False
        board = chess.Board()
        san_moves = ("e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5")
        for san in san_moves:
            move = board.parse_san(san)
            board.push(move)
        self.coach_pending_premove = None
        self._coach_premove_needs_engine = False
        self._last_engine_context = ""
        self.coach_board.board = board
        self.coach_board.free_mode = False
        self.coach_board.local_two_player = True
        self.coach_board.input_enabled = True
        self.coach_board.human_color = chess.WHITE
        self.coach_board.flipped = False
        self.coach_board.refresh()
        self.chat_status.setText("Italian Game — Giuoco Piano loaded: 1.e4 e5 2.Nf3 Nc6 3.Bc4 Bc5.")
        self.chat_transcript.append(
            "<p><b style='color:#55A6FF'>KnightMind:</b> Loaded the Italian Game (Giuoco Piano) "
            "on the study board: <b>1.e4 e5 2.Nf3 Nc6 3.Bc4 Bc5</b>.</p>"
        )
        return True

    def answer_known_opening_question(self, question):
        q = " ".join(question.lower().split())
        if q in {"italian game", "what is the italian game", "explain italian game", "tell me about italian game"}:
            answer = (
                "The Italian Game is an opening that starts with 1.e4 e5 2.Nf3 Nc6 3.Bc4. "
                "White develops the bishop to c4 and puts pressure on the f7-square. "
                "A common continuation is the Giuoco Piano: 3...Bc5. "
                "If Black instead plays 3...Nf6, it is the Two Knights Defence. "
                "The standard starting board alone is not yet an Italian Game."
            )
            self._last_chat_answer = answer
            self.chat_messages.append({"role": "assistant", "content": answer})
            self.chat_transcript.append(f"<p><b style='color:#55A6FF'>KnightMind:</b> {html.escape(answer)}</p>")
            self.chat_status.setText("Opening guide • verified move sequence")
            if self._speak_next_answer:
                self._speak_next_answer = False
                self.speak_last_answer()
            return True
        return False

    def answer_from_verified_engine(self, question, board, context):
        """Answer tactical 'why' and draw questions from the exact Stockfish snapshot.

        This deliberately bypasses the language model for these questions: a tutor
        model must not replace the engine's top move with a fabricated move.
        """
        if not context:
            return None
        q = " ".join((question or "").lower().replace("?", " ").split())
        asks_draw = any(term in q for term in ("draw", "drawn position", "is the position drawn"))
        asks_why = any(term in q for term in (
            "why is it best", "why it is best", "why is it the best", "why it is the best",
            "why is this best", "why this move", "why is that the best", "explain the best move",
            "why best move", "why is this move best"
        ))
        asks_worst = any(term in q for term in (
            "worst move", "worst possible move", "worst legal move", "what is the worst",
            "which move is worst", "bad move", "blunder move"
        ))
        asks_best = any(term in q for term in (
            "best move", "what should i play", "what move should i play", "what is stockfish's move",
            "what is stockfish move", "top move", "what is the best", "suggest a move",
            "recommend a move", "best continuation"
        ))
        if not (asks_draw or asks_why or asks_best or asks_worst):
            return None

        fields = {}
        for line in context.splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                fields[key.strip().lower()] = value.strip()
        fen = fields.get("position", "")
        # Refuse to use an old analysis after the board has changed.
        if not fen or fen != board.fen():
            return None
        try:
            analysed_board = chess.Board(fen)
        except ValueError:
            return None
        top_san = fields.get("stockfish top move", "")
        pv = fields.get("principal variation", "")
        eval_text = fields.get("evaluation", "")
        depth = fields.get("depth", "?")
        score_match = re.search(r"([+-]?\d+(?:\.\d+)?)", eval_text)
        score = float(score_match.group(1)) if score_match else None

        if asks_draw:
            outcome = analysed_board.outcome(claim_draw=True)
            if outcome and outcome.winner is None:
                reason = outcome.termination.name.replace("_", " ").lower()
                return f"Yes. Python-chess confirms a draw by {reason}."
            if analysed_board.is_checkmate():
                return "No. This position is checkmate, so the game is won by the player who delivered mate."
            if analysed_board.can_claim_draw():
                return "A draw can be claimed in this position under the repetition or move-count rules. That is different from saying every continuation is forced to be a draw."
            if score is None:
                return "I can't verify a draw from the available engine score. Please run Stockfish position analysis again."
            if abs(score) <= 0.15:
                balance = "The engine evaluation is very close to equal."
            elif score > 0:
                balance = f"Stockfish gives White a small advantage ({score:+.2f})."
            else:
                balance = f"Stockfish gives Black a small advantage ({score:+.2f})."
            return (
                f"A forced draw is not established. {balance} This is an evaluation of the current position, "
                "not a guaranteed game result; either side may still win or the game may later be drawn. "
                f"Stockfish searched to depth {depth}."
            )

        if asks_worst:
            worst_san = fields.get("stockfish worst move", "")
            ranked_count = fields.get("worst move candidates ranked", "")
            if not worst_san:
                return "Stockfish did not provide a verified worst-move ranking for this position. Please run the worst-move analysis again."
            try:
                worst_move = analysed_board.parse_san(worst_san)
            except ValueError:
                return "The stored Stockfish worst move could not be verified against the current board. Please analyse again."
            mover_piece = analysed_board.piece_at(worst_move.from_square)
            target_piece = analysed_board.piece_at(worst_move.to_square)
            if target_piece:
                effect = f"It captures the {chess.piece_name(target_piece.piece_type)} on {chess.square_name(worst_move.to_square)}."
            elif analysed_board.gives_check(worst_move):
                effect = "It gives check, but is still ranked last in this search."
            else:
                piece_name = chess.piece_name(mover_piece.piece_type) if mover_piece else "piece"
                effect = f"It moves the {piece_name} from {chess.square_name(worst_move.from_square)} to {chess.square_name(worst_move.to_square)}."
            return (
                f"Stockfish's worst-ranked legal move is {worst_san} for the side to move. {effect} "
                f"Stockfish ranked {ranked_count or 'the available'} legal candidates. This is a search-based ranking, "
                "not a guarantee that the move immediately loses; the result depends on search depth and time."
            )
        if not top_san:
            return "Stockfish did not provide a verified top move for this exact position. Run position analysis again."
        if asks_best and not asks_why:
            return (
                f"Stockfish's verified top move is {top_san} (depth {depth}); evaluation: {eval_text}. "
                f"Principal variation: {pv or 'not available'}. This is the engine's top candidate in this search."
            )
        try:
            move = analysed_board.parse_san(top_san)
        except ValueError:
            return "The stored Stockfish move could not be verified against the current board. Please analyse again."
        mover = analysed_board.piece_at(move.from_square)
        target = analysed_board.piece_at(move.to_square)
        if move == chess.Move.null():
            effect = "Stockfish selected a null move."
        elif analysed_board.is_castling(move):
            effect = "It castles, improving king safety and connecting the rook."
        elif analysed_board.is_en_passant(move):
            effect = "It is an en-passant pawn capture."
        elif target:
            colour = "Black" if target.color == chess.BLACK else "White"
            piece_name = chess.piece_name(target.piece_type)
            effect = f"It captures the {colour.lower()} {piece_name} on {chess.square_name(move.to_square)}."
        elif analysed_board.gives_check(move):
            effect = "It gives check and forces the opponent to respond to the king threat."
        else:
            piece_name = chess.piece_name(mover.piece_type) if mover else "piece"
            effect = f"It moves the {piece_name} to {chess.square_name(move.to_square)}."
        score_summary = f"The position is evaluated at {eval_text}." if eval_text else "No numerical evaluation was supplied."
        pv_summary = f"The principal variation is: {pv}." if pv else "No principal variation was supplied."
        pv_tokens = pv.split()
        recapture_note = ""
        if target and len(pv_tokens) > 1 and pv_tokens[0] == top_san:
            recapture_note = (
                f" In the engine's main line, the opponent replies {pv_tokens[1]}, so this capture is not simply "
                "a free pawn. The short line does not by itself prove the deeper strategic reason."
            )
        return (
            f"Stockfish's verified top move is {top_san} (depth {depth}). {effect} "
            f"{score_summary} {pv_summary}{recapture_note} The engine ranks this move highest in its search; "
            "the short principal variation is the continuation it expects, not proof that every reply is forced. "
            "I won't substitute a different move name because it would contradict the verified analysis."
        )

    def send_chess_question(self):
        question = self.chat_input.text().strip()
        if not question:
            return
        if self.chat_worker and self.chat_worker.isRunning():
            return
        # Tactical recommendations must always come from a fresh Stockfish search
        # of the current board. Do not let the language model invent a best move
        # when the user asks in ordinary language (e.g. "best move?").
        q_intent = " ".join((question or "").lower().replace("?", " ").replace("!", " ").split())
        asks_worst_move = any(phrase in q_intent for phrase in (
            "worst move", "worst possible move", "worst legal move", "what is the worst",
            "which move is worst", "bad move", "blunder move"
        ))
        asks_best_move = any(phrase in q_intent for phrase in (
            "best move", "top move", "what should i play", "what move should i play",
            "what is the best", "suggest a move", "recommend a move", "best continuation"
        ))
        asks_move_explanation = any(phrase in q_intent for phrase in (
            "why is it best", "why is this best", "why this move", "why not",
            "explain this move", "is this move good"
        ))
        has_game_context = bool(self.coach_board.board.move_stack) and bool(self.chat_messages)
        needs_position_analysis = (
            self._coach_play_active or question_uses_move_notation(question)
            or asks_best_move or asks_worst_move or asks_move_explanation
        )
        if needs_position_analysis and not self._engine_context_ready:
            if self.position_analysis_worker and self.position_analysis_worker.isRunning():
                self.chat_status.setText("Stockfish is already analysing the current position. Please wait…")
                return
            self._pending_engine_question = question
            self._chat_position_override = self.coach_board.board.copy(stack=True)
            self.chat_input.clear()
            self.chat_send.setEnabled(False)
            self.position_analysis_worker = PositionAnalysisWorker(
                self.coach_board.board, seconds=2.5 if asks_worst_move else 1.5,
                analyse_worst=asks_worst_move,
            )
            self.position_analysis_worker.completed.connect(self.on_question_position_analysed)
            self.position_analysis_worker.evaluation_ready.connect(self.on_coach_position_evaluation_ready)
            self.position_analysis_worker.failed.connect(self.on_question_analysis_failed)
            self.position_analysis_worker.status.connect(self.chat_status.setText)
            self.position_analysis_worker.start()
            return
        self._engine_context_ready = False
        if not is_chess_question(question, has_game_context=has_game_context):
            self.chat_transcript.append(
                "<p style='color:#FFCC80'><b>KnightMind:</b> I can help only with chess-related "
                "questions. Ask me about chess rules, moves, openings, tactics, strategy, or endgames.</p>"
            )
            self.chat_status.setText("Only chess-related questions are allowed.")
            self.chat_input.clear()
            return
        q = " ".join(question.lower().replace(",", " ").split())
        play_italian = (
            "italian" in q and any(word in q for word in ("play", "show", "load", "set up", "setup"))
            and any(word in q for word in ("board", "position", "opening"))
        )
        self.chat_transcript.append(f"<p><b style='color:#8FC5FF'>You:</b> {html.escape(question)}</p>")
        self.chat_input.clear()
        if play_italian:
            self.play_italian_opening_on_board()
            return
        if self.answer_known_opening_question(question):
            return
        if self.chat_model_mode.currentText() == "Hugging Face Cloud" and not self.hf_token_input.text().strip() and not os.environ.get("HF_TOKEN"):
            self.chat_status.setText("Cloud mode needs a Hugging Face access token. See the token instructions above.")
            self.chat_transcript.append(
                "<p style='color:#FFB4A9'><b>KnightMind:</b> Enter your Hugging Face access token "
                "in the password field above. Local AI does not need a token.</p>"
            )
            return
        context_board = self._chat_position_override or self.coach_board.board
        self._chat_position_override = None
        fen = context_board.fen()
        history_board = context_board.root()
        current_san_history = []
        for recorded_move in context_board.move_stack:
            current_san_history.append(history_board.san(recorded_move))
            history_board.push(recorded_move)
        current_move_history = " ".join(current_san_history) if current_san_history else "No moves recorded."

        # Opening-identification questions must be answered from the actual move
        # history, not by repeating the last Stockfish recommendation.
        q_opening = " ".join(question.lower().replace("?", " ").replace("!", " ").split())
        explicit_opening_question = any(term in q_opening for term in (
            "what is the opening", "which opening", "what opening", "opening is this",
            "name of the opening", "identify the opening", "opening name"
        ))
        # A short "now?" immediately after an opening-identification question means
        # re-identify the opening after the latest move, not request a best move.
        previous_user_texts = [m.get("content", "") for m in self.chat_messages if m.get("role") == "user"]
        previous_user_text = previous_user_texts[-1].lower() if previous_user_texts else ""
        opening_followup = (
            q_opening in {"now", "and now", "what now", "now then"}
            and any(term in previous_user_text for term in ("opening", "what opening", "which opening"))
        )
        if explicit_opening_question or opening_followup:
            opening_name, opening_detail, opening_eco = identify_opening(context_board)
            history_board = context_board.root()
            san_history = []
            for historical_move in context_board.move_stack:
                san_history.append(history_board.san(historical_move))
                history_board.push(historical_move)
            history_text = " ".join(san_history) if san_history else "No moves have been played yet."
            if opening_name == "Unclassified opening" and san_history:
                opening_explanation = "The played move order is not enough to assign a recognised named opening confidently."
            else:
                opening_explanation = f"The recognised opening is {opening_name} ({opening_detail}; ECO {opening_eco})."
            engine_fields = {}
            for context_line in (self._last_engine_context or "").splitlines():
                if ":" in context_line:
                    k, v = context_line.split(":", 1)
                    engine_fields[k.strip().lower()] = v.strip()
            engine_line = ""
            if engine_fields.get("position") == fen:
                score_line = engine_fields.get("evaluation", "evaluation unavailable")
                best_line = engine_fields.get("stockfish top move", "not supplied")
                pv_line = engine_fields.get("principal variation", "not supplied")
                engine_line = f" In the current position, Stockfish evaluates the position at {score_line} and recommends {best_line}; its searched line is {pv_line}. This describes the position after the moves played, not an isolated proof that the last move was best or bad."
            if opening_followup and opening_name == "Ruy Lopez":
                opening_explanation = (
                    "After ...a6, this is the Ruy Lopez (Spanish Opening), Morphy Defence. "
                    "Black attacks the bishop on b5 with the a-pawn. White commonly retreats the bishop "
                    "to a4, while Bxc6 is also a playable Exchange Variation choice; identifying the opening "
                    "does not itself recommend either move."
                )
            opening_answer = f"Move history: {history_text}. {opening_explanation}{engine_line}"
            self._last_chat_answer = opening_answer
            self.chat_messages.append({"role": "user", "content": question})
            self.chat_messages.append({"role": "assistant", "content": opening_answer})
            self.chat_transcript.append(f"<p><b style='color:#55A6FF'>KnightMind:</b> {html.escape(opening_answer)}</p>")
            self.chat_status.setText("Opening identified from the recorded move history")
            if self._speak_next_answer:
                self._speak_next_answer = False
                self.speak_last_answer()
            return

        verified_answer = self.answer_from_verified_engine(question, context_board, self._last_engine_context)
        if verified_answer:
            self._last_chat_answer = verified_answer
            self.chat_messages.append({"role": "user", "content": question})
            self.chat_messages.append({"role": "assistant", "content": verified_answer})
            self.chat_transcript.append(
                f"<p><b style='color:#55A6FF'>KnightMind:</b> {html.escape(verified_answer)}</p>"
            )
            self.chat_status.setText("Answered from the matching Stockfish analysis • no generated move substitution")
            if self._speak_next_answer:
                self._speak_next_answer = False
                self.speak_last_answer()
            return
        self.chat_messages.append({
            "role": "user",
            "content": (
                f"User question: {question}\n"
                f"Verified study-board FEN: {fen}\n"
                f"Complete recorded move history (SAN): {current_move_history}\n"
                f"Side to move: {'White' if context_board.turn else 'Black'}.\n"
                f"Pieces on squares (from python-chess): {', '.join(f'{chess.square_name(sq)}={piece.symbol()}' for sq, piece in context_board.piece_map().items()) or 'no pieces'}.\n"
                f"Legal moves in this position (SAN, generated by python-chess): {', '.join(context_board.san(m) for m in list(context_board.legal_moves)[:40]) or 'none'}.\n"
                f"Verified Stockfish analysis (when available): {self._last_engine_context or 'Not requested for this question.'}\n"
                "When Stockfish analysis is supplied, explain its top move and principal variation in context. Do not contradict the engine line or invent alternatives. Clearly say if the engine line is only a short search. /no_think"
            )
        })
        self.chat_transcript.append("<p><i style='color:#AFC1D8'>KnightMind Chess Tutor is preparing an answer…</i></p>")
        self.chat_send.setEnabled(False)
        mode = self.chat_model_mode.currentText()
        self.chat_status.setText("Starting " + mode + "…")
        self.chat_worker = ChessChatWorker(
            list(self.chat_messages), mode=mode,
            hf_token=self.hf_token_input.text(),
            cloud_model=self.hf_model_input.text()
        )
        self.chat_worker.completed.connect(self.chess_chat_done)
        self.chat_worker.failed.connect(self.chess_chat_failed)
        self.chat_worker.status.connect(self.chat_status.setText)
        self.chat_worker.finished.connect(lambda: self.chat_send.setEnabled(True))
        self.chat_worker.start()

    def on_question_position_analysed(self, context):
        self._last_engine_context = context
        question = self._pending_engine_question or ""
        self._pending_engine_question = None
        self._engine_context_ready = True
        self.chat_input.setText(question)
        self.chat_send.setEnabled(True)
        self.chat_status.setText("Stockfish analysis ready. The chess tutor is explaining the position…")
        self.send_chess_question()

    def on_question_analysis_failed(self, message):
        question = self._pending_engine_question or ""
        self._pending_engine_question = None
        self._chat_position_override = None
        self._engine_context_ready = True
        self.chat_send.setEnabled(True)
        self.chat_status.setText(message)
        self.chat_transcript.append(
            f"<p style='color:#FFB4A9'><b>Stockfish:</b> {html.escape(message)}. "
            "You can still ask a general chess question, but no verified engine move is available.</p>"
        )
        if question:
            self.chat_input.setText(question)
            self.send_chess_question()

    def analyze_coach_position(self):
        if self.position_analysis_worker and self.position_analysis_worker.isRunning():
            self.chat_status.setText("Stockfish is already analysing a position…")
            return
        self.analyze_position_button.setEnabled(False)
        self.position_analysis_worker = PositionAnalysisWorker(self.coach_board.board, seconds=2.0)
        self.position_analysis_worker.completed.connect(self.on_manual_position_analysis_done)
        self.position_analysis_worker.evaluation_ready.connect(self.on_coach_position_evaluation_ready)
        self.position_analysis_worker.failed.connect(self.on_manual_position_analysis_failed)
        self.position_analysis_worker.status.connect(self.chat_status.setText)
        self.position_analysis_worker.finished.connect(lambda: self.analyze_position_button.setEnabled(True))
        self.position_analysis_worker.start()

    def on_coach_position_evaluation_ready(self, score_cp):
        """Update the visible coach-board evaluation bar with Stockfish's score."""
        self.coach_board.eval_cp = int(score_cp)
        self.coach_board.refresh()

    def on_manual_position_analysis_done(self, context):
        self._last_engine_context = context
        self.chat_transcript.append(
            f"<p><b style='color:#55A6FF'>Stockfish position analysis:</b><br>"
            f"{html.escape(context).replace(chr(10), '<br>')}</p>"
        )
        self.chat_status.setText("Stockfish analysis complete. Ask the tutor to explain the top move.")

    def on_manual_position_analysis_failed(self, message):
        self.chat_status.setText(message)
        self.chat_transcript.append(f"<p style='color:#FFB4A9'>{html.escape(message)}</p>")

    def chess_chat_done(self, answer):
        self._last_chat_answer = answer
        self.chat_messages.append({"role": "assistant", "content": answer})
        self.chat_transcript.append(f"<p><b style='color:#55A6FF'>KnightMind:</b> {html.escape(answer).replace(chr(10), '<br>')}</p>")
        self.chat_status.setText("Ready • Local ChessCommNet tutor • chess questions only")
        if self._speak_next_answer:
            self._speak_next_answer = False
            self.speak_last_answer()

    def chess_chat_failed(self, message):
        self.chat_status.setText("Chatbot unavailable")
        self.chat_transcript.append(f"<p style='color:#FFB4A9'>{html.escape(message)}</p>")

    def build_analysis_tab(self):
        tab = QWidget(); layout = QVBoxLayout(tab)
        layout.addWidget(QLabel("IMPORT A PGN FROM CHESS.COM OR ANOTHER CHESS APP"))
        self.pgn_input = QTextEdit()
        self.pgn_input.setPlaceholderText('[Event "Casual Game"]\n1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5 *')
        layout.addWidget(self.pgn_input, 2)
        controls = QHBoxLayout()
        self.analysis_seconds = QDoubleSpinBox(); self.analysis_seconds.setRange(.05, 2); self.analysis_seconds.setValue(.15); self.analysis_seconds.setSuffix(" sec / position")
        controls.addWidget(self.analysis_seconds)
        load = QPushButton("Load PGN file"); load.clicked.connect(self.load_pgn); controls.addWidget(load)
        self.analyse_button = QPushButton("Analyse Game"); self.analyse_button.setObjectName("primaryButton"); self.analyse_button.clicked.connect(self.run_pgn_analysis); controls.addWidget(self.analyse_button)
        layout.addLayout(controls)
        self.analysis_progress = QProgressBar(); layout.addWidget(self.analysis_progress)
        self.analysis_status = QLabel("Move labels are KnightMind estimates based on engine evaluation loss.")
        layout.addWidget(self.analysis_status)
        analysis_row = QHBoxLayout()
        self.analysis_board = ChessBoard(); self.analysis_board.input_enabled = False
        analysis_row.addWidget(self.analysis_board, 0, Qt.AlignmentFlag.AlignTop)
        right_analysis = QVBoxLayout()
        self.analysis_table = QTableWidget(0, 7)
        self.analysis_table.setHorizontalHeaderLabels(["Ply", "Side", "Move", "Best move", "Eval loss (cp)", "Assessment", "FEN"])
        self.analysis_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.analysis_table.setColumnHidden(6, True)
        self.analysis_table.itemSelectionChanged.connect(self.show_analysis_position)
        right_analysis.addWidget(self.analysis_table, 1)
        nav = QHBoxLayout()
        self.analysis_prev = QPushButton("◀ Previous"); self.analysis_prev.clicked.connect(lambda: self.select_analysis_row(-1)); nav.addWidget(self.analysis_prev)
        self.analysis_next = QPushButton("Next ▶"); self.analysis_next.clicked.connect(lambda: self.select_analysis_row(1)); nav.addWidget(self.analysis_next)
        self.analysis_eval = QLabel("Evaluation: —")
        self.analysis_eval.setStyleSheet("font-size:16px;font-weight:700;color:#75B8FF;padding:6px")
        nav.addWidget(self.analysis_eval, 1)
        right_analysis.addLayout(nav)
        self.best_move_text = QLabel("Select a move after analysis to inspect the position and engine recommendation."); self.best_move_text.setWordWrap(True); right_analysis.addWidget(self.best_move_text)
        analysis_row.addLayout(right_analysis, 1)
        layout.addLayout(analysis_row, 4)
        self.analysis_summary = QLabel(""); layout.addWidget(self.analysis_summary)
        self.tabs.addTab(tab, "▤  Game Review")

    def load_pgn(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open PGN", "", "PGN files (*.pgn);;All files (*)")
        if path:
            try:
                self.pgn_input.setPlainText(Path(path).read_text(encoding="utf-8-sig"))
            except Exception as exc:
                QMessageBox.critical(self, "Could not open PGN", str(exc))

    def run_pgn_analysis(self):
        if self.pgn_worker and self.pgn_worker.isRunning():
            return
        pgn = self.pgn_input.toPlainText().strip()
        if not pgn:
            QMessageBox.information(self, "PGN required", "Paste a PGN or load a .pgn file first.")
            return
        self.analyse_button.setEnabled(False); self.analysis_progress.setValue(0)
        self.analysis_status.setText("Starting Stockfish… first use downloads it automatically.")
        self.pgn_worker = PgnWorker(pgn, self.analysis_seconds.value())
        self.pgn_worker.progress.connect(self.analysis_progress_update)
        self.pgn_worker.completed.connect(self.pgn_analysis_done)
        self.pgn_worker.failed.connect(self.pgn_analysis_failed)
        self.pgn_worker.finished.connect(lambda: self.analyse_button.setEnabled(True))
        self.pgn_worker.start()

    def analysis_progress_update(self, percent, message):
        if percent:
            self.analysis_progress.setValue(percent)
        self.analysis_status.setText(message)

    def pgn_analysis_failed(self, message):
        self.analysis_status.setText("Analysis failed.")
        QMessageBox.critical(self, "PGN analysis", message)

    def pgn_analysis_done(self, data):
        rows = data["rows"]
        self.pgn_rows = rows
        self.analysis_table.setRowCount(len(rows))
        counts = {name: 0 for name in ("Brilliant? (heuristic)", "Great", "Best", "Excellent", "Good", "Inaccuracy", "Mistake", "Blunder")}
        for row_index, row in enumerate(rows):
            counts[row["label"]] += 1
            values = [row["move"], row["side"], row["san"], row["best_move"], row["loss"], row["label"], row["before_fen"]]
            for column, value in enumerate(values):
                self.analysis_table.setItem(row_index, column, QTableWidgetItem(str(value)))
        self.analysis_summary.setText("   |   ".join(f"{name}: {count}" for name, count in counts.items()))
        if rows: self.analysis_table.selectRow(0)
        headers = data["headers"]
        self.analysis_status.setText(f"Finished: {headers.get('White', 'White')} vs {headers.get('Black', 'Black')} • {data['total']} plies")

    def select_analysis_row(self, delta):
        count = self.analysis_table.rowCount()
        if not count:
            return
        current = self.analysis_table.currentRow()
        target = max(0, min(count - 1, (current if current >= 0 else 0) + delta))
        self.analysis_table.selectRow(target)

    def show_analysis_position(self):
        row = self.analysis_table.currentRow()
        if row < 0 or not self.pgn_rows: return
        data = self.pgn_rows[row]
        board = chess.Board(data["before_fen"])
        self.analysis_board.board = board; self.analysis_board.refresh(); self.analysis_board.best_move = chess.Move.from_uci(data["best_uci"]) if data.get("best_uci") else None; self.analysis_board.update()
        eval_text = data.get("eval_before", 0) / 100
        self.analysis_eval.setText(f"Position eval: {eval_text:+.2f} pawns  •  Loss: {data['loss']} cp")
        self.best_move_text.setText(f"YOUR MOVE: {data['san']}\nASSESSMENT: {data['label']}\nBEST MOVE: {data['best_move']}\nBEST CONTINUATION: {data.get('best_line', '—')}\n\nWHY THIS MOVE: The blue arrow shows Stockfish's top move in the position before your selected move. Compare the suggested move and continuation with the game move, then step through the game to follow the evaluation.\n\nThis is engine-based feedback; explanations are concise instructional guidance, not Chess.com's proprietary text.")

    def build_account_tab(self):
        tab = QWidget(); layout = QVBoxLayout(tab)
        layout.addWidget(QLabel("CHESS.COM PUBLIC ACCOUNT STATISTICS — no password or login required"))
        row = QHBoxLayout()
        self.chesscom_username = QLineEdit(); self.chesscom_username.setPlaceholderText("Chess.com username"); row.addWidget(self.chesscom_username)
        self.archive_range = QComboBox(); self.archive_range.addItems(["Last 3 months", "Last 6 months", "Last 12 months", "All available"]); row.addWidget(self.archive_range)
        self.fetch_account_button = QPushButton("Load Player Stats"); self.fetch_account_button.setObjectName("primaryButton"); self.fetch_account_button.clicked.connect(self.fetch_account); row.addWidget(self.fetch_account_button)
        layout.addLayout(row)
        self.account_status = QLabel("Enter a public Chess.com username."); layout.addWidget(self.account_status)
        self.account_table = QTableWidget(0, 2); self.account_table.setHorizontalHeaderLabels(["Statistic", "Value"]); self.account_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch); layout.addWidget(self.account_table, 1)
        self.account_report = QTextEdit(); self.account_report.setReadOnly(True); self.account_report.setMaximumHeight(110); layout.addWidget(self.account_report)
        self.tabs.addTab(tab, "◷  Player Stats")

    def fetch_account(self):
        username = self.chesscom_username.text().strip()
        if not username:
            QMessageBox.information(self, "Username required", "Enter your Chess.com username.")
            return
        months = [3, 6, 12, 0][self.archive_range.currentIndex()]
        self.fetch_account_button.setEnabled(False); self.account_status.setText("Fetching public Chess.com archives…")
        self.account_worker = AccountWorker(username, months)
        self.account_worker.progress.connect(self.account_status.setText)
        self.account_worker.completed.connect(self.account_done)
        self.account_worker.failed.connect(self.account_failed)
        self.account_worker.finished.connect(lambda: self.fetch_account_button.setEnabled(True))
        self.account_worker.start()

    def account_done(self, data):
        self.account_data = data
        self.account_status.setText("Account statistics loaded.")
        stats = [("Player", data["username"]), ("Games", data["games"]), ("Wins", data["wins"]), ("Losses", data["losses"]), ("Draws", data["draws"]), ("Win rate", f"{data['win_rate']}%"), ("Average rating", data["average_rating"]), ("Games as White", data["white"]), ("Games as Black", data["black"]), ("Archives checked", data["archives"])]
        self.account_table.setRowCount(len(stats))
        for i, (label, value) in enumerate(stats):
            self.account_table.setItem(i, 0, QTableWidgetItem(str(label))); self.account_table.setItem(i, 1, QTableWidgetItem(str(value)))
        self.account_report.setPlainText("Profile: " + data["url"] + "\nMove-quality totals require PGN analysis; public account data does not provide verified brilliant/blunder counts.")

    def account_failed(self, message):
        self.account_status.setText("Could not fetch account data.")
        QMessageBox.critical(self, "Chess.com account lookup", message)

    def closeEvent(self, event):
        for worker in (self.play_worker, self.pgn_worker, self.account_worker, self.chat_worker, self.voice_worker, self.speak_worker, self.coach_play_worker):
            if worker and worker.isRunning():
                if hasattr(worker, "stop"):
                    worker.stop()
                worker.requestInterruption()
                worker.wait(3000)
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
