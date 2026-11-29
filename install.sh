#!/usr/bin/env bash
# Installs St.Pablo for this user (Linux and macOS), so a new terminal can start it with `stpablo` or `saintpablo`.
#   ./install.sh              normal install
#   ./install.sh --editable   for St.Pablo's developers: changes to this folder apply without reinstalling
#   ./install.sh --uninstall  removes the program (keeps ~/.stpablo settings and ~/projects)
# shortcut: Linux and macOS only; the full installer for Windows, updates and uninstall comes in week 16.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/stpablo"
BIN="$HOME/.local/bin"
COMMANDS=(stpablo saintpablo)

if [[ "${1:-}" == "--uninstall" ]]; then
  for c in "${COMMANDS[@]}"; do
    [[ -L "$BIN/$c" && "$(readlink "$BIN/$c")" == "$HOME_DIR/venv/bin/$c" ]] && rm "$BIN/$c"
  done
  rm -rf "$HOME_DIR/venv"
  echo "St.Pablo is removed. Your settings (~/.stpablo) and projects (~/projects) were kept."
  exit 0
fi

PY=""
for p in python3.13 python3.12 python3; do
  if command -v "$p" >/dev/null && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then PY="$p"; break; fi
done
if [[ -z "$PY" ]]; then
  echo "St.Pablo needs Python 3.12 or newer. On Ubuntu: sudo apt install python3 python3-venv" >&2
  exit 1
fi

echo "St.Pablo is installing with $($PY --version)..."
mkdir -p "$HOME_DIR" "$BIN"
if ! "$PY" -m venv --clear "$HOME_DIR/venv" 2>/dev/null; then
  echo "Python cannot create environments here. On Ubuntu: sudo apt install python3-venv, then run this again." >&2
  exit 1
fi
if [[ "${1:-}" == "--editable" ]]; then
  "$HOME_DIR/venv/bin/pip" install --quiet --timeout 60 --retries 10 -e "$SRC"
else
  "$HOME_DIR/venv/bin/pip" install --quiet --timeout 60 --retries 10 "$SRC"
fi

for c in "${COMMANDS[@]}"; do
  if [[ -e "$BIN/$c" && ! -L "$BIN/$c" ]]; then
    echo "Skipped $BIN/$c: a different program already uses that name." >&2
    continue
  fi
  ln -sf "$HOME_DIR/venv/bin/$c" "$BIN/$c"
done

case ":$PATH:" in
  *":$BIN:"*) echo "St.Pablo is installed. Open a terminal and type: stpablo (or saintpablo)" ;;
  *)
    for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
      [[ -f "$rc" ]] && ! grep -q 'St.Pablo: commands' "$rc" &&
        printf '\n# St.Pablo: commands in ~/.local/bin\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$rc"
    done
    echo "St.Pablo is installed. Open a NEW terminal and type: stpablo (or saintpablo)" ;;
esac
