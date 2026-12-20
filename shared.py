"""
shared.py - permission helpers, shared fun content, embed builders and prefix-parsing helpers
used by bot.py (moved out of it to keep every file short).
"""
import logging
import os
import random
import re
import unicodedata
from datetime import timedelta
from typing import Optional

import discord
from discord import app_commands

# ====================== MASTER DEV LIST ======================
TRUSTED_DEV_IDS = [
    1151184036681752576,  # pepper
    1273920706584776764,  # ahnitpa
    1325908309534048318,  # luchoo (Lightsout)
]


# ====================== PREFIX HELP ======================
PREFIX_HELP = (
    "**📖 VLG Bot — `!v` Commands**\n\n"
    "**Fun:** `coinflip`, `rate <thing>`, `8ball <question>`, "
    "`slap @member`, `roast @member`, `qna [food|gaming|life]`\n"
    "**Utility:** `ping`, `afk [reason]`, `afklist`, `avatar [@member]`, `whois [@member]`, "
    "`leaderboard [scan]` (or `lb`), `devlist`\n"
    "**Fun Extras:** `cat`, `dog`, `meme`, `joke`, `fact`, `ship @member [@member]`, "
    "`choose <a>, <b>, ...`\n"
    "**Moderation:** `kick @member [reason]`, `ban @member [reason]`, "
    "`timeout @member <minutes> [reason]`, `removetimeout @member`, "
    "`addrole @member @role`, `removerole @member @role`, `purge <1-100>` (deletes my own latest messages)\n"
    "**Developers:** `setstatus <text>`\n"
    "**Server Admin:** `say <text>`, `createcategory <name>`, "
    "`createchannel <name> [category_id]`, `createvoice <name> [category_id]`, "
    "`movechannel <#channel|id> <up|down>`, `cleancache`\n\n"
    "**Countdown:** `newyear`\n"
    "Music uses slash commands: `/play`, `/queue`, `/skip`, `/stop`, and `/leave`."
)


# ====================== BANNED WORDS (for /say) ======================
BANNED_WORDS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "banned_words.txt")
_logger = logging.getLogger("vlg_bot")

# Characters people swap in to dodge a filter: 1 -> i, @ -> a, Cyrillic or Greek look-alikes ...
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})
_LOOKALIKES = str.maketrans("аеорсухіѕјԁɡοαειρκν", "aeopcyxisjdgoaeipkv")


def _normalize(text: str, leet: bool) -> str:
    """Lowercase, drop accents and invisible characters, and fold look-alikes to plain letters."""
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(ch for ch in text if unicodedata.category(ch) not in ("Mn", "Cf"))
    text = text.translate(_LOOKALIKES)
    return text.translate(_LEET) if leet else text


def _word_pattern(entry: str) -> "re.Pattern[str]":
    parts = []
    for word in entry.split():
        letters = [re.escape(ch) + "+" for ch in word]          # "niiigger" still matches
        parts.append(r"[^a-z]{0,3}".join(letters))               # also "n.i.g.g.e.r" and "n i g g e r"
    return re.compile(r"(?<![a-z])" + r"[^a-z]+".join(parts) + r"[sz]?(?![a-z])")


