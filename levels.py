"""
levels.py - message-based levels and automatic level roles.

Levels come from the XP fun.py stores: one per message, at most once a minute. Level roles are detected by name ("Level 10", "lvl 5",
"Lv.20", "⭐ Level 30"), so servers need no setup.
"""
import logging
import re
from typing import Literal, Optional

import discord
from discord import app_commands

import fun

logger = logging.getLogger("vlg_bot")

# Every level takes the same amount of XP.
# With 15: level 1 = 15, level 10 = 150, level 50 = 750, level 100 = 1,500.
XP_PER_LEVEL = 15

_ROLE_NAME = re.compile(r"^[\W_]*(?:level|lvl|lv)[\s\-_.:#]*(\d{1,4})(?!\d)", re.IGNORECASE)

# Never hand these out automatically, even if the role is named like a level.
_RISKY_PERMISSIONS = (
    "administrator", "manage_guild", "manage_roles", "manage_channels",
    "manage_messages", "manage_threads", "manage_webhooks", "manage_nicknames",
    "kick_members", "ban_members", "moderate_members", "mention_everyone",
)

_syncing = set()  # guild IDs with a role sync in progress

PREFIX_HELP = (
    "**📈 Levels (`!v`)**\n"
    "`level [@member]`, `levelroles`, `levelsync` (managers), `levelmessages [on|off]` (admins)"
)


# ====================== LEVEL MATH ======================
def xp_for_level(level: int) -> int:
    return XP_PER_LEVEL * level


def level_for_xp(xp: int) -> int:
    return max(xp, 0) // XP_PER_LEVEL


def get_xp(guild_id: int, user_id: int) -> int:
    with fun._db_lock:
        row = fun._db.execute(
            "SELECT xp FROM message_counts WHERE guild_id=? AND user_id=?",
            (guild_id, user_id),
        ).fetchone()
    return row[0] if row else 0


# ====================== ROLE DETECTION ======================
def find_level_roles(guild: discord.Guild) -> list:
    """All roles named like a level, as (level, role), lowest level first."""
    found = []
    for role in guild.roles:
        match = _ROLE_NAME.match(role.name)
        if match and not role.is_default():
            found.append((int(match.group(1)), role))
    return sorted(found, key=lambda item: (item[0], item[1].position))


def role_problem(guild: discord.Guild, role: discord.Role) -> Optional[str]:
    """Why the bot will not assign this role, or None if it can."""
    if role.managed:
        return "managed by an integration"
    risky = [name for name in _RISKY_PERMISSIONS if getattr(role.permissions, name)]
    if risky:
        return f"has the {risky[0].replace('_', ' ')} permission"
    if not guild.me.guild_permissions.manage_roles:
        return "I need the Manage Roles permission"
    if role >= guild.me.top_role:
        return "move my role above it"
    return None


def missing_roles(member: discord.Member, level: int) -> list:
    """Earned, assignable level roles the member does not have yet."""
    return [
        role for needed, role in find_level_roles(member.guild)
        if needed <= level and role not in member.roles
        and role_problem(member.guild, role) is None
    ]


async def give_roles(member: discord.Member, roles: list) -> list:
    """Add roles and return the ones actually added."""
    if not roles:
        return []
    try:
        await member.add_roles(*roles, reason="Level reward")
    except discord.HTTPException:
        logger.warning("Could not give level roles to %s in %s", member.id, member.guild.id)
        return []
    return roles


# ====================== MESSAGE HOOK ======================
async def on_message(message: discord.Message, gained_xp: bool):
    """Call after fun.on_message, which has already counted this message."""
    member = message.author
    if message.guild is None or member.bot or not isinstance(member, discord.Member):
        return

    xp = get_xp(message.guild.id, member.id)
    level = level_for_xp(xp)
    if level == 0 and not any(needed == 0 for needed, _ in find_level_roles(message.guild)):
        return
    leveled_up = gained_xp and level > level_for_xp(xp - 1)

    # Checked on every message so members who earned a role earlier catch up.
    added = await give_roles(member, missing_roles(member, level))

    if not leveled_up:
        return
    from server_setup import get_server_config  # imported here to avoid a circular import
    if not get_server_config(message.guild.id)["level_announcements"]:
        return  # a server turned level-up messages off; the roles were still given above
    text = f"🎉 {member.mention} reached **level {level}**!"
    if added:
        text += " New role: " + ", ".join(f"**{role.name}**" for role in added)
    try:
        await message.channel.send(
            text,
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]),
        )
    except discord.HTTPException:
        pass


# ====================== COMMAND OUTPUT ======================
def level_embed(member: discord.Member) -> discord.Embed:
    xp = get_xp(member.guild.id, member.id)
    level = level_for_xp(xp)
    start, goal = xp_for_level(level), xp_for_level(level + 1)
    filled = int(20 * (xp - start) / (goal - start))

    embed = discord.Embed(title=f"📈 {member.display_name} — Level {level}", color=discord.Color.blurple())
    embed.description = (
        f"`{'█' * filled}{'░' * (20 - filled)}`\n"
        f"**{xp:,}** XP • **{goal - xp:,}** to level {level + 1}"
    )
    upcoming = next(((n, r) for n, r in find_level_roles(member.guild)
                     if n > level and role_problem(member.guild, r) is None), None)
    if upcoming:
        embed.add_field(name="Next role", value=f"{upcoming[1].name} at level {upcoming[0]}")
    return embed


