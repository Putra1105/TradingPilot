"""Telegram login from the dashboard: API id/hash, phone number, login code, 2FA password.

The login spans several HTTP requests, so the half-finished login (Telethon string session
plus phone_code_hash) is kept encrypted in Redis for a few minutes. The finished session is
stored encrypted in telegram_accounts, where the listener picks it up.

The login code and the 2FA password are passed straight to Telegram and never stored or
logged.
"""

import asyncio
import contextlib
import json
import re
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session
from telethon import TelegramClient, errors
from telethon.sessions import StringSession

from app.core.secrets import SecretBox, SecretsUnavailable
from app.db.models import TelegramAccount
from app.services.connections import ConnectionProblem, record_connection_event

LOGIN_KEY_PREFIX = "tradepilot:telegram:login:"
PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def login_key(tenant_id: uuid.UUID) -> str:
    return f"{LOGIN_KEY_PREFIX}{tenant_id}"


class KeyValueStore(Protocol):
    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str, ex: int | None = None) -> Any: ...
    def delete(self, key: str) -> Any: ...


ClientFactory = Callable[[str, int, str], TelegramClient]


def string_session_client(session: str, api_id: int, api_hash: str) -> TelegramClient:
    return TelegramClient(StringSession(session), api_id, api_hash)


def normalize_phone(raw: str) -> str:
    phone = re.sub(r"[\s\-().]", "", raw)
    if phone.startswith("00"):
        phone = "+" + phone[2:]
    if phone.startswith("0"):
        raise ConnectionProblem(
            "Tulis nomor dengan kode negara, tanpa 0 di depan. Contoh: 0812… menjadi +62812…"
        )
    if not phone.startswith("+"):
        phone = "+" + phone
    if not PHONE_RE.match(phone):
        raise ConnectionProblem("Nomor HP tidak valid. Contoh format: +6281234567890")
    return phone


def phone_hint(phone: str) -> str:
    return f"{phone[:4]}…{phone[-3:]}"


def _code_type(sent: Any) -> str:
    name = type(getattr(sent, "type", None)).__name__
    if "App" in name:
        return "app"
    if "Sms" in name:
        return "sms"
    if "Call" in name or "FlashCall" in name:
        return "call"
    return "other"


def _telegram_problem(exc: Exception) -> ConnectionProblem:
    """Turn a Telethon error into a message for the dashboard."""
    if isinstance(exc, errors.FloodWaitError):
        return ConnectionProblem(
            f"Terlalu banyak percobaan. Telegram meminta menunggu {exc.seconds} detik."
        )
    messages: list[tuple[type[Exception], str]] = [
        (errors.ApiIdInvalidError, "API ID / API Hash tidak valid. Cek lagi di my.telegram.org."),
        (errors.PhoneNumberInvalidError, "Nomor HP tidak valid. Contoh format: +6281234567890"),
        (errors.PhoneNumberBannedError, "Nomor ini diblokir oleh Telegram."),
        (errors.PhoneNumberUnoccupiedError, "Nomor ini belum terdaftar di Telegram."),
        (errors.PhoneCodeInvalidError, "Kode login salah. Cek lagi kodenya di aplikasi Telegram."),
        (errors.PhoneCodeExpiredError, "Kode login kedaluwarsa. Kirim kode baru."),
        (errors.PhoneCodeEmptyError, "Kode login kosong."),
        (errors.PasswordHashInvalidError, "Password 2FA salah."),
        (errors.AuthKeyUnregisteredError, "Sesi login berakhir. Mulai lagi dari nomor HP."),
    ]
    for error_type, message in messages:
        if isinstance(exc, error_type):
            return ConnectionProblem(message)
    return ConnectionProblem(f"Telegram menolak: {exc}")


@dataclass
class TelegramStatus:
    configured: bool
    api_id: int | None = None
    logged_in: bool = False
    display_name: str | None = None
    username: str | None = None
    user_id: str | None = None
    phone_hint: str | None = None
    logged_in_at: datetime | None = None
    pending_step: str | None = None
    pending_phone_hint: str | None = None
    pending_code_type: str | None = None


