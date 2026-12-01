"""Small Discord helpers shared by Uri, Swing, Bumi and the backtest posts."""
from __future__ import annotations

import logging
import re

import discord

MENTION_RE = re.compile(r"^\s*<@!?\d+>\s*")       # a leading @mention, e.g. on a trade card


class DiscordErrorHandler(logging.Handler):
    """Posts ERROR log lines to #system with an @mention, through the bot's post_error_threadsafe (rate limited there)."""

    def __init__(self, bot):
        super().__init__(level=logging.ERROR)
        self.bot = bot

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith("discord"):
            return   # never loop on Discord's own errors
        try:
            self.bot.post_error_threadsafe(f"Error: {record.getMessage()[:300]} (details in logs/app.log)")
        except Exception:  # noqa: BLE001
            pass


async def post_once(cfg, channel_id: int, messages: list[tuple[str, discord.Embed | None, discord.ui.View | None]],
                    files: list | None = None) -> list[int]:
    """Post without connecting to the gateway (backtests, research). cfg needs bot_token. `files` (paths) are
    attached to the last message."""
    client = discord.Client(intents=discord.Intents(guilds=True))
    ids = []
    async with client:
        await client.login(cfg.bot_token)
        ch = await client.fetch_channel(channel_id)
        for i, (content, embed, view) in enumerate(messages):
            kwargs = {"embed": embed} if embed else {}
            if view:
                kwargs["view"] = view
            if files and i == len(messages) - 1:
                kwargs["files"] = [discord.File(str(f)) for f in files]
            ids.append((await ch.send(content, **kwargs)).id)
    return ids
