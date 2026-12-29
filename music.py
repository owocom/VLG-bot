"""Music: SoundCloud search, SoundCloud and YouTube links, and uploaded audio files."""

import asyncio
import logging
import os
import random
import shlex
import shutil
import tempfile
from collections import deque
from dataclasses import dataclass
from urllib.parse import urlsplit

import discord
import imageio_ffmpeg
import yt_dlp
from discord import app_commands

log = logging.getLogger(__name__)

FFMPEG = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()
EXTENSIONS = (".mp3", ".ogg", ".wav", ".flac", ".m4a", ".opus")
HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be",
         "soundcloud.com", "www.soundcloud.com", "m.soundcloud.com", "on.soundcloud.com"}
MAX_QUEUE = 200
MAX_PLAYLIST = 50
NO_PINGS = discord.AllowedMentions.none()


@dataclass
class Track:
    title: str
    url: str
    requester: str
    upload: bool = False


class Player:
    def __init__(self):
        self.queue: deque[Track] = deque()
        self.current: Track | None = None
        self.last: Track | None = None
        self.channel = None  # text channel for playback errors
        self.volume = 0.5
        self.loop = "off"
        self.auto_paused = False
        self.no_repeat = False  # set when the current track is skipped or replaced
        self.replaying = False  # the current track is already queued again
        self.lock = asyncio.Lock()


players: dict[int, Player] = {}


def _cookie_file() -> str | None:
    for path in (os.environ.get("YTDLP_COOKIES_FILE"), "/etc/secrets/cookies.txt", "cookies.txt"):
        if path and os.path.isfile(path):
            # yt-dlp writes to its cookie file, and host secret files are read-only.
            handle, copy = tempfile.mkstemp(suffix=".txt")
            os.close(handle)
            shutil.copyfile(path, copy)
            return copy
    return None


COOKIES = _cookie_file()


def _extract(query: str, **extra) -> dict:
    options = {"quiet": True, "no_warnings": True, "socket_timeout": 15, "format": "bestaudio/best",
               # No generic extractor, so a link can't redirect the bot to some other site.
               "allowed_extractors": ["youtube.*", "soundcloud.*"], **extra}
    if COOKIES:
        options["cookiefile"] = COOKIES
    with yt_dlp.YoutubeDL(options) as ydl:
        return ydl.extract_info(query, download=False)


async def _find(query: str, requester: str) -> list[Track]:
    """Turn a search or link into tracks without fetching audio stream addresses yet."""
    if query.startswith(("http://", "https://")):
        if urlsplit(query).hostname not in HOSTS:
            raise ValueError("Only SoundCloud and YouTube links work.")
        target = query
    else:
        target = f"scsearch1:{query}"
    info = await asyncio.to_thread(_extract, target, extract_flat="in_playlist", playlistend=MAX_PLAYLIST)
    entries = info.get("entries")
    tracks = []
    for entry in [info] if entries is None else list(entries)[:MAX_PLAYLIST]:
        url = (entry or {}).get("webpage_url") or (entry or {}).get("url")
        if url:
            tracks.append(Track(entry.get("title") or url.rstrip("/").rsplit("/", 1)[-1], url, requester))
    return tracks


def _name(track: Track) -> str:
    return discord.utils.escape_markdown(track.title[:100])


async def _source(track: Track, volume: float) -> discord.PCMVolumeTransformer:
    url, headers = track.url, {}
    if not track.upload:
        # Stream addresses expire, so look them up just before playing.
        info = await asyncio.to_thread(_extract, track.url, noplaylist=True)
        url, headers = info["url"], info.get("http_headers") or {}
    before = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
    if headers:
        before += " -headers " + shlex.quote("".join(f"{k}: {v}\r\n" for k, v in headers.items()))
    audio = discord.FFmpegPCMAudio(url, executable=FFMPEG, before_options=before, options="-vn")
    return discord.PCMVolumeTransformer(audio, volume=volume)


async def _advance(guild: discord.Guild) -> None:
    """Start the next queued track if nothing is playing."""
    player = players.get(guild.id)
    if not player:
        return
    async with player.lock:
        while players.get(guild.id) is player:
            voice = guild.voice_client
            if not voice or not voice.is_connected() or voice.is_playing() or voice.is_paused():
                return
            if not player.queue:
                player.current = None
                return
            track = player.current = player.queue.popleft()
            player.no_repeat = player.auto_paused = False
            try:
                source = await _source(track, player.volume)
            except Exception:
                log.exception("Could not load %s", track.url)
                player.current = None
                if player.channel:
                    try:
                        await player.channel.send(f"Couldn't play **{_name(track)}**.", allowed_mentions=NO_PINGS)
                    except discord.HTTPException:
                        pass
                continue
            # /stop, /leave or /skip may have been used while the track was loading.
            voice = guild.voice_client
            if players.get(guild.id) is not player or player.current is not track or not voice:
                source.cleanup()
                continue
            loop = asyncio.get_running_loop()

            def after(error, track=track):
                if error:
                    log.error("Playback error in guild %s: %s", guild.id, error)
                asyncio.run_coroutine_threadsafe(_finished(guild, player, track), loop)

            voice.play(source, after=after)
            return