class TelegramWebLogin:
    def __init__(
        self,
        session: Session,
        box: SecretBox,
        store: KeyValueStore,
        tenant_id: uuid.UUID,
        *,
        ttl_seconds: int = 600,
        client_factory: ClientFactory = string_session_client,
    ) -> None:
        self.session = session
        self.box = box
        self.store = store
        self.tenant_id = tenant_id
        self.ttl_seconds = ttl_seconds
        self.client_factory = client_factory

    # -- state ---------------------------------------------------------------------------

    def account(self) -> TelegramAccount | None:
        return self.session.scalar(
            select(TelegramAccount).where(TelegramAccount.tenant_id == self.tenant_id)
        )

    def _require_account(self) -> tuple[TelegramAccount, str]:
        account = self.account()
        if account is None:
            raise ConnectionProblem("Isi API ID dan API Hash dulu.")
        try:
            return account, self.box.decrypt(account.api_hash_encrypted)
        except SecretsUnavailable as exc:
            raise ConnectionProblem("API Hash tersimpan tidak bisa dibaca: isi ulang.") from exc

    def _pending(self) -> dict[str, Any] | None:
        raw = self.store.get(login_key(self.tenant_id))
        if not raw:
            return None
        try:
            return json.loads(self.box.decrypt(raw))
        except (SecretsUnavailable, ValueError):
            self.cancel()
            return None

    def _save_pending(self, state: dict[str, Any]) -> None:
        self.store.set(
            login_key(self.tenant_id), self.box.encrypt(json.dumps(state)), ex=self.ttl_seconds
        )

    def cancel(self) -> None:
        self.store.delete(login_key(self.tenant_id))

    def status(self) -> TelegramStatus:
        account = self.account()
        if account is None:
            return TelegramStatus(configured=False)
        pending = self._pending()
        if pending is not None and pending.get("api_id") != account.api_id:
            self.cancel()
            pending = None
        return TelegramStatus(
            configured=True,
            api_id=account.api_id,
            logged_in=account.session_encrypted is not None,
            display_name=account.display_name,
            username=account.username,
            user_id=account.user_id,
            phone_hint=account.phone_hint,
            logged_in_at=account.logged_in_at,
            pending_step=pending.get("step") if pending else None,
            pending_phone_hint=phone_hint(pending["phone"]) if pending else None,
            pending_code_type=pending.get("code_type") if pending else None,
        )

    # -- steps ---------------------------------------------------------------------------

    def save_credentials(self, api_id: int, api_hash: str) -> TelegramStatus:
        account = self.account()
        if account is None:
            account = TelegramAccount(
                id=uuid.uuid4(), tenant_id=self.tenant_id, api_id=api_id, session_version=0
            )
            self.session.add(account)
            changed = True
        else:
            changed = account.api_id != api_id or (
                self._decrypt_or_none(account.api_hash_encrypted) != api_hash
            )
        account.api_id = api_id
        account.api_hash_encrypted = self.box.encrypt(api_hash)
        if changed:
            # A session belongs to the API id it was made with: log in again.
            if account.session_encrypted is not None:
                self._forget_session(account)
            self.cancel()
            record_connection_event(
                self.session,
                self.tenant_id,
                account.id,
                None,
                "TELEGRAM_CREDENTIALS_SAVED",
                {"api_id": api_id},
            )
        self.session.flush()
        return self.status()

    def _decrypt_or_none(self, token: str | None) -> str | None:
        if token is None:
            return None
        try:
            return self.box.decrypt(token)
        except SecretsUnavailable:
            return None

    def start(self, raw_phone: str) -> TelegramStatus:
        phone = normalize_phone(raw_phone)
        account, api_hash = self._require_account()

        async def send() -> tuple[str, str, str]:
            client = self.client_factory("", account.api_id, api_hash)
            await client.connect()
            try:
                sent = await client.send_code_request(phone)
                return client.session.save(), sent.phone_code_hash, _code_type(sent)
            finally:
                await client.disconnect()

        session_str, code_hash, code_type = self._run(send)
        self._save_pending(
            {
                "step": "code",
                "api_id": account.api_id,
                "phone": phone,
                "phone_code_hash": code_hash,
                "code_type": code_type,
                "session": session_str,
            }
        )
        return self.status()

    def submit_code(self, raw_code: str) -> TelegramStatus:
        code = re.sub(r"\D", "", raw_code)
        if not 4 <= len(code) <= 8:
            raise ConnectionProblem("Kode login berupa 4–8 angka.")
        pending = self._pending_for("code")
        account, api_hash = self._require_account()

        async def sign_in() -> tuple[str, Any | None]:
            client = self.client_factory(pending["session"], account.api_id, api_hash)
            await client.connect()
            try:
                try:
                    await client.sign_in(
                        pending["phone"], code, phone_code_hash=pending["phone_code_hash"]
                    )
                except errors.SessionPasswordNeededError:
                    return client.session.save(), None
                return client.session.save(), await client.get_me()
            finally:
                await client.disconnect()

        session_str, me = self._run(sign_in)
        if me is None:
            self._save_pending({**pending, "step": "password", "session": session_str})
            return self.status()
        return self._finish(account, pending["phone"], session_str, me)

    def submit_password(self, password: str) -> TelegramStatus:
        if not password:
            raise ConnectionProblem("Password 2FA kosong.")
        pending = self._pending_for("password")
        account, api_hash = self._require_account()

        async def check() -> tuple[str, Any]:
            client = self.client_factory(pending["session"], account.api_id, api_hash)
            await client.connect()
            try:
                await client.sign_in(password=password)
                return client.session.save(), await client.get_me()
            finally:
                await client.disconnect()

        session_str, me = self._run(check)
        return self._finish(account, pending["phone"], session_str, me)

    def logout(self) -> TelegramStatus:
        account, api_hash = self._require_account()
        self.cancel()
        if account.session_encrypted is not None:
            old = self._decrypt_or_none(account.session_encrypted)
            if old:
                self._log_out_quietly(old, account.api_id, api_hash)
            self._forget_session(account)
            record_connection_event(
                self.session, self.tenant_id, account.id, "LOGGED_IN", "LOGGED_OUT", None
            )
        self.session.flush()
        return self.status()

    # -- helpers -------------------------------------------------------------------------

    def _pending_for(self, step: str) -> dict[str, Any]:
        pending = self._pending()
        if pending is None:
            raise ConnectionProblem("Sesi login sudah kedaluwarsa. Mulai lagi dari nomor HP.")
        if pending.get("step") != step:
            raise ConnectionProblem("Urutan login tidak sesuai. Mulai lagi dari nomor HP.")
        return pending

    def _finish(
        self, account: TelegramAccount, phone: str, session_str: str, me: Any
    ) -> TelegramStatus:
        api_hash = self.box.decrypt(account.api_hash_encrypted)
        previous = self._decrypt_or_none(account.session_encrypted)
        if previous and previous != session_str:
            self._log_out_quietly(previous, account.api_id, api_hash)
        name = " ".join(p for p in (me.first_name, getattr(me, "last_name", None)) if p)
        account.session_encrypted = self.box.encrypt(session_str)
        account.session_version = (account.session_version or 0) + 1
        account.user_id = str(me.id)
        account.display_name = name or None
        account.username = getattr(me, "username", None)
        account.phone_hint = phone_hint(phone)
        account.logged_in_at = datetime.now(UTC)
        record_connection_event(
            self.session,
            self.tenant_id,
            account.id,
            None,
            "LOGGED_IN",
            {"user_id": account.user_id, "phone": account.phone_hint},
        )
        self.cancel()
        self.session.flush()
        return self.status()

    def _forget_session(self, account: TelegramAccount) -> None:
        account.session_encrypted = None
        account.session_version = (account.session_version or 0) + 1
        account.user_id = None
        account.display_name = None
        account.username = None
        account.phone_hint = None
        account.logged_in_at = None

    def _log_out_quietly(self, session_str: str, api_id: int, api_hash: str) -> None:
        """Ends a replaced session at Telegram (it disappears from Settings > Devices)."""

        async def log_out() -> None:
            client = self.client_factory(session_str, api_id, api_hash)
            await client.connect()
            try:
                await client.log_out()
            finally:
                await client.disconnect()

        with contextlib.suppress(ConnectionProblem):
            self._run(log_out)

    @staticmethod
    def _run[T](step: Callable[[], Coroutine[Any, Any, T]]) -> T:
        try:
            return asyncio.run(step())
        except ConnectionProblem:
            raise
        except (errors.RPCError, ConnectionError, OSError, ValueError) as exc:
            raise _telegram_problem(exc) from exc
