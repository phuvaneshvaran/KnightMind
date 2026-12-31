"""Beginner-friendly chess coaching: phase detection, opening recognition and plans."""
from __future__ import annotations
import chess

OPENINGS = [
    (("e4", "e5", "Nf3", "Nc6", "Bc4"), "Italian Game", "Develop quickly, castle, and put pressure on f7. Black should develop naturally and contest the centre."),
    (("e4", "e5", "Nf3", "Nc6", "Bb5"), "Ruy Lopez", "White pressures the c6-knight and the e5-pawn. Develop calmly, castle, and avoid moving the same piece repeatedly."),
    (("e4", "c5"), "Sicilian Defence", "Black fights for the centre asymmetrically. White usually develops actively; Black should develop pieces and watch the d4/e5 squares."),
    (("d4", "d5", "c4"), "Queen's Gambit", "White challenges the d5-pawn and seeks central control. Black can accept or maintain the centre with a sound defence."),
    (("e4", "e6"), "French Defence", "Black prepares a solid pawn chain. White should use space; Black should plan a timely …c5 or …f6 break."),
    (("e4", "c6"), "Caro-Kann Defence", "A solid structure for Black. Develop the light-squared bishop before …e6 when possible and challenge White's centre."),
    (("d4", "Nf6", "c4", "g6"), "King's Indian setup", "Black allows a broad centre and later counterattacks. White should use space while keeping the centre stable."),
    (("Nf3", "d5", "g3"), "King's Indian Attack setup", "White fianchettoes the bishop and builds a flexible kingside setup. Complete development before launching an attack."),
]


def _san_history(board):
    replay = board.root()
    san = []
    for move in board.move_stack:
        san.append(replay.san(move))
        replay.push(move)
    return san


def detect_opening(board):
    history = _san_history(board)
    best = None
    for prefix, name, plan in OPENINGS:
        if len(history) >= len(prefix) and tuple(history[:len(prefix)]) == prefix:
            if best is None or len(prefix) > len(best[0]):
                best = (prefix, name, plan)
    if best:
        return best[1], best[2]
    if len(history) < 10:
        return "Unclassified / developing", "Follow opening principles: fight for the centre, develop knights and bishops, castle early, and avoid unnecessary queen moves."
    return "Opening not in built-in guide", "The move sequence is not in KnightMind's small opening guide. Use the position's piece activity and king safety to choose a plan."


def game_phase(board):
    non_pawn_material = sum((4 if p.piece_type == chess.QUEEN else 2 if p.piece_type in (chess.ROOK, chess.BISHOP, chess.KNIGHT) else 0)
                            for p in board.piece_map().values())
    if board.fullmove_number <= 12 and non_pawn_material >= 22:
        return "Opening"
    if non_pawn_material <= 12 or board.fullmove_number >= 35:
        return "Endgame"
    return "Middlegame"


def _material(board, color):
    values = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}
    return sum(values.get(p.piece_type, 0) for p in board.piece_map().values() if p.color == color)


def coach_position(board):
    """Return useful general guidance for the current position; not a substitute for engine eval."""
    phase = game_phase(board)
    opening, opening_plan = detect_opening(board)
    side = "White" if board.turn else "Black"
    lines = [f"POSITION COACH — {side} to move", f"Game phase: {phase}"]
    if phase == "Opening":
        lines += [f"Opening family: {opening}", f"Plan: {opening_plan}"]
        undeveloped = []
        for color, label in ((chess.WHITE, "White"), (chess.BLACK, "Black")):
            home_rank = 0 if color else 7
            for file_idx, piece_type, name in ((1, chess.KNIGHT, "b-knight"), (6, chess.KNIGHT, "g-knight"), (2, chess.BISHOP, "c-bishop"), (5, chess.BISHOP, "f-bishop")):
                piece = board.piece_at(chess.square(file_idx, home_rank))
                if piece and piece.color == color and piece.piece_type == piece_type:
                    undeveloped.append(f"{label} {name}")
        if undeveloped:
            lines.append("Development reminder: " + ", ".join(undeveloped) + " remain on their starting squares.")
        if not board.has_castling_rights(board.turn):
            lines.append("King safety: you have no castling rights left; keep the king safe and avoid opening the centre carelessly.")
        else:
            lines.append("King safety: consider castling if it is legal and useful.")
    elif phase == "Middlegame":
        lines.append("Plan: improve your least-active piece, look for pawn breaks, and create targets before attacking.")
        lines.append("Before every move, check forcing moves in this order: checks, captures, threats — for both sides.")
        if board.is_check():
            lines.append("Urgent: your king is in check. First find every legal escape, block, or capture of the checking piece.")
        if board.fullmove_number > 15:
            lines.append("Strategic checklist: identify weak pawns, open files for rooks, outposts for knights, and diagonals for bishops.")
    else:
        lines.append("Endgame priorities: activate your king, create a passed pawn, and keep your pieces coordinated.")
        lines.append("Pawn endgames: calculate king opposition and the square of the pawn before pushing a pawn.")
        lines.append("Rook endgames: keep the rook active, usually behind passed pawns, and cut off the enemy king where possible.")
        if len(board.pieces(chess.QUEEN, chess.WHITE)) + len(board.pieces(chess.QUEEN, chess.BLACK)) == 0:
            lines.append("Queens are off the board: king activity and pawn structure often become decisive.")
    white_mat, black_mat = _material(board, chess.WHITE), _material(board, chess.BLACK)
    lines.append(f"Material count (pawn=1, minor=3, rook=5, queen=9): White {white_mat} — Black {black_mat}.")
    if board.is_check():
        lines.append("Tactical alert: the side to move is in check.")
    if board.is_game_over(claim_draw=True):
        lines.append(f"Game status: {board.result(claim_draw=True)} ({board.outcome(claim_draw=True).termination.name.replace('_', ' ').title()}).")
    lines.append("Calculation habit: do not play the first attractive move. Check your opponent's strongest reply before committing.")
    return "\n".join(lines)


