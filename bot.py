import env_loader  # noqa: F401  (must stay first: loads .env before other modules)

import os
import random
import re
import sys
import time
import logging
import asyncio
from datetime import timedelta
from threading import Thread
from typing import Optional

import discord
from discord import app_commands
from discord.ext import tasks
from flask import Flask

import afk
import ai_responses
import countdown
import fun
import levels
import music
import server_setup
import storage

# ====================== LOGGING ======================
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
LOG_CHANNEL_NAME = "bot-logs"
GENERIC_ERROR = "Something went wrong. The details are in the bot's logs. (VLG-SYS-001)"
# Technical logs can mention any server, so they only go to the server you choose.
LOG_GUILD_ID = os.environ.get("LOG_GUILD_ID", "").strip()


class DiscordLogHandler(logging.Handler):
    """Mirrors bot logs to the configured guild log channel."""

    def __init__(self, bot):
        super().__init__()
        self.bot = bot

    def _find_log_channel(self):
        if not LOG_GUILD_ID.isdigit():
            return None
        return get_log_channel(self.bot.get_guild(int(LOG_GUILD_ID)))

    def emit(self, record):
        if not self.bot or not self.bot.is_ready():
            return
        channel = self._find_log_channel()
        if channel is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        msg = self.format(record)
        loop.create_task(self._send_message(channel, msg))

    async def _send_message(self, channel, message):
        try:
            await channel.send(message[:2000])
        except Exception:
            pass


logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
    force=True,
)
logger = logging.getLogger("vlg_bot")
logger.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
logger.propagate = False
logger.handlers.clear()
logger.addHandler(logging.StreamHandler(sys.stdout))

# ====================== CONFIG ======================
ROLE_ID = 1535617025744048268
CUSTOM_EMOJI_ID = 1559616784200499291

# ====================== BOT SETUP ======================
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.guilds = True
intents.voice_states = True

# Text typed by members is often repeated back, so never ping @everyone or roles.
bot = discord.Client(
    intents=intents,
    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False),
)
tree = app_commands.CommandTree(bot)

# Registers music commands (slash commands)
music.setup(bot, tree)

# Registers the economy / leveling / games / fun commands (slash + `!v` prefix)
fun.setup(bot, tree)

# Registers the AFK system (slash + `!v` prefix)
afk.setup(bot, tree)

# Registers the New Year countdown (slash command)
countdown.setup(bot, tree)

# Registers the level / level role system (slash + `!v` prefix)
levels.setup(tree, lambda user, guild: is_authorized_user(user, guild))

# Global configuration variable trackers
synced_once = False
inactive_config = {
    guild_id: {"channel_id": channel_id, "idle_since": None}
    for guild_id, channel_id in storage.load("inactive_channels").items()
}
moderation_warnings: dict[int, dict[int, list[str]]] = {}

# Permission helpers, shared content and prefix-parsing helpers live in shared.py
from shared import *  # noqa: F401,F403

# Attach the Discord channel logger after the bot exists.
logger.addHandler(DiscordLogHandler(bot))


def get_log_channel(guild: Optional[discord.Guild]):
    if guild is None:
        return None
    channel_id = server_setup.get_server_config(guild.id)["log_channel_id"]
    channel = guild.get_channel(channel_id) if channel_id else None
    if isinstance(channel, discord.TextChannel):
        return channel
    return discord.utils.get(guild.text_channels, name=LOG_CHANNEL_NAME)


async def send_mod_log(guild: discord.Guild, actor: discord.abc.User, action: str,
                       target, reason: Optional[str] = None, label: str = "Member"):
    """Post a moderation action to the channel chosen in /setup, if any."""
    channel_id = server_setup.get_server_config(guild.id)["moderation_channel_id"]
    channel = guild.get_channel(channel_id) if channel_id else None
    if not isinstance(channel, discord.TextChannel):
        return
    embed = discord.Embed(title=f"Moderation: {action}", color=discord.Color.orange())
    embed.add_field(name=label, value=f"{target.mention} (`{target.id}`)", inline=False)
    embed.add_field(name="Moderator", value=actor.mention, inline=False)
    if reason:
        embed.add_field(name="Reason", value=truncate_text(reason), inline=False)
    try:
        await channel.send(embed=embed)
    except discord.HTTPException:
        pass


def match_prefix(content: str, guild_id: int) -> Optional[str]:
    """Return the text after the command prefix, or None if this isn't a command.
    `!v` always works; a prefix chosen in /setup works as well."""
    legacy = re.match(r"(?is)^!v(.*)$", content)
    if legacy:
        return legacy.group(1).strip()
    prefix = server_setup.get_server_config(guild_id)["prefix"].strip()
    if not prefix or len(prefix) > 10 or not content.lower().startswith(prefix.lower()):
        return None
    rest = content[len(prefix):]
    # A word-like prefix ("vlg") needs a space after it, so normal words don't trigger it.
    if prefix[-1].isalnum() and rest and not rest[0].isspace():
        return None
    # A lone one-character prefix such as "?" shouldn't print the help text.
    if not rest.strip() and len(prefix) < 2:
        return None
    return rest.strip()


def truncate_text(value: str, limit: int = 1000) -> str:
    value = value or ""
    if len(value) <= limit:
        return value
    return value[:limit - 3] + "..."


async def send_log_embed(
    guild: discord.Guild,
    title: str,
    description: str,
    color: discord.Color = discord.Color.blurple(),
    fields: Optional[list] = None,
):
    channel = get_log_channel(guild)
    if channel is None:
        return
    embed = discord.Embed(title=title, description=description, color=color)
    if fields:
        for name, value, inline in fields:
            embed.add_field(name=name, value=value, inline=inline)
    try:
        await channel.send(embed=embed)
    except discord.HTTPException:
        pass


