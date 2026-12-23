import asyncio
import importlib.metadata
import logging
import math
import time
from pathlib import Path

import discord
import requests
import yt_dlp
from discord import app_commands
from discord.ext import commands

from bot import BOT_START_TIME
from bot.queue import format_uptime

VOICELINES_DIR = Path("./joining voicelines")
AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".ogg", ".opus", ".flac", ".webm"}


def _list_voicelines() -> list[str]:
    if not VOICELINES_DIR.is_dir():
        return []
    return sorted(
        p.name for p in VOICELINES_DIR.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS
    )


async def get_meme() -> str:
    """Fetch a random meme URL without blocking the event loop."""

    def _fetch() -> str:
        response = requests.get("https://meme-api.com/gimme", timeout=10)
        response.raise_for_status()
        json_data = response.json()
        url = json_data.get("url") if isinstance(json_data, dict) else None
        if not url:
            raise ValueError("Meme API response missing url")
        return url

    return await asyncio.to_thread(_fetch)


async def get_dad() -> str:
    """Fetch a random dad joke without blocking the event loop."""

    def _fetch() -> str:
        url = "https://icanhazdadjoke.com/"
        headers = {
            "Accept": "application/json",
            "User-Agent": "Discord Python Bot",
        }
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        json_data = response.json()
        joke = json_data.get("joke") if isinstance(json_data, dict) else None
        if not joke:
            raise ValueError("Dad joke API response missing joke")
        return joke

    return await asyncio.to_thread(_fetch)


async def get_yeah_nah() -> list[str]:
    """Fetch a random yes/no answer and GIF URL without blocking the event loop."""

    def _fetch() -> list[str]:
        url = "https://yesno.wtf/api"
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        json_data = response.json()
        if not isinstance(json_data, dict) or "answer" not in json_data or "image" not in json_data:
            raise ValueError("Yes/No API response missing answer or image")
        return [json_data["answer"], json_data["image"]]

    return await asyncio.to_thread(_fetch)