def load_banned_words(path: str = BANNED_WORDS_FILE) -> list:
    """Compile banned_words.txt. A missing file means no filtering, so it is logged loudly."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        _logger.error("banned_words.txt could not be read, so /say is NOT filtering words")
        return []
    patterns = []
    for number, line in enumerate(lines, 1):
        entry = line.split("#", 1)[0].strip().lower()
        if not entry:
            continue
        if not re.fullmatch(r"[a-z]+( [a-z]+)*", entry) or len(entry.replace(" ", "")) < 3:
            _logger.warning("Ignoring line %d of banned_words.txt: use letters and spaces, at least 3 letters", number)
            continue
        patterns.append(_word_pattern(entry))
    return patterns


_BANNED_PATTERNS = load_banned_words()


def contains_banned_word(text: str) -> bool:
    # Checked twice: with 1/@/$ read as letters (n1gger), and as typed (nigger!, kys@).
    views = (_normalize(text, leet=False), _normalize(text, leet=True))
    return any(pattern.search(view) for pattern in _BANNED_PATTERNS for view in views)


def say_problem(text: str) -> Optional[str]:
    """Why the bot refuses to say this, or None if it is fine."""
    if contains_banned_word(text):
        return "❌ I can't say that: it contains a word that isn't allowed."
    return None


# ====================== PURGE (the bot's own messages) ======================
PURGE_MAX = 100
PURGE_SCAN = 500  # how many recent messages to look through for the bot's own


async def purge_messages(channel, amount: int):
    """Delete the bot's own newest messages in a channel, never anyone else's.

    Pinned messages are kept. With Manage Messages the bot deletes recent ones in bulk
    (faster); without it, or for messages older than 14 days, it deletes them one by one.
    Returns (number deleted, problem text or None).
    """
    if not hasattr(channel, "history"):
        return 0, "❌ I can't delete messages in this kind of channel."
    me = channel.guild.me
    perms = channel.permissions_for(me)
    if not perms.read_message_history:
        return 0, "❌ I need the `Read Message History` permission in this channel."

    deleted = 0
    try:
        mine = []
        async for message in channel.history(limit=PURGE_SCAN):
            if message.author.id == me.id and not message.pinned:
                mine.append(message)
                if len(mine) == amount:
                    break

        remaining = mine
        if perms.manage_messages:
            cutoff = discord.utils.utcnow() - timedelta(days=14) + timedelta(minutes=5)
            recent = [m for m in mine if m.created_at > cutoff]
            if len(recent) >= 2:
                await channel.delete_messages(recent)
                deleted += len(recent)
                remaining = [m for m in mine if m not in recent]
        for message in remaining:
            try:
                await message.delete()
                deleted += 1
            except discord.NotFound:  # someone else removed it first
                pass
    except discord.Forbidden:
        return deleted, "❌ I'm not allowed to delete messages here."
    except discord.HTTPException:
        return deleted, "❌ Discord refused the delete request. Try a smaller number."
    return deleted, None


def purge_summary(deleted: int, amount: int) -> str:
    text = f"🧹 Deleted **{deleted}** of my own message{'s' if deleted != 1 else ''}."
    if deleted < amount:
        text += f" That's all I could find in the last {PURGE_SCAN} messages here (pinned ones are kept)."
    return text


def build_prefix_help() -> str:
    """Return the current main `!v` help text."""
    return PREFIX_HELP


# ====================== PERMISSION HELPERS ======================
def is_privileged_user(user: discord.abc.User, guild: Optional[discord.Guild]) -> bool:
    """Trusted developers and the server owner (they also skip role-hierarchy checks)."""
    if user.id in TRUSTED_DEV_IDS:
        return True
    return bool(guild and user.id == guild.owner_id)


def is_authorized_user(user: discord.Member, guild: Optional[discord.Guild]) -> bool:
    """Developer, owner, or any administrator."""
    if is_privileged_user(user, guild):
        return True
    return bool(guild and user.guild_permissions.administrator)


def message_is_authorized(message: discord.Message) -> bool:
    return is_authorized_user(message.author, message.guild)


def has_mod_perms(message: discord.Message, perm_name: str) -> bool:
    """Dev/owner/admin always pass; everyone else needs the named permission."""
    if is_authorized_user(message.author, message.guild):
        return True
    return bool(getattr(message.author.guild_permissions, perm_name, False))


def hierarchy_error(actor: discord.Member, target: discord.Member,
                    guild: discord.Guild, verb: str) -> Optional[str]:
    """Shared safety checks for kick / ban / timeout (slash and prefix)."""
    if target == actor:
        return f"You can't {verb} yourself."
    if target == guild.owner:
        return f"You can't {verb} the server owner."
    if target.top_role >= actor.top_role and not is_privileged_user(actor, guild):
        return f"You can't {verb} someone with equal or higher role than you."
    return None


# ----- slash-command check decorators -----
def is_developer():
    """Trusted devs only, for settings that affect every server the bot is in."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if interaction.user.id in TRUSTED_DEV_IDS:
            return True

        await interaction.response.send_message(
            "❌ **Access Denied:** Only an authorized developer can use this command.",
            ephemeral=True
        )
        return False
    return app_commands.check(predicate)