async def _finished(guild: discord.Guild, player: Player, track: Track) -> None:
    if players.get(guild.id) is not player:
        return
    player.last, player.current = track, None
    if player.replaying:
        player.replaying = False
    elif player.loop == "track" and not player.no_repeat:
        player.queue.appendleft(track)
    elif player.loop == "queue":
        player.queue.append(track)
    await _advance(guild)


async def on_voice_state_update(member, before, after) -> None:
    """Pause while nobody is listening, and forget the queue once the bot has left."""
    guild = member.guild
    if member.id == guild.me.id and after.channel is None:
        players.pop(guild.id, None)
        return
    player, voice = players.get(guild.id), guild.voice_client
    if not player or not voice or not voice.channel:
        return
    listening = any(not m.bot for m in voice.channel.members)
    if not listening and voice.is_playing():
        voice.pause()
        player.auto_paused = True
    elif listening and player.auto_paused and voice.is_paused():
        voice.resume()
        player.auto_paused = False


async def _say(interaction: discord.Interaction, text: str, private: bool = False) -> None:
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    await send(text, ephemeral=private, allowed_mentions=NO_PINGS)


async def _in_my_channel(interaction: discord.Interaction) -> bool:
    voice, state = interaction.guild.voice_client, interaction.user.voice
    if voice and (interaction.user.guild_permissions.administrator or (state and state.channel == voice.channel)):
        return True
    await _say(interaction, "You need to be in my voice channel.", private=True)
    return False


async def _connect(interaction: discord.Interaction) -> Player | None:
    """Join the caller's channel. Replies and returns None if that isn't possible."""
    state = interaction.user.voice
    if not state or not state.channel:
        await _say(interaction, "Join a voice channel first.", private=True)
        return None
    if not interaction.response.is_done():
        await interaction.response.defer()
    voice = interaction.guild.voice_client
    try:
        if voice is None:
            await state.channel.connect(self_deaf=True)
        elif voice.channel != state.channel:
            if voice.is_playing() or voice.is_paused():
                await _say(interaction, "I'm busy in another voice channel.")
                return None
            await voice.move_to(state.channel)
    except (discord.ClientException, asyncio.TimeoutError):
        # Another command may have connected first.
        voice = interaction.guild.voice_client
        if not voice or voice.channel != state.channel:
            await _say(interaction, "I couldn't join that channel.")
            return None
    player = players.setdefault(interaction.guild_id, Player())
    player.channel = interaction.channel
    return player


