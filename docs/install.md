# Installing St.Pablo

St.Pablo needs Python 3.12 or newer (on Ubuntu: `sudo apt install python3 python3-venv`).

1. Open a terminal in the St.Pablo folder.
2. Run:
   ```
   ./install.sh
   ```
3. Open a new terminal and type `stpablo` (or `saintpablo`). Both start the same program; `stpablo serve` opens the web page.

At the end, the installer offers offline mode, where the AI model runs on your computer and nothing is sent over the internet:

- **Install Ollama now? [y/N]** Ollama is the free program that runs the model. On yes, its official installer is downloaded from ollama.com and run; it asks for your password because it installs for the whole computer. On macOS, Homebrew is used when you have it. Skipped if Ollama is already installed.
- **Download the AI model now? [y/N]** One model of about 2 to 3.4 GB, chosen for your computer's memory. A stopped download continues the next time.

Answering no (or just Enter) skips that step: St.Pablo still works with an online AI provider, and you can add offline mode later with Ollama from [ollama.com](https://ollama.com) and `stpablo model pull`.

St.Pablo is installed for your user only, in `~/.local/share/stpablo`, with the two commands in `~/.local/bin`. If that folder was not on your PATH, the installer adds it to `~/.bashrc` (and `~/.zshrc`), which is why a new terminal is needed.

| To | Run |
|---|---|
| Update after getting a new version of the folder | `./install.sh` again |
| Remove the program (settings in `~/.stpablo`, code in `~/projects`, Ollama and its models are kept) | `./install.sh --uninstall` |
| Work on St.Pablo's own code (changes apply without reinstalling) | `./install.sh --editable` |
| Install with offline mode, without questions (Ollama still asks for your password) | `./install.sh --offline-ready` |
| Install without any questions about offline mode | `./install.sh --online-only` |

Windows: see the "Install (Windows 10 and 11)" section of the README. A Windows installer, and one that does not need the folder, come later.
