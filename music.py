"""Voice playback of audio files that members upload: /play, /queue, /skip, /stop, /leave."""

import asyncio
import shutil
from collections import deque

import discord
import imageio_ffmpeg
from discord import app_commands

FFMPEG = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()
EXTENSIONS = (".mp3", ".ogg", ".wav", ".flac", ".m4a", ".opus")
MAX_QUEUE = 25


class Player:
    def __init__(self):
        self.queue: deque[discord.Attachment] = deque()
        self.current: discord.Attachment | None = None
        self.lock = asyncio.Lock()


players: dict[int, Player] = {}


def _name(track: discord.Attachment) -> str:
    return discord.utils.escape_markdown(track.filename[:100])


def _start_next(guild: discord.Guild) -> None:
    player = players.get(guild.id)
    voice = guild.voice_client
    if not player or not voice or not voice.is_connected() or voice.is_playing() or voice.is_paused():
        return
    player.current = player.queue.popleft() if player.queue else None
    if not player.current:
        return
    source = discord.FFmpegPCMAudio(
        player.current.url,
        executable=FFMPEG,
        before_options="-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
        options="-vn",
    )
    loop = asyncio.get_running_loop()

    def after(error):
        if error:
            print(f"Playback error in guild {guild.id}: {error}")
        # Runs on the audio thread, so hand back to the event loop.
        loop.call_soon_threadsafe(_start_next, guild)

    voice.play(source, after=after)


async def on_voice_state_update(member, before, after) -> None:
    """Forget the queue once the bot has left voice."""
    if member.id == member.guild.me.id and after.channel is None:
        players.pop(member.guild.id, None)


async def _in_my_channel(interaction: discord.Interaction) -> bool:
    voice = interaction.guild.voice_client
    state = interaction.user.voice
    if voice and state and state.channel == voice.channel:
        return True
    await interaction.response.send_message("You need to be in my voice channel.", ephemeral=True)
    return False


def setup(bot: discord.Client, tree: app_commands.CommandTree) -> None:
    @tree.command(name="play", description="Play an audio file in your voice channel")
    @app_commands.describe(file="Audio file you have the right to play")
    @app_commands.guild_only()
    async def play(interaction: discord.Interaction, file: discord.Attachment):
        state = interaction.user.voice
        if not state or not state.channel:
            return await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
        if not file.filename.lower().endswith(EXTENSIONS):
            return await interaction.response.send_message("That isn't a supported audio file.", ephemeral=True)

        await interaction.response.defer()
        guild = interaction.guild
        player = players.setdefault(guild.id, Player())

        async with player.lock:
            voice = guild.voice_client
            try:
                if voice is None:
                    await state.channel.connect(self_deaf=True)
                elif voice.channel != state.channel:
                    if voice.is_playing() or voice.is_paused():
                        return await interaction.followup.send("I'm busy in another voice channel.")
                    await voice.move_to(state.channel)
            except (discord.ClientException, asyncio.TimeoutError):
                return await interaction.followup.send("I couldn't join that channel.")

            if len(player.queue) >= MAX_QUEUE:
                return await interaction.followup.send("The queue is full.")
            player.queue.append(file)
            _start_next(guild)

        await interaction.followup.send(f"Queued **{_name(file)}**", allowed_mentions=discord.AllowedMentions.none())

    @tree.command(name="queue", description="Show the current and upcoming tracks")
    @app_commands.guild_only()
    async def queue_command(interaction: discord.Interaction):
        player = players.get(interaction.guild_id)
        if not player or not player.current:
            return await interaction.response.send_message("Nothing is playing.")
        lines = [f"Now: {_name(player.current)}"]
        lines += [f"{number}. {_name(track)}" for number, track in enumerate(list(player.queue)[:10], 1)]
        await interaction.response.send_message("\n".join(lines), allowed_mentions=discord.AllowedMentions.none())

    @tree.command(name="skip", description="Skip the current track")
    @app_commands.guild_only()
    async def skip(interaction: discord.Interaction):
        if await _in_my_channel(interaction):
            interaction.guild.voice_client.stop()
            await interaction.response.send_message("Skipped.")

    @tree.command(name="stop", description="Stop playback and clear the queue")
    @app_commands.guild_only()
    async def stop(interaction: discord.Interaction):
        if await _in_my_channel(interaction):
            players.pop(interaction.guild_id, None)
            interaction.guild.voice_client.stop()
            await interaction.response.send_message("Stopped.")

    @tree.command(name="leave", description="Leave the voice channel")
    @app_commands.guild_only()
    async def leave(interaction: discord.Interaction):
        if await _in_my_channel(interaction):
            await interaction.response.defer()
            players.pop(interaction.guild_id, None)
            await interaction.guild.voice_client.disconnect()
            await interaction.followup.send("Left the channel.")
