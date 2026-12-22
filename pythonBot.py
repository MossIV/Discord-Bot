import asyncio
from collections import deque
import importlib.metadata
import json
import logging
import math
import os
import random
import re
import signal
import time
import discord
from dotenv import load_dotenv
import requests
import yt_dlp

load_dotenv()

DISCORD_TOKEN = os.getenv('DISCORD_TOKEN')

BOT_START_TIME = time.monotonic()
PREFETCH_TTL_SECONDS = 1800
HISTORY_MAX_ITEMS = 10
QUEUE_PAGE_SIZE = 10
MAX_SPOTIFY_TRACKS = 50
LOUDNORM_FILTER = 'loudnorm=I=-16:TP=-1.5:LRA=11'
DEFAULT_VOLUME = 1.0
SPOTIFY_URL_RE = re.compile(
    r'https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(track|playlist|album)/([A-Za-z0-9]+)'
)


class GuildQueue:
    """Async deque-backed queue supporting front insertion, snapshots, and reordering."""

    def __init__(self):
        self._items: deque[dict] = deque()
        self._not_empty = asyncio.Event()

    def append(self, item: dict) -> None:
        self._items.append(item)
        self._not_empty.set()

    def appendleft(self, item: dict) -> None:
        self._items.appendleft(item)
        self._not_empty.set()

    async def get(self) -> dict:
        while not self._items:
            self._not_empty.clear()
            await self._not_empty.wait()
        item = self._items.popleft()
        if not self._items:
            self._not_empty.clear()
        return item

    def peek(self) -> dict | None:
        return self._items[0] if self._items else None

    def snapshot(self) -> list[dict]:
        return list(self._items)

    def remove(self, index: int) -> dict:
        item = self._items[index]
        del self._items[index]
        if not self._items:
            self._not_empty.clear()
        return item

    def move(self, src: int, dst: int) -> dict:
        item = self._items[src]
        del self._items[src]
        self._items.insert(dst, item)
        return item

    def clear(self) -> None:
        self._items.clear()
        self._not_empty.clear()

    def __len__(self) -> int:
        return len(self._items)

    def __bool__(self) -> bool:
        return bool(self._items)


# Per-guild playback state
guild_queues: dict[int, GuildQueue] = {}
guild_inactivity_tasks: dict[int, asyncio.Task] = {}
guild_text_channels: dict[int, discord.abc.Messageable] = {}
player_tasks: dict[int, asyncio.Task] = {}
guild_auto_paused: dict[int, bool] = {}
guild_now_playing_msgs: dict[int, discord.Message] = {}
guild_current_track: dict[int, dict] = {}
guild_history: dict[int, deque[dict]] = {}
guild_skip_history_once: set[int] = set()
guild_volumes: dict[int, float] = {}


def _format_duration(seconds: int | float | None) -> str:
    total = max(0, int(seconds or 0))
    if total >= 3600:
        hours = total // 3600
        minutes = (total % 3600) // 60
        secs = total % 60
        return f"{hours}h {minutes}m {secs}s"
    if total >= 60:
        minutes = total // 60
        secs = total % 60
        return f"{minutes}m {secs}s"
    return f"{total}s"


def _format_uptime(seconds: int | float) -> str:
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or parts:
        parts.append(f"{hours}h")
    if minutes or parts:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


def _clean_track(item: dict) -> dict:
    return {k: v for k, v in item.items() if k not in ('_prefetched_url', '_prefetched_at')}


def _push_history(guild_id: int, item: dict) -> None:
    history = guild_history.setdefault(guild_id, deque(maxlen=HISTORY_MAX_ITEMS))
    history.append(_clean_track(item))


async def get_meme():
    """Fetch a random meme URL without blocking the event loop."""
    def _fetch():
        response = requests.get('https://meme-api.com/gimme', timeout=10)
        response.raise_for_status()
        json_data = response.json()
        url = json_data.get('url') if isinstance(json_data, dict) else None
        if not url:
            raise ValueError('Meme API response missing url')
        return url

    return await asyncio.to_thread(_fetch)


async def get_dad():
    """Fetch a random dad joke without blocking the event loop."""
    def _fetch():
        url = "https://icanhazdadjoke.com/"
        headers = {
            "Accept": "application/json",  # get JSON instead of HTML
            "User-Agent": "Discord Python Bot"  # identify your app
        }
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        json_data = response.json()
        joke = json_data.get('joke') if isinstance(json_data, dict) else None
        if not joke:
            raise ValueError('Dad joke API response missing joke')
        return joke

    return await asyncio.to_thread(_fetch)


