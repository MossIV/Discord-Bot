from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from bot.cogs.fun import FunCog
from bot.cogs.music import MusicCog
from bot.stats_db import StatsDB


def sample_track(**overrides) -> dict:
    """Return a standard track metadata dictionary with optional overrides."""
    vid = overrides.get("id", "abc123")
    track = {
        "id": vid,
        "title": "Test Song",
        "duration": 180,
        "webpage_url": f"https://www.youtube.com/watch?v={vid}",
        "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
    }
    track.update(overrides)
    return track


def make_member(
    user_id: int = 100,
    name: str = "alice",
    display_name: str = "Alice",
    bot: bool = False,
    voice_channel=None,
) -> MagicMock:
    """Create a mocked Discord member."""
    member = MagicMock(spec=discord.Member)
    member.id = user_id
    member.name = name
    member.display_name = display_name
    member.bot = bot
    member.mention = f"<@{user_id}>"
    if voice_channel is not None:
        voice_state = MagicMock()
        voice_state.channel = voice_channel
        member.voice = voice_state
    else:
        member.voice = None
    return member


def make_voice_channel(
    name: str = "General",
    members: list | None = None,
    vc=None,
) -> MagicMock:
    """Create a mocked Discord voice channel."""
    channel = MagicMock(spec=discord.VoiceChannel)
    channel.name = name
    channel.members = list(members) if members is not None else []
    channel.connect = AsyncMock(return_value=vc)
    return channel


def make_voice_client(
    guild=None,
    channel=None,
    playing: bool = False,
    paused: bool = False,
    source=None,
) -> MagicMock:
    """Create a mocked Discord VoiceClient."""
    vc = MagicMock(spec=discord.VoiceClient)
    vc.guild = guild
    vc.channel = channel
    vc.source = source
    vc.is_playing = MagicMock(return_value=playing)
    vc.is_paused = MagicMock(return_value=paused)
    vc.play = MagicMock()
    vc.pause = MagicMock()
    vc.resume = MagicMock()
    vc.stop = MagicMock()
    vc.disconnect = AsyncMock()
    vc.move_to = AsyncMock()
    return vc


def make_text_channel(channel_id: int = 999, send_messages: bool = True) -> MagicMock:
    """Create a mocked Discord text channel."""
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = channel_id
    msg = MagicMock(spec=discord.Message)
    msg.delete = AsyncMock()
    channel.send = AsyncMock(return_value=msg)
    perms = MagicMock()
    perms.send_messages = send_messages
    channel.permissions_for = MagicMock(return_value=perms)
    return channel


def make_guild(
    guild_id: int = 1,
    name: str = "Test Guild",
    voice_client=None,
    text_channels: list | None = None,
    me=None,
) -> MagicMock:
    """Create a mocked Discord guild."""
    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    guild.name = name
    guild.voice_client = voice_client
    guild.text_channels = list(text_channels) if text_channels is not None else []
    guild.me = me if me is not None else make_member(user_id=9999, name="bot", display_name="Bot", bot=True)
    if voice_client is not None and voice_client.guild is None:
        voice_client.guild = guild
    return guild


def make_interaction(guild=None, user=None, channel=None) -> MagicMock:
    """Create a mocked Discord interaction with async response/followup methods."""
    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = guild if guild is not None else make_guild()
    interaction.user = user if user is not None else make_member()
    interaction.channel = channel if channel is not None else make_text_channel()

    interaction.response = MagicMock()
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.response.edit_message = AsyncMock()

    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    return interaction


def make_bot(
    stats_db: StatsDB | None = None,
    guilds: list | None = None,
    voice_clients: list | None = None,
    ready: bool = True,
    latency: float = 0.042,
    user=None,
    cogs: dict | None = None,
) -> MagicMock:
    """Create a mocked Discord bot instance."""
    bot = MagicMock()
    bot.stats_db = stats_db
    guild_list = list(guilds) if guilds is not None else []
    guild_map = {g.id: g for g in guild_list}
    cog_map = dict(cogs) if cogs is not None else {}

    bot.guilds = guild_list
    bot.voice_clients = list(voice_clients) if voice_clients is not None else []
    bot.latency = latency
    bot.user = user if user is not None else make_member(user_id=9999, name="bot", display_name="Bot", bot=True)
    bot.is_ready = MagicMock(return_value=ready)
    bot.get_guild = MagicMock(side_effect=lambda gid: guild_map.get(gid))
    bot.get_cog = MagicMock(side_effect=lambda name: cog_map.get(name))
    bot.change_presence = AsyncMock()
    bot.close = AsyncMock()
    bot.load_extension = AsyncMock()
    bot.add_cog = AsyncMock()
    bot._guild_map = guild_map
    bot._cog_map = cog_map
    return bot


@pytest.fixture
def stats_db(tmp_path) -> StatsDB:
    """Provide an isolated temporary StatsDB instance."""
    return StatsDB(tmp_path / "stats.db")


@pytest.fixture
def mock_bot(stats_db: StatsDB) -> MagicMock:
    """Provide a mocked bot wired to a temporary StatsDB."""
    return make_bot(stats_db=stats_db)


@pytest.fixture
def music_cog(mock_bot: MagicMock) -> MusicCog:
    """Provide a MusicCog registered on mock_bot."""
    cog = MusicCog(mock_bot)
    mock_bot._cog_map["MusicCog"] = cog
    return cog


@pytest.fixture
def fun_cog(mock_bot: MagicMock) -> FunCog:
    """Provide a FunCog registered on mock_bot."""
    cog = FunCog(mock_bot)
    mock_bot._cog_map["FunCog"] = cog
    return cog