def setup(bot: discord.Client, tree: app_commands.CommandTree) -> None:
    def command(name: str, description: str):
        def wrap(func):
            return tree.command(name=name, description=description)(app_commands.guild_only()(func))
        return wrap

    @command("join", "Join your voice channel")
    async def join(interaction: discord.Interaction):
        if await _connect(interaction):
            await _say(interaction, "Joined.")

    @command("play", "Play a search, a SoundCloud or YouTube link, or an audio file")
    @app_commands.describe(query="Search words or a link", file="Or an audio file you have the right to play")
    async def play(interaction: discord.Interaction, query: str | None = None, file: discord.Attachment | None = None):
        if bool(query) == bool(file):
            return await _say(interaction, "Give me either a search or link, or a file.", private=True)
        if file and not file.filename.lower().endswith(EXTENSIONS):
            return await _say(interaction, "That isn't a supported audio file.", private=True)
        player = await _connect(interaction)
        if not player:
            return
        requester = interaction.user.display_name
        try:
            tracks = [Track(file.filename, file.url, requester, True)] if file else await _find(query.strip(), requester)
        except ValueError as error:
            return await _say(interaction, str(error))
        except Exception:
            log.exception("Lookup failed for %r", query)
            return await _say(interaction, "I couldn't load that.")
        if not tracks:
            return await _say(interaction, "Nothing found.")
        if players.get(interaction.guild_id) is not player:
            return await _say(interaction, "Playback was stopped, so nothing was added.")
        tracks = tracks[: MAX_QUEUE - len(player.queue)]
        if not tracks:
            return await _say(interaction, "The queue is full.")
        player.queue.extend(tracks)
        await _say(interaction, f"Queued **{_name(tracks[0])}**" if len(tracks) == 1 else f"Queued {len(tracks)} tracks.")
        await _advance(interaction.guild)

    @command("pause", "Pause the music")
    async def pause(interaction: discord.Interaction):
        if await _in_my_channel(interaction):
            voice = interaction.guild.voice_client
            if not voice.is_playing():
                return await _say(interaction, "Nothing is playing.")
            voice.pause()
            await _say(interaction, "Paused.")

    @command("resume", "Resume the music")
    async def resume(interaction: discord.Interaction):
        if await _in_my_channel(interaction):
            voice = interaction.guild.voice_client
            if not voice.is_paused():
                return await _say(interaction, "Nothing is paused.")
            voice.resume()
            await _say(interaction, "Resumed.")

    @command("skip", "Skip the current track")
    async def skip(interaction: discord.Interaction):
        if await _in_my_channel(interaction):
            player = players.get(interaction.guild_id)
            if not player or not player.current:
                return await _say(interaction, "Nothing is playing.")
            player.no_repeat = True
            voice = interaction.guild.voice_client
            if voice.is_playing() or voice.is_paused():
                voice.stop()
            else:
                player.current = None  # still loading
            await _say(interaction, "Skipped.")

    @command("stop", "Stop playback and clear the queue")
    async def stop(interaction: discord.Interaction):
        if await _in_my_channel(interaction):
            players.pop(interaction.guild_id, None)
            interaction.guild.voice_client.stop()
            await _say(interaction, "Stopped.")

    @command("leave", "Leave the voice channel")
    async def leave(interaction: discord.Interaction):
        if await _in_my_channel(interaction):
            await interaction.response.defer()
            players.pop(interaction.guild_id, None)
            await interaction.guild.voice_client.disconnect()
            await _say(interaction, "Left the channel.")

    @command("queue", "Show the current and upcoming tracks")
    async def queue_command(interaction: discord.Interaction):
        player = players.get(interaction.guild_id)
        if not player or not (player.current or player.queue):
            return await _say(interaction, "The queue is empty.")
        lines = [f"Now: {_name(player.current)}"] if player.current else []
        lines += [f"{n}. {_name(t)}" for n, t in enumerate(list(player.queue)[:10], 1)]
        if len(player.queue) > 10:
            lines.append(f"...and {len(player.queue) - 10} more")
        await _say(interaction, "\n".join(lines))

    @command("nowplaying", "Show the current track")
    async def nowplaying(interaction: discord.Interaction):
        player = players.get(interaction.guild_id)
        if not player or not player.current:
            return await _say(interaction, "Nothing is playing.")
        await _say(interaction, f"**{_name(player.current)}**, requested by {player.current.requester}\n"
                                f"Volume {round(player.volume * 100)}% · Loop {player.loop}")

    @command("volume", "Set the volume")
    async def volume(interaction: discord.Interaction, percent: app_commands.Range[int, 0, 100]):
        if await _in_my_channel(interaction):
            player = players.setdefault(interaction.guild_id, Player())
            player.volume = percent / 100
            source = interaction.guild.voice_client.source
            if isinstance(source, discord.PCMVolumeTransformer):
                source.volume = player.volume
            await _say(interaction, f"Volume set to {percent}%.")

    @command("shuffle", "Shuffle the queue")
    async def shuffle(interaction: discord.Interaction):
        if await _in_my_channel(interaction):
            player = players.get(interaction.guild_id)
            if not player or len(player.queue) < 2:
                return await _say(interaction, "Not enough tracks to shuffle.")
            tracks = list(player.queue)
            random.shuffle(tracks)
            player.queue = deque(tracks)
            await _say(interaction, "Queue shuffled.")

    @command("loop", "Repeat the track or the whole queue")
    @app_commands.choices(mode=[app_commands.Choice(name=m, value=m) for m in ("off", "track", "queue")])
    async def loop_command(interaction: discord.Interaction, mode: app_commands.Choice[str]):
        if await _in_my_channel(interaction):
            players.setdefault(interaction.guild_id, Player()).loop = mode.value
            await _say(interaction, f"Loop: {mode.value}.")

    @command("remove", "Remove a track from the queue")
    @app_commands.describe(position="Its number in /queue")
    async def remove(interaction: discord.Interaction, position: app_commands.Range[int, 1, MAX_QUEUE]):
        if await _in_my_channel(interaction):
            player = players.get(interaction.guild_id)
            if not player or position > len(player.queue):
                return await _say(interaction, "There's no track at that position.")
            track = player.queue[position - 1]
            del player.queue[position - 1]
            await _say(interaction, f"Removed **{_name(track)}**.")

    @command("clear", "Clear the upcoming tracks")
    async def clear(interaction: discord.Interaction):
        if await _in_my_channel(interaction):
            if player := players.get(interaction.guild_id):
                player.queue.clear()
            await _say(interaction, "Queue cleared.")

    @command("replay", "Play the current or last track from the start")
    async def replay(interaction: discord.Interaction):
        if await _in_my_channel(interaction):
            player = players.get(interaction.guild_id)
            track = player and (player.current or player.last)
            if not track:
                return await _say(interaction, "Nothing to replay.")
            voice = interaction.guild.voice_client
            await _say(interaction, f"Replaying **{_name(track)}**.")
            if player.current and (voice.is_playing() or voice.is_paused()):
                player.replaying = True
                player.queue.appendleft(track)
                voice.stop()
            elif not player.current:
                player.queue.appendleft(track)
                await _advance(interaction.guild)