async def get_yeah_nah():
    """Fetch a random yes/no answer and GIF URL without blocking the event loop."""
    def _fetch():
        url = "https://yesno.wtf/api"
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        json_data = response.json()
        if not isinstance(json_data, dict) or 'answer' not in json_data or 'image' not in json_data:
            raise ValueError('Yes/No API response missing answer or image')
        return [json_data['answer'], json_data['image']]

    return await asyncio.to_thread(_fetch)


async def _safe_send(channel: discord.abc.Messageable | None, content: str) -> discord.Message | None:
    if channel is None:
        return None
    try:
        return await channel.send(content)
    except discord.HTTPException:
        logging.warning('Failed to send message to channel %s', getattr(channel, 'id', channel), exc_info=True)
        return None


async def _delete_now_playing_msg(guild_id: int) -> None:
    msg = guild_now_playing_msgs.pop(guild_id, None)
    if msg is not None:
        try:
            await msg.delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass


async def _update_presence() -> None:
    if not client.is_ready():
        return
    try:
        active_track = next(iter(guild_current_track.values()), None)
        if active_track and active_track.get('title'):
            activity_name = str(active_track['title'])[:128]
        else:
            activity_name = "/play"
        await client.change_presence(
            activity=discord.Activity(type=discord.ActivityType.listening, name=activity_name)
        )
    except Exception:
        logging.debug('Failed to update bot presence', exc_info=True)


async def _cleanup_guild_playback(guild_id: int) -> None:
    """Cancel guild player/inactivity tasks and clear queued playback state."""
    task = player_tasks.pop(guild_id, None)
    if task is not None and not task.done():
        task.cancel()

    q = guild_queues.pop(guild_id, None)
    if q is not None:
        q.clear()

    guild_text_channels.pop(guild_id, None)
    guild_auto_paused.pop(guild_id, None)
    guild_current_track.pop(guild_id, None)
    guild_history.pop(guild_id, None)
    guild_skip_history_once.discard(guild_id)

    inactivity_task = guild_inactivity_tasks.pop(guild_id, None)
    if (
        inactivity_task is not None
        and not inactivity_task.done()
        and inactivity_task is not asyncio.current_task()
    ):
        inactivity_task.cancel()

    await _delete_now_playing_msg(guild_id)
    await _update_presence()


async def _ensure_guild_queue(guild_id: int) -> GuildQueue:
    if guild_id not in guild_queues:
        guild_queues[guild_id] = GuildQueue()
    return guild_queues[guild_id]


async def check_inactivity_and_schedule(guild: discord.Guild, text_channel: discord.abc.Messageable = None):
    """Auto-pause when alone, auto-resume on rejoin, and disconnect after 5 minutes empty."""
    guild_id = guild.id
    vc = guild.voice_client

    if text_channel is not None:
        guild_text_channels[guild_id] = text_channel

    if vc is None:
        if guild_id in guild_inactivity_tasks:
            guild_inactivity_tasks[guild_id].cancel()
            del guild_inactivity_tasks[guild_id]
        guild_auto_paused.pop(guild_id, None)
        return

    users_in_vc = [m for m in vc.channel.members if not m.bot]

    if len(users_in_vc) > 0:
        if guild_id in guild_inactivity_tasks:
            guild_inactivity_tasks[guild_id].cancel()
            del guild_inactivity_tasks[guild_id]
        if guild_auto_paused.pop(guild_id, False) and vc.is_paused():
            vc.resume()
        return

    # Bot is alone: pause playback to save bandwidth
    if vc.is_playing():
        vc.pause()
        guild_auto_paused[guild_id] = True

    if guild_id in guild_inactivity_tasks and not guild_inactivity_tasks[guild_id].done():
        return  # Timer already running, don't restart

    async def disconnect_after_timeout():
        try:
            await asyncio.sleep(300)  # 5 minutes

            current_vc = guild.voice_client
            if current_vc is None:
                return

            users_still_in_vc = [m for m in current_vc.channel.members if not m.bot]
            if len(users_still_in_vc) == 0:
                channel_to_use = guild_text_channels.get(guild_id) or text_channel
                if channel_to_use is None:
                    for channel in guild.text_channels:
                        if channel.permissions_for(guild.me).send_messages:
                            channel_to_use = channel
                            break

                if channel_to_use:
                    await channel_to_use.send(
                        "I've been alone for 5 minutes... I guess nobody wants to listen to me anymore. I'm leaving now, baka!"
                    )

                await current_vc.disconnect()
                await _cleanup_guild_playback(guild_id)
        except asyncio.CancelledError:
            pass
        except Exception:
            logging.exception('Error in inactivity disconnect')
        finally:
            if guild_inactivity_tasks.get(guild_id) is asyncio.current_task():
                del guild_inactivity_tasks[guild_id]

    guild_inactivity_tasks[guild_id] = asyncio.create_task(disconnect_after_timeout())


