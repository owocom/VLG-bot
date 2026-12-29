"""AFK status: set with /afk or `!v afk`, cleared when the member next sends a message."""

import time

import discord
from discord import app_commands

import storage

MAX_REASON = 200
NO_PINGS = discord.AllowedMentions.none()
# user_id -> {"reason": str, "since": int}; shared by every server the bot is in.
AFK_USERS: dict[int, dict] = storage.load("afk_status")


def _set(user_id: int, reason: str) -> str:
    reason = reason.strip()[:MAX_REASON] or "AFK"
    AFK_USERS[user_id] = {"reason": reason, "since": int(time.time())}
    storage.save("afk_status", AFK_USERS)
    return reason


async def prefix_afk(message: discord.Message, reason: str = "AFK") -> str:
    reason = discord.utils.escape_mentions(_set(message.author.id, reason))
    return f"**{message.author.display_name}** is now AFK: {reason}"


async def prefix_afklist(guild: discord.Guild) -> discord.Embed:
    lines = []
    for user_id, info in AFK_USERS.items():
        member = guild.get_member(user_id)
        if member:
            lines.append(f"**{member.display_name}**: {info['reason']} (<t:{info['since']}:R>)")
    text = "\n".join(lines) or "No one is AFK right now."
    if len(text) > 4000:
        text = text[:4000].rsplit("\n", 1)[0] + "\n..."
    return discord.Embed(title="AFK list", description=text)


async def handle_message(message: discord.Message) -> None:
    lines = []
    if AFK_USERS.pop(message.author.id, None):
        storage.save("afk_status", AFK_USERS)
        lines.append(f"Welcome back, {message.author.display_name}. AFK removed.")

    for user in message.mentions[:5]:
        info = AFK_USERS.get(user.id)
        if info and user.id != message.author.id:
            lines.append(f"{user.display_name} is AFK: {info['reason']} (<t:{info['since']}:R>)")

    if lines:
        try:
            await message.channel.send("\n".join(lines), allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            pass


def setup(bot: discord.Client, tree: app_commands.CommandTree) -> None:
    @tree.command(name="afk", description="Mark yourself as away")
    @app_commands.describe(reason="Why you're away")
    @app_commands.guild_only()
    async def afk_command(
        interaction: discord.Interaction, reason: app_commands.Range[str, 1, MAX_REASON] = "AFK"
    ):
        saved = _set(interaction.user.id, reason)
        await interaction.response.send_message(f"You're now AFK: {saved}", allowed_mentions=NO_PINGS)

    @tree.command(name="afklist", description="List everyone who is AFK")
    @app_commands.guild_only()
    async def afklist_command(interaction: discord.Interaction):
        await interaction.response.send_message(embed=await prefix_afklist(interaction.guild))
