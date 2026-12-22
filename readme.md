# Discord Bot

A Discord music and utility bot built with `discord.py` and `yt-dlp`.

## Features & Slash Commands

### Music & Voice
- `/play <search_or_url>` — Joins or follows you into your voice channel (playing a random voiceline from `joining voicelines/` on initial join), then queues audio from YouTube/other `yt-dlp` URLs, Spotify track/playlist/album links, or a search query (e.g., `/play never gonna give you up`).
- `/playnext <search_or_url>` — Inserts track(s) at the front of the queue to play right after the current song.
- `/queue` — Displays the currently playing track and queued tracks in a paginated embed (`◀ Prev` / `Next ▶` buttons for long queues).
- `/pause` / `/resume` — Pauses or resumes the current audio track.
- `/volume [level]` — Gets or sets the server playback volume (`0`–`150%`, default `100%`).
- `/skip` — Skips the current track (including when paused).
- `/back` — Plays the previous track from the last 10 played tracks (re-queuing the interrupted track right after it).
- `/replay` — Replays the currently playing or last played track.
- `/remove <position>` — Removes a track from the queue by its 1-based position.
- `/move <from_pos> <to_pos>` — Moves a queued track to a new position.
- `/clear` — Clears all upcoming tracks from the queue without stopping the current song.
- `/leave` — Disconnects from the voice channel and clears the guild queue and playback state.

### Quality-of-Life Behavior
- **Playback Volume Normalization** — Applies real-time FFmpeg EBU R128 loudness normalization (`loudnorm=I=-16:TP=-1.5:LRA=11`) to both music streams and joining voicelines so tracks play at a consistent level.
- **Spotify Link Support** — Automatically resolves Spotify track, playlist, and album URLs (up to 50 tracks per playlist/album) into YouTube audio searches.
- **Stream Pre-fetching** — Pre-fetches the next queued track's stream URL in the background while the current track plays to eliminate delays between songs.
- **Auto-pause & Auto-resume** — Automatically pauses playback when everyone leaves the voice channel, resumes if someone rejoins within 5 minutes, and disconnects after 5 minutes empty.
- **Auto-cleaning `Now Playing`** — Deletes the previous `Now Playing` message when the next track begins or when disconnecting.
- **Live Discord Presence** — Updates the bot's status to `Listening to <track title>` while playing (resetting to `Listening to /play` when idle).
- **Smart Voice Follow & Tidy Chat** — Moves to your voice channel automatically when idle/alone, uses ephemeral replies for errors and empty-state notices, and cleans up state if kicked from voice.
- **Graceful Shutdown (`SIGTERM` / `SIGINT`)** — Notifies active channels and cleanly disconnects voice clients when Watchtower or Docker restarts the container.

### Fun & Self-Hosting Utility
- `/status` — Shows bot uptime, gateway ping, active voice connections, and running `discord.py`, `davey`, and `yt-dlp` versions.
- `/ping` — Replies with `pong!`.
- `/meme` — Fetches and posts a random meme.
- `/dadjoke` — Fetches and posts a random dad joke.
- `/yayornay` — Fetches and posts a random yes/no answer with a GIF.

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

## Running the Bot

### Locally
1. Install system dependencies (`FFmpeg` and `Deno`) and ensure they are on `PATH`.
2. Install Python dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Start the bot:
   ```bash
   python pythonBot.py
   ```

### With Docker Compose
See [README.Docker.md](README.Docker.md) for container setup details:

```bash
docker compose up --build
```

### Updating `yt-dlp`
- **Automated (CI):** A daily scheduled check in [`.github/workflows/build.yml`](.github/workflows/build.yml) bumps `yt-dlp[default]` in `requirements.txt` and rebuilds when a new PyPI release is published.
- **Manual permanent update:** Bump the pinned `yt-dlp[default]` version in `requirements.txt` and rebuild the image (`docker compose up --build`).
- **Temporary inside a running container:**
  ```bash
  docker exec -u root <container_name> python -m pip install -U "yt-dlp[default]"
  docker restart <container_name>
  ```

## CI/CD

Pushes to `main` (excluding docs-only edits) and daily scheduled `yt-dlp` updates trigger [`.github/workflows/build.yml`](.github/workflows/build.yml), which validates Python dependencies and builds and pushes native multi-architecture (`linux/amd64`, `linux/arm64`) Docker images to Docker Hub.
