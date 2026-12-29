# VLG Bot

<img width="234" height="234" alt="VLG Bot logo" src="https://github.com/user-attachments/assets/04928022-0d2c-4d49-882b-1173a4013042" />

A Discord bot for moderation, levels, music, fun commands and Gemini-powered replies. It is a personal hobby project written in Python and runs as a single process with a SQLite database.

## Privacy Policy and ToS

https://telegra.ph/VLG-Privacy-Policy-12-11 & 
https://telegra.ph/VLG-Terms-of-Service-12-11 

## Add the Original Bot
https://discord.com/oauth2/authorize?client_id=1548652504655331409

## Contents

- [Data storage policy & ToS](#Privacy-Policy-and-ToS)
- [Features](#features)
- [Setup](#setup)
- [Hosting](#hosting)
- [Commands](#commands)
- [Levels and level roles](#levels-and-level-roles)
- [Backups](#backups)
- [Troubleshooting](#troubleshooting)
- [Project structure](#project-structure)
- [License](#license)

## Features

- **Moderation:** kick, ban, timeout, roles, channel management and optional logs
- **Levels:** based on chat activity, with automatic level roles
- **Music:** SoundCloud search and links supported by `yt-dlp`, with a queue
- **Server setup:** welcome messages, log and moderation channels, custom prefix, level-up message on/off
- **Utility and fun:** AFK, avatar and profile info, leaderboard, New Year countdown, games and random content
- **AI replies:** optional Gemini replies with short per-server memory

## Setup

### 1. Create the Discord application

1. Create an application and bot in the [Discord Developer Portal](https://discord.com/developers/applications).
2. Under **Bot**, enable both **Message Content Intent** and **Server Members Intent**.
3. Copy the bot token. Treat it like a password.
4. Invite the bot with the `bot` and `applications.commands` scopes.

Give it the permissions for the features you use: View Channels, Send Messages, Embed Links, Add Reactions, Read Message History, Connect, Speak, Manage Roles, Manage Channels, Kick Members, Ban Members, Moderate Members. Manage Messages is optional: it makes `/purge` faster.

### 2. Install

You need Python 3.11 or newer. FFmpeg is recommended; if it isn't installed, the copy bundled with `imageio-ffmpeg` is used.

```bash
git clone https://github.com/owo-pepper/VLG-bot.git
cd VLG-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### 3. Configure

Fill in `.env`. Variables already set by a host take priority over the file.

| Variable | Required | Purpose |
|---|---|---|
| `TOKEN` | Yes | Discord bot token |
| `GEMINI_API_KEY` | No | Enables AI replies. Read [AI replies](#ai-replies-gemini) first |
| `GEMINI_MODEL` | No | Model ID (default `gemini-3.1-flash-lite`) |
| `AI_PERSONALITY` | No | Replaces the default AI personality |
| `YTDLP_COOKIES_FILE` | No | Path to a host secret file containing Netscape-format YouTube cookies |
| `LOG_GUILD_ID` | No | Server whose log channel receives technical logs |
| `LOG_LEVEL` | No | For example `INFO` or `DEBUG` |
| `DB_PATH` | No | Database file (default `bot.db` next to `bot.py`) |
| `PORT` | No | Starts a keep-alive web page on this port. Leave empty at home |

### 4. Run

```bash
python bot.py
```

Slash commands sync at startup. In each server, run `/setup` to choose channels, the welcome message, a one-symbol prefix such as `!` or `?` and whether level-ups are announced in chat.

## Hosting

The bot must run continuously, and its database must be on storage that survives restarts. Run only **one copy** per bot token, or commands and message counts can be handled twice.

### On a Mac

```bash
source .venv/bin/activate
caffeinate -i python bot.py
```

`caffeinate -i` stops idle sleep. Closing the lid can still put the Mac to sleep, and the bot is offline while it sleeps.

### With Docker (any server or VM)

```bash
docker build -t vlg-bot .
docker run -d --name vlg-bot --restart unless-stopped \
  --env-file .env -e DB_PATH=/data/bot.db -v vlg-data:/data vlg-bot
docker logs -f vlg-bot
```

The `vlg-data` volume keeps your data when the container is replaced. In `.env`, don't put quotes or trailing comments around values used by Docker.

To update:

```bash
git pull
docker build -t vlg-bot .
docker rm -f vlg-bot
# then repeat the `docker run` command above
```

### Google Cloud

A Compute Engine VM running the Docker commands above works like any other server. At the time of writing (December 2026), the [free tier](https://docs.cloud.google.com/free/docs/free-cloud-features) includes one `e2-micro` VM in `us-west1`, `us-central1` or `us-east1`, 30 GB of standard disk and 1 GB of outbound data per month from North America.

- Music uses outbound data and can pass 1 GB quickly.
- Check current pricing for anything else, including the VM's external IP address, and set a budget alert.

### Render

[Free web services](https://render.com/docs/free) are not suitable for keeping data: they spin down after 15 minutes without inbound traffic, their filesystem is erased on restart, redeploy or spin-down, and they can't use persistent disks. On a paid service, attach a persistent disk and point `DB_PATH` to a file on it. The built-in web page on `PORT` serves Render's web service check.

### YouTube on hosted servers

YouTube may ask hosted servers to sign in to prove they are not a bot. Plain search terms in `/play` use SoundCloud. You can also upload an audio file. `/play` only accepts SoundCloud and YouTube links.

If YouTube requires cookies, export a fresh `cookies.txt` in Netscape format and add it to your host as a secret file. Set `YTDLP_COOKIES_FILE` to that file's path; the bot can also read Render's `/etc/secrets/cookies.txt` automatically or a local `cookies.txt`. Never commit or share the cookie file.

YouTube extraction requires yt-dlp's EJS challenge scripts and a JavaScript runtime; both are included by the `yt-dlp[default,deno]` requirement. Rebuild or redeploy after changing dependencies. If playback still reports that no format is available for one video, check whether it can be played from the host or requires sign-in cookies.

## Commands

### Slash commands

| Area | Commands |
|---|---|
| Moderation | `/warn` `/warnings` `/clearwarnings` `/kick` `/ban` `/timeout` `/removetimeout` `/purge` `/addrole` `/removerole` |
| Server | `/setup` (also `/setup_wizard`, `/server-setup`) `/createcategory` `/createchannel` `/createvoice` `/movechannel` `/say` `/setstatus` (developers only) |
| Levels | `/level` `/levelroles` `/levelsync` `/levelmessages` |
| Music | `/join` `/leave` `/play` `/pause` `/resume` `/stop` `/skip` `/queue` `/nowplaying` `/volume` `/shuffle` `/loop` `/remove` `/clear` `/replay` |
| Utility | `/afk` `/afklist` `/avatar` `/whois` `/newyear` |
| Fun | `/coinflip` `/rate` `/8ball` `/slap` `/roast` `/qna` `/cat` `/dog` `/meme` `/joke` `/fact` `/ship` `/choose` |
| AI memory | `/ai-memory-forget` `/ai-memory-clear` |

Each member can get one AI reply every 10 seconds per server, and one `/play` adds at most 50 playlist tracks.

Warnings are kept in memory and reset when the bot restarts.

Losing `/coinflip` gives you a one-minute timeout. Music controls require being in the bot's voice channel (administrators are exempt).

### Prefix commands

`!v help` lists them. A custom prefix set in `/setup` works as well as `!v`.

- `!v leaderboard` (or `!v lb`) shows the top 10 members with their levels and message totals.
- `!v leaderboard scan` (Manage Server) rebuilds totals from readable message history. It replaces the current totals, so totals can go down if messages or access are gone.
- `!inactive <voice_channel_id>` (owner or developers) sets a voice channel to join when idle.
- `!v purge <1-100>` (Manage Messages) deletes the bot's own latest messages in the channel, looking back through the last 500 messages. Pinned ones are kept, and nobody else's messages are touched.
- `!v levelmessages [on|off]` shows or changes level-up messages (owner, administrators or developers).
- `!v say <text>` and `/say` refuse any message containing a listed term from `banned_words.txt`, including inside other words (one word or phrase per line, restart to reload). This catches more evasions but can also block harmless words that contain a listed term. Each refusal is posted to the moderation channel without repeating the text.
- `!setup` and `!forcesync` (developers) re-sync slash commands.
- `!serverlist` (developers) lists the bot's servers.

Developer IDs are set in `TRUSTED_DEV_IDS` in `shared.py`. Change them if you run your own copy: developers pass permission checks in every server.

## Levels and level roles

A message earns 1 XP, at most once a minute. Every **15 XP** is one level, so level 100 takes 1,500 XP. Change `XP_PER_LEVEL` in `levels.py` or `XP_COOLDOWN_SECONDS` in `fun.py` to adjust this.

When an older database is upgraded, existing message totals become XP. `!v leaderboard scan` counts at most one XP per minute and never lowers XP.

Roles named like `Level 10`, `lvl-5` or `Lv.20` are detected automatically. Members keep every level role they earn.

1. Give the bot **Manage Roles** and move its role above the level roles.
2. Run `/levelroles` to check what was detected.
3. Run `/levelsync` to give existing members their roles.

Roles with administrator or moderation permissions are never given automatically.

## Backups

All data is in one SQLite file. This is safe while the bot runs and keeps the newest 7 backups:

```bash
python scripts/backup_db.py
```

With Docker:

```bash
docker exec vlg-bot python scripts/backup_db.py
docker cp vlg-bot:/data/backups ./backups
```

Backups run only when you run the script. Keep a copy on another device. They contain the same personal data as the database, so don't share or commit them.

**Restore:** stop the bot, delete any `bot.db-journal`, `bot.db-wal` or `bot.db-shm` files, copy a backup over `bot.db`, then start the bot.


### Read or copied, but not stored in the database

- The bot reads messages to run commands, count them and handle AFK.
- `!v leaderboard scan` reads accessible message history to count messages.
- If a server has a log channel (set in `/setup`, or named `#bot-logs`), the bot posts **the text of edited and deleted messages** there, along with join, leave and voice activity. Those posts stay in Discord until removed.
- Technical logs, which can include server and user IDs, names, search terms and error details, go to the host's console and, if `LOG_GUILD_ID` is set, to that server's log channel.

### AFK across servers

AFK status follows a member across servers the bot shares with them: mentioning them anywhere shows their reason. `/afklist` only lists members of the current server.

### AI replies (Gemini)

When someone mentions the bot or replies to it, the bot sends Google the prompt, the member's display name, username and user ID, and the recent AI exchanges from that server. Memory is shared across a server's channels, including with people who can't see the original channel, so tell members before enabling it.

Google's [Gemini API terms](https://ai.google.dev/gemini-api/terms) apply:

- On **unpaid** services, Google may use content to improve its products and human reviewers may read it. **Paid** services don't use it to improve products, but log it for a limited time for abuse and legal purposes.
- Apps made available to users in the EEA, Switzerland or the UK may only use **paid** services.
- The terms require API users to be 18 or older, and don't allow apps directed at or likely to be used by people under 18.

The AI also receives the facts in `bot_knowledge.md`, the server name, its prefix and the names of its custom emojis, which it can use in replies. Edit that file and restart the bot to change what it knows.

Check the current terms before enabling AI replies. To turn them off, leave `GEMINI_API_KEY` empty.

### Other services

Discord carries all bot activity. `/cat`, `/dog`, `/meme`, `/joke` and `/fact` call public APIs without sending member data. Music lookups send your search or link to SoundCloud or the linked site.

### Deleting data manually

Stop the bot, back up the database, then use `sqlite3 bot.db`, replacing the IDs:

```sql
DELETE FROM message_counts WHERE guild_id = SERVER_ID AND user_id = USER_ID;
-- Everything for one server:
DELETE FROM message_counts WHERE guild_id = SERVER_ID;
DELETE FROM guild_config WHERE guild_id = SERVER_ID;
DELETE FROM ai_memory WHERE guild_id = SERVER_ID;
```

The idle voice channel and AFK list are stored as JSON in the `bot_state` table.

## Troubleshooting

| Problem | Check |
|---|---|
| Bot doesn't start | `TOKEN` is set, and both intents are enabled |
| Slash commands missing | Run `!forcesync`, then restart Discord |
| Welcome messages missing | A welcome channel is set in `/setup` and the bot can post there |
| Level roles not given | Manage Roles, role order and `/levelroles` |
| Levels reset | `DB_PATH` points to the same persistent file as before |
| No sound | Connect and Speak permissions, and the console's FFmpeg messages |

## Project structure

```text
.
├── bot.py              # Entry point, events, moderation commands
├── afk.py              # AFK status
├── ai_responses.py     # Gemini replies and memory
├── bot_knowledge.md    # Facts the AI replies can answer from
├── countdown.py        # New Year countdown
├── env_loader.py       # Loads .env and sets the database location
├── error_codes.py      # Error code list
├── fun.py              # Fun commands and message counting
├── levels.py           # Levels and level roles
├── music.py            # Music playback
├── server_setup.py     # /setup and server settings
├── shared.py           # Permissions and shared helpers
├── storage.py          # AFK and idle channel persistence
├── scripts/
│   ├── backup_db.py    # Database backup
│   └── init_db.py      # Older schema script, not needed to run the bot
├── Dockerfile
├── requirements.txt
└── .env.example
```

## License

This repository uses Prosperity Public License 3.0.0. Please check the License before using any part of the code from the Repository.
