import asyncio
import logging
import random
import re
import time
from collections import deque
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from bot.queue import GuildQueue, LoopMode, clean_track, format_duration
from bot.ui import (
    NowPlayingView,
    QueuePaginationView,
    SearchSelectView,
    build_now_playing_embed,
)
from bot.ytdlp_service import (
    LOUDNORM_FILTER,
    SPOTIFY_URL_RE,
    extract_tracks_from_url,
    get_fresh_stream_url,
    get_related_track,
    resolve_spotify_url,
    search_youtube,
)

PREFETCH_TTL_SECONDS = 1800
HISTORY_MAX_ITEMS = 10
DEFAULT_VOLUME = 1.0
VOICELINES_DIR = Path("./joining voicelines")


class MusicCog(commands.Cog):
    """Voice playback, queue management, search, autoplay, and interactive controls."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.queues: dict[int, GuildQueue] = {}
        self.inactivity_tasks: dict[int, asyncio.Task] = {}
        self.text_channels: dict[int, discord.abc.Messageable] = {}
        self.player_tasks: dict[int, asyncio.Task] = {}
        self.auto_paused: dict[int, bool] = {}
        self.now_playing_msgs: dict[int, discord.Message] = {}
        self.current_track: dict[int, dict] = {}
        self.track_started_at: dict[int, float] = {}
        self.track_paused_at: dict[int, float] = {}
        self.track_paused_total: dict[int, float] = {}
        self.history: dict[int, deque[dict]] = {}
        self.skip_history_once: set[int] = set()
        self.skip_track_loop_once: set[int] = set()
        self.skip_queue_loop_once: set[int] = set()
        self.audio_locks: dict[int, asyncio.Lock] = {}
        self.volumes: dict[int, float] = {}
        self.loop_modes: dict[int, LoopMode] = {}
        self.autoplay_enabled: dict[int, bool] = {}
        self.seen_video_ids: dict[int, set[str]] = {}

    def _ensure_audio_lock(self, guild_id: int) -> asyncio.Lock:
        if guild_id not in self.audio_locks:
            self.audio_locks[guild_id] = asyncio.Lock()
        return self.audio_locks[guild_id]

    def _ensure_queue(self, guild_id: int) -> GuildQueue:
        if guild_id not in self.queues:
            self.queues[guild_id] = GuildQueue()
        return self.queues[guild_id]

    def _push_history(self, guild_id: int, item: dict) -> None:
        history = self.history.setdefault(guild_id, deque(maxlen=HISTORY_MAX_ITEMS))
        history.append(clean_track(item))

    def _mark_paused(self, guild_id: int) -> None:
        if guild_id not in self.track_paused_at:
            self.track_paused_at[guild_id] = time.monotonic()

    def _mark_resumed(self, guild_id: int) -> None:
        paused_at = self.track_paused_at.pop(guild_id, None)
        if paused_at is not None:
            self.track_paused_total[guild_id] = (
                self.track_paused_total.get(guild_id, 0.0) + (time.monotonic() - paused_at)
            )

    def _get_elapsed(self, guild_id: int) -> float | None:
        started_at = self.track_started_at.get(guild_id)
        if started_at is None:
            return None
        now = self.track_paused_at.get(guild_id, time.monotonic())
        return max(0.0, now - started_at - self.track_paused_total.get(guild_id, 0.0))

    async def _safe_send(
        self,
        channel: discord.abc.Messageable | None,
        content: str | None = None,
        *,
        embed: discord.Embed | None = None,
        view: discord.ui.View | None = None,
    ) -> discord.Message | None:
        if channel is None:
            return None
        try:
            kwargs = {}
            if content is not None:
                kwargs["content"] = content
            if embed is not None:
                kwargs["embed"] = embed
            if view is not None:
                kwargs["view"] = view
            return await channel.send(**kwargs)
        except discord.HTTPException:
            logging.warning(
                "Failed to send message to channel %s",
                getattr(channel, "id", channel),
                exc_info=True,
            )
            return None

    async def _delete_now_playing_msg(self, guild_id: int) -> None:
        msg = self.now_playing_msgs.pop(guild_id, None)
        if msg is not None:
            try:
                await msg.delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

    async def _update_presence(self) -> None:
        if not self.bot.is_ready():
            return
        try:
            active_track = next(iter(self.current_track.values()), None)
            if active_track and active_track.get("title"):
                activity_name = str(active_track["title"])[:128]
            else:
                activity_name = "/play"
            await self.bot.change_presence(
                activity=discord.Activity(type=discord.ActivityType.listening, name=activity_name)
            )
        except Exception:
            logging.debug("Failed to update bot presence", exc_info=True)

    def build_np_embed(self, guild_id: int, *, include_elapsed: bool = False) -> discord.Embed | None:
        track = self.current_track.get(guild_id)
        if not track:
            return None
        guild = self.bot.get_guild(guild_id)
        vc = guild.voice_client if guild else None
        paused = bool(vc and vc.is_paused())
        elapsed_s = self._get_elapsed(guild_id) if include_elapsed else None
        return build_now_playing_embed(
            track,
            loop_mode=self.loop_modes.get(guild_id, LoopMode.OFF),
            volume_pct=round(self.volumes.get(guild_id, DEFAULT_VOLUME) * 100),
            autoplay=self.autoplay_enabled.get(guild_id, False),
            queue_len=len(self._ensure_queue(guild_id)),
            paused=paused,
            elapsed_s=elapsed_s,
        )

    async def cleanup_guild_playback(self, guild_id: int) -> None:
        """Cancel guild player/inactivity tasks and clear queued playback state."""
        task = self.player_tasks.pop(guild_id, None)
        if task is not None and not task.done():
            task.cancel()

        q = self.queues.pop(guild_id, None)
        if q is not None:
            q.clear()

        self.text_channels.pop(guild_id, None)
        self.auto_paused.pop(guild_id, None)
        self.current_track.pop(guild_id, None)
        self.track_started_at.pop(guild_id, None)
        self.track_paused_at.pop(guild_id, None)
        self.track_paused_total.pop(guild_id, None)
        self.history.pop(guild_id, None)
        self.skip_history_once.discard(guild_id)
        self.skip_track_loop_once.discard(guild_id)
        self.skip_queue_loop_once.discard(guild_id)
        self.seen_video_ids.pop(guild_id, None)

        inactivity_task = self.inactivity_tasks.pop(guild_id, None)
        if (
            inactivity_task is not None
            and not inactivity_task.done()
            and inactivity_task is not asyncio.current_task()
        ):
            inactivity_task.cancel()

        await self._delete_now_playing_msg(guild_id)
        await self._update_presence()

    async def graceful_shutdown(self) -> None:
        for _, channel in list(self.text_channels.items()):
            await self._safe_send(channel, "Updating / restarting, I'll be right back!")

        for vc in list(self.bot.voice_clients):
            try:
                await self.cleanup_guild_playback(vc.guild.id)
                await vc.disconnect(force=True)
            except Exception:
                logging.exception("Error disconnecting voice client during shutdown")

    async def check_inactivity_and_schedule(
        self,
        guild: discord.Guild,
        text_channel: discord.abc.Messageable | None = None,
    ) -> None:
        """Auto-pause when alone, auto-resume on rejoin, and disconnect after 5 minutes empty."""
        guild_id = guild.id
        vc = guild.voice_client

        if text_channel is not None:
            self.text_channels[guild_id] = text_channel

        if vc is None:
            if guild_id in self.inactivity_tasks:
                self.inactivity_tasks[guild_id].cancel()
                del self.inactivity_tasks[guild_id]
            self.auto_paused.pop(guild_id, None)
            return

        users_in_vc = [m for m in vc.channel.members if not m.bot]

        if len(users_in_vc) > 0:
            if guild_id in self.inactivity_tasks:
                self.inactivity_tasks[guild_id].cancel()
                del self.inactivity_tasks[guild_id]
            if self.auto_paused.pop(guild_id, False) and vc.is_paused():
                self._mark_resumed(guild_id)
                vc.resume()
            return

        if vc.is_playing():
            self._mark_paused(guild_id)
            vc.pause()
            self.auto_paused[guild_id] = True

        if guild_id in self.inactivity_tasks and not self.inactivity_tasks[guild_id].done():
            return

        async def disconnect_after_timeout():
            try:
                await asyncio.sleep(300)

                current_vc = guild.voice_client
                if current_vc is None:
                    return

                users_still_in_vc = [m for m in current_vc.channel.members if not m.bot]
                if len(users_still_in_vc) == 0:
                    channel_to_use = self.text_channels.get(guild_id) or text_channel
                    if channel_to_use is None:
                        for channel in guild.text_channels:
                            if channel.permissions_for(guild.me).send_messages:
                                channel_to_use = channel
                                break

                    await self._safe_send(
                        channel_to_use,
                        "I've been alone for 5 minutes... I guess nobody wants to listen to me anymore. I'm leaving now, baka!",
                    )
                    await self.cleanup_guild_playback(guild_id)
                    await current_vc.disconnect()
            except asyncio.CancelledError:
                pass
            except Exception:
                logging.exception("Error in inactivity disconnect")
            finally:
                if self.inactivity_tasks.get(guild_id) is asyncio.current_task():
                    del self.inactivity_tasks[guild_id]

        self.inactivity_tasks[guild_id] = asyncio.create_task(disconnect_after_timeout())

    async def play_local_clip(self, vc: discord.VoiceClient, clip_path: Path) -> None:
        loop = asyncio.get_running_loop()
        done = asyncio.Event()
        playback_error: Exception | None = None

        def _after(err: Exception | None) -> None:
            nonlocal playback_error
            playback_error = err
            loop.call_soon_threadsafe(done.set)

        pcm_source = discord.FFmpegPCMAudio(
            str(clip_path),
            options=f"-vn -af {LOUDNORM_FILTER}",
        )
        source = discord.PCMVolumeTransformer(
            pcm_source,
            volume=self.volumes.get(vc.guild.id, DEFAULT_VOLUME),
        )
        async with self._ensure_audio_lock(vc.guild.id):
            if not vc.is_connected():
                return
            vc.play(source, after=_after)
            await done.wait()
        if playback_error:
            logging.warning("FFmpeg error while playing clip %s: %s", clip_path, playback_error)

    async def startup(self, vc: discord.VoiceClient, user_id: int | None = None) -> None:
        chosen_path: Path | None = None
        if user_id is not None and hasattr(self.bot, "stats_db"):
            custom_clip = await asyncio.to_thread(
                self.bot.stats_db.get_user_intro,
                vc.guild.id,
                user_id,
            )
            if custom_clip:
                candidate = VOICELINES_DIR / custom_clip
                if candidate.is_file():
                    chosen_path = candidate

        if chosen_path is None:
            startup_voices = [
                VOICELINES_DIR / "1.m4a",
                VOICELINES_DIR / "2.m4a",
                VOICELINES_DIR / "3.m4a",
                VOICELINES_DIR / "special.m4a",
            ]
            weights = [33, 33, 33, 1]
            chosen_path = random.choices(startup_voices, weights=weights, k=1)[0]

        if chosen_path.is_file():
            await self.play_local_clip(vc, chosen_path)

    async def start_player_task_if_needed(
        self,
        guild: discord.Guild,
        text_channel: discord.abc.Messageable,
    ) -> None:
        if guild.id in self.player_tasks and not self.player_tasks[guild.id].done():
            return

        async def player_loop():
            q = self._ensure_queue(guild.id)

            async def _prefetch_next():
                next_item = q.peek()
                if next_item is None:
                    return
                is_fresh = (
                    next_item.get("_prefetched_url")
                    and (time.monotonic() - next_item.get("_prefetched_at", 0)) < PREFETCH_TTL_SECONDS
                )
                if is_fresh:
                    return
                target = next_item.get("webpage_url") or next_item.get("id")
                if not target:
                    return
                try:
                    stream_url, meta = await get_fresh_stream_url(target)
                    next_item["_prefetched_url"] = stream_url
                    next_item["_prefetched_meta"] = meta
                    next_item["_prefetched_at"] = time.monotonic()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logging.debug("Prefetch failed for %s", next_item.get("title"), exc_info=True)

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
                            logging.warning("No voice client for guild %s, skipping playback", guild.id)
                            continue

                        prefetched_url = item.get("_prefetched_url")
                        prefetched_at = item.get("_prefetched_at", 0)
                        if prefetched_url and (time.monotonic() - prefetched_at) < PREFETCH_TTL_SECONDS:
                            stream_url = prefetched_url
                            meta = item.get("_prefetched_meta") or {}
                        else:
                            try:
                                stream_url, meta = await get_fresh_stream_url(
                                    item.get("webpage_url") or item.get("id")
                                )
                            except Exception:
                                logging.exception("Failed to get streaming URL")
                                active_channel = self.text_channels.get(guild.id) or text_channel
                                await self._safe_send(
                                    active_channel,
                                    f"Failed to play: {item.get('title', 'Unknown')} - Could not retrieve stream",
                                )
                                continue

                        # Enrich lazy metadata (e.g. Spotify or flat playlist entries)
                        if meta.get("id") and not item.get("id"):
                            item["id"] = meta["id"]
                        if meta.get("thumbnail") and not item.get("thumbnail"):
                            item["thumbnail"] = meta["thumbnail"]
                        if meta.get("duration") and not item.get("duration"):
                            item["duration"] = meta["duration"]
                        if meta.get("webpage_url") and not str(item.get("webpage_url", "")).startswith("http"):
                            item["webpage_url"] = meta["webpage_url"]

                        if item.get("id"):
                            self.seen_video_ids.setdefault(guild.id, set()).add(item["id"])

                        pcm_source = discord.FFmpegPCMAudio(
                            stream_url,
                            before_options="-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
                            options=f"-vn -af {LOUDNORM_FILTER}",
                        )
                        source = discord.PCMVolumeTransformer(
                            pcm_source,
                            volume=self.volumes.get(guild.id, DEFAULT_VOLUME),
                        )

                        loop = asyncio.get_running_loop()
                        done = asyncio.Event()
                        playback_error: Exception | None = None

                        def _on_track_end(err: Exception | None) -> None:
                            nonlocal playback_error
                            playback_error = err
                            loop.call_soon_threadsafe(done.set)

                        active_channel = self.text_channels.get(guild.id) or text_channel
                        async with self._ensure_audio_lock(guild.id):
                            vc = guild.voice_client
                            if vc is None or not vc.is_connected():
                                logging.warning("Voice client disconnected before playback in guild %s", guild.id)
                                continue

                            await self._delete_now_playing_msg(guild.id)
                            self.current_track[guild.id] = item
                            self.track_started_at[guild.id] = time.monotonic()
                            self.track_paused_at.pop(guild.id, None)
                            self.track_paused_total[guild.id] = 0.0
                            await self._update_presence()

                            np_embed = self.build_np_embed(guild.id, include_elapsed=False)
                            np_view = NowPlayingView(self, guild.id)
                            np_msg = await self._safe_send(active_channel, embed=np_embed, view=np_view)
                            if np_msg is not None:
                                self.now_playing_msgs[guild.id] = np_msg

                            vc.play(source, after=_on_track_end)
                            prefetch_task = asyncio.create_task(_prefetch_next())
                            await done.wait()

                        if playback_error:
                            logging.warning("FFmpeg playback error in guild %s: %s", guild.id, playback_error)

                        if hasattr(self.bot, "stats_db"):
                            try:
                                await asyncio.to_thread(
                                    self.bot.stats_db.record_play,
                                    guild.id,
                                    item.get("requested_by_id"),
                                    item.get("requested_by"),
                                    item.get("title") or "Unknown Title",
                                    item.get("webpage_url"),
                                )
                            except Exception:
                                logging.debug("Failed to record play stats", exc_info=True)

                        if guild.id in self.skip_history_once:
                            self.skip_history_once.discard(guild.id)
                        else:
                            self._push_history(guild.id, item)

                        skipped_loop = guild.id in self.skip_track_loop_once
                        self.skip_track_loop_once.discard(guild.id)
                        skipped_queue_loop = guild.id in self.skip_queue_loop_once
                        self.skip_queue_loop_once.discard(guild.id)
                        loop_mode = self.loop_modes.get(guild.id, LoopMode.OFF)
                        if loop_mode == LoopMode.TRACK and not skipped_loop:
                            q.appendleft(clean_track(item))
                        elif loop_mode == LoopMode.QUEUE and not skipped_queue_loop:
                            q.append(clean_track(item))

                        if not q and self.autoplay_enabled.get(guild.id, False) and item.get("id"):
                            seen = self.seen_video_ids.setdefault(guild.id, set())
                            related = await get_related_track(item["id"], seen)
                            if related:
                                related["requested_by"] = "Autoplay"
                                q.append(related)
                                await self._safe_send(
                                    active_channel,
                                    f"Autoplay queued: **{related.get('title', 'Unknown')}**",
                                )

                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logging.exception("Error during playback")
                        active_channel = self.text_channels.get(guild.id) or text_channel
                        await self._safe_send(
                            active_channel,
                            f"Failed to play: {item.get('title', 'Unknown')}",
                        )
                    finally:
                        if prefetch_task is not None and not prefetch_task.done():
                            prefetch_task.cancel()
                        self.current_track.pop(guild.id, None)
                        self.track_started_at.pop(guild.id, None)
                        self.track_paused_at.pop(guild.id, None)
                        self.track_paused_total.pop(guild.id, None)
                        if not q:
                            await self._update_presence()
            finally:
                if self.player_tasks.get(guild.id) is asyncio.current_task():
                    del self.player_tasks[guild.id]
                self.current_track.pop(guild.id, None)
                self.track_started_at.pop(guild.id, None)
                self.track_paused_at.pop(guild.id, None)
                self.track_paused_total.pop(guild.id, None)
                await self._update_presence()

        self.player_tasks[guild.id] = asyncio.create_task(player_loop())

    async def ensure_voice_connection(self, interaction: discord.Interaction) -> discord.VoiceClient | None:
        user_voice = interaction.user.voice
        if user_voice is None:
            await interaction.followup.send("You need to be in a voice channel first.", ephemeral=True)
            return None

        user_channel = user_voice.channel
        voice_client = interaction.guild.voice_client

        if voice_client is None:
            voice_client = await user_channel.connect()
            await self.startup(voice_client, user_id=interaction.user.id)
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

    async def enqueue_resolved_tracks(
        self,
        interaction: discord.Interaction,
        resolved_tracks: list[dict],
        *,
        play_next: bool = False,
        already_deferred: bool = True,
    ) -> None:
        if not already_deferred:
            await interaction.response.defer()

        voice_client = await self.ensure_voice_connection(interaction)
        if voice_client is None:
            return

        for track in resolved_tracks:
            track.setdefault("requested_by", interaction.user.display_name)
            track.setdefault("requested_by_id", interaction.user.id)

        q = self._ensure_queue(interaction.guild.id)
        if play_next:
            for track in reversed(resolved_tracks):
                q.appendleft(track)
        else:
            for track in resolved_tracks:
                q.append(track)

        self.text_channels[interaction.guild.id] = interaction.channel
        await self.start_player_task_if_needed(interaction.guild, interaction.channel)

        if len(resolved_tracks) > 1:
            action = "Queued next" if play_next else "wants me to play"
            preview = "\n".join(f"- {t.get('title') or 'Unknown'}" for t in resolved_tracks[:10])
            if len(resolved_tracks) > 10:
                preview += f"\n...and {len(resolved_tracks) - 10} more"
            await interaction.followup.send(
                f"My Onii Sama {interaction.user.name} {action} **{len(resolved_tracks)} tracks**:\n{preview}"
            )
        else:
            info = resolved_tracks[0]
            title = info.get("title") or "Unknown Title"
            display_url = info.get("webpage_url") or ""
            if not display_url.startswith("http"):
                display_url = (
                    f"https://www.youtube.com/watch?v={info['id']}"
                    if info.get("id")
                    else ""
                )
            prefix = "Playing next: " if play_next else ""
            msg = f"{prefix}My Onii Sama {interaction.user.name} wants {title}, its not like I wanted to play it or anything."
            if display_url:
                msg += f"\n{display_url}"
            await interaction.followup.send(msg)

        await self.check_inactivity_and_schedule(interaction.guild, interaction.channel)

    async def _enqueue_from_input(
        self,
        interaction: discord.Interaction,
        search_or_url: str,
        *,
        play_next: bool = False,
    ) -> None:
        await interaction.response.defer()
        urls = re.findall(r"https?://\S+", search_or_url)
        resolved_tracks: list[dict] = []

        if urls:
            for raw_url in urls:
                try:
                    if SPOTIFY_URL_RE.match(raw_url):
                        resolved_tracks.extend(await resolve_spotify_url(raw_url))
                    else:
                        resolved_tracks.extend(await extract_tracks_from_url(raw_url))
                except Exception:
                    logging.exception("Failed to extract info for URL: %s", raw_url)
                    await interaction.followup.send(
                        f"Failed to retrieve info for: {raw_url}",
                        ephemeral=True,
                    )
                    return
        else:
            try:
                resolved_tracks.extend(await extract_tracks_from_url(f"ytsearch:{search_or_url}"))
            except Exception:
                logging.exception("Failed to extract info for search query")
                await interaction.followup.send(
                    f"Failed to retrieve info for search query: {search_or_url}",
                    ephemeral=True,
                )
                return

        await self.enqueue_resolved_tracks(
            interaction,
            resolved_tracks,
            play_next=play_next,
            already_deferred=True,
        )

    # --- Interactive NowPlayingView button handlers ---

    async def _require_guild_vc(self, interaction: discord.Interaction) -> discord.VoiceClient | None:
        vc = interaction.guild.voice_client if interaction.guild else None
        if vc is None:
            await interaction.response.send_message("Bot is not connected to a voice channel.", ephemeral=True)
            return None
        return vc

    async def _refresh_np_interaction(self, interaction: discord.Interaction, view: NowPlayingView) -> None:
        embed = self.build_np_embed(interaction.guild.id, include_elapsed=True)
        if embed is not None:
            await interaction.response.edit_message(embed=embed, view=view)
        else:
            await interaction.response.defer()

    async def handle_pause_resume_button(self, interaction: discord.Interaction, view: NowPlayingView) -> None:
        vc = await self._require_guild_vc(interaction)
        if vc is None:
            return
        guild_id = interaction.guild.id
        if vc.is_playing():
            self.auto_paused[guild_id] = False
            self._mark_paused(guild_id)
            vc.pause()
        elif vc.is_paused():
            self.auto_paused.pop(guild_id, None)
            self._mark_resumed(guild_id)
            vc.resume()
        else:
            await interaction.response.send_message("No audio is currently active.", ephemeral=True)
            return
        await self._refresh_np_interaction(interaction, view)

    async def handle_skip_button(self, interaction: discord.Interaction) -> None:
        vc = await self._require_guild_vc(interaction)
        if vc is None:
            return
        if not (vc.is_playing() or vc.is_paused()):
            await interaction.response.send_message("No audio is currently playing.", ephemeral=True)
            return
        self.auto_paused.pop(interaction.guild.id, None)
        self.skip_track_loop_once.add(interaction.guild.id)
        vc.stop()
        await interaction.response.send_message(f"Skipped by {interaction.user.mention}.")

    async def handle_back_button(self, interaction: discord.Interaction) -> None:
        vc = await self._require_guild_vc(interaction)
        if vc is None:
            return
        guild_id = interaction.guild.id
        history = self.history.get(guild_id)
        if not history:
            await interaction.response.send_message("There is no previous track in history.", ephemeral=True)
            return
        prev_track = history.pop()
        q = self._ensure_queue(guild_id)
        if vc.is_playing() or vc.is_paused():
            current = self.current_track.get(guild_id)
            if current:
                q.appendleft(clean_track(current))
                self.skip_queue_loop_once.add(guild_id)
            q.appendleft(prev_track)
            self.skip_history_once.add(guild_id)
            self.skip_track_loop_once.add(guild_id)
            self.auto_paused.pop(guild_id, None)
            vc.stop()
        else:
            q.appendleft(prev_track)
            await self.start_player_task_if_needed(interaction.guild, interaction.channel)
        await interaction.response.send_message(f"Going back to: **{prev_track.get('title', 'Unknown')}**")

    async def handle_leave_button(self, interaction: discord.Interaction) -> None:
        vc = await self._require_guild_vc(interaction)
        if vc is None:
            return
        await self.cleanup_guild_playback(interaction.guild.id)
        await vc.disconnect()
        await interaction.response.send_message(
            f"Disconnected from the voice channel, {interaction.user.name} Onii Sama."
        )

    async def handle_loop_button(self, interaction: discord.Interaction, view: NowPlayingView) -> None:
        guild_id = interaction.guild.id
        order = [LoopMode.OFF, LoopMode.TRACK, LoopMode.QUEUE]
        current = self.loop_modes.get(guild_id, LoopMode.OFF)
        self.loop_modes[guild_id] = order[(order.index(current) + 1) % len(order)]
        await self._refresh_np_interaction(interaction, view)

    async def handle_shuffle_button(self, interaction: discord.Interaction, view: NowPlayingView) -> None:
        q = self._ensure_queue(interaction.guild.id)
        if len(q) < 2:
            await interaction.response.send_message("Need at least 2 queued tracks to shuffle.", ephemeral=True)
            return
        q.shuffle()
        await self._refresh_np_interaction(interaction, view)

    async def handle_autoplay_button(self, interaction: discord.Interaction, view: NowPlayingView) -> None:
        guild_id = interaction.guild.id
        self.autoplay_enabled[guild_id] = not self.autoplay_enabled.get(guild_id, False)
        await self._refresh_np_interaction(interaction, view)

    # --- Voice State Listener ---

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        vc = member.guild.voice_client
        expecting_disconnect = getattr(getattr(vc, "_connection", None), "_expecting_disconnect", False) is True
        if member == self.bot.user and after.channel is None and not expecting_disconnect:
            await self.cleanup_guild_playback(member.guild.id)
            return

        voice_client = member.guild.voice_client
        if voice_client is None:
            return

        bot_channel = voice_client.channel
        if before.channel == bot_channel or after.channel == bot_channel:
            await self.check_inactivity_and_schedule(member.guild)

    # --- Slash Commands ---

    @app_commands.guild_only()
    @app_commands.command(name="play", description="Plays audio from a YouTube/Spotify URL or playlist, or search query")
    async def play(self, interaction: discord.Interaction, search_or_url: str):
        await self._enqueue_from_input(interaction, search_or_url, play_next=False)

    @app_commands.guild_only()
    @app_commands.command(name="playnext", description="Adds a YouTube/Spotify URL or search query to the front of the queue")
    async def playnext(self, interaction: discord.Interaction, search_or_url: str):
        await self._enqueue_from_input(interaction, search_or_url, play_next=True)

    @app_commands.guild_only()
    @app_commands.command(name="search", description="Search YouTube and pick a track from the top 5 results")
    async def search(self, interaction: discord.Interaction, query: str):
        await interaction.response.defer()
        try:
            results = await search_youtube(query, limit=5)
        except Exception:
            logging.exception("YouTube search failed")
            await interaction.followup.send(f"Failed to search YouTube for: {query}", ephemeral=True)
            return

        if not results:
            await interaction.followup.send(f"No results found for: {query}", ephemeral=True)
            return

        lines = [
            f"`{idx}.` **{r.get('title', 'Unknown')}** (`{format_duration(r.get('duration'))}`)"
            for idx, r in enumerate(results, start=1)
        ]
        embed = discord.Embed(
            title=f"Search results for: {query[:200]}",
            description="\n".join(lines),
            color=discord.Color.blurple(),
        )
        view = SearchSelectView(self, interaction.user.id, results)
        await interaction.followup.send(embed=embed, view=view)

    @app_commands.guild_only()
    @app_commands.command(name="nowplaying", description="Shows the currently playing track with controls and progress")
    async def nowplaying(self, interaction: discord.Interaction):
        embed = self.build_np_embed(interaction.guild.id, include_elapsed=True)
        if embed is None:
            await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)
            return
        view = NowPlayingView(self, interaction.guild.id)
        await interaction.response.send_message(embed=embed, view=view)

    @app_commands.guild_only()
    @app_commands.command(name="queue", description="Shows the current audio queue")
    async def show_queue(self, interaction: discord.Interaction):
        guild_id = interaction.guild.id
        q = self._ensure_queue(guild_id)
        items = q.snapshot()
        current = self.current_track.get(guild_id)
        if not items and not current:
            await interaction.response.send_message("The audio queue is currently empty.", ephemeral=True)
            return

        view = QueuePaginationView(
            guild_id,
            items,
            current,
            loop_mode=self.loop_modes.get(guild_id, LoopMode.OFF),
            autoplay=self.autoplay_enabled.get(guild_id, False),
        )
        embed = view.build_embed()
        if view.total_pages > 1:
            await interaction.response.send_message(embed=embed, view=view)
        else:
            await interaction.response.send_message(embed=embed)

    @app_commands.guild_only()
    @app_commands.command(name="pause", description="Pauses the current audio track")
    async def pause(self, interaction: discord.Interaction):
        voice_client = interaction.guild.voice_client
        if voice_client is None or not voice_client.is_playing():
            await interaction.response.send_message("No audio is currently playing.", ephemeral=True)
            return

        guild_id = interaction.guild.id
        self.auto_paused[guild_id] = False
        self._mark_paused(guild_id)
        voice_client.pause()
        await interaction.response.send_message(f"Audio paused, {interaction.user.name} Onii Sama.")

    @app_commands.guild_only()
    @app_commands.command(name="resume", description="Resumes the paused audio track")
    async def resume(self, interaction: discord.Interaction):
        voice_client = interaction.guild.voice_client
        if voice_client is None or not voice_client.is_paused():
            await interaction.response.send_message("No audio is currently paused.", ephemeral=True)
            return

        guild_id = interaction.guild.id
        self.auto_paused.pop(guild_id, None)
        self._mark_resumed(guild_id)
        voice_client.resume()
        await interaction.response.send_message(f"Audio resumed, {interaction.user.name} Onii Sama.")

    @app_commands.guild_only()
    @app_commands.command(name="volume", description="Gets or sets the server playback volume (0-150%)")
    async def volume(
        self,
        interaction: discord.Interaction,
        level: app_commands.Range[int, 0, 150] | None = None,
    ):
        guild_id = interaction.guild.id
        if level is None:
            current_pct = round(self.volumes.get(guild_id, DEFAULT_VOLUME) * 100)
            await interaction.response.send_message(
                f"Current server volume: **{current_pct}%**",
                ephemeral=True,
            )
            return

        vol = level / 100.0
        self.volumes[guild_id] = vol
        vc = interaction.guild.voice_client
        if vc is not None and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = vol

        await interaction.response.send_message(f"Server volume set to **{level}%**.")

    @app_commands.guild_only()
    @app_commands.command(name="skip", description="Skips the current audio track")
    async def skip(self, interaction: discord.Interaction):
        voice_client = interaction.guild.voice_client
        if voice_client is None or not (voice_client.is_playing() or voice_client.is_paused()):
            await interaction.response.send_message("No audio is currently playing.", ephemeral=True)
            return

        self.auto_paused.pop(interaction.guild.id, None)
        self.skip_track_loop_once.add(interaction.guild.id)
        voice_client.stop()
        await interaction.response.send_message(
            f"Does this mean you want me to play the next track, {interaction.user.name} Onii Sama?"
        )

    @app_commands.guild_only()
    @app_commands.command(name="back", description="Plays the previous track from history")
    async def back(self, interaction: discord.Interaction):
        voice_client = interaction.guild.voice_client
        if voice_client is None:
            await interaction.response.send_message("Bot is not connected to a voice channel.", ephemeral=True)
            return

        guild_id = interaction.guild.id
        history = self.history.get(guild_id)
        if not history:
            await interaction.response.send_message("There is no previous track in history.", ephemeral=True)
            return

        prev_track = history.pop()
        q = self._ensure_queue(guild_id)
        if voice_client.is_playing() or voice_client.is_paused():
            current = self.current_track.get(guild_id)
            if current:
                q.appendleft(clean_track(current))
                self.skip_queue_loop_once.add(guild_id)
            q.appendleft(prev_track)
            self.skip_history_once.add(guild_id)
            self.skip_track_loop_once.add(guild_id)
            self.auto_paused.pop(guild_id, None)
            voice_client.stop()
        else:
            q.appendleft(prev_track)
            await self.start_player_task_if_needed(interaction.guild, interaction.channel)

        await interaction.response.send_message(
            f"Going back to: **{prev_track.get('title', 'Unknown')}**"
        )

    @app_commands.guild_only()
    @app_commands.command(name="replay", description="Replays the current or last played track")
    async def replay(self, interaction: discord.Interaction):
        voice_client = interaction.guild.voice_client
        if voice_client is None:
            await interaction.response.send_message("Bot is not connected to a voice channel.", ephemeral=True)
            return

        guild_id = interaction.guild.id
        q = self._ensure_queue(guild_id)
        if voice_client.is_playing() or voice_client.is_paused():
            current = self.current_track.get(guild_id)
            if not current:
                await interaction.response.send_message("No track metadata available to replay.", ephemeral=True)
                return
            q.appendleft(clean_track(current))
            self.skip_history_once.add(guild_id)
            self.skip_track_loop_once.add(guild_id)
            self.skip_queue_loop_once.add(guild_id)
            self.auto_paused.pop(guild_id, None)
            voice_client.stop()
            title = current.get("title", "Unknown")
        else:
            history = self.history.get(guild_id)
            if not history:
                await interaction.response.send_message("There is no track to replay.", ephemeral=True)
                return
            last_track = clean_track(history[-1])
            q.appendleft(last_track)
            self.skip_history_once.add(guild_id)
            await self.start_player_task_if_needed(interaction.guild, interaction.channel)
            title = last_track.get("title", "Unknown")

        await interaction.response.send_message(f"Replaying: **{title}**")

    @app_commands.guild_only()
    @app_commands.command(name="shuffle", description="Shuffles all upcoming tracks in the queue")
    async def shuffle(self, interaction: discord.Interaction):
        q = self._ensure_queue(interaction.guild.id)
        if len(q) < 2:
            await interaction.response.send_message("Need at least 2 tracks in the queue to shuffle.", ephemeral=True)
            return
        q.shuffle()
        await interaction.response.send_message(f"Shuffled **{len(q)}** queued track(s).")

    @app_commands.guild_only()
    @app_commands.command(name="loop", description="Sets or shows the loop mode (off, track, or queue)")
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="off", value="off"),
            app_commands.Choice(name="track", value="track"),
            app_commands.Choice(name="queue", value="queue"),
        ]
    )
    async def loop(self, interaction: discord.Interaction, mode: app_commands.Choice[str] | None = None):
        guild_id = interaction.guild.id
        if mode is None:
            current = self.loop_modes.get(guild_id, LoopMode.OFF)
            await interaction.response.send_message(f"Current loop mode: **{current.value}**", ephemeral=True)
            return

        new_mode = LoopMode(mode.value)
        self.loop_modes[guild_id] = new_mode
        await interaction.response.send_message(f"Loop mode set to **{new_mode.value}**.")

    @app_commands.guild_only()
    @app_commands.command(name="autoplay", description="Toggles automatic queuing of related YouTube tracks")
    async def autoplay(self, interaction: discord.Interaction):
        guild_id = interaction.guild.id
        new_state = not self.autoplay_enabled.get(guild_id, False)
        self.autoplay_enabled[guild_id] = new_state
        await interaction.response.send_message(
            f"Autoplay is now **{'enabled' if new_state else 'disabled'}**."
        )

    @app_commands.guild_only()
    @app_commands.command(name="remove", description="Removes a track from the queue by its position")
    async def remove_track(self, interaction: discord.Interaction, position: int):
        q = self._ensure_queue(interaction.guild.id)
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

    @app_commands.guild_only()
    @app_commands.command(name="move", description="Moves a track from one position in the queue to another")
    async def move_track(self, interaction: discord.Interaction, from_pos: int, to_pos: int):
        q = self._ensure_queue(interaction.guild.id)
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

    @app_commands.guild_only()
    @app_commands.command(name="clear", description="Clears all upcoming tracks from the queue")
    async def clear_queue(self, interaction: discord.Interaction):
        q = self._ensure_queue(interaction.guild.id)
        count = len(q)
        if count == 0:
            await interaction.response.send_message("The audio queue is already empty.", ephemeral=True)
            return

        q.clear()
        await interaction.response.send_message(f"Cleared {count} track(s) from the queue.")

    @app_commands.guild_only()
    @app_commands.command(name="leave", description="Disconnects the bot from the voice channel")
    async def leave(self, interaction: discord.Interaction):
        voice_client = interaction.guild.voice_client
        if voice_client is not None:
            await self.cleanup_guild_playback(interaction.guild.id)
            await voice_client.disconnect()
            if interaction.user.name == "mossv":
                await interaction.response.send_message("I have retreated from the discussion chambers, My Creator")
            else:
                await interaction.response.send_message(
                    f"Disconnected from the voice channel, {interaction.user.name} Onii Sama."
                )
        else:
            await interaction.response.send_message(
                "I am not connected to any voice channel, are you dumb?",
                ephemeral=True,
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(MusicCog(bot))
