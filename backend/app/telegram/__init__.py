"""Telegram integration: a read-only listener on the user's own account (MTProto via Telethon).

The listener only moves text from trusted chats onto the signal queue. It never parses,
validates or trades; the worker does that. Nothing here sends messages or changes the account.
"""
