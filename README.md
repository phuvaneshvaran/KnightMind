# KnightMind ♟️

### Offline AI-Powered Chess Analysis and Tutoring Application

KnightMind is a desktop chess application that combines chess engine analysis with a local AI model to help players understand positions, evaluate moves, and improve their chess skills.

## Features

- Chessboard with interactive piece movement.
- Play against a local chess AI.
- Stockfish-powered chess analysis.
- AI chess tutor powered by Qwen.
- Move evaluation and position analysis.
- Opening identification.
- Offline operation after initial setup.

## Technologies Used

- Python
- Stockfish Chess Engine
- Qwen Large Language Model
- Python Chess
- Desktop GUI

## Requirements

- Windows 10/11
- Python 3.10
- Sufficient RAM and storage for the selected Qwen model.
- Stockfish chess engine.
- Qwen model.

## Installation

1. Clone or download this repository.
2. Install Python 3.10.
3. Open the project folder in a terminal.
4. Install dependencies:

```bash
pip install -r requirements.txt
```

## Download Qwen Model

Download the Qwen model separately and place its files inside:

```text
KnightMind/models/
```

The model must match the filename and format expected by the application.

## Download Stockfish

Download the Windows version of Stockfish separately.

Official website: https://stockfishchess.org/download/

Place the extracted engine files inside:

```text
KnightMind/engines/
```

## Run KnightMind

Double-click:

```text
run.bat
```

Alternatively, run the application's entry point using the appropriate Python command.

## Offline Support

After installing dependencies and downloading the Qwen model and Stockfish engine, KnightMind is designed to operate locally without an internet connection.

## License

Add your preferred license before distributing the project.