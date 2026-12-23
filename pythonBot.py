import asyncio
import logging
import os
import signal

import discord
from discord.ext import commands
from dotenv import load_dotenv

from bot.stats_db import StatsDB

load_dotenv()


class DiscordBot(commands.Bot):
    """Discord music and utility bot with modular cogs and graceful shutdown."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stats_db = StatsDB()
        self._shutting_down = False
        self._synced = False

    async def setup_hook(self):
        await self.load_extension("bot.cogs.music")
        await self.load_extension("bot.cogs.fun")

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
        logging.info("Received shutdown signal, cleaning up voice connections...")

        music_cog = self.get_cog("MusicCog")
        if music_cog is not None:
            await music_cog.graceful_shutdown()
        else:
            for vc in list(self.voice_clients):
                try:
                    await vc.disconnect(force=True)
                except Exception:
                    logging.exception("Error disconnecting voice client during shutdown")

        await self.close()

    async def on_ready(self):
        if not self._synced:
            await self.tree.sync()
            self._synced = True
            print("Tree synced")

        music_cog = self.get_cog("MusicCog")
        if music_cog is not None:
            await music_cog._update_presence()

        print(f"Logged on as {self.user}!")


def main() -> None:
    token = os.getenv("DISCORD_TOKEN")
    if token is None:
        raise ValueError("DISCORD_TOKEN environment variable is not set")

    intents = discord.Intents.default()
    intents.message_content = True

    bot = DiscordBot(command_prefix=commands.when_mentioned, intents=intents)
    bot.run(token)


if __name__ == "__main__":
    main()
