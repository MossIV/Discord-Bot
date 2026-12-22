# Discord Bot

A Discord music and utility bot built with `discord.py` and `yt-dlp`.

## Features & Slash Commands

### Music & Voice
- `/play <search_or_url>` — Joins your voice channel (playing a random voiceline from `joining voicelines/`), then queues audio from one or more space-separated URLs or a YouTube search query (e.g., `/play never gonna give you up`).
- `/queue` — Displays the currently queued tracks and total queued duration.
- `/pause` — Pauses the current audio track.
- `/resume` — Resumes a paused audio track.
- `/skip` — Skips the current track (including when paused).
- `/leave` — Disconnects from the voice channel and clears the guild queue and player state.
- **Auto-disconnect** — Automatically leaves the voice channel after 5 minutes if no non-bot users remain in the channel.

### Fun & Utility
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
- `davey`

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
- **Permanent (recommended):** Bump the pinned `yt-dlp[default]` version in `requirements.txt` and rebuild the image (`docker compose up --build`).
- **Temporary inside a running container:**
  ```bash
  docker exec -u root <container_name> python -m pip install -U "yt-dlp[default]"
  docker restart <container_name>
  ```

## CI/CD

Pushes to `main` trigger [`.github/workflows/build.yml`](.github/workflows/build.yml), which validates Python dependencies and builds and pushes multi-architecture (`linux/amd64`, `linux/arm64`) Docker images to Docker Hub.