async def handle_prefix_command(message: discord.Message, command: str, args: list) -> None:
    """Every `!v <command>` lands here."""
    guild = message.guild
    author = message.author
    send = message.channel.send

    # determine developer flag locally
    is_dev = author.id in TRUSTED_DEV_IDS

    # Economy / leveling / games / fun commands live in fun.py
    if await fun.handle_prefix(message, command, args, privileged=message_is_authorized(message)):
        return

    # Level commands live in levels.py
    if await levels.handle_prefix(message, command, args, privileged=message_is_authorized(message)):
        return

    async def deny_admin():
        await send("❌ **Access Denied:** Missing privileges.")

    async def deny_perm(label: str):
        await send(f"❌ **Access Denied:** You need the `{label}` permission.")

    # --- HELP ---
    if command == "help":
        await send(build_prefix_help())
        await send(f"{fun.PREFIX_HELP}\n{levels.PREFIX_HELP}")
        prefix = server_setup.get_server_config(guild.id)["prefix"]
        if prefix.lower() != "!v":
            await send(f"This server's prefix `{prefix}` works in place of `!v`.")
        return

    # --- NEW YEAR COUNTDOWN ---
    if command == "newyear":
        return await send(countdown.countdown_text())

    # --- AFK ---
    if command == "afk":
        reason = " ".join(args) if args else "AFK"
        if author.id in afk.AFK_USERS:
            return await send("❌ **You are already marked as AFK.**")
        return await send(await afk.prefix_afk(message, reason))

    if command == "afklist":
        return await send(embed=await afk.prefix_afklist(guild))

    # --- SET STATUS ---
    if command == "setstatus":
        # The status is shared by every server, so server admins can't change it.
        if not is_dev:
            return await send("❌ **Access Denied:** Developers only.")
        if not args:
            return await send("❌ **Usage:** `!v setstatus <text>`")
        status_text = " ".join(args)
        await bot.change_presence(activity=discord.Game(name=status_text))
        return await send(f"✅ Status updated to: **Playing {status_text}**")

    # --- PING (LATENCY PERFORMANCE) ---
    if command == "ping":
        start_time = time.time()
        msg = await message.channel.send("Calculating performance spikes...")
        end_time = time.time()

        gateway_ping = round(bot.latency * 1000)
        message_ping = round((end_time - start_time) * 1000)

        await msg.edit(content=(
            f"**Pong!**\n"
            f"**API Gateway Latency:** `{gateway_ping}ms`\n"
            f"**Message Processing Speed:** `{message_ping}ms`"
        ))
        return

    # --- CLEAN CACHE (DEVELOPER ONLY) ---
    if command == "cleancache":
        if not is_dev:
            await message.channel.send("**Access Denied:** Not a dev.")
            return

        status_msg = await message.channel.send("*Initializing memory array cache purging...*")

        try:
            try:
                bot._connection._messages.clear()
            except Exception:
                pass

            import gc
            gc.collect()

            await status_msg.edit(content="✅ **Cache Clean Complete!**")
        except Exception as e:
            await status_msg.edit(content=f"❌ **Purge Failed:** Internal fault tracking error: `{e}`")
        return

    # --- SAY ---
    if command == "say":
        if not message_is_authorized(message):
            return await deny_admin()
        if not args:
            return await send("❌ **Usage:** `!v say <text>`")
        text = " ".join(args)
        problem = say_problem(text)
        if problem:
            logger.warning("Blocked !v say from user %s in guild %s (banned word)", author.id, guild.id)
            await send_mod_log(guild, author, "Blocked say (banned word)", author)
            return await send(problem)
        return await send(text)

    # --- COINFLIP ---
    if command == "coinflip":
        if random.choice(["Heads", "Tails"]) == "Heads":
            return await send("🪙 **Heads!** You lucked out. You survive... for now.")
        try:
            await author.timeout(timedelta(seconds=60), reason="Lost prefix coinflip")
            return await send("🪙 **Tails!** Enjoy your **1-minute timeout**! :D")
        except discord.Forbidden:
            return await send("🪙 **Tails!** You should be timed out, but your permissions protected you.")

    # (`steal` now lives in fun.py with real coins)

    # --- RATE ---
    if command == "rate":
        if not args:
            return await send("❌ **Usage:** `!v rate <thing>`")
        return await send(rate_text(" ".join(args)))

    # --- 8BALL ---
    if command == "8ball":
        if not args:
            return await send("❌ **Usage:** `!v 8ball <question>`")
        return await send(
            f"**The Magic 8-Ball**\n**Question:** {' '.join(args)}\n**Answer:** {random.choice(EIGHTBALL_RESPONSES)}")

    # --- SLAP ---
    if command == "slap":
        target, _ = resolve_member(message, args)
        if target is None:
            return await send("❌ **Usage:** `!v slap @member`")
        if target == author:
            return await send(f"{author.mention} tried to slap themselves but missed.")
        return await send(f"WHACK! {author.mention} slaps {target.mention} with {random.choice(SLAP_ITEMS)}!")

    # --- ROAST ---
    if command == "roast":
        target, _ = resolve_member(message, args)
        if target is None:
            return await send("❌ **Usage:** `!v roast @member`")
        if target == author:
            return await send(f"{author.mention}, roasting error: check code e12.")
        if target == bot.user:
            return await send("You can't roast bots.. Not on discord.. (error code 9)")
        return await send(f"{target.mention}, {random.choice(ROASTS)}")

    # --- AVATAR ---
    if command == "avatar":
        target, _ = resolve_member(message, args)
        return await send(embed=build_avatar_embed(target or author))

    # --- WHOIS ---
    if command == "whois":
        target, _ = resolve_member(message, args)
        return await send(embed=build_whois_embed(target or author, author))

    # --- QNA ---
    if command == "qna":
        topic = args[0] if args else None
        return await send(embed=build_qna_embed(topic))

    # ---------------- MODERATION ----------------
    # --- KICK ---
    if command == "kick":
        if not has_mod_perms(message, "kick_members"):
            return await deny_perm("Kick Members")
        member, rest = resolve_member(message, args)
        if member is None:
            return await send("❌ **Usage:** `!v kick @member [reason]`")
        error = hierarchy_error(author, member, guild, "kick")
        if error:
            return await send(error)
        reason = " ".join(rest) or "No reason provided"
        try:
            await member.kick(reason=f"{author} | {reason}")
            await send_mod_log(guild, author, "Kick", member, reason)
            return await send(f"{member} has been kicked.\nReason: {reason}")
        except discord.Forbidden:
            return await send("I don't have permission to kick this member. (error code e13)")

    # --- BAN ---
    if command == "ban":
        if not has_mod_perms(message, "ban_members"):
            return await deny_perm("Ban Members")
        member, rest = resolve_member(message, args)
        if member is None:
            return await send("❌ **Usage:** `!v ban @member [reason]`")
        error = hierarchy_error(author, member, guild, "ban")
        if error:
            return await send(error)
        reason = " ".join(rest) or "No reason provided"
        try:
            await member.ban(reason=f"{author} | {reason}")
            await send_mod_log(guild, author, "Ban", member, reason)
            return await send(f"{member} has been banned.\nReason: {reason}")
        except discord.Forbidden:
            return await send("I don't have permission to ban this member.")

    # --- TIMEOUT ---
    if command == "timeout":
        if not has_mod_perms(message, "moderate_members"):
            return await deny_perm("Moderate Members")
        member, rest = resolve_member(message, args)
        if member is None or not rest or not rest[0].isdigit():
            return await send("❌ **Usage:** `!v timeout @member <minutes> [reason]`")
        minutes = int(rest[0])
        if not 1 <= minutes <= 40320:
            return await send("❌ Minutes must be between 1 and 40320.")
        error = hierarchy_error(author, member, guild, "timeout")
        if error:
            return await send(error)
        reason = " ".join(rest[1:]) or "No reason provided"
        try:
            await member.timeout(timedelta(minutes=minutes), reason=f"{author} | {reason}")
            await send_mod_log(guild, author, f"Timeout ({minutes} min)", member, reason)
            return await send(f"{member} has been timed out for {minutes} minutes.\nReason: {reason}")
        except discord.Forbidden:
            return await send("I don't have permission to timeout this member.")

    # --- REMOVE TIMEOUT ---
    if command == "removetimeout":
        if not has_mod_perms(message, "moderate_members"):
            return await deny_perm("Moderate Members")
        member, _ = resolve_member(message, args)
        if member is None:
            return await send("❌ **Usage:** `!v removetimeout @member`")
        try:
            await member.timeout(None)
            await send_mod_log(guild, author, "Timeout removed", member)
            return await send(f"Timeout removed from {member}.")
        except discord.Forbidden:
            return await send("I don't have permission to remove the timeout.")

    # --- PURGE ---
    if command == "purge":
        channel = message.channel
        if not (is_authorized_user(author, guild) or channel.permissions_for(author).manage_messages):
            return await deny_perm("Manage Messages")
        if len(args) != 1 or not (args[0].isascii() and args[0].isdigit()) or not 1 <= int(args[0]) <= PURGE_MAX:
            return await send(f"❌ **Usage:** `!v purge <1-{PURGE_MAX}>` (deletes my own latest messages)")
        amount = int(args[0])
        deleted, problem = await purge_messages(channel, amount)
        if deleted:
            await send_mod_log(guild, author, f"Purge ({deleted} of the bot's messages)", channel, label="Channel")
        return await send(problem or purge_summary(deleted, amount), delete_after=10)

    # --- ADD ROLE / REMOVE ROLE ---
    if command in ("addrole", "removerole"):
        if not has_mod_perms(message, "manage_roles"):
            return await deny_perm("Manage Roles")
        member, rest = resolve_member(message, args)
        role = resolve_role(message, rest[0]) if rest else None
        if member is None or role is None:
            return await send(f"❌ **Usage:** `!v {command} @member @role`")
        if role >= guild.me.top_role:
            return await send("That role is higher than my highest role.")
        adding = command == "addrole"
        if role >= author.top_role and not is_privileged_user(author, guild):
            word = "give" if adding else "remove"
            return await send(f"You can't {word} a role equal to or higher than your own.")
        try:
            if adding:
                if role in member.roles:
                    return await send(f"{member} already has the {role.name} role.")
                await member.add_roles(role, reason=f"Given by {author}")
                return await send(f"Gave {role.name} to {member}.")
            if role not in member.roles:
                return await send(f"{member} doesn't have the {role.name} role.")
            await member.remove_roles(role, reason=f"Removed by {author}")
            return await send(f"Removed {role.name} from {member}.")
        except discord.Forbidden:
            return await send("I don't have permission to manage that role.")

    # ---------------- CHANNEL UTILITIES ----------------
    # --- CREATE CATEGORY ---
    if command == "createcategory":
        if not message_is_authorized(message):
            return await deny_admin()
        if not args:
            return await send("❌ **Usage:** `!v createcategory <name>`")
        try:
            category = await guild.create_category(name=" ".join(args))
            return await send(f"📁 Successfully created category: **{category.name}**")
        except discord.Forbidden:
            return await send("❌ Error: I do not have permission to manage channels.")
        except Exception as e:
            return await send(f"❌ Failed to create category: `{e}`")

    # --- CREATE CHANNEL / CREATE VOICE ---
    if command in ("createchannel", "createvoice"):
        if not message_is_authorized(message):
            return await deny_admin()
        if not args:
            return await send(f"❌ **Usage:** `!v {command} <name> [category_id]`")

        category = None
        name_parts = list(args)
        if len(name_parts) > 1 and name_parts[-1].isdigit():
            maybe_category = guild.get_channel(int(name_parts[-1]))
            if isinstance(maybe_category, discord.CategoryChannel):
                category = maybe_category
                name_parts = name_parts[:-1]
        name = " ".join(name_parts)

        try:
            location_text = f" inside **{category.name}**" if category else ""
            if command == "createchannel":
                channel = await guild.create_text_channel(name=name.lower().replace(" ", "-"), category=category)
                return await send(f"💬 Successfully created text channel: {channel.mention}{location_text}")
            voice_channel = await guild.create_voice_channel(name=name, category=category)
            return await send(f"🔊 Successfully created voice channel: **{voice_channel.name}**{location_text}")
        except discord.Forbidden:
            return await send("❌ Error: I do not have permission to manage channels.")
        except Exception as e:
            return await send(f"❌ Failed to create channel: `{e}`")

    # --- MOVE CHANNEL ---
    if command == "movechannel":
        if not message_is_authorized(message):
            return await deny_admin()
        target = resolve_channel(message, args[0]) if args else None
        direction = args[1].lower() if len(args) > 1 else ""
        if target is None or direction not in ("up", "down"):
            return await send("❌ **Usage:** `!v movechannel <#channel or channel/category ID> <up|down>`")
        try:
            change = -1 if direction == "up" else 1
            await target.edit(position=max(0, target.position + change))
            return await send(f"✅ Successfully moved **{target.name}** {direction}!")
        except discord.Forbidden:
            return await send("❌ Error: I don't have permission to manage this channel. "
                              "Make sure my bot role is high enough in the server settings!")
        except Exception as e:
            return await send(f"❌ Failed to move channel: `{e}`")

    # Unknown command: stay quiet so normal chat starting with "!v " isn't spammed


