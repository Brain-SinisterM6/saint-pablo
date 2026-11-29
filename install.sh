#!/usr/bin/env bash
# Installs St.Pablo for this user (Linux and macOS), so a new terminal can start it with `stpablo` or `saintpablo`.
#   ./install.sh              normal install
#   ./install.sh --editable   for St.Pablo's developers: changes to this folder apply without reinstalling
#   ./install.sh --uninstall  removes the program (keeps ~/.stpablo settings and ~/projects)
#   ./install.sh --offline-ready   also installs Ollama and the local model without asking (Ollama asks for your password)
#   ./install.sh --online-only     never asks about Ollama or the local model
# shortcut: Linux and macOS only; the full installer for Windows, updates and uninstall comes in week 16.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/stpablo"
BIN="$HOME/.local/bin"
COMMANDS=(stpablo saintpablo)
EDITABLE="" UNINSTALL="" OFFLINE=""   # OFFLINE: "yes" (--offline-ready), "no" (--online-only), "" (ask)
for arg in "$@"; do
  case "$arg" in
    --editable) EDITABLE=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --offline-ready) OFFLINE=yes ;;
    --online-only) OFFLINE=no ;;
    *) echo "Unknown option: $arg (see the top of install.sh)" >&2; exit 1 ;;
  esac
done

if [[ -n "$UNINSTALL" ]]; then
  for c in "${COMMANDS[@]}"; do
    [[ -L "$BIN/$c" && "$(readlink "$BIN/$c")" == "$HOME_DIR/venv/bin/$c" ]] && rm "$BIN/$c"
  done
  rm -rf "$HOME_DIR/venv"
  echo "St.Pablo is removed. Your settings (~/.stpablo) and projects (~/projects) were kept."
  command -v ollama >/dev/null && echo "Ollama and its models were kept (other programs may use them). To remove them: https://github.com/ollama/ollama/blob/main/docs/linux.md#uninstall"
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
if [[ -n "$EDITABLE" ]]; then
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

# ---- Offline mode (optional): Ollama runs the AI model on this computer ----
ask() {   # ask "question": yes only on y/yes; --offline-ready answers yes, and nothing is asked without a person to answer
  [[ "$OFFLINE" == yes ]] && return 0
  local answer
  read -r -p "$1 [y/N] " answer || return 1
  [[ "$answer" =~ ^[Yy]([Ee][Ss])?$ ]]
}

ollama_up() {   # waits up to 20 seconds for Ollama to answer (it starts as a service right after installing)
  for _ in $(seq 1 20); do
    "$HOME_DIR/venv/bin/python" -c 'import sys; from stpablo.core import local, settings; sys.exit(0 if local.running(settings.load()) else 1)' && return 0
    sleep 1
  done
  return 1
}

install_ollama() {
  case "$(uname -s)" in
    Linux)
      command -v curl >/dev/null || { echo "  Ollama's installer needs curl. On Ubuntu: sudo apt install curl"; return 1; }
      local tmp
      tmp="$(mktemp)"
      echo "  Downloading Ollama's official installer from ollama.com..."
      if ! curl -fsSL https://ollama.com/install.sh -o "$tmp"; then
        rm -f "$tmp"; echo "  The download failed. Later: curl -fsSL https://ollama.com/install.sh | sh"; return 1
      fi
      echo "  Running it. It asks for your password because it installs Ollama for the whole computer."
      sh "$tmp"; local status=$?
      rm -f "$tmp"
      return $status ;;
    Darwin)
      if command -v brew >/dev/null; then
        brew install ollama && brew services start ollama
      else
        echo "  Download the Ollama app from https://ollama.com/download, open it once, then run: stpablo model pull"
        return 1
      fi ;;
    *) echo "  On this system, install Ollama from https://ollama.com/download"; return 1 ;;
  esac
}

offline_setup() {
  local py="$HOME_DIR/venv/bin/python" model size
  echo
  echo "St.Pablo can also work offline, with an AI model running on this computer: nothing is sent over the internet."
  echo "That needs Ollama (a free program from ollama.com) and one AI model. You can also do this later."
  if command -v ollama >/dev/null; then
    echo "  Ollama is already installed."
  elif ask "Install Ollama now?"; then
    install_ollama || { echo "  Skipped Ollama. St.Pablo works online; see docs/install.md to add offline mode later."; return 0; }
  else
    echo "  Skipped. Later: install Ollama from https://ollama.com, then run: stpablo model pull"
    return 0
  fi
  if ! ollama_up; then
    echo "  Ollama is installed but not running. Start it (ollama serve, or open the Ollama app), then run: stpablo model pull"
    return 0
  fi
  model="$("$py" -c 'from stpablo.core import local, settings; print(local.chosen(settings.load()))')"
  size="$("$py" -c 'import sys; from stpablo.core import local; print(next((s for n, _, s in local.MODELS if n == sys.argv[1]), "a few GB"))' "$model")"
  if "$py" -c 'import sys; from stpablo.core import local, settings; s = settings.load(); sys.exit(0 if local.has(s, sys.argv[1]) and local.has(s, local.EMBED_MODEL) else 1)' "$model" 2>/dev/null; then
    echo "  The AI model $model is already downloaded."
    return 0
  fi
  echo "  St.Pablo would download $model ($size): about 1 hour at 1 MB/s, about 6 minutes at 10 MB/s. A stopped download continues later."
  if ask "Download the AI model now?"; then
    "$HOME_DIR/venv/bin/stpablo" model pull || echo "  The download stopped. Run it again any time: stpablo model pull"
  else
    echo "  Skipped. Later: stpablo model pull"
  fi
}

if [[ "$OFFLINE" == no ]]; then
  echo "Offline mode was not set up (--online-only). Later: see docs/install.md"
elif [[ "$OFFLINE" == yes || -t 0 ]]; then
  offline_setup || echo "Offline mode was not set up. St.Pablo works online; see docs/install.md to add it later."
else
  echo "Offline mode was not set up (no one to ask). Run ./install.sh in a terminal, or use --offline-ready."
fi
echo

case ":$PATH:" in
  *":$BIN:"*) echo "St.Pablo is installed. Open a terminal and type: stpablo (or saintpablo)" ;;
  *)
    for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
      [[ -f "$rc" ]] && ! grep -q 'St.Pablo: commands' "$rc" &&
        printf '\n# St.Pablo: commands in ~/.local/bin\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$rc"
    done
    echo "St.Pablo is installed. Open a NEW terminal and type: stpablo (or saintpablo)" ;;
esac