class FunCog(commands.Cog):
    """Fun commands, status diagnostics, voiceline soundboard, and SQLite server stats."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _clip_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        clips = _list_voicelines()
        lowered = current.lower()
        return [
            app_commands.Choice(name=c, value=c)
            for c in clips
            if lowered in c.lower()
        ][:25]

    async def _intro_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        choices = ["default"] + _list_voicelines()
        lowered = current.lower()
        return [
            app_commands.Choice(name=c, value=c)
            for c in choices
            if lowered in c.lower()
        ][:25]

    @app_commands.command(name="ping", description="Replies with pong!")
    async def ping(self, interaction: discord.Interaction):
        await interaction.response.send_message("pong!")

    @app_commands.command(name="meme", description="Sends a random meme")
    async def meme(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            meme_url = await get_meme()
        except Exception:
            logging.exception("Failed to fetch meme")
            await interaction.followup.send("Sorry, I couldn't fetch a meme right now.")
            return
        await interaction.followup.send(meme_url)

    @app_commands.command(name="dadjoke", description="Sends a random dad joke")
    async def dadjoke(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            joke = await get_dad()
        except Exception:
            logging.exception("Failed to fetch dad joke")
            await interaction.followup.send("Sorry, I couldn't fetch a dad joke right now.")
            return
        await interaction.followup.send(joke)

    @app_commands.command(name="yayornay", description="Sends a random yes or no with gif")
    async def yayornay(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            answer_array = await get_yeah_nah()
        except Exception:
            logging.exception("Failed to fetch yes/no response")
            await interaction.followup.send("Sorry, I couldn't fetch an answer right now.")
            return
        await interaction.followup.send(answer_array[0])
        await interaction.followup.send(answer_array[1])

    @app_commands.command(name="status", description="Shows bot uptime, latency, and dependency versions")
    async def status(self, interaction: discord.Interaction):
        try:
            davey_version = importlib.metadata.version("davey")
        except importlib.metadata.PackageNotFoundError:
            davey_version = "not installed"

        uptime_str = format_uptime(time.monotonic() - BOT_START_TIME)
        latency = self.bot.latency
        latency_str = f"{round(latency * 1000)} ms" if math.isfinite(latency) else "N/A"

        embed = discord.Embed(title="Bot Status", color=discord.Color.green())
        embed.add_field(name="Uptime", value=uptime_str, inline=True)
        embed.add_field(name="Ping", value=latency_str, inline=True)
        embed.add_field(name="Voice Connections", value=str(len(self.bot.voice_clients)), inline=True)
        embed.add_field(
            name="Versions",
            value=(
                f"`discord.py`: {discord.__version__}\n"
                f"`davey`: {davey_version}\n"
                f"`yt-dlp`: {yt_dlp.version.__version__}"
            ),
            inline=False,
        )

        music_cog = self.bot.get_cog("MusicCog")
        if music_cog and interaction.guild and interaction.guild.id in music_cog.current_track:
            cur = music_cog.current_track[interaction.guild.id]
            embed.add_field(name="Now Playing", value=cur.get("title") or "Unknown", inline=False)

        await interaction.response.send_message(embed=embed)

    @app_commands.guild_only()
    @app_commands.command(name="voiceline", description="Lists or plays a voiceline clip in your voice channel")
    @app_commands.autocomplete(clip=_clip_autocomplete)
    async def voiceline(self, interaction: discord.Interaction, clip: str | None = None):
        clips = _list_voicelines()
        if not clips:
            await interaction.response.send_message("No voiceline clips found.", ephemeral=True)
            return

        if clip is None:
            await interaction.response.send_message(
                "Available voicelines:\n" + "\n".join(f"- `{c}`" for c in clips),
                ephemeral=True,
            )
            return

        if clip not in clips:
            await interaction.response.send_message(
                f"Unknown clip `{clip}`. Available: {', '.join(f'`{c}`' for c in clips)}",
                ephemeral=True,
            )
            return

        if interaction.user.voice is None:
            await interaction.response.send_message("You need to be in a voice channel first.", ephemeral=True)
            return

        music_cog = self.bot.get_cog("MusicCog")
        if music_cog is None:
            await interaction.response.send_message("Music module is unavailable.", ephemeral=True)
            return

        vc = interaction.guild.voice_client
        if vc is not None and (vc.is_playing() or vc.is_paused()):
            await interaction.response.send_message(
                "Audio is currently playing. Pause or wait until idle before playing a voiceline.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        user_channel = interaction.user.voice.channel
        if vc is None:
            vc = await user_channel.connect()
        elif vc.channel != user_channel:
            await vc.move_to(user_channel)

        await interaction.followup.send(f"Playing voiceline: `{clip}`")
        await music_cog.play_local_clip(vc, VOICELINES_DIR / clip)
        await music_cog.check_inactivity_and_schedule(interaction.guild, interaction.channel)

    @app_commands.guild_only()
    @app_commands.command(name="setintro", description="Sets or resets your custom join voiceline for this server")
    @app_commands.autocomplete(clip=_intro_autocomplete)
    async def setintro(self, interaction: discord.Interaction, clip: str | None = None):
        if clip is None or clip.lower() == "default":
            await asyncio.to_thread(
                self.bot.stats_db.set_user_intro,
                interaction.guild.id,
                interaction.user.id,
                None,
            )
            await interaction.response.send_message(
                "Reset your join voiceline to the server random default.",
                ephemeral=True,
            )
            return

        clips = _list_voicelines()
        if clip not in clips:
            await interaction.response.send_message(
                f"Unknown clip `{clip}`. Available: {', '.join(f'`{c}`' for c in clips)}",
                ephemeral=True,
            )
            return

        await asyncio.to_thread(
            self.bot.stats_db.set_user_intro,
            interaction.guild.id,
            interaction.user.id,
            clip,
        )
        await interaction.response.send_message(
            f"Set your custom join voiceline to `{clip}`.",
            ephemeral=True,
        )

    @app_commands.guild_only()
    @app_commands.command(name="toptracks", description="Shows the top 10 most played tracks in this server")
    async def toptracks(self, interaction: discord.Interaction):
        rows = await asyncio.to_thread(self.bot.stats_db.get_top_tracks, interaction.guild.id, 10)
        if not rows:
            await interaction.response.send_message("No playback history recorded yet for this server.", ephemeral=True)
            return

        lines = []
        for idx, (title, url, count) in enumerate(rows, start=1):
            label = f"[{title}]({url})" if url and url.startswith("http") else title
            lines.append(f"`{idx}.` {label} — **{count}** play(s)")

        embed = discord.Embed(
            title=f"Top Tracks in {interaction.guild.name}",
            description="\n".join(lines),
            color=discord.Color.gold(),
        )
        await interaction.response.send_message(embed=embed)

    @app_commands.guild_only()
    @app_commands.command(name="stats", description="Shows music playback statistics for this server")
    async def stats(self, interaction: discord.Interaction):
        data = await asyncio.to_thread(self.bot.stats_db.get_guild_stats, interaction.guild.id)
        if data["total_plays"] == 0:
            await interaction.response.send_message("No playback stats recorded yet for this server.", ephemeral=True)
            return

        embed = discord.Embed(
            title=f"Server Music Stats — {interaction.guild.name}",
            color=discord.Color.teal(),
        )
        embed.add_field(name="Total Plays", value=str(data["total_plays"]), inline=True)
        embed.add_field(name="Unique Tracks", value=str(data["unique_tracks"]), inline=True)

        if data["top_djs"]:
            dj_lines = "\n".join(
                f"`{idx}.` {name} — **{count}** request(s)"
                for idx, (name, count) in enumerate(data["top_djs"], start=1)
            )
            embed.add_field(name="Top Requesters", value=dj_lines, inline=False)

        await interaction.response.send_message(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(FunCog(bot))
