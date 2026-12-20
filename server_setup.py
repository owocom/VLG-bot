import asyncio
import os
import re
import sqlite3
import unicodedata
from typing import Any

import discord
from discord import app_commands

from shared import is_authorized

DB_PATH = os.environ.get("DB_PATH") or os.environ.get("BOT_DB_PATH") or "bot.db"
DEFAULT_PREFIX = "!v"
DEFAULT_WELCOME_MESSAGE = "Welcome {user} to {server}!"
MAX_WELCOME_LENGTH = 500
_BAD_PREFIX_CHARS = set("@<>`")  # would ping people or break the formatting of help text


def prefix_problem(text: str) -> str | None:
    """Why this can't be a command prefix, or None if it is fine.

    A custom prefix is one symbol, like ! ? . or $. The default `!v` is always allowed.
    """
    if text == DEFAULT_PREFIX:
        return None
    if not text:
        return "It can't be empty."
    if len(text) != 1:
        return "It has to be a single symbol, like `!`, `?` or `.`."
    if text in _BAD_PREFIX_CHARS:
        return "It can't be `@`, `<`, `>` or a backtick."
    if unicodedata.category(text)[0] not in "PS":  # punctuation or symbol
        return "It has to be a symbol or punctuation mark, not a letter, number or space."
    return None


def _clean_prefix(value: Any) -> str:
    text = str(value or "").strip()
    return text if prefix_problem(text) is None else DEFAULT_PREFIX


def _parse_yes_no(answer: str | None) -> bool | None:
    clean = (answer or "").strip().lower()
    if clean in {"yes", "y", "enable", "enabled", "on", "true"}:
        return True
    if clean in {"no", "n", "disable", "disabled", "off", "false"}:
        return False
    return None