# ====================== INACTIVITY TRACKING TASK ======================
@tasks.loop(minutes=1)
async def check_inactivity_timers():
    """Loops every 60 seconds to monitor server playback inactivity."""
    # Once an hour (and at startup), enforce the AI memory retention period.
    if check_inactivity_timers.current_loop % 60 == 0:
        try:
            ai_responses.purge_expired()
        except Exception:
            logger.exception("Could not delete expired AI memory")

    for guild_id, info in list(inactive_config.items()):
        guild = bot.get_guild(guild_id)
        if not guild:
            continue

        vc = guild.voice_client
        player = music.players.get(guild_id) if hasattr(music, "players") else None

        is_user_active = False

        if vc and vc.channel:
            active_listeners = [m for m in vc.channel.members if not m.bot]
            if (vc.is_playing() or vc.is_paused()) and len(active_listeners) > 0:
                is_user_active = True

        if player and (player.current or player.queue):
            if getattr(player, "auto_paused", False):
                is_user_active = False
            elif player.current:
                is_user_active = True

        if is_user_active:
            info["idle_since"] = None
        else:
            if info["idle_since"] is None:
                info["idle_since"] = time.time()
            elif time.time() - info["idle_since"] >= 300:
                target_channel = guild.get_channel(info["channel_id"])
                if target_channel and (vc is None or vc.channel != target_channel):
                    try:
                        if vc is None:
                            await target_channel.connect()
                        else:
                            await vc.move_to(target_channel)
                        logger.info("💤 Uptime Connection: Auto-joined idle channel in server %s", guild.name)
                    except Exception as exc:
                        logger.exception("Could not complete auto-join sequence in server %s", guild.name)
                    info["idle_since"] = None


