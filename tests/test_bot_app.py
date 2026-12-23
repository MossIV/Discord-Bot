import asyncio
import signal
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

import pythonBot
from tests.conftest import make_voice_client


def _make_app_bot(tmp_path, monkeypatch):
    monkeypatch.setenv("STATS_DB_PATH", str(tmp_path / "stats.db"))
    intents = discord.Intents.default()
    return pythonBot.DiscordBot(command_prefix="!", intents=intents)


def test_setup_hook_loads_extensions_and_handles_signal_error(tmp_path, monkeypatch):
    async def scenario():
        bot = _make_app_bot(tmp_path, monkeypatch)
        bot.load_extension = AsyncMock()
        loop = asyncio.get_running_loop()

        with patch.object(loop, "add_signal_handler", side_effect=NotImplementedError):
            await bot.setup_hook()

        assert [c.args[0] for c in bot.load_extension.await_args_list] == [
            "bot.cogs.music",
            "bot.cogs.fun",
        ]

        bot.load_extension.reset_mock()
        with patch.object(loop, "add_signal_handler") as mock_add_sig:
            await bot.setup_hook()
        registered_sigs = [c.args[0] for c in mock_add_sig.call_args_list]
        assert registered_sigs == [signal.SIGTERM, signal.SIGINT]

    asyncio.run(scenario())


def test_graceful_shutdown_with_and_without_music_cog(tmp_path, monkeypatch):
    async def scenario():
        bot = _make_app_bot(tmp_path, monkeypatch)
        bot.close = AsyncMock()
        music_cog = MagicMock()
        music_cog.graceful_shutdown = AsyncMock()

        with patch.object(bot, "get_cog", return_value=music_cog):
            await bot.graceful_shutdown()
            # Second call should be a no-op because _shutting_down is True
            await bot.graceful_shutdown()

        music_cog.graceful_shutdown.assert_awaited_once()
        bot.close.assert_awaited_once()

        # Fallback path when MusicCog is absent
        bot2 = _make_app_bot(tmp_path, monkeypatch)
        bot2.close = AsyncMock()
        vc_ok = make_voice_client()
        vc_err = make_voice_client()
        vc_err.disconnect = AsyncMock(side_effect=RuntimeError("disconnect fail"))

        with (
            patch.object(bot2, "get_cog", return_value=None),
            patch.object(type(bot2), "voice_clients", new=[vc_ok, vc_err]),
        ):
            await bot2.graceful_shutdown()

        vc_ok.disconnect.assert_awaited_once_with(force=True)
        vc_err.disconnect.assert_awaited_once_with(force=True)
        bot2.close.assert_awaited_once()

    asyncio.run(scenario())


def test_on_ready_syncs_tree_once_and_updates_presence(tmp_path, monkeypatch):
    async def scenario():
        bot = _make_app_bot(tmp_path, monkeypatch)
        bot.tree.sync = AsyncMock()
        music_cog = MagicMock()
        music_cog._update_presence = AsyncMock()

        with (
            patch.object(bot, "get_cog", return_value=music_cog),
            patch.object(type(bot), "user", new=MagicMock(name="BotUser")),
        ):
            await bot.on_ready()
            await bot.on_ready()

        bot.tree.sync.assert_awaited_once()
        assert bot._synced is True
        assert music_cog._update_presence.await_count == 2

    asyncio.run(scenario())


def test_main_requires_token_and_runs_bot(tmp_path, monkeypatch):
    monkeypatch.setenv("STATS_DB_PATH", str(tmp_path / "stats.db"))
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)

    with pytest.raises(ValueError, match="DISCORD_TOKEN"):
        pythonBot.main()

    monkeypatch.setenv("DISCORD_TOKEN", "fake-token-123")
    with patch.object(pythonBot.DiscordBot, "run") as mock_run:
        pythonBot.main()
    mock_run.assert_called_once_with("fake-token-123")