LESSONS = {
    "Opening": """OPENING PLAY — YOUR FIRST 10–12 MOVES\n\n1. Fight for the centre: occupy or influence e4, d4, e5 and d5.\n2. Develop knights and bishops before making repeated pawn moves.\n3. Castle to improve king safety and connect your rooks.\n4. Avoid bringing the queen out early unless there is a concrete reason.\n5. Do not move the same piece several times while other pieces remain undeveloped.\n6. Do not grab poisoned pawns; calculate the opponent's forcing replies.\n\nWhite's goal: gain space and complete development.\nBlack's goal: challenge the centre, develop efficiently, and reach a sound position.\n\nPractice: after each opening move, ask: does it control the centre, develop a piece, or improve king safety?""",
    "Middlegame": """MIDDLEGAME PLAY — MAKE A PLAN\n\n1. Improve your worst-placed piece before starting an unsound attack.\n2. Look for forcing moves: checks, captures and direct threats.\n3. Identify weak pawns and squares that cannot be defended by another pawn.\n4. Put rooks on open or semi-open files.\n5. Use knights on stable outposts; use bishops on open diagonals.\n6. Prepare pawn breaks that open lines for your pieces.\n7. When ahead in material, consider exchanges that reduce counterplay; when behind, preserve activity.\n\nAttack checklist: are more of your pieces participating than the defender's? Is the king exposed? Can the opponent counterattack?\n\nPractice: name your opponent's threat before choosing your own move.""",
    "Endgame": """ENDGAME PLAY — ACTIVATE YOUR KING\n\n1. The king becomes an active fighting piece; centralize it when safe.\n2. Create passed pawns and support them with your king and pieces.\n3. Learn opposition in king-and-pawn endings.\n4. Calculate the square of a passed pawn before deciding whether the king can catch it.\n5. Rook endgames reward active rooks: place the rook behind passed pawns when appropriate.\n6. Do not rush pawn pushes; each push can create a permanent weakness.\n7. Know basic mates: king + queen vs king, king + rook vs king, and two-rook ladder mate.\n\nDraw-saving habits: seek a fortress, active checking distance, stalemate resources, or a theoretical drawn setup.\n\nPractice: before exchanging the last pieces, check whether the resulting pawn ending is actually winning."""
}