def level_roles_embed(guild: discord.Guild) -> discord.Embed:
    found = find_level_roles(guild)
    embed = discord.Embed(title="🏷️ Level roles", color=discord.Color.blurple())
    if not found:
        embed.description = "No level roles found. Create roles named like `Level 5` or `Level 10`."
        return embed

    lines = []
    for needed, role in found:
        problem = role_problem(guild, role)
        status = f"⚠️ skipped: {problem}" if problem else "✅"
        lines.append(f"{role.mention} — level {needed} ({xp_for_level(needed):,} XP) {status}")
    text = "\n".join(lines)
    embed.description = text if len(text) <= 4000 else text[:4000].rsplit("\n", 1)[0] + "\n…"
    return embed


async def sync_guild(guild: discord.Guild) -> str:
    """Give every member the level roles their stored XP has earned."""
    if not any(role_problem(guild, role) is None for _, role in find_level_roles(guild)):
        return "❌ There are no level roles I can assign. Check `!v levelroles`."
    if guild.id in _syncing:
        return "A level role sync is already running in this server."

    _syncing.add(guild.id)
    try:
        with fun._db_lock:
            rows = fun._db.execute(
                "SELECT user_id, xp FROM message_counts WHERE guild_id=?", (guild.id,)
            ).fetchall()
        updated = failed = 0
        for user_id, xp in rows:
            member = guild.get_member(user_id)
            if member is None or member.bot:
                continue
            wanted = missing_roles(member, level_for_xp(xp))
            if not wanted:
                continue
            if await give_roles(member, wanted):
                updated += 1
            else:
                failed += 1
        note = f" Failed for {failed}." if failed else ""
        return f"✅ Level role sync done: updated **{updated}** members.{note}"
    finally:
        _syncing.discard(guild.id)


def level_messages_reply(guild_id: int, state: Optional[str]) -> str:
    """Show or change whether level-up messages are posted. `state` is "on", "off" or None."""
    from server_setup import get_server_config, set_level_announcements  # avoids a circular import
    if state is None:
        current = "on" if get_server_config(guild_id)["level_announcements"] else "off"
        return f"Level-up messages are **{current}**. Admins can change this with `levelmessages on` or `off`."
    set_level_announcements(guild_id, state == "on")
    if state == "on":
        return "✅ Level-up messages are now **on**."
    return "✅ Level-up messages are now **off**. Members still gain levels and level roles quietly."


def can_sync(member: discord.Member, privileged: bool) -> bool:
    return privileged or member.guild_permissions.manage_roles


# ====================== PREFIX COMMANDS ======================
async def handle_prefix(message: discord.Message, command: str, args: list, privileged: bool = False) -> bool:
    if message.guild is None:
        return False
    send = message.channel.send

    if command in ("level", "rank"):
        member = message.author
        if args:
            target = args[0].strip("<@!>")
            member = message.guild.get_member(int(target)) if target.isdigit() else None
        if member is None:
            await send("❌ **Usage:** `!v level [@member]`")
        else:
            await send(embed=level_embed(member))
        return True

    if command == "levelroles":
        await send(embed=level_roles_embed(message.guild))
        return True

    if command == "levelmessages":
        state = args[0].lower() if args else None
        if state not in (None, "on", "off") or len(args) > 1:
            await send("❌ **Usage:** `!v levelmessages [on|off]`")
        elif state is not None and not privileged:
            await send("❌ **Access Denied:** Only the server owner, an administrator or a developer can change this.")
        else:
            await send(level_messages_reply(message.guild.id, state))
        return True

    if command == "levelsync":
        if not can_sync(message.author, privileged):
            await send("❌ **Access Denied:** You need the `Manage Roles` permission.")
            return True
        await send("🔄 Syncing level roles. This can take a while on big servers.")
        await send(await sync_guild(message.guild))
        return True

    return False


# ====================== SLASH COMMANDS ======================
def setup(tree: app_commands.CommandTree, is_privileged):
    @tree.command(name="level", description="Show a member's level and progress")
    @app_commands.describe(member="The member (leave empty for yourself)")
    @app_commands.guild_only()
    async def level(interaction: discord.Interaction, member: Optional[discord.Member] = None):
        await interaction.response.send_message(embed=level_embed(member or interaction.user))

    @tree.command(name="levelroles", description="Show the level roles detected in this server")
    @app_commands.guild_only()
    async def levelroles(interaction: discord.Interaction):
        await interaction.response.send_message(embed=level_roles_embed(interaction.guild))

    @tree.command(name="levelmessages", description="Turn level-up messages on or off in this server")
    @app_commands.describe(state="on or off (leave empty to see the current setting)")
    @app_commands.guild_only()
    async def levelmessages(interaction: discord.Interaction, state: Optional[Literal["on", "off"]] = None):
        if state is not None and not is_privileged(interaction.user, interaction.guild):
            return await interaction.response.send_message(
                "❌ **Access Denied:** Only the server owner, an administrator or a developer can change this.",
                ephemeral=True)
        await interaction.response.send_message(level_messages_reply(interaction.guild.id, state), ephemeral=True)

    @tree.command(name="levelsync", description="Give everyone the level roles they have earned")
    @app_commands.guild_only()
    async def levelsync(interaction: discord.Interaction):
        if not can_sync(interaction.user, is_privileged(interaction.user, interaction.guild)):
            return await interaction.response.send_message(
                "❌ **Access Denied:** You need the `Manage Roles` permission.", ephemeral=True)
        await interaction.response.send_message("🔄 Syncing level roles. This can take a while on big servers.")
        result = await sync_guild(interaction.guild)
        # A plain channel message still works after the interaction token expires.
        await interaction.channel.send(result)