# ====================== EVENTS ======================
@bot.event
async def on_ready():
    global synced_once
    logger.info("Logged in as %s (%s)", bot.user, bot.user.id)
    logger.info("Registered slash commands: %s", sorted(c.name for c in tree.get_commands()))

    if not check_inactivity_timers.is_running():
        check_inactivity_timers.start()
        logger.info("Background inactivity tracking routine initialized.")

    if not synced_once:
        synced_once = True
        try:
            logger.info("Syncing slash commands globally...")
            synced = await tree.sync()
            logger.info("Success! Synced %s commands globally.", len(synced))
        except Exception:
            logger.exception("Slash command sync failed")


@bot.event
async def on_guild_join(guild: discord.Guild):
    await send_log_embed(
        guild,
        "Bot Joined Server",
        f"The bot has been invited to **{guild.name}**.\nMembers: **{guild.member_count}**",
        discord.Color.green(),
        [
            ("Server ID", f"`{guild.id}`", True),
            ("Owner", f"{guild.owner.mention if guild.owner else 'Unknown'}", True),
        ],
    )
    logger.info("Joined guild %s (%s)", guild.name, guild.id)


@bot.event
async def on_guild_remove(guild: discord.Guild):
    logger.warning("Left guild %s (%s)", guild.name, guild.id)


@bot.event
async def on_member_join(member: discord.Member):
    await server_setup.handle_member_join(member)
    await send_log_embed(
        member.guild,
        "Member Joined",
        f"**{member.mention}** joined the server.",
        discord.Color.green(),
        [
            ("Account", f"`{member.id}`", True),
            ("Joined At", f"<t:{int(member.joined_at.timestamp())}:F>", True),
        ],
    )


@bot.event
async def on_member_remove(member: discord.Member):
    await send_log_embed(
        member.guild,
        "Member Left",
        f"**{member.mention}** left the server.",
        discord.Color.red(),
        [
            ("Account", f"`{member.id}`", True),
            ("Joined At", f"<t:{int(member.joined_at.timestamp())}:F>", True),
        ],
    )