# Structured, piece-specific learning path. These are original instructional notes,
# not copied Chess.com lessons or proprietary annotations.
COACH_LIBRARY = {
    "Opening fundamentals": "OPENING FUNDAMENTALS\n\nWhite and Black both compete for the centre, develop minor pieces, protect the king and connect the rooks.\n\nMove-order checklist: (1) play a central pawn move when appropriate; (2) develop knights and bishops toward useful squares; (3) avoid repeated moves with the same piece without a concrete reason; (4) castle; (5) prepare a pawn break.\n\nWhite often tries to gain space or initiative. Black aims to challenge White's centre and complete development without falling behind. Always adapt to the opponent's move.",
    "Italian Game — Giuoco Piano": "ITALIAN GAME • GIUOCO PIANO\n\nTypical start: 1.e4 e5 2.Nf3 Nc6 3.Bc4 Bc5.\n\nWhite's ideas: c3 and d4 to build a strong centre, or d3 for a slower setup; develop Nc3, castle, and watch f7. Black's ideas: ...Nf6, ...d6 or ...d5 when tactically sound, castle and challenge the centre.\n\nVariation awareness: after 3...Nf6 the game enters the Two Knights Defence rather than the Giuoco Piano. Do not assume the same plans apply to every Italian move order.",
    "Ruy Lopez — Berlin Defence": "RUY LOPEZ • BERLIN DEFENCE\n\nTypical start: 1.e4 e5 2.Nf3 Nc6 3.Bb5 Nf6.\n\nWhite pressures the e5-knight and often prepares c3 and d4. Black develops actively and challenges White's centre. The Berlin can lead to early queen exchanges and technical endgames; both sides must understand piece activity and pawn structure rather than rely only on an attack.",
    "Sicilian — Open and Najdorf": "SICILIAN DEFENCE • OPEN SICILIAN / NAJDORF\n\nTypical start: 1.e4 c5 2.Nf3 d6 3.d4 cxd4 4.Nxd4 Nf6 5.Nc3 a6.\n\nBlack creates an asymmetrical position and fights for ...d5 or queenside counterplay. White often gains space and may attack on the kingside. In the Najdorf, ...a6 controls b5 and keeps options open. White's fifth move and later setup determine which variation is being played.",
    "French and Caro-Kann structures": "FRENCH & CARO-KANN\n\nFrench: 1.e4 e6 2.d4 d5. Black challenges the centre but may have a light-squared bishop restricted by the pawn chain. Typical breaks include ...c5 and sometimes ...f6.\n\nCaro-Kann: 1.e4 c6 2.d4 d5. Black usually aims for a sound structure and a more reliable route for the light-squared bishop. White may choose the Advance, Exchange or Classical setups. Learn the pawn structure before memorising moves.",
    "Queen's Gambit and Slav": "QUEEN'S GAMBIT FAMILY\n\n1.d4 d5 2.c4 challenges Black's central d5-pawn. In the Queen's Gambit Declined, ...e6 supports d5; in the Slav, ...c6 supports it while leaving the c8-bishop less restricted. White often seeks a central majority or pressure on the queenside. Black should complete development and choose a timely ...c5 or ...e5 break.",
    "Knight strategy — middlegame": "KNIGHTS IN THE MIDDLEGAME\n\nKnights are strongest on stable outposts that cannot be chased by an enemy pawn. They can fork pieces and are useful in closed pawn structures. Look for routes that improve a knight in two or three moves. A knight on the rim is often less active, but tactical reasons can justify an edge square. Before a fork, verify that the target pieces cannot simply move or defend each other.",
    "Bishop strategy — middlegame": "BISHOPS IN THE MIDDLEGAME\n\nBishops thrive on open diagonals and can attack from a distance. Try to open the position when your bishop is more active than the opponent's. A bishop pair can be powerful in open positions. In a closed position, a knight may outperform a bishop. Avoid locking your own bishop behind pawns of the same colour unless the structure or plan justifies it.",
    "Rook strategy — middlegame": "ROOKS IN THE MIDDLEGAME\n\nPlace rooks on open or semi-open files, support passed pawns and coordinate on the seventh rank when safe. Connect rooks before launching speculative operations. Ask whether an exchange gives the opponent an open file or active rook. Rooks need entry squares: control a file first, then invade.",
    "Queen and king safety — middlegame": "QUEEN & KING SAFETY\n\nThe queen is powerful but vulnerable to tempo-gaining attacks. Coordinate it with other pieces; avoid checking without a follow-up. Before attacking, count how many pieces join the attack and how many defend the king. Keep escape squares and back-rank weaknesses in mind. If your king is exposed, trade attacking pieces or create luft when appropriate.",
    "Pawn structure and breaks": "PAWN STRUCTURE & BREAKS\n\nPawns define the position. Identify isolated, doubled, backward and passed pawns. A pawn break changes the structure and opens lines for pieces: common examples include c4/c5, d4/d5, e4/e5 and f-pawn breaks. Prepare breaks with pieces first. Do not push a pawn merely because it attacks something; each push can leave a permanent square or pawn weakness.",
    "King and pawn endings": "KING & PAWN ENDGAMES\n\nThe king becomes an active piece. Learn opposition, corresponding squares, the rule of the square and shouldering. Before pushing a passed pawn, calculate whether the enemy king can enter its square. A king in front of its pawn is often valuable. Count tempi carefully: one tempo can decide the result. Do not exchange into a pawn ending without calculating it.",
    "Rook endgames": "ROOK ENDGAMES\n\nActivity matters more than passive pawn protection. Put the rook behind a passed pawn when possible, cut off the enemy king, and activate your king. Learn the Lucena winning method and Philidor drawing method. In practical positions, use checks from the side or behind and avoid placing your rook passively in front of your own pawns.",
    "Bishop and knight endgames": "BISHOP & KNIGHT ENDGAMES\n\nA bishop is usually better with pawns on both wings and open diagonals; a knight can be stronger with fixed pawns and outposts. With opposite-coloured bishops, attacks can be dangerous even when material is equal. In bishop endings, remember that a rook pawn whose promotion square is the bishop's opposite colour may be a theoretical draw. Keep your king active and create targets on both wings.",
    "Queen and minor-piece endgames": "QUEEN & MINOR-PIECE ENDGAMES\n\nQueens create perpetual-check and mating threats, so king safety remains critical. Coordinate queen and king rather than checking aimlessly. In queen-versus-pawn races, calculate promotion and checking distance. With a minor piece against pawns, use blockades and forks, but do not assume a material edge is automatically winning. Calculate forcing checks, captures and promotions first.",
}
