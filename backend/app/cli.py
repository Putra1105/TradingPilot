"""Admin commands.

python -m app.cli add-tenant "My desk"
python -m app.cli add-source <tenant-id> <telegram-chat-id> "Signal group name"
python -m app.cli telegram-login
python -m app.cli telegram-chats
"""

import argparse
import uuid

from app.db.models import SignalSource, Tenant
from app.db.session import get_session_factory
from app.domain.enums import SourceKind


def add_tenant(name: str) -> uuid.UUID:
    with get_session_factory()() as session:
        tenant = Tenant(id=uuid.uuid4(), name=name)
        session.add(tenant)
        session.commit()
        return tenant.id


def add_source(tenant_id: uuid.UUID, chat_id: str, name: str) -> uuid.UUID:
    with get_session_factory()() as session:
        if session.get(Tenant, tenant_id) is None:
            raise SystemExit(f"tenant {tenant_id} not found")
        source = SignalSource(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            kind=SourceKind.TELEGRAM,
            external_chat_id=chat_id,
            name=name,
            enabled=True,
        )
        session.add(source)
        session.commit()
        return source.id


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    tenant_cmd = sub.add_parser("add-tenant")
    tenant_cmd.add_argument("name")
    source_cmd = sub.add_parser("add-source", help="trust a Telegram chat for a tenant")
    source_cmd.add_argument("tenant_id", type=uuid.UUID)
    source_cmd.add_argument("chat_id")
    source_cmd.add_argument("name")
    sub.add_parser("telegram-login", help="log in to your Telegram account (interactive)")
    sub.add_parser("telegram-chats", help="list your chats with their ids")
    args = parser.parse_args()

    if args.command == "add-tenant":
        print(add_tenant(args.name))
    elif args.command == "add-source":
        print(add_source(args.tenant_id, args.chat_id, args.name))
    else:
        import asyncio

        from app.core.config import get_settings
        from app.telegram.client import list_chats, login

        command = login if args.command == "telegram-login" else list_chats
        asyncio.run(command(get_settings()))


if __name__ == "__main__":
    main()
