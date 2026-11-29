# saint-pablo

Your offline AI support.

Saint Pablo is a developer assistant built around an AI model that runs on your own computer, so you can get help with your code without sending it anywhere or needing an internet connection.

Status: early development. It can also use an online AI provider of your choice.

## Install (Linux and macOS)

Needs Python 3.12 or newer.

```
git clone https://github.com/Brain-SinisterM6/saint-pablo.git
cd saint-pablo
./install.sh
```

More in [docs/install.md](docs/install.md) and [docs/adding-ai-providers.md](docs/adding-ai-providers.md).

## Install (Windows 10 and 11)

Not yet tested on Windows; a Windows installer is planned. Until then, install it by hand:

1. **Install Python 3.12 or newer** from [python.org](https://www.python.org/downloads/windows/). In the installer, tick **"Add python.exe to PATH"**. Or, in PowerShell:
   ```
   winget install Python.Python.3.12
   ```
2. **Get the code.** Either install [Git](https://git-scm.com/download/win) (`winget install Git.Git`) and run:
   ```
   git clone https://github.com/Brain-SinisterM6/saint-pablo.git
   ```
   or click **Code > Download ZIP** on this page and unzip it.
3. **Open PowerShell in the `saint-pablo` folder** (in File Explorer: open the folder, then type `powershell` in the address bar and press Enter), and run:
   ```
   py -m venv .venv
   .venv\Scripts\python -m pip install .
   ```
4. **Start it** from that folder:
   ```
   .venv\Scripts\stpablo            # in the terminal
   .venv\Scripts\stpablo serve      # in your browser at http://127.0.0.1:8080
   ```
   To type just `stpablo` from any folder, add the full path of `saint-pablo\.venv\Scripts` to your user **Path** (Start > "Edit environment variables for your account" > Path > Edit > New), then open a new PowerShell window.

Your AI provider keys are kept in Windows Credential Manager. To update after getting a new version, run step 3 again. To remove it, delete the `saint-pablo` folder (your settings are in `%USERPROFILE%\.stpablo`).

## Use

```
stpablo            # in the terminal
stpablo serve      # in your browser at http://127.0.0.1:8080
```

Type `help` to see what it can do.

## Offline

On Linux and macOS, `./install.sh` offers to set this up at the end (Ollama, then the AI model); just answer yes. Otherwise:

1. Install [Ollama](https://ollama.com) (it runs the AI model on your computer).
2. Download a model once: `stpablo model pull` (St.Pablo picks one that fits your computer's memory; `stpablo model` shows it).

Then go offline: `stpablo mode offline`, or type `go offline`. In offline mode nothing is sent over the internet.

Small local models are slower and less capable than online ones. When a task is too big for the local model, it says so and you choose: keep it for later, send that one task online, or try anyway.

## Development

```
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

## Licence

The code is under the [Apache License 2.0](LICENSE). The names "St.Pablo" and "Saint Pablo" and the St.Pablo logo are not covered by the licence: a modified version must use another name and logo.
