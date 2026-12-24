#!/usr/bin/env bash
# CIE PACK - one-command runner for macOS/Linux
# Usage (after publishing): curl -fsSL https://raw.githubusercontent.com/Sudafox/CIE-PACK/main/run.sh | bash
set -e
REPO="https://github.com/Sudafox/CIE-PACK.git"
DIR="$HOME/CIE-PACK"
if [ -d "$DIR/.git" ]; then git -C "$DIR" pull; else git clone "$REPO" "$DIR"; fi
cd "$DIR"
python3 -m pip install --upgrade pymupdf
python3 server.py