@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    # This handler replaces the one music.setup() registers, so forward to it
    await music.on_voice_state_update(member, before, after)

    if before.channel == after.channel:
        return

    guild = member.guild
    if before.channel is not None:
        await send_log_embed(
            guild,
            "Voice Leave",
            f"**{member.mention}** left **{before.channel.name}**.",
            discord.Color.orange(),
            [("Channel ID", f"`{before.channel.id}`", True)],
        )
    if after.channel is not None:
        await send_log_embed(
            guild,
            "Voice Join",
            f"**{member.mention}** joined **{after.channel.name}**.",
            discord.Color.blue(),
            [("Channel ID", f"`{after.channel.id}`", True)],
        )


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or message.guild is None:
        return

    await afk.handle_message(message)

    try:
        gained_xp = await fun.on_message(message)
        await levels.on_message(message, gained_xp)
    except Exception:
        logger.exception("Unhandled error while counting messages / leveling")

    is_dev = message.author.id in TRUSTED_DEV_IDS
    is_owner = message.author.id == message.guild.owner_id
    content = message.content.strip()
    content_lower = content.lower()

    if content_lower == "!setup":
        if not is_dev:
            await message.channel.send(
                "❌ **Access Denied:** Developers only. Server owners can use `/setup`.")
            return

        status = await message.channel.send("⚙️ *Initializing configuration and syncing slash commands globally...*")
        try:
            synced = await tree.sync()
            embed = discord.Embed(
                title="✅ Setup Successfully Completed!",
                description=(
                    f"Thank you for activating me on **{message.guild.name}**!\n\n"
                    f"📦 **{len(synced)} Slash Commands Registered!**\n"
                    "Type `/` to see slash commands, or use `!v help` for prefix commands."
                ),
                color=discord.Color.green()
            )
            await status.delete()
            await message.channel.send(embed=embed)
        except Exception as e:
            await status.edit(content=f"❌ **Setup Failed:** `{e}`")
            logger.exception("Setup command failed")
        return

    if content_lower == "!forcesync":
        if not is_dev:
            await message.channel.send("❌ **Access Denied:** Developers only.")
            return

        status = await message.channel.send("🔄 *Manually broadcasting and refreshing command layout strings globally...*")
        try:
            synced = await tree.sync()
            await status.edit(
                content=f"**Force-Sync Complete!** `{len(synced)}` global app slash commands refreshed everywhere.")
        except Exception as e:
            await status.edit(content=f"❌ **Force-Sync Failed:** `{e}`")
            logger.exception("Force sync command failed")
        return

    if content_lower == "!serverlist":
        if not is_dev:
            await message.channel.send("❌ **Access Denied:** Developer eyes only.")
            return

        sorted_guilds = sorted(bot.guilds, key=lambda g: g.member_count or 0, reverse=True)
        report = "**Bot Server Presence List (Largest to Smallest):**\n\n"
        for index, guild in enumerate(sorted_guilds, start=1):
            report += f"`{index}.` **{guild.name}** | ID: `{guild.id}` | 👥 Members: `{guild.member_count}`\n"
            if len(report) > 1800:
                report += "...and more servers."
                break

        await message.channel.send(report)
        return

    if content_lower.startswith("!inactive"):
        if not (is_dev or is_owner):
            await message.channel.send("❌ **Access Denied:** Server Owner or Devs only.")
            return

        parts = content.split()
        if len(parts) < 2:
            await message.channel.send("❌ **Usage:** `!inactive <voice_channel_id>`")
            return

        try:
            channel_id = int(parts[1])
            vc_channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)

            if not isinstance(vc_channel, discord.VoiceChannel):
                await message.channel.send(
                    "❌ **Error:** That ID belongs to a text or category channel. "
                    "Please supply a valid Voice Channel ID.")
                return

            inactive_config[message.guild.id] = {"channel_id": vc_channel.id, "idle_since": None}
            storage.save("inactive_channels",
                         {gid: info["channel_id"] for gid, info in inactive_config.items()})
            await message.channel.send(
                f"**Inactive Channel activated**, I will automatically join **{vc_channel.name}**.")

        except ValueError:
            await message.channel.send("❌ **Error:** The voice channel ID must be a valid number.")
        except discord.NotFound:
            await message.channel.send("❌ **Error:** Could not locate that voice channel ID. Is it hidden from me?")
        except Exception as e:
            await message.channel.send(f"❌ **Failed to map channel:** `{e}`")
            logger.exception("Failed to map inactivity channel")
        return

    command_text = match_prefix(content, message.guild.id)
    if command_text is not None:
        if not command_text:
            try:
                await handle_prefix_command(message, "help", [])
            except Exception:
                logger.exception("Unhandled error in !v help")
                try:
                    await message.channel.send(GENERIC_ERROR)
                except discord.HTTPException:
                    pass
            return

        parts = command_text.split()
        if parts:
            try:
                await handle_prefix_command(message, parts[0].lower(), parts[1:])
            except Exception:
                logger.exception("Unhandled error in !v prefix command %s", parts[0])
                try:
                    await message.channel.send(GENERIC_ERROR)
                except discord.HTTPException:
                    pass
        return

    if bot.user in message.mentions and not message.mention_everyone:
        if f"<@{bot.user.id}>" in message.content or f"<@!{bot.user.id}>" in message.content:
            try:
                await message.reply("Hi")
            except discord.HTTPException:
                pass
            return

    if "vlg" in content_lower:
        try:
            emoji = bot.get_emoji(1559616784200499291)
            await message.add_reaction(emoji if emoji else "")
        except discord.HTTPException:
            pass


@bot.event
async def on_message_edit(before: discord.Message, after: discord.Message):
    if before.author is None or before.author.bot or before.guild is None:
        return
    if before.content == after.content:
        return

    channel = get_log_channel(before.guild)
    if channel is None:
        return

    embed = discord.Embed(
        title="Message Edited",
        description=(
            f"**Author:** {before.author.mention}\n"
            f"**Channel:** {before.channel.mention}\n"
            f"**Jump to message:** [link]({after.jump_url})"
        ),
        color=discord.Color.orange(),
    )
    embed.add_field(name="Before", value=f"```{truncate_text(before.content or '[no text]')}```", inline=False)
    embed.add_field(name="After", value=f"```{truncate_text(after.content or '[no text]')}```", inline=False)
    try:
        await channel.send(embed=embed)
    except discord.HTTPException:
        pass


@bot.event
async def on_message_delete(message: discord.Message):
    if message.author is None or message.author.bot or message.guild is None:
        return

    channel = get_log_channel(message.guild)
    if channel is None:
        return

    embed = discord.Embed(
        title="Message Deleted",
        description=(
            f"**Author:** {message.author.mention}\n"
            f"**Channel:** {message.channel.mention}\n"
            f"**Content:** ```{truncate_text(message.content or '[empty message]')}```"
        ),
        color=discord.Color.red(),
    )
    try:
        await channel.send(embed=embed)
    except discord.HTTPException:
        pass


# ====================== ADVANCED LOGGING MODULE ======================
@bot.event
async def on_guild_channel_delete(channel: discord.abc.GuildChannel):
    """Logs unusual activity like text, voice, or category channels being deleted."""
    log_channel = get_log_channel(channel.guild)
    if not log_channel:
        return

    if channel.id == log_channel.id:
        return

    embed = discord.Embed(
        title="Unusual Activity: Channel Deleted",
        description=f"The channel/category **{channel.name}** (Type: `{channel.type}`) was deleted from the server.",
        color=discord.Color.dark_red()
    )
    embed.add_field(name="Channel ID", value=f"`{channel.id}`", inline=True)

    try:
        await log_channel.send(embed=embed)
    except discord.HTTPException:
        pass


