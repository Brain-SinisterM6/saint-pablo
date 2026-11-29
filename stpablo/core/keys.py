"""API keys, kept only in the system's password store (keyring): never in a file, a log or the screen (roadmap week 3)."""
import keyring
from keyring.errors import KeyringError

SERVICE = "stpablo"


class NoKeyStore(Exception):
    """This computer has no password store St.Pablo can use; the key is not saved anywhere else."""


def _set(provider: str, key: str) -> None:
    keyring.set_password(SERVICE, provider, key)


def _get(provider: str) -> str | None:
    return keyring.get_password(SERVICE, provider)


def _delete(provider: str) -> None:
    keyring.delete_password(SERVICE, provider)


def save(provider: str, key: str) -> None:
    try:
        _set(provider, key)
    except KeyringError as e:
        raise NoKeyStore(str(e)) from e


def get(provider: str) -> str | None:
    try:
        return _get(provider)
    except KeyringError:
        return None


def remove(provider: str) -> None:
    try:
        _delete(provider)
    except KeyringError:
        pass
