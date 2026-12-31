"""Curated common opening recognition and starter catalogue.

For broad coverage the recognizer compares exact SAN prefixes; unknown lines are
reported honestly rather than assigned a guessed variation.
"""
import chess

# SAN sequences are intentionally conservative. ECO/name are standard common labels.
LINES = [
 ("A02", "Bird's Opening", "Bird's Opening", ["f4"]),
 ("C30", "King's Gambit", "King's Gambit", ["e4","e5","f4"]),
 ("C50", "Italian Game", "Giuoco Piano setup", ["e4","e5","Nf3","Nc6","Bc4"]),
 ("C54", "Italian Game", "Giuoco Piano", ["e4","e5","Nf3","Nc6","Bc4","Bc5"]),
 ("C55", "Italian Game", "Two Knights Defence", ["e4","e5","Nf3","Nc6","Bc4","Nf6"]),
 ("C60", "Ruy Lopez", "Ruy Lopez — main line", ["e4","e5","Nf3","Nc6","Bb5"]),
 ("C70", "Ruy Lopez", "Morphy Defence", ["e4","e5","Nf3","Nc6","Bb5","a6"]),
 ("C60", "Ruy Lopez", "Berlin Defence", ["e4","e5","Nf3","Nc6","Bb5","Nf6"]),
 ("C65", "Ruy Lopez", "Berlin Defence", ["e4","e5","Nf3","Nc6","Bb5","Nf6","O-O"]),
 ("B20", "Sicilian Defence", "Open Sicilian setup", ["e4","c5"]),
 ("B33", "Sicilian Defence", "Sveshnikov Variation", ["e4","c5","Nf3","Nc6","d4","cxd4","Nxd4","Nf6","Nc3","e5"]),
 ("B90", "Sicilian Defence", "Najdorf Variation", ["e4","c5","Nf3","d6","d4","cxd4","Nxd4","Nf6","Nc3","a6"]),
 ("C00", "French Defence", "French Defence", ["e4","e6"]),
 ("C10", "French Defence", "Classical setup", ["e4","e6","d4","d5","Nc3","Nf6"]),
 ("B10", "Caro-Kann Defence", "Caro-Kann Defence", ["e4","c6"]),
 ("B12", "Caro-Kann Defence", "Advance Variation", ["e4","c6","d4","d5","e5"]),
 ("D06", "Queen's Gambit", "Queen's Gambit Declined setup", ["d4","d5","c4","e6"]),
 ("D10", "Slav Defence", "Slav Defence", ["d4","d5","c4","c6"]),
 ("A10", "English Opening", "English Opening", ["c4"]),
 ("A04", "Réti Opening", "Réti setup", ["Nf3"]),
 ("A80", "Dutch Defence", "Dutch Defence", ["d4","f5"]),
 ("E60", "King's Indian Defence", "King's Indian setup", ["d4","Nf6","c4","g6"]),
 ("D70", "Grünfeld Defence", "Grünfeld setup", ["d4","Nf6","c4","g6","Nc3","d5"]),
 ("E20", "Nimzo-Indian Defence", "Nimzo-Indian Defence", ["d4","Nf6","c4","e6","Nc3","Bb4"]),
 ("B06", "Pirc Defence", "Pirc setup", ["e4","d6","d4","Nf6","Nc3","g6"]),
 ("B01", "Scandinavian Defence", "Scandinavian Defence", ["e4","d5"]),
]

OPENING_CATALOG = {
 "White": ["King's Pawn Game", "Italian Game", "Ruy Lopez", "Scotch Game", "Vienna Game", "King's Gambit", "Queen's Gambit", "London System", "Catalan Opening", "English Opening", "Réti Opening", "Bird's Opening", "King's Indian Attack"],
 "Black": ["Sicilian Defence", "French Defence", "Caro-Kann Defence", "Scandinavian Defence", "Pirc Defence", "Alekhine's Defence", "Modern Defence", "Philidor Defence", "Petrov's Defence", "Queen's Gambit Declined", "Slav Defence", "King's Indian Defence", "Grünfeld Defence", "Nimzo-Indian Defence", "Dutch Defence", "Benoni Defence"]
}

def identify_opening(board):
    sans=[]; replay=chess.Board()
    for move in board.move_stack:
        sans.append(replay.san(move)); replay.push(move)
    match=None
    for line in LINES:
        seq=line[3]
        if len(sans)>=len(seq) and sans[:len(seq)]==seq:
            if match is None or len(seq)>len(match[3]): match=line
    if match:
        eco,name,var,_=match
        # If a known line continues beyond its named branch, retain the named variation.
        return name,var,eco
    if not sans: return "Starting position", "—", "—"
    first=sans[0]
    if first in ("e4","d4","c4","Nf3"): return "Unclassified opening", "Developing line — variation not in the built-in recognizer", "—"
    return "Unclassified opening", "No verified variation match", "—"