def is_authorized():
    """Devs, the server owner, or any administrator."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if is_authorized_user(interaction.user, interaction.guild):
            return True

        await interaction.response.send_message(
            "❌ **Access Denied:** Only the Server Owner, an Administrator, or an authorized developer can use this command.",
            ephemeral=True
        )
        return False
    return app_commands.check(predicate)


def dev_or_permissions(**perms: bool):
    """Like has_permissions(), but trusted devs and the server owner always pass.
    Administrators pass automatically because Discord grants them every permission."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if is_privileged_user(interaction.user, interaction.guild):
            return True

        permissions = interaction.permissions
        if permissions.administrator:
            return True

        missing = [name for name, value in perms.items() if getattr(permissions, name) != value]
        if not missing:
            return True

        raise app_commands.MissingPermissions(missing)
    return app_commands.check(predicate)


# ====================== SHARED CONTENT ======================
EIGHTBALL_RESPONSES = ["Absolutely yes.", "Signs point to yes.", "Try again later.", "Don't count on it.", "Don't do it!"]

SLAP_ITEMS = ["a giant wet trout", "a broken keyboard", "a stale baguette", "a comically large rubber duck"]

ROASTS = [
    "is the type of person who pushes a door that clearly says 'Pull'.",
    "looks like a person who claps when the airplane lands.",
    "probably types with their two index fingers while looking at the keyboard.",
    "has the emotional stability of an expired carton of milk.",
    "is the human equivalent of a participation trophy.",
]

GENERAL_QUESTIONS = [
    "If you could have any superpower but it only worked on Tuesdays, what would it be?",
    "Would you rather fight 100 duck-sized horses or 1 horse-sized duck?",
    "What's the weirdest thing you've ever eaten on purpose?",
]

TOPIC_QUESTIONS = {
    "food": ["What's a food combination that sounds disgusting but is actually fire?"],
    "gaming": ["What's the most rage-inducing game you've ever played?"],
    "life": ["What's a piece of advice that actually made your life worse?"],
}


def rate_comment(score: int) -> str:
    if score <= 3:
        return random.choice(["Absolutely tragic. Delete this.", "This is so bad it almost crashed my servers."])
    if score <= 7:
        return random.choice(["It's oki.", "Decent effort."])
    return random.choice(["Magnificent! I'm impressed.", "Amazing"])


def rate_text(thing: str) -> str:
    score = random.randint(0, 10)
    return (f"**Judgement Time!**\n**Thing:** {thing}\n**Rating:** `{score}/10`\n"
            f"*\"{rate_comment(score)}\"*")


def pick_question(topic: Optional[str]) -> str:
    if topic and topic.lower() in TOPIC_QUESTIONS:
        return random.choice(TOPIC_QUESTIONS[topic.lower()])
    return random.choice(GENERAL_QUESTIONS)


def build_qna_embed(topic: Optional[str]) -> discord.Embed:
    embed = discord.Embed(title="Random Silly Question", description=pick_question(topic),
                          color=discord.Color.random())
    if topic:
        embed.set_footer(text=f"Topic: {topic}")
    return embed