# ====================== SLASH ERROR HANDLER ======================
@tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CommandOnCooldown):
        msg = f"Slow down! Try again in **{error.retry_after:.1f}** seconds. (error code 4)"
    elif isinstance(error, app_commands.MissingPermissions):
        needed = ", ".join(p.replace("_", " ").title() for p in error.missing_permissions)
        msg = f"**Access Denied!** You need these permissions: `{needed}`. (error code 6)"
    elif isinstance(error, app_commands.CheckFailure):
        if interaction.response.is_done():
            return
        msg = "You can't use this command."
    else:
        original = getattr(error, "original", error)
        logger.error("Unhandled slash command error", exc_info=original)
        msg = GENERIC_ERROR

    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except discord.HTTPException:
        pass


# ====================== SLASH COMMANDS ======================

@tree.command(name="setstatus", description="Change the bot's playing status")
@app_commands.describe(text="The text you want the bot to display")
@is_developer()
async def setstatus(interaction: discord.Interaction, text: str):
    await bot.change_presence(activity=discord.Game(name=text))
    await interaction.response.send_message(
        f"Status successfully updated to: **Playing {text}**",
        ephemeral=True
    )


@tree.command(name="say", description="Make the bot repeat a message")
@app_commands.guild_only()
@app_commands.describe(message="The text you want the bot to say")
@is_authorized()
async def say(interaction: discord.Interaction, message: str):
    problem = say_problem(message)
    if problem:
        logger.warning("Blocked /say from user %s in guild %s (banned word)", interaction.user.id, interaction.guild.id)
        await send_mod_log(interaction.guild, interaction.user, "Blocked say (banned word)", interaction.user)
        return await interaction.response.send_message(problem, ephemeral=True)
    await interaction.response.send_message("Sending message...", ephemeral=True)
    await interaction.channel.send(message)


@tree.command(name="coinflip", description="Flip a coin. Heads you win, Tails you get timed out!")
@app_commands.guild_only()
async def coinflip(interaction: discord.Interaction):
    if random.choice(["Heads", "Tails"]) == "Heads":
        await interaction.response.send_message("🪙 **Heads!** You lucked out. You survive... for now.")
    else:
        try:
            await interaction.user.timeout(timedelta(seconds=60), reason="Lost the coinflip")
            await interaction.response.send_message("🪙 **Tails!** Enjoy your **1-minute timeout**! :D")
        except discord.Forbidden:
            await interaction.response.send_message(
                "🪙 **Tails!** You should be timed out, but your permissions protected you. (error code 7)"
            )


# (`/steal` now lives in fun.py with real coins)

@tree.command(name="rate", description="Have the bot judge and rate anything out of 10!")
@app_commands.describe(thing="The object, person, or idea you want rated")
async def rate(interaction: discord.Interaction, thing: str):
    await interaction.response.send_message(rate_text(thing))


@tree.command(name="8ball", description="Ask the Magic 8-Ball a question")
@app_commands.describe(question="The question you want answered")
async def eightball(interaction: discord.Interaction, question: str):
    await interaction.response.send_message(
        f"**The Magic 8-Ball**\n**Question:** {question}\n**Answer:** {random.choice(EIGHTBALL_RESPONSES)}"
    )


@tree.command(name="slap", description="Slap a server member with a random object!")
@app_commands.describe(target="The server member you want to slap")
async def slap(interaction: discord.Interaction, target: discord.Member):
    if target == interaction.user:
        await interaction.response.send_message(f"{interaction.user.mention} tried to slap themselves but missed.")
        return

    await interaction.response.send_message(
        f"WHACK! {interaction.user.mention} slaps {target.mention} with {random.choice(SLAP_ITEMS)}!"
    )


@tree.command(name="roast", description="Hit a fellow server member with a funny roast!")
@app_commands.describe(target="The server member you want to roast")
async def roast(interaction: discord.Interaction, target: discord.Member):
    if target == interaction.user:
        await interaction.response.send_message(
            f"{interaction.user.mention}, roasting error: check code e12.", ephemeral=True)
        return
    if target == bot.user:
        await interaction.response.send_message(
            "You can't roast bots.. Not on discord.. (error code 9)", ephemeral=True)
        return

    await interaction.response.send_message(f"{target.mention}, {random.choice(ROASTS)}")


@tree.command(name="avatar", description="Fetch a user's profile picture")
@app_commands.describe(target="The server member (leave empty for yourself)")
async def avatar(interaction: discord.Interaction, target: Optional[discord.Member] = None):
    await interaction.response.send_message(embed=build_avatar_embed(target or interaction.user))


@tree.command(name="whois", description="View detailed profile information")
@app_commands.guild_only()
@app_commands.describe(target="The server member (leave empty for yourself)")
async def whois(interaction: discord.Interaction, target: Optional[discord.Member] = None):
    await interaction.response.send_message(
        embed=build_whois_embed(target or interaction.user, interaction.user))


@tree.command(name="qna", description="Get a random silly question about anything")
@app_commands.describe(topic="Optional topic: food, gaming or life (leave empty for random)")
async def qna(interaction: discord.Interaction, topic: Optional[str] = None):
    await interaction.response.send_message(embed=build_qna_embed(topic))


# ====================== SLASH MODERATION COMMANDS ======================
# Devs and the server owner always pass. Administrators pass automatically.
# Everyone else needs the matching Discord permission. Devs and the owner also
# skip the "equal or higher role" check (the bot's own role must still be high enough).

@tree.command(name="warn", description="Warn a member")
@app_commands.guild_only()
@app_commands.describe(member="The member to warn", reason="Reason for the warning")
@dev_or_permissions(manage_messages=True)
async def warn(interaction: discord.Interaction, member: discord.Member, reason: str):
    entries = moderation_warnings.setdefault(interaction.guild.id, {}).setdefault(member.id, [])
    entries.append(reason)
    await interaction.response.send_message(
        f"⚠️ Warned {member.mention} for: **{truncate_text(reason, 1500)}**\n"
        f"Total warnings: **{len(entries)}**",
        allowed_mentions=discord.AllowedMentions.none(),
    )
    await send_mod_log(interaction.guild, interaction.user, "Warning", member, reason)