def _connect_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema() -> None:
    conn = _connect_db()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS guild_config (
            guild_id INTEGER PRIMARY KEY,
            log_channel_id INTEGER,
            moderation_channel_id INTEGER,
            welcome_channel_id INTEGER,
            welcome_enabled INTEGER NOT NULL DEFAULT 1,
            welcome_message TEXT NOT NULL DEFAULT 'Welcome {user} to {server}!',
            prefix TEXT NOT NULL DEFAULT '!v',
            level_announcements INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    columns = {row[1] for row in conn.execute("PRAGMA table_info(guild_config)")}
    if "level_announcements" not in columns:  # databases from before this setting
        conn.execute("ALTER TABLE guild_config ADD COLUMN level_announcements INTEGER NOT NULL DEFAULT 1")
    conn.commit()
    conn.close()


_config_cache: dict[int, dict[str, Any]] = {}


def get_server_config(guild_id: int) -> dict[str, Any]:
    """Settings for one server. Cached, because they are read on every message."""
    if guild_id not in _config_cache:
        _config_cache[guild_id] = _read_server_config(guild_id)
    return dict(_config_cache[guild_id])


def _read_server_config(guild_id: int) -> dict[str, Any]:
    ensure_schema()
    with _connect_db() as conn:
        row = conn.execute(
            "SELECT log_channel_id, moderation_channel_id, welcome_channel_id, welcome_enabled, welcome_message, prefix, level_announcements FROM guild_config WHERE guild_id = ?",
            (guild_id,),
        ).fetchone()

    if row is None:
        return {
            "log_channel_id": None,
            "moderation_channel_id": None,
            "welcome_channel_id": None,
            "welcome_enabled": True,
            "welcome_message": DEFAULT_WELCOME_MESSAGE,
            "prefix": DEFAULT_PREFIX,
            "level_announcements": True,
        }

    return {
        "log_channel_id": row["log_channel_id"],
        "moderation_channel_id": row["moderation_channel_id"],
        "welcome_channel_id": row["welcome_channel_id"],
        "welcome_enabled": bool(row["welcome_enabled"]),
        "welcome_message": row["welcome_message"] or DEFAULT_WELCOME_MESSAGE,
        "prefix": _clean_prefix(row["prefix"]),
        "level_announcements": bool(row["level_announcements"]),
    }


def update_server_config(guild_id: int, **values: Any) -> None:
    ensure_schema()
    payload = {
        "guild_id": guild_id,
        "log_channel_id": values.get("log_channel_id"),
        "moderation_channel_id": values.get("moderation_channel_id"),
        "welcome_channel_id": values.get("welcome_channel_id"),
        "welcome_enabled": int(bool(values.get("welcome_enabled", True))),
        "welcome_message": (values.get("welcome_message") or DEFAULT_WELCOME_MESSAGE)[:MAX_WELCOME_LENGTH],
        "prefix": _clean_prefix(values.get("prefix")),
        "level_announcements": int(bool(values.get("level_announcements", True))),
    }

    with _connect_db() as conn:
        conn.execute(
            """
            INSERT INTO guild_config (
                guild_id, log_channel_id, moderation_channel_id, welcome_channel_id,
                welcome_enabled, welcome_message, prefix, level_announcements
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                log_channel_id = excluded.log_channel_id,
                moderation_channel_id = excluded.moderation_channel_id,
                welcome_channel_id = excluded.welcome_channel_id,
                welcome_enabled = excluded.welcome_enabled,
                welcome_message = excluded.welcome_message,
                prefix = excluded.prefix,
                level_announcements = excluded.level_announcements
            """,
            (
                payload["guild_id"],
                payload["log_channel_id"],
                payload["moderation_channel_id"],
                payload["welcome_channel_id"],
                payload["welcome_enabled"],
                payload["welcome_message"],
                payload["prefix"],
                payload["level_announcements"],
            ),
        )
        conn.commit()
    _config_cache.pop(guild_id, None)


def set_level_announcements(guild_id: int, enabled: bool) -> None:
    """Turn level-up messages on or off without touching the other settings."""
    update_server_config(guild_id, **{**get_server_config(guild_id), "level_announcements": enabled})


def _parse_channel_token(guild: discord.Guild, value: str) -> discord.abc.GuildChannel | None:
    text = value.strip()
    if not text or text.lower() in {"skip", "none", "cancel"}:
        return None

    match = re.search(r"<#(\d+)>", text)
    if match:
        channel_id = int(match.group(1))
        return guild.get_channel(channel_id)

    if text.isdigit():
        return guild.get_channel(int(text))

    lowered = text.lower()
    for channel in guild.channels:
        if channel.name.lower() == lowered:
            return channel
    return None


async def _prompt_for_response(bot: discord.Client, channel: discord.abc.Messageable, author_id: int, question: str, timeout: int = 120) -> str | None:
    await channel.send(question)

    def check(message: discord.Message) -> bool:
        return (
            message.author.id == author_id
            and message.channel.id == channel.id
            and message.content.strip() != ""
        )

    try:
        msg = await bot.wait_for("message", check=check, timeout=timeout)
        return msg.content.strip()
    except asyncio.TimeoutError:
        return None


async def handle_member_join(member: discord.Member) -> None:
    config = get_server_config(member.guild.id)
    if not config["welcome_enabled"]:
        return

    channel_id = config["welcome_channel_id"]
    if channel_id is None:
        return

    channel = member.guild.get_channel(channel_id)
    if not hasattr(channel, "send"):  # missing, or a category
        return

    # Plain replacement, so a stray { or } in the saved text can't break welcomes.
    message = config["welcome_message"]
    for placeholder, value in (
        ("{user}", member.mention), ("{member}", member.mention), ("{username}", member.name),
        ("{server}", member.guild.name), ("{guild}", member.guild.name),
    ):
        message = message.replace(placeholder, value)

    try:
        await channel.send(message)
    except discord.HTTPException:
        pass


async def _run_setup_wizard(interaction: discord.Interaction) -> None:
    if interaction.guild is None or interaction.user is None:
        await interaction.response.send_message("This setup command must be used in a server.", ephemeral=True)
        return

    channel = interaction.channel
    if channel is None:
        await interaction.response.send_message("I need a valid text channel to run the setup wizard.", ephemeral=True)
        return

    await interaction.response.send_message(
        "I’ll ask a few quick questions to set up this server. Reply with `start` to begin or `cancel` to stop.",
        ephemeral=True,
    )

    start_reply = await _prompt_for_response(
        interaction.client,
        channel,
        interaction.user.id,
        "Type `start` to begin your server setup.",
        timeout=60,
    )

    if start_reply is None:
        await channel.send("Setup timed out. Run `/setup` again when you’re ready.")
        return

    if start_reply.lower() in {"cancel", "stop", "exit"}:
        await channel.send("Setup cancelled.")
        return

    if start_reply.lower() not in {"start", "begin", "go"}:
        await channel.send("I didn’t receive a valid start command. Setup cancelled.")
        return

    current = get_server_config(interaction.guild.id)

    log_answer = await _prompt_for_response(
        interaction.client,
        channel,
        interaction.user.id,
        "Q1: Which channel should receive bot log messages? Mention the channel, use its ID, or type `skip`.",
        timeout=120,
    )
    if log_answer and log_answer.lower() not in {"skip", "none"}:
        target = _parse_channel_token(interaction.guild, log_answer)
        if target is not None:
            current["log_channel_id"] = target.id

    moderation_answer = await _prompt_for_response(
        interaction.client,
        channel,
        interaction.user.id,
        "Q2: Which channel should receive moderation updates? Mention the channel, use its ID, or type `skip`.",
        timeout=120,
    )
    if moderation_answer and moderation_answer.lower() not in {"skip", "none"}:
        target = _parse_channel_token(interaction.guild, moderation_answer)
        if target is not None:
            current["moderation_channel_id"] = target.id

    welcome_answer = await _prompt_for_response(
        interaction.client,
        channel,
        interaction.user.id,
        "Q3: Which channel should welcome new members? Mention the channel, use its ID, or type `skip`.",
        timeout=120,
    )
    if welcome_answer and welcome_answer.lower() not in {"skip", "none"}:
        target = _parse_channel_token(interaction.guild, welcome_answer)
        if target is not None:
            current["welcome_channel_id"] = target.id

    enable_answer = await _prompt_for_response(
        interaction.client,
        channel,
        interaction.user.id,
        "Q4: Enable welcome messages? Reply with `yes` or `no`.",
        timeout=120,
    )
    if enable_answer is not None:
        clean = enable_answer.lower()
        if clean in {"yes", "y", "enable", "enabled", "on", "true"}:
            current["welcome_enabled"] = True
        elif clean in {"no", "n", "disable", "disabled", "off", "false"}:
            current["welcome_enabled"] = False

    message_answer = await _prompt_for_response(
        interaction.client,
        channel,
        interaction.user.id,
        "Q5: What should the welcome message say? Use {user} and {server}. Type `default` to keep the default value.",
        timeout=120,
    )
    if message_answer is not None and message_answer.lower() not in {"default", "skip", "none"}:
        if len(message_answer.strip()) > MAX_WELCOME_LENGTH:
            await channel.send(f"That welcome message is longer than {MAX_WELCOME_LENGTH} characters, so I kept the current one.")
        else:
            current["welcome_message"] = message_answer.strip()

    question = (
        "Q6: What prefix should the bot use for `!v`-style commands? Pick a single symbol, "
        "like `!`, `?` or `.`. `!v` keeps working either way. Type `default` to keep `!v`."
    )
    for _ in range(3):  # allow a couple of corrections
        prefix_answer = await _prompt_for_response(interaction.client, channel, interaction.user.id, question, timeout=120)
        if prefix_answer is None or prefix_answer.lower() in {"default", "skip", "none"}:
            break
        problem = prefix_problem(prefix_answer.strip())
        if problem is None:
            current["prefix"] = prefix_answer.strip()
            break
        question = f"❌ {problem} Try another prefix, or type `skip` to keep `{current['prefix']}`."
    else:
        await channel.send(f"I kept the prefix `{current['prefix']}`.")

    announce_answer = await _prompt_for_response(
        interaction.client,
        channel,
        interaction.user.id,
        "Q7: Announce level-ups in chat? Reply `yes` or `no`. With `no`, members still gain levels and level roles quietly. Type `skip` to keep the current setting.",
        timeout=120,
    )
    announce = _parse_yes_no(announce_answer)
    if announce is not None:
        current["level_announcements"] = announce

    update_server_config(
        interaction.guild.id,
        log_channel_id=current["log_channel_id"],
        moderation_channel_id=current["moderation_channel_id"],
        welcome_channel_id=current["welcome_channel_id"],
        welcome_enabled=current["welcome_enabled"],
        welcome_message=current["welcome_message"],
        prefix=current["prefix"],
        level_announcements=current["level_announcements"],
    )

    embed = discord.Embed(
        title="✅ Server setup saved",
        description="Your server settings are now stored.",
        color=discord.Color.green(),
    )
    embed.add_field(name="Log channel", value=f"<#{current['log_channel_id']}>" if current.get("log_channel_id") else "Not set", inline=True)
    embed.add_field(name="Moderation channel", value=f"<#{current['moderation_channel_id']}>" if current.get("moderation_channel_id") else "Not set", inline=True)
    embed.add_field(name="Welcome channel", value=f"<#{current['welcome_channel_id']}>" if current.get("welcome_channel_id") else "Not set", inline=True)
    embed.add_field(name="Welcome enabled", value="Yes" if current.get("welcome_enabled") else "No", inline=True)
    embed.add_field(name="Prefix", value=current.get("prefix", DEFAULT_PREFIX), inline=True)
    embed.add_field(name="Level-up messages", value="On" if current.get("level_announcements") else "Off", inline=True)
    await channel.send(embed=embed)


def setup(bot: discord.Client, tree: app_commands.CommandTree) -> None:
    ensure_schema()

    async def _run_setup_command(interaction: discord.Interaction):
        await _run_setup_wizard(interaction)

    @tree.command(name="setup", description="Run a quick setup wizard for this server")
    @app_commands.guild_only()
    @is_authorized()
    async def setup_command(interaction: discord.Interaction):
        await _run_setup_command(interaction)

    @tree.command(name="setup_wizard", description="Run a quick setup wizard for this server")
    @app_commands.guild_only()
    @is_authorized()
    async def setup_wizard_command(interaction: discord.Interaction):
        await _run_setup_command(interaction)

    @tree.command(name="server-setup", description="Run a quick setup wizard for this server")
    @app_commands.guild_only()
    @is_authorized()
    async def server_setup_command(interaction: discord.Interaction):
        await _run_setup_command(interaction)

    bot.server_setup = get_server_config
    bot.setup_wizard = get_server_config
    return None


__all__ = [
    "DEFAULT_PREFIX",
    "DEFAULT_WELCOME_MESSAGE",
    "prefix_problem",
    "ensure_schema",
    "get_server_config",
    "update_server_config",
    "set_level_announcements",
    "handle_member_join",
    "setup",
]

