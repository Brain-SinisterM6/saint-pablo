# saint-pablo

Your offline AI support.

Saint Pablo is a developer assistant built around an AI model that runs on your own computer, so you can get help with your code without sending it anywhere or needing an internet connection.

Status: early development. Offline model support is in progress; until then it can use an online AI provider of your choice.

## Install (Linux and macOS)

Needs Python 3.12 or newer.

```
git clone https://github.com/Brain-SinisterM6/saint-pablo.git
cd saint-pablo
./install.sh
```

More in [docs/install.md](docs/install.md) and [docs/adding-ai-providers.md](docs/adding-ai-providers.md).

## Use

```
stpablo            # in the terminal
stpablo serve      # in your browser at http://127.0.0.1:8080
```

Type `help` to see what it can do.

## Development

```
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

## Licence

The code is under the [Apache License 2.0](LICENSE). The names "St.Pablo" and "Saint Pablo" and the St.Pablo logo are not covered by the licence: a modified version must use another name and logo.
