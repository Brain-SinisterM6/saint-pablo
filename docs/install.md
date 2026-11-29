# Installing St.Pablo

St.Pablo needs Python 3.12 or newer (on Ubuntu: `sudo apt install python3 python3-venv`).

1. Open a terminal in the St.Pablo folder.
2. Run:
   ```
   ./install.sh
   ```
3. Open a new terminal and type `stpablo` (or `saintpablo`). Both start the same program; `stpablo serve` opens the web page.

St.Pablo is installed for your user only, in `~/.local/share/stpablo`, with the two commands in `~/.local/bin`. If that folder was not on your PATH, the installer adds it to `~/.bashrc` (and `~/.zshrc`), which is why a new terminal is needed.

| To | Run |
|---|---|
| Update after getting a new version of the folder | `./install.sh` again |
| Remove the program (settings in `~/.stpablo` and code in `~/projects` are kept) | `./install.sh --uninstall` |
| Work on St.Pablo's own code (changes apply without reinstalling) | `./install.sh --editable` |

Windows: see the "Install (Windows 10 and 11)" section of the README. A Windows installer, and one that does not need the folder, come later.