@tree.command(name="warnings", description="List warnings for a member")
@app_commands.guild_only()
@app_commands.describe(member="The member to inspect")
@dev_or_permissions(manage_messages=True)
async def warnings(interaction: discord.Interaction, member: discord.Member):
    entries = moderation_warnings.get(interaction.guild.id, {}).get(member.id, [])
    if not entries:
        return await interaction.response.send_message(
            f"{member.mention} has no warnings.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    header = f"⚠️ Warnings for {member.mention}:\n"
    lines = []
    for index, reason in enumerate(entries, start=1):
        line = f"{index}. {truncate_text(reason, 500)}"
        if len(header) + sum(len(item) + 1 for item in lines) + len(line) > 1800:
            lines.append(f"...and {len(entries) - index + 1} more warning(s).")
            break
        lines.append(line)
    await interaction.response.send_message(
        header + "\n".join(lines),
        allowed_mentions=discord.AllowedMentions.none(),
    )


@tree.command(name="clearwarnings", description="Clear all warnings for a member")
@app_commands.guild_only()
@app_commands.describe(member="The member whose warnings to clear")
@dev_or_permissions(manage_messages=True)
async def clearwarnings(interaction: discord.Interaction, member: discord.Member):
    guild_warnings = moderation_warnings.get(interaction.guild.id, {})
    removed = len(guild_warnings.pop(member.id, []))
    if not guild_warnings:
        moderation_warnings.pop(interaction.guild.id, None)
    await interaction.response.send_message(
        f"Cleared **{removed}** warning(s) for {member.mention}.",
        allowed_mentions=discord.AllowedMentions.none(),
    )


@tree.command(name="kick", description="Kick a member from the server")
@app_commands.guild_only()
@app_commands.describe(member="The member to kick", reason="Reason for the kick")
@dev_or_permissions(kick_members=True)
async def kick(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    error = hierarchy_error(interaction.user, member, interaction.guild, "kick")
    if error:
        return await interaction.response.send_message(error, ephemeral=True)

    try:
        await member.kick(reason=f"{interaction.user} | {reason}")
        await interaction.response.send_message(f"{member} has been kicked.\nReason: {reason}")
        await send_mod_log(interaction.guild, interaction.user, "Kick", member, reason)
    except discord.Forbidden:
        await interaction.response.send_message(
            "I don't have permission to kick this member. (error code e13)", ephemeral=True)


@tree.command(name="ban", description="Ban a member from the server")
@app_commands.guild_only()
@app_commands.describe(
    member="The member to ban",
    reason="Reason for the ban",
    delete_days="Delete messages from last X days"
)
@dev_or_permissions(ban_members=True)
async def ban(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str = "No reason provided",
    delete_days: app_commands.Range[int, 0, 7] = 0
):
    error = hierarchy_error(interaction.user, member, interaction.guild, "ban")
    if error:
        return await interaction.response.send_message(error, ephemeral=True)

    try:
        await member.ban(reason=f"{interaction.user} | {reason}", delete_message_seconds=delete_days * 86400)
        await interaction.response.send_message(f"{member} has been banned.\nReason: {reason}")
        await send_mod_log(interaction.guild, interaction.user, "Ban", member, reason)
    except discord.Forbidden:
        await interaction.response.send_message("I don't have permission to ban this member.", ephemeral=True)


@tree.command(name="timeout", description="Timeout a member")
@app_commands.guild_only()
@app_commands.describe(
    member="The member to timeout",
    minutes="Minutes to last",
    reason="Reason for the timeout"
)
@dev_or_permissions(moderate_members=True)
async def timeout(
    interaction: discord.Interaction,
    member: discord.Member,
    minutes: app_commands.Range[int, 1, 40320],
    reason: str = "No reason provided"
):
    error = hierarchy_error(interaction.user, member, interaction.guild, "timeout")
    if error:
        return await interaction.response.send_message(error, ephemeral=True)

    try:
        await member.timeout(timedelta(minutes=minutes), reason=f"{interaction.user} | {reason}")
        await interaction.response.send_message(
            f"{member} has been timed out for {minutes} minutes.\nReason: {reason}")
        await send_mod_log(interaction.guild, interaction.user, f"Timeout ({minutes} min)", member, reason)
    except discord.Forbidden:
        await interaction.response.send_message("I don't have permission to timeout this member.", ephemeral=True)


@tree.command(name="removetimeout", description="Remove timeout from a member")
@app_commands.guild_only()
@app_commands.describe(member="The member to remove timeout from")
@dev_or_permissions(moderate_members=True)
async def removetimeout(interaction: discord.Interaction, member: discord.Member):
    try:
        await member.timeout(None)
        await interaction.response.send_message(f"Timeout removed from {member}.")
        await send_mod_log(interaction.guild, interaction.user, "Timeout removed", member)
    except discord.Forbidden:
        await interaction.response.send_message("I don't have permission to remove the timeout.", ephemeral=True)


@tree.command(name="purge", description="Delete the bot's own most recent messages in this channel")
@app_commands.guild_only()
@app_commands.describe(amount=f"How many of my latest messages to delete (1-{PURGE_MAX})")
@dev_or_permissions(manage_messages=True)
async def purge(interaction: discord.Interaction, amount: app_commands.Range[int, 1, PURGE_MAX]):
    await interaction.response.defer(ephemeral=True)  # deleting can take a few seconds
    deleted, problem = await purge_messages(interaction.channel, amount)
    await interaction.followup.send(problem or purge_summary(deleted, amount), ephemeral=True)
    if deleted:
        await send_mod_log(interaction.guild, interaction.user, f"Purge ({deleted} of the bot's messages)",
                           interaction.channel, label="Channel")


@tree.command(name="addrole", description="Give a role to a member")
@app_commands.guild_only()
@app_commands.describe(member="The member", role="The role to give")
@dev_or_permissions(manage_roles=True)
async def addrole(interaction: discord.Interaction, member: discord.Member, role: discord.Role):
    if role >= interaction.guild.me.top_role:
        return await interaction.response.send_message("That role is higher than my highest role.", ephemeral=True)
    if role >= interaction.user.top_role and not is_privileged_user(interaction.user, interaction.guild):
        return await interaction.response.send_message(
            "You can't give a role equal to or higher than your own.", ephemeral=True)
    if role in member.roles:
        return await interaction.response.send_message(
            f"{member} already has the {role.name} role.", ephemeral=True)

    try:
        await member.add_roles(role, reason=f"Given by {interaction.user}")
        await interaction.response.send_message(f"Gave {role.name} to {member}.")
    except discord.Forbidden:
        await interaction.response.send_message("I don't have permission to manage that role.", ephemeral=True)


@tree.command(name="removerole", description="Remove a role from a member")
@app_commands.guild_only()
@app_commands.describe(member="The member", role="The role to remove")
@dev_or_permissions(manage_roles=True)
async def removerole(interaction: discord.Interaction, member: discord.Member, role: discord.Role):
    if role >= interaction.guild.me.top_role:
        return await interaction.response.send_message("That role is higher than my highest role.", ephemeral=True)
    if role >= interaction.user.top_role and not is_privileged_user(interaction.user, interaction.guild):
        return await interaction.response.send_message(
            "You can't remove a role equal to or higher than your own.", ephemeral=True)
    if role not in member.roles:
        return await interaction.response.send_message(
            f"{member} doesn't have the {role.name} role.", ephemeral=True)

    try:
        await member.remove_roles(role, reason=f"Removed by {interaction.user}")
        await interaction.response.send_message(f"Removed {role.name} from {member}.")
    except discord.Forbidden:
        await interaction.response.send_message("I don't have permission to manage that role.", ephemeral=True)


# ====================== SLASH UTILITY CREATION COMMANDS ======================

@tree.command(name="createcategory", description="Create a new category channel in the server.")
@app_commands.guild_only()
@app_commands.describe(name="The name of the new category")
@is_authorized()
async def createcategory(interaction: discord.Interaction, name: str):
    await interaction.response.defer(ephemeral=True)
    try:
        category = await interaction.guild.create_category(name=name)
        await interaction.followup.send(f"📁 Successfully created category: **{category.name}**", ephemeral=True)
    except discord.Forbidden:
        await interaction.followup.send("❌ Error: I do not have permission to manage channels.", ephemeral=True)
    except Exception as e:
        await interaction.followup.send(f"❌ Failed to create category: `{e}`", ephemeral=True)


@tree.command(name="createchannel", description="Create a new text channel inside an optional category.")
@app_commands.guild_only()
@app_commands.describe(name="The name of the text channel", category="The category folder to place this channel into")
@is_authorized()
async def createchannel(
    interaction: discord.Interaction,
    name: str,
    category: Optional[discord.CategoryChannel] = None
):
    await interaction.response.defer(ephemeral=True)
    try:
        formatted_name = name.lower().replace(" ", "-")
        channel = await interaction.guild.create_text_channel(name=formatted_name, category=category)

        location_text = f" inside **{category.name}**" if category else ""
        await interaction.followup.send(
            f"💬 Successfully created text channel: {channel.mention}{location_text}", ephemeral=True)
    except discord.Forbidden:
        await interaction.followup.send("❌ Error: I do not have permission to manage channels.", ephemeral=True)
    except Exception as e:
        await interaction.followup.send(f"❌ Failed to create text channel: `{e}`", ephemeral=True)


@tree.command(name="createvoice", description="Create a new voice channel inside an optional category.")
@app_commands.guild_only()
@app_commands.describe(name="The name of the voice channel", category="The category folder to place this voice channel into")
@is_authorized()
async def createvoice(
    interaction: discord.Interaction,
    name: str,
    category: Optional[discord.CategoryChannel] = None
):
    await interaction.response.defer(ephemeral=True)
    try:
        voice_channel = await interaction.guild.create_voice_channel(name=name, category=category)

        location_text = f" inside **{category.name}**" if category else ""
        await interaction.followup.send(
            f"🔊 Successfully created voice channel: **{voice_channel.name}**{location_text}", ephemeral=True)
    except discord.Forbidden:
        await interaction.followup.send("❌ Error: I do not have permission to manage channels.", ephemeral=True)
    except Exception as e:
        await interaction.followup.send(f"❌ Failed to create voice channel: `{e}`", ephemeral=True)


@tree.command(name="movechannel", description="Move a channel, voice channel, or category up or down.")
@app_commands.guild_only()
@app_commands.describe(target="The channel, voice channel, or category folder you want to move", direction="Choose whether to nudge it Up or Down")
@app_commands.choices(direction=[
    app_commands.Choice(name="🔼 Move Up", value="up"),
    app_commands.Choice(name="🔽 Move Down", value="down"),
])
@is_authorized()
async def movechannel(
    interaction: discord.Interaction,
    target: discord.abc.GuildChannel,
    direction: app_commands.Choice[str]
):
    await interaction.response.defer(ephemeral=True)

    try:
        change = -1 if direction.value == "up" else 1
        await target.edit(position=max(0, target.position + change))

        await interaction.followup.send(
            f"✅ Successfully moved **{target.name}** {direction.name.lower()}!",
            ephemeral=True
        )

    except discord.Forbidden:
        await interaction.followup.send(
            "❌ Error: I don't have permission to manage this channel. "
            "Make sure my bot role is high enough in the server settings!",
            ephemeral=True
        )
    except Exception as e:
        await interaction.followup.send(f"❌ Failed to move channel: `{e}`", ephemeral=True)


# ====================== KEEP ALIVE ======================
app = Flask(__name__)


@app.route("/")
def home():
    return "Bot is online and active!"


def run_web_server():
    port = int(os.environ.get("PORT", 8080))
    logger.info("Starting keep-alive web server on port %s", port)
    app.run(host="0.0.0.0", port=port)


def keep_alive():
    Thread(target=run_web_server, daemon=True).start()


# ====================== START ======================
if __name__ == "__main__":
    token = os.environ.get("TOKEN")
    if not token:
        raise SystemExit("TOKEN environment variable is not set.")
    if os.environ.get("PORT"):  # hosts such as Render set this; not needed at home
        keep_alive()
    bot.run(token)