async def _run_yt_dlp_info(url: str) -> dict:
    """Extract metadata only, not the streaming URL."""
    def extract():
        ydl_opts = {
            'format': 'bestaudio/best',
            'noplaylist': True,
            'skip_download': True,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if '_type' in info and info['_type'] == 'playlist':
                entries = info.get('entries') or []
                if not entries:
                    raise ValueError('No search results found')
                info = entries[0]
            return {
                'id': info.get('id', ''),
                'duration': info.get('duration', 0) or 0,
                'title': info.get('title'),
                'webpage_url': info.get('webpage_url', url),
            }

    return await asyncio.to_thread(extract)


async def _resolve_spotify_url(url: str) -> list[dict]:
    """Resolve a Spotify track, playlist, or album URL into YouTube search track entries."""
    match = SPOTIFY_URL_RE.match(url.strip())
    if not match:
        raise ValueError('Unsupported Spotify URL')

    kind, item_id = match.groups()
    embed_url = f"https://open.spotify.com/embed/{kind}/{item_id}"

    def _fetch():
        resp = requests.get(
            embed_url,
            headers={'User-Agent': 'Mozilla/5.0'},
            timeout=10,
        )
        resp.raise_for_status()
        script_match = re.search(
            r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
            resp.text,
        )
        if not script_match:
            raise ValueError('Could not parse Spotify metadata')

        data = json.loads(script_match.group(1))
        entity = (
            data.get('props', {})
            .get('pageProps', {})
            .get('state', {})
            .get('data', {})
            .get('entity', {})
        )
        if not entity:
            raise ValueError('Empty Spotify entity data')

        tracks: list[dict] = []
        if kind == 'track':
            name = entity.get('name') or entity.get('title') or ''
            artists = ', '.join(
                a.get('name') for a in entity.get('artists', []) if a.get('name')
            )
            dur_s = (entity.get('duration') or 0) // 1000
            title = f"{artists} - {name}" if artists else name
            query = f"{artists} {name}".strip()
            if title:
                tracks.append({
                    'id': '',
                    'duration': dur_s,
                    'title': title,
                    'webpage_url': f"ytsearch:{query}",
                })
        else:
            for item in (entity.get('trackList') or [])[:MAX_SPOTIFY_TRACKS]:
                name = item.get('title') or item.get('name') or ''
                artists = item.get('subtitle') or ''
                dur_s = (item.get('duration') or 0) // 1000
                title = f"{artists} - {name}" if artists else name
                query = f"{artists} {name}".strip()
                if title:
                    tracks.append({
                        'id': '',
                        'duration': dur_s,
                        'title': title,
                        'webpage_url': f"ytsearch:{query}",
                    })

        if not tracks:
            raise ValueError('No tracks found in Spotify URL')
        return tracks

    return await asyncio.to_thread(_fetch)


async def _get_fresh_stream_url(video_id_or_url: str) -> str:
    """Extract fresh streaming URL right before playback."""
    def extract():
        ydl_opts = {
            'format': 'bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best',
            'noplaylist': True,
            'quiet': True,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            url_to_extract = video_id_or_url
            if not url_to_extract.startswith(('http://', 'https://', 'ytsearch:')):
                url_to_extract = f"https://www.youtube.com/watch?v={url_to_extract}"

            info = ydl.extract_info(url_to_extract, download=False)
            if '_type' in info and info['_type'] == 'playlist':
                entries = info.get('entries') or []
                if not entries:
                    raise ValueError('No matching stream found')
                info = entries[0]

            stream_url = info.get('url')
            if not stream_url and info.get('requested_formats'):
                for fmt in info['requested_formats']:
                    if fmt.get('acodec') != 'none' and fmt.get('url'):
                        stream_url = fmt['url']
                        break
            if not stream_url:
                raise ValueError('No playable stream URL found')
            return stream_url

    return await asyncio.to_thread(extract)


async def startup(vc: discord.VoiceClient):
    startupVoices = [
        "./joining voicelines/1.m4a",
        "./joining voicelines/2.m4a",
        "./joining voicelines/3.m4a",
        "./joining voicelines/special.m4a",
    ]
    weights = [33, 33, 33, 1]
    choice = random.choices(startupVoices, weights=weights, k=1)[0]
    pcm_source = discord.FFmpegPCMAudio(
        choice,
        options=f'-vn -af {LOUDNORM_FILTER}',
    )
    source = discord.PCMVolumeTransformer(
        pcm_source,
        volume=guild_volumes.get(vc.guild.id, DEFAULT_VOLUME),
    )
    vc.play(source)

    while vc.is_playing():
        await asyncio.sleep(0.5)


async def start_player_task_if_needed(
    guild: discord.Guild,
    voice_client: discord.VoiceClient,
    text_channel: discord.abc.Messageable,
):
    if guild.id in player_tasks and not player_tasks[guild.id].done():
        return

    async def player_loop():
        q = await _ensure_guild_queue(guild.id)

        async def _prefetch_next():
            next_item = q.peek()
            if next_item is None:
                return
            is_fresh = (
                next_item.get('_prefetched_url')
                and (time.monotonic() - next_item.get('_prefetched_at', 0)) < PREFETCH_TTL_SECONDS
            )
            if is_fresh:
                return
            target = next_item.get('webpage_url') or next_item.get('id')
            if not target:
                return
            try:
                next_item['_prefetched_url'] = await _get_fresh_stream_url(target)
                next_item['_prefetched_at'] = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.debug('Prefetch failed for %s', next_item.get('title'), exc_info=True)

        try:
            while True:
                try:
                    item = await q.get()
                except asyncio.CancelledError:
                    break

                prefetch_task: asyncio.Task | None = None
                try:
                    vc = guild.voice_client
                    if vc is None:
                        logging.warning(f"No voice client for guild {guild.id}, skipping playback")
                        continue

                    prefetched_url = item.get('_prefetched_url')
                    prefetched_at = item.get('_prefetched_at', 0)
                    if prefetched_url and (time.monotonic() - prefetched_at) < PREFETCH_TTL_SECONDS:
                        stream_url = prefetched_url
                    else:
                        try:
                            stream_url = await _get_fresh_stream_url(item.get('webpage_url') or item.get('id'))
                        except Exception:
                            logging.exception('Failed to get streaming URL')
                            active_channel = guild_text_channels.get(guild.id) or text_channel
                            await _safe_send(
                                active_channel,
                                f"Failed to play: {item.get('title', 'Unknown')} - Could not retrieve stream",
                            )
                            continue

                    pcm_source = discord.FFmpegPCMAudio(
                        stream_url,
                        before_options='-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5',
                        options=f'-vn -af {LOUDNORM_FILTER}',
                    )
                    source = discord.PCMVolumeTransformer(
                        pcm_source,
                        volume=guild_volumes.get(guild.id, DEFAULT_VOLUME),
                    )

                    await _delete_now_playing_msg(guild.id)
                    guild_current_track[guild.id] = item
                    await _update_presence()

                    active_channel = guild_text_channels.get(guild.id) or text_channel
                    dur = item.get('duration') or 0
                    dur_label = f" (`{_format_duration(dur)}`)" if dur else ""
                    np_msg = await _safe_send(
                        active_channel,
                        f"Now Playing: **{item.get('title', 'Unknown')}**{dur_label}",
                    )
                    if np_msg is not None:
                        guild_now_playing_msgs[guild.id] = np_msg

                    vc.play(source)
                    prefetch_task = asyncio.create_task(_prefetch_next())

                    while vc.is_playing() or vc.is_paused():
                        await asyncio.sleep(1)

                    if guild.id in guild_skip_history_once:
                        guild_skip_history_once.discard(guild.id)
                    else:
                        _push_history(guild.id, item)

                except asyncio.CancelledError:
                    raise
                except Exception:
                    logging.exception('Error during playback')
                    active_channel = guild_text_channels.get(guild.id) or text_channel
                    await _safe_send(active_channel, f"Failed to play: {item.get('title', 'Unknown')}")
                finally:
                    if prefetch_task is not None and not prefetch_task.done():
                        prefetch_task.cancel()
                    guild_current_track.pop(guild.id, None)
                    if not q:
                        await _update_presence()
        finally:
            if player_tasks.get(guild.id) is asyncio.current_task():
                del player_tasks[guild.id]
            guild_current_track.pop(guild.id, None)
            await _update_presence()

    player_tasks[guild.id] = asyncio.create_task(player_loop())


class QueuePaginationView(discord.ui.View):
    """Interactive pagination view for long guild audio queues."""

    def __init__(self, guild_id: int, items: list[dict], current_track: dict | None):
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.items = items
        self.current_track = current_track
        self.page = 0
        self.total_pages = max(1, math.ceil(len(items) / QUEUE_PAGE_SIZE))
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.prev_button.disabled = self.page <= 0
        self.next_button.disabled = self.page >= self.total_pages - 1

    def build_embed(self) -> discord.Embed:
        start = self.page * QUEUE_PAGE_SIZE
        end = start + QUEUE_PAGE_SIZE
        page_items = self.items[start:end]

        lines = []
        for idx, item in enumerate(page_items, start=start + 1):
            title = item.get('title') or 'Unknown Title'
            dur = item.get('duration') or 0
            dur_str = f" `[{_format_duration(dur)}]`" if dur else ""
            lines.append(f"`{idx}.` {title}{dur_str}")

        description = "\n".join(lines) if lines else "No upcoming tracks in queue."
        if len(description) > 4000:
            description = description[:3997] + "..."

        embed = discord.Embed(
            title="Audio Queue",
            description=description,
            color=discord.Color.blurple(),
        )
        if self.current_track:
            cur_title = self.current_track.get('title') or 'Unknown Title'
            cur_dur = self.current_track.get('duration') or 0
            cur_dur_str = f" (`{_format_duration(cur_dur)}`)" if cur_dur else ""
            embed.add_field(name="Now Playing", value=f"{cur_title}{cur_dur_str}", inline=False)

        total_duration = sum((item.get('duration') or 0) for item in self.items)
        embed.set_footer(
            text=f"Page {self.page + 1}/{self.total_pages} • {len(self.items)} track(s) • Total queued: {_format_duration(total_duration)}"
        )
        return embed

    @discord.ui.button(label="◀ Prev", style=discord.ButtonStyle.secondary)
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.page > 0:
            self.page -= 1
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.page < self.total_pages - 1:
            self.page += 1
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


class MyClient(discord.Client):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._shutting_down = False

    async def setup_hook(self):
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, lambda: asyncio.create_task(self.graceful_shutdown()))
            except NotImplementedError:
                pass

    async def graceful_shutdown(self):
        if self._shutting_down:
            return
        self._shutting_down = True
        logging.info('Received shutdown signal, cleaning up voice connections...')

        for guild_id, channel in list(guild_text_channels.items()):
            try:
                await channel.send("Updating / restarting, I'll be right back!")
            except Exception:
                pass

        for vc in list(self.voice_clients):
            try:
                await _cleanup_guild_playback(vc.guild.id)
                await vc.disconnect(force=True)
            except Exception:
                logging.exception('Error disconnecting voice client during shutdown')

        await self.close()

    async def on_ready(self):
        await tree.sync()
        await _update_presence()
        print('Tree synced')
        print('Logged on as {0}!'.format(self.user))

    async def on_message(self, message):
        if message.author == self.user:
            return

    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        """Monitor voice channel activity and clean up if the bot itself is disconnected."""
        if member == self.user and after.channel is None:
            await _cleanup_guild_playback(member.guild.id)
            return

        voice_client = member.guild.voice_client
        if voice_client is None:
            return

        bot_channel = voice_client.channel
        if before.channel == bot_channel or after.channel == bot_channel:
            await check_inactivity_and_schedule(member.guild)


intents = discord.Intents.default()
intents.message_content = True

client = MyClient(intents=intents)
tree = discord.app_commands.CommandTree(client)


@tree.command(name="meme", description="Sends a random meme")
async def meme(interaction: discord.Interaction):
    await interaction.response.defer()
    try:
        meme_url = await get_meme()
    except Exception:
        logging.exception('Failed to fetch meme')
        await interaction.followup.send("Sorry, I couldn't fetch a meme right now.")
        return
    await interaction.followup.send(meme_url)


@tree.command(name="ping", description="Replies with pong!")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("pong!")


@tree.command(name="dadjoke", description="Sends a random dad joke")
async def dadjoke(interaction: discord.Interaction):
    await interaction.response.defer()
    try:
        joke = await get_dad()
    except Exception:
        logging.exception('Failed to fetch dad joke')
        await interaction.followup.send("Sorry, I couldn't fetch a dad joke right now.")
        return
    await interaction.followup.send(joke)


@tree.command(name="yayornay", description="Sends a random yes or no with gif")
async def yayornay(interaction: discord.Interaction):
    await interaction.response.defer()
    try:
        answer_array = await get_yeah_nah()
    except Exception:
        logging.exception('Failed to fetch yes/no response')
        await interaction.followup.send("Sorry, I couldn't fetch an answer right now.")
        return
    await interaction.followup.send(answer_array[0])
    await interaction.followup.send(answer_array[1])


@tree.command(name="status", description="Shows bot uptime, latency, and dependency versions")
async def status(interaction: discord.Interaction):
    try:
        davey_version = importlib.metadata.version('davey')
    except importlib.metadata.PackageNotFoundError:
        davey_version = 'not installed'

    uptime_str = _format_uptime(time.monotonic() - BOT_START_TIME)
    latency_ms = round(client.latency * 1000)

    embed = discord.Embed(title="Bot Status", color=discord.Color.green())
    embed.add_field(name="Uptime", value=uptime_str, inline=True)
    embed.add_field(name="Ping", value=f"{latency_ms} ms", inline=True)
    embed.add_field(name="Voice Connections", value=str(len(client.voice_clients)), inline=True)
    embed.add_field(
        name="Versions",
        value=(
            f"`discord.py`: {discord.__version__}\n"
            f"`davey`: {davey_version}\n"
            f"`yt-dlp`: {yt_dlp.version.__version__}"
        ),
        inline=False,
    )
    if interaction.guild and interaction.guild.id in guild_current_track:
        cur = guild_current_track[interaction.guild.id]
        embed.add_field(name="Now Playing", value=cur.get('title') or 'Unknown', inline=False)

    await interaction.response.send_message(embed=embed)


@discord.app_commands.guild_only()
@tree.command(name="leave", description="Disconnects the bot from the voice channel")
async def leave(interaction: discord.Interaction):
    voice_client = interaction.guild.voice_client
    if voice_client is not None:
        await voice_client.disconnect()
        await _cleanup_guild_playback(interaction.guild.id)
        if interaction.user.name == "mossv":
            await interaction.response.send_message("I have retreated from the discussion chambers, My Creator")
        else:
            await interaction.response.send_message(f"Disconnected from the voice channel, {interaction.user.name} Onii Sama.")
    else:
        await interaction.response.send_message("I am not connected to any voice channel, are you dumb?", ephemeral=True)


@discord.app_commands.guild_only()
@tree.command(name="skip", description="Skips the current audio track")
async def skip(interaction: discord.Interaction):
    voice_client = interaction.guild.voice_client
    if voice_client is None or not (voice_client.is_playing() or voice_client.is_paused()):
        await interaction.response.send_message("No audio is currently playing.", ephemeral=True)
        return

    guild_auto_paused.pop(interaction.guild.id, None)
    voice_client.stop()
    await interaction.response.send_message(
        f"Does this mean you want me to play the next track, {interaction.user.name} Onii Sama?"
    )


@discord.app_commands.guild_only()
@tree.command(name="queue", description="Shows the current audio queue")
async def show_queue(interaction: discord.Interaction):
    q = await _ensure_guild_queue(interaction.guild.id)
    items = q.snapshot()
    current = guild_current_track.get(interaction.guild.id)
    if not items and not current:
        await interaction.response.send_message("The audio queue is currently empty.", ephemeral=True)
        return

    view = QueuePaginationView(interaction.guild.id, items, current)
    embed = view.build_embed()
    if view.total_pages > 1:
        await interaction.response.send_message(embed=embed, view=view)
    else:
        await interaction.response.send_message(embed=embed)


@discord.app_commands.guild_only()
@tree.command(name="pause", description="Pauses the current audio track")
async def pause(interaction: discord.Interaction):
    voice_client = interaction.guild.voice_client
    if voice_client is None or not voice_client.is_playing():
        await interaction.response.send_message("No audio is currently playing.", ephemeral=True)
        return

    guild_auto_paused[interaction.guild.id] = False
    voice_client.pause()
    await interaction.response.send_message(f"Audio paused, {interaction.user.name} Onii Sama.")


@discord.app_commands.guild_only()
@tree.command(name="resume", description="Resumes the paused audio track")
async def resume(interaction: discord.Interaction):
    voice_client = interaction.guild.voice_client
    if voice_client is None or not voice_client.is_paused():
        await interaction.response.send_message("No audio is currently paused.", ephemeral=True)
        return

    guild_auto_paused.pop(interaction.guild.id, None)
    voice_client.resume()
    await interaction.response.send_message(f"Audio resumed, {interaction.user.name} Onii Sama.")


@discord.app_commands.guild_only()
@tree.command(name="volume", description="Gets or sets the server playback volume (0-150%)")
async def volume(
    interaction: discord.Interaction,
    level: discord.app_commands.Range[int, 0, 150] | None = None,
):
    if level is None:
        current_pct = round(guild_volumes.get(interaction.guild.id, DEFAULT_VOLUME) * 100)
        await interaction.response.send_message(
            f"Current server volume: **{current_pct}%**",
            ephemeral=True,
        )
        return

    vol = level / 100.0
    guild_volumes[interaction.guild.id] = vol
    vc = interaction.guild.voice_client
    if vc is not None and isinstance(vc.source, discord.PCMVolumeTransformer):
        vc.source.volume = vol

    await interaction.response.send_message(f"Server volume set to **{level}%**.")


@discord.app_commands.guild_only()
@tree.command(name="back", description="Plays the previous track from history")
async def back(interaction: discord.Interaction):
    voice_client = interaction.guild.voice_client
    if voice_client is None:
        await interaction.response.send_message("Bot is not connected to a voice channel.", ephemeral=True)
        return

    history = guild_history.get(interaction.guild.id)
    if not history:
        await interaction.response.send_message("There is no previous track in history.", ephemeral=True)
        return

    prev_track = history.pop()
    q = await _ensure_guild_queue(interaction.guild.id)
    if voice_client.is_playing() or voice_client.is_paused():
        current = guild_current_track.get(interaction.guild.id)
        if current:
            q.appendleft(_clean_track(current))
        q.appendleft(prev_track)
        guild_skip_history_once.add(interaction.guild.id)
        guild_auto_paused.pop(interaction.guild.id, None)
        voice_client.stop()
    else:
        q.appendleft(prev_track)
        await start_player_task_if_needed(interaction.guild, voice_client, interaction.channel)

    await interaction.response.send_message(
        f"Going back to: **{prev_track.get('title', 'Unknown')}**"
    )


@discord.app_commands.guild_only()
@tree.command(name="replay", description="Replays the current or last played track")
async def replay(interaction: discord.Interaction):
    voice_client = interaction.guild.voice_client
    if voice_client is None:
        await interaction.response.send_message("Bot is not connected to a voice channel.", ephemeral=True)
        return

    q = await _ensure_guild_queue(interaction.guild.id)
    if voice_client.is_playing() or voice_client.is_paused():
        current = guild_current_track.get(interaction.guild.id)
        if not current:
            await interaction.response.send_message("No track metadata available to replay.", ephemeral=True)
            return
        q.appendleft(_clean_track(current))
        guild_skip_history_once.add(interaction.guild.id)
        guild_auto_paused.pop(interaction.guild.id, None)
        voice_client.stop()
        title = current.get('title', 'Unknown')
    else:
        history = guild_history.get(interaction.guild.id)
        if not history:
            await interaction.response.send_message("There is no track to replay.", ephemeral=True)
            return
        last_track = _clean_track(history[-1])
        q.appendleft(last_track)
        guild_skip_history_once.add(interaction.guild.id)
        await start_player_task_if_needed(interaction.guild, voice_client, interaction.channel)
        title = last_track.get('title', 'Unknown')

    await interaction.response.send_message(f"Replaying: **{title}**")


@discord.app_commands.guild_only()
@tree.command(name="remove", description="Removes a track from the queue by its position")
async def remove_track(interaction: discord.Interaction, position: int):
    q = await _ensure_guild_queue(interaction.guild.id)
    if position < 1 or position > len(q):
        await interaction.response.send_message(
            f"Invalid position. Enter a number between 1 and {len(q)}.",
            ephemeral=True,
        )
        return

    removed = q.remove(position - 1)
    await interaction.response.send_message(
        f"Removed `{position}.` **{removed.get('title', 'Unknown')}** from the queue."
    )


@discord.app_commands.guild_only()
@tree.command(name="move", description="Moves a track from one position in the queue to another")
async def move_track(interaction: discord.Interaction, from_pos: int, to_pos: int):
    q = await _ensure_guild_queue(interaction.guild.id)
    if len(q) < 2:
        await interaction.response.send_message("Need at least 2 tracks in the queue to move.", ephemeral=True)
        return
    if not (1 <= from_pos <= len(q)) or not (1 <= to_pos <= len(q)):
        await interaction.response.send_message(
            f"Positions must be between 1 and {len(q)}.",
            ephemeral=True,
        )
        return

    moved = q.move(from_pos - 1, to_pos - 1)
    await interaction.response.send_message(
        f"Moved **{moved.get('title', 'Unknown')}** from position `{from_pos}` to `{to_pos}`."
    )


@discord.app_commands.guild_only()
@tree.command(name="clear", description="Clears all upcoming tracks from the queue")
async def clear_queue(interaction: discord.Interaction):
    q = await _ensure_guild_queue(interaction.guild.id)
    count = len(q)
    if count == 0:
        await interaction.response.send_message("The audio queue is already empty.", ephemeral=True)
        return

    q.clear()
    await interaction.response.send_message(f"Cleared {count} track(s) from the queue.")


async def _ensure_voice_connection(interaction: discord.Interaction) -> discord.VoiceClient | None:
    user_voice = interaction.user.voice
    if user_voice is None:
        await interaction.followup.send("You need to be in a voice channel first.", ephemeral=True)
        return None

    user_channel = user_voice.channel
    voice_client = interaction.guild.voice_client

    if voice_client is None:
        voice_client = await user_channel.connect()
        await startup(voice_client)
        return voice_client

    if voice_client.channel != user_channel:
        non_bot_listeners = [m for m in voice_client.channel.members if not m.bot]
        if (not voice_client.is_playing() and not voice_client.is_paused()) or len(non_bot_listeners) == 0:
            await voice_client.move_to(user_channel)
        else:
            await interaction.followup.send(
                f"I'm currently playing in **{voice_client.channel.name}**. Join that channel or wait until I'm idle.",
                ephemeral=True,
            )
            return None

    return voice_client


async def _enqueue_tracks(interaction: discord.Interaction, search_or_url: str, play_next: bool = False) -> None:
    await interaction.response.defer()
    user = interaction.user
    text_channel = interaction.channel

    voice_client = await _ensure_voice_connection(interaction)
    if voice_client is None:
        return

    q = await _ensure_guild_queue(interaction.guild.id)
    urls = re.findall(r'https?://\S+', search_or_url)
    resolved_tracks: list[dict] = []

    if urls:
        for raw_url in urls:
            try:
                if SPOTIFY_URL_RE.match(raw_url):
                    resolved_tracks.extend(await _resolve_spotify_url(raw_url))
                else:
                    resolved_tracks.append(await _run_yt_dlp_info(raw_url))
            except Exception:
                logging.exception('Failed to extract info for URL: %s', raw_url)
                await interaction.followup.send(f'Failed to retrieve info for: {raw_url}', ephemeral=True)
                return
    else:
        search_query = f"ytsearch:{search_or_url}"
        try:
            resolved_tracks.append(await _run_yt_dlp_info(search_query))
        except Exception:
            logging.exception('Failed to extract info for search query')
            await interaction.followup.send(
                f'Failed to retrieve info for search query: {search_or_url}',
                ephemeral=True,
            )
            return

    if play_next:
        for track in reversed(resolved_tracks):
            q.appendleft(track)
    else:
        for track in resolved_tracks:
            q.append(track)

    guild_text_channels[interaction.guild.id] = text_channel
    await start_player_task_if_needed(interaction.guild, voice_client, text_channel)

    if len(resolved_tracks) > 1:
        action = "Queued next" if play_next else "wants me to play"
        preview = "\n".join(f"- {t.get('title') or 'Unknown'}" for t in resolved_tracks[:10])
        if len(resolved_tracks) > 10:
            preview += f"\n...and {len(resolved_tracks) - 10} more"
        await interaction.followup.send(
            f"My Onii Sama {user.name} {action} **{len(resolved_tracks)} tracks**:\n{preview}"
        )
    else:
        info = resolved_tracks[0]
        title = info.get('title') or search_or_url
        if info.get('webpage_url', '').startswith('http'):
            display_url = info['webpage_url']
        elif info.get('id'):
            display_url = f"https://www.youtube.com/watch?v={info['id']}"
        else:
            display_url = f"{user.name} Onii Sama asked me to search: {search_or_url}"

        prefix = "Playing next: " if play_next else ""
        await interaction.followup.send(
            f"{prefix}My Onii Sama {user.name} wants {title}, its not like I wanted to play it or anything.\n{display_url}"
        )

    await check_inactivity_and_schedule(interaction.guild, text_channel)


@discord.app_commands.guild_only()
@tree.command(name="play", description="Plays audio from a YouTube/Spotify URL or search query")
async def play(interaction: discord.Interaction, search_or_url: str):
    await _enqueue_tracks(interaction, search_or_url, play_next=False)


@discord.app_commands.guild_only()
@tree.command(name="playnext", description="Adds a YouTube/Spotify URL or search query to the front of the queue")
async def playnext(interaction: discord.Interaction, search_or_url: str):
    await _enqueue_tracks(interaction, search_or_url, play_next=True)


if DISCORD_TOKEN is None:
    raise ValueError("DISCORD_TOKEN environment variable is not set")
client.run(DISCORD_TOKEN)