def build_avatar_embed(target: discord.Member) -> discord.Embed:
    embed = discord.Embed(
        title=f"Avatar of {target.display_name}",
        color=target.color if target.color.value else discord.Color.blue()
    )
    if target.avatar:
        embed.set_image(url=target.avatar.url)
        embed.description = f"[Open original image]({target.avatar.url})"
    else:
        embed.set_image(url=target.default_avatar.url)
        embed.description = "This user is using the default Discord avatar. (error code 5)"
    return embed


def build_whois_embed(target: discord.Member, requester: discord.Member) -> discord.Embed:
    account_created = target.created_at.strftime("%d %b %Y")
    server_joined = target.joined_at.strftime("%d %b %Y") if target.joined_at else "Unknown"

    roles = [role.mention for role in target.roles if role.name != "@everyone"]
    roles_display = " ".join(roles[:15]) if roles else "No special roles"
    if len(roles) > 15:
        roles_display += f" (+{len(roles) - 15} more)"

    status_tags = []
    if target.guild_permissions.administrator:
        status_tags.append("Administrator")
    elif target.guild_permissions.manage_guild:
        status_tags.append("Server Manager")
    elif target.guild_permissions.kick_members or target.guild_permissions.ban_members:
        status_tags.append("Moderator")
    if target.bot:
        status_tags.append("Bot Account")
    status_display = ", ".join(status_tags) if status_tags else "Regular Member"

    embed = discord.Embed(
        title=f"User Info - {target}",
        color=target.color if target.color.value else discord.Color.blue()
    )
    embed.set_thumbnail(url=target.display_avatar.url)
    embed.add_field(name="Display Name", value=target.mention, inline=True)
    embed.add_field(name="Account ID", value=f"{target.id}", inline=True)
    embed.add_field(name="Status", value=status_display, inline=True)
    embed.add_field(name="Created On", value=account_created, inline=True)
    embed.add_field(name="Joined Server", value=server_joined, inline=True)
    embed.add_field(name=f"Roles ({len(roles)})", value=roles_display, inline=False)
    embed.set_footer(text=f"Requested by {requester.display_name}")
    return embed


# ====================== PREFIX PARSING HELPERS ======================
def _token_id(token: str, chars: str) -> Optional[int]:
    digits = token.strip(chars)
    return int(digits) if digits.isdigit() else None


def resolve_member(message: discord.Message, args: list):
    """Reads a member (@mention or ID) from the first argument. Returns (member, remaining_args)."""
    if not args:
        return None, []
    member_id = _token_id(args[0], "<@!>")
    member = message.guild.get_member(member_id) if member_id else None
    return member, args[1:]


def resolve_role(message: discord.Message, token: str) -> Optional[discord.Role]:
    role_id = _token_id(token, "<@&>")
    return message.guild.get_role(role_id) if role_id else None


def resolve_channel(message: discord.Message, token: str) -> Optional[discord.abc.GuildChannel]:
    channel_id = _token_id(token, "<#>")
    return message.guild.get_channel(channel_id) if channel_id else None


# Install !v devlist through the fun prefix router. Keep this wrapper so the
# command works through the same prefix dispatch used by all fun/utility commands.
import fun as _fun_module
_original_fun_handle_prefix = _fun_module.handle_prefix


async def _handle_prefix_with_devlist(message, command, args, privileged=False):
    if command.lower() == "devlist":
        lines = []
        for user_id in TRUSTED_DEV_IDS:
            member = message.guild.get_member(user_id)
            if member is None:
                lines.append(f"• `{user_id}`")
            else:
                # Plain text instead of a mention, so this command never pings users.
                lines.append(f"• @{member.name} (`{user_id}`)")

        embed = discord.Embed(
            title="🛠️ Trusted Developers",
            description="\n".join(lines),
            color=discord.Color.blurple(),
        )
        await message.channel.send(embed=embed)
        return True

    return await _original_fun_handle_prefix(message, command, args, privileged=privileged)


_fun_module.handle_prefix = _handle_prefix_with_devlist
