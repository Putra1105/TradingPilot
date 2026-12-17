"""Encryption at rest for credentials entered on the dashboard (exchange API keys, the
Telegram API hash and login session).

The key comes from SECRETS_KEY, or else from a key file next to the Telegram session
(.secrets/secrets.key), created on first use with owner-only permissions. Losing the key
only means the credentials have to be entered again.
"""

import contextlib
import os
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import Settings, get_settings


class SecretsUnavailable(RuntimeError):
    """The stored value cannot be decrypted (wrong or replaced key)."""


class SecretBox:
    def __init__(self, key: bytes) -> None:
        self._fernet = Fernet(key)

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken as exc:
            raise SecretsUnavailable(
                "stored credentials cannot be decrypted: the secrets key changed"
            ) from exc


def _load_or_create_key(path: Path) -> bytes:
    if path.exists():
        return path.read_bytes().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # Another process created it first: use theirs.
        return path.read_bytes().strip()
    with os.fdopen(fd, "wb") as handle:
        handle.write(key)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    return key


def make_secret_box(settings: Settings) -> SecretBox:
    if settings.secrets_key is not None:
        return SecretBox(settings.secrets_key.get_secret_value().encode())
    return SecretBox(_load_or_create_key(Path(settings.secrets_key_file)))


@lru_cache
def get_secret_box() -> SecretBox:
    return make_secret_box(get_settings())


def mask(value: str, visible: int = 4) -> str:
    """'abcd…wxyz'-style hint that is safe to show on the dashboard."""
    if len(value) <= visible * 2:
        return "…" + value[-visible:] if len(value) > visible else "…"
    return f"{value[:visible]}…{value[-visible:]}"
