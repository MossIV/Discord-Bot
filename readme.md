# Discord Bot

A modular Discord music and utility bot built with `discord.py` and `yt-dlp`.

## Features & Slash Commands

### Music & Voice
- `/play <search_or_url>` — Joins or follows you into your voice channel (playing your custom intro or a random voiceline from `joining voicelines/`), then queues audio from YouTube/other `yt-dlp` URLs, YouTube playlists (up to 50 tracks via fast flat extraction), Spotify track/playlist/album links, or a search query.
- `/playnext <search_or_url>` — Inserts track(s) at the front of the queue to play right after the current song.
- `/search <query>` — Searches YouTube for the top 5 matches and lets you choose one with an interactive dropdown menu.
- `/nowplaying` — Displays the rich `Now Playing` embed with thumbnail, live progress bar, and interactive control buttons (`⏮ Back`, `⏯ Pause/Resume`, `⏭ Skip`, `🔁 Loop`, `🔀 Shuffle`, `📻 Autoplay`, `⏹ Leave`).
- `/queue` — Displays the currently playing track and queued tracks in a paginated embed (`◀ Prev` / `Next ▶` buttons for long queues).
- `/pause` / `/resume` — Pauses or resumes the current audio track.
- `/volume [level]` — Gets or sets the server playback volume (`0`–`150%`, default `100%`).
- `/skip` — Skips the current track (including when paused).
- `/back` — Plays the previous track from the last 10 played tracks (re-queuing the interrupted track right after it).
- `/replay` — Replays the currently playing or last played track.
- `/shuffle` — Shuffles all upcoming tracks in the queue.
- `/loop [off|track|queue]` — Sets or displays the server loop mode.
- `/autoplay` — Toggles automatic queuing of related YouTube Mix tracks when the queue empties.
- `/remove <position>` — Removes a track from the queue by its 1-based position.
- `/move <from_pos> <to_pos>` — Moves a queued track to a new position.
- `/clear` — Clears all upcoming tracks from the queue without stopping the current song.
- `/leave` — Disconnects from the voice channel and clears the guild queue and playback state.

### Soundboard, Stats & Utility
- `/voiceline [clip]` — Lists or plays a clip from `joining voicelines/` when idle.
- `/setintro [clip]` — Sets a custom join voiceline clip for yourself in this server (or resets to `default`).
- `/toptracks` — Shows the top 10 most-played tracks in the server (stored in SQLite).
- `/stats` — Shows total plays, unique tracks, and top requesters in the server.
- `/status` — Shows bot uptime, gateway ping, active voice connections, and running `discord.py`, `davey`, and `yt-dlp` versions.
- `/ping` — Replies with `pong!`.
- `/meme` — Fetches and posts a random meme.
- `/dadjoke` — Fetches and posts a random dad joke.
- `/yayornay` — Fetches and posts a random yes/no answer with a GIF.

### Quality-of-Life Behavior
- **Rich `Now Playing` Controls** — Every track posts an embed with thumbnail, requester, settings summary, and clickable playback buttons.
- **Event-Driven Transitions** — Uses `vc.play(..., after=...)` callbacks with `asyncio.Event` for instant track handoff with no polling delay.
- **Playback Volume Normalization** — Applies real-time FFmpeg EBU R128 loudness normalization (`loudnorm=I=-16:TP=-1.5:LRA=11`) to both music streams and joining voicelines.
- **Spotify & YouTube Playlist Support** — Resolves Spotify track/playlist/album URLs and YouTube playlists (up to 50 tracks).
- **Stream Pre-fetching** — Pre-fetches the next queued track's stream URL in the background while the current track plays.
- **Auto-pause & Auto-resume** — Automatically pauses when everyone leaves VC, resumes on rejoin within 5 minutes, and disconnects after 5 minutes empty.
- **Auto-cleaning `Now Playing` & Live Presence** — Deletes the previous `Now Playing` message on track change/disconnect and updates the bot's status to `Listening to <track title>`.
- **Graceful Shutdown (`SIGTERM` / `SIGINT`)** — Notifies active channels and cleanly disconnects voice clients when Watchtower or Docker restarts the container.

## Project Structure

- [`pythonBot.py`](pythonBot.py) — Bot entrypoint, cog loader, and signal handling.
- [`bot/cogs/music.py`](bot/cogs/music.py) — Music playback, queue commands, search, loop, autoplay, and voice state handling.
- [`bot/cogs/fun.py`](bot/cogs/fun.py) — Utility, soundboard (`/voiceline`, `/setintro`), stats (`/toptracks`, `/stats`), and `/status` commands.
- [`bot/ui.py`](bot/ui.py) — Discord UI embeds, pagination, playback buttons, and search select menu.
- [`bot/ytdlp_service.py`](bot/ytdlp_service.py) — `yt-dlp` extraction, YouTube search/mix autoplay, and Spotify embed resolution.
- [`bot/queue.py`](bot/queue.py) — `GuildQueue`, `LoopMode`, and formatting helpers.
- [`bot/stats_db.py`](bot/stats_db.py) — Thread-safe SQLite store for play history and custom user intro clips.
- [`tests/test_bot_core.py`](tests/test_bot_core.py) — Unit tests for queue, formatters, regex, and SQLite stats.

## Dependencies

### System
- Python 3.14
- [FFmpeg](https://ffmpeg.org/)
- [Deno](https://deno.com/) (used by `yt-dlp` to solve YouTube JS challenges)

### Python (`requirements.txt`)
- `discord.py`
- `python-dotenv`
- `requests`
- `yt-dlp[default]` (pinned in `requirements.txt`)
- `PyNaCl`
- `ffmpeg-python`
- `davey` (`>=0.1.6,<0.2` pinned for `discord.py 2.7.1` voice compatibility)

## Configuration

Create a `.env` file in the project root containing your Discord bot token:

```env
DISCORD_TOKEN=your_bot_token_here
```

Optional: set `STATS_DB_PATH` to customize where SQLite stores playback stats and custom intros (defaults to `~/.local/share/discord-bot/stats.db`).

## Running & Testing

### Locally
```bash
pip install -r requirements.txt
python pythonBot.py
```

Run lint and unit tests:
```bash
pip install ruff pytest
ruff check .
pytest -q
```

### With Docker Compose
See [README.Docker.md](README.Docker.md) for production Watchtower pulls and local development build instructions.

## CI/CD

Pushes to `main` (excluding docs-only edits) and daily scheduled `yt-dlp` updates trigger [`.github/workflows/build.yml`](.github/workflows/build.yml), which runs `ruff check .` and `pytest -q`, then builds and pushes native multi-architecture (`linux/amd64`, `linux/arm64`) Docker images to Docker Hub.
