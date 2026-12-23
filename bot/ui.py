import discord

from bot.queue import LoopMode, format_duration, format_progress_bar


def build_now_playing_embed(
    track: dict,
    *,
    loop_mode: LoopMode,
    volume_pct: int,
    autoplay: bool,
    queue_len: int,
    paused: bool = False,
    elapsed_s: float | None = None,
) -> discord.Embed:
    title = track.get("title") or "Unknown Title"
    webpage_url = track.get("webpage_url") or ""
    embed = discord.Embed(
        title=title[:256],
        url=webpage_url if webpage_url.startswith("http") else None,
        color=discord.Color.orange() if paused else discord.Color.blurple(),
    )
    embed.set_author(name="Paused" if paused else "Now Playing")

    if track.get("thumbnail"):
        embed.set_thumbnail(url=track["thumbnail"])

    dur = track.get("duration") or 0
    if elapsed_s is not None and dur > 0:
        bar = format_progress_bar(elapsed_s, dur)
        embed.add_field(
            name="Progress",
            value=f"`{format_duration(elapsed_s)}` {bar} `{format_duration(dur)}`",
            inline=False,
        )
    elif dur > 0:
        embed.add_field(name="Duration", value=f"`{format_duration(dur)}`", inline=True)

    if track.get("requested_by"):
        embed.add_field(name="Requested by", value=track["requested_by"], inline=True)

    embed.set_footer(
        text=(
            f"Volume: {volume_pct}% • Loop: {loop_mode.value} • "
            f"Autoplay: {'on' if autoplay else 'off'} • Up next: {queue_len}"
        )
    )
    return embed


class NowPlayingView(discord.ui.View):
    """Interactive playback control buttons attached to Now Playing embeds."""

    def __init__(self, cog, guild_id: int):
        super().__init__(timeout=3600)
        self.cog = cog
        self.guild_id = guild_id

    @discord.ui.button(label="⏮ Back", style=discord.ButtonStyle.secondary, row=0)
    async def back_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_back_button(interaction)

    @discord.ui.button(label="⏯ Pause/Resume", style=discord.ButtonStyle.primary, row=0)
    async def pause_resume_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_pause_resume_button(interaction, self)

    @discord.ui.button(label="⏭ Skip", style=discord.ButtonStyle.secondary, row=0)
    async def skip_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_skip_button(interaction)

    @discord.ui.button(label="⏹ Leave", style=discord.ButtonStyle.danger, row=0)
    async def leave_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_leave_button(interaction)

    @discord.ui.button(label="🔁 Loop", style=discord.ButtonStyle.secondary, row=1)
    async def loop_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_loop_button(interaction, self)

    @discord.ui.button(label="🔀 Shuffle", style=discord.ButtonStyle.secondary, row=1)
    async def shuffle_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_shuffle_button(interaction, self)

    @discord.ui.button(label="📻 Autoplay", style=discord.ButtonStyle.secondary, row=1)
    async def autoplay_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_autoplay_button(interaction, self)


class QueuePaginationView(discord.ui.View):
    """Interactive pagination view for long guild audio queues."""

    PAGE_SIZE = 10

    def __init__(
        self,
        guild_id: int,
        items: list[dict],
        current_track: dict | None,
        *,
        loop_mode: LoopMode = LoopMode.OFF,
        autoplay: bool = False,
    ):
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.items = items
        self.current_track = current_track
        self.loop_mode = loop_mode
        self.autoplay = autoplay
        self.page = 0
        self.total_pages = max(1, (len(items) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.prev_button.disabled = self.page <= 0
        self.next_button.disabled = self.page >= self.total_pages - 1

    def build_embed(self) -> discord.Embed:
        start = self.page * self.PAGE_SIZE
        end = start + self.PAGE_SIZE
        page_items = self.items[start:end]

        lines = []
        for idx, item in enumerate(page_items, start=start + 1):
            title = item.get("title") or "Unknown Title"
            dur = item.get("duration") or 0
            dur_str = f" `[{format_duration(dur)}]`" if dur else ""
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
            cur_title = self.current_track.get("title") or "Unknown Title"
            cur_dur = self.current_track.get("duration") or 0
            cur_dur_str = f" (`{format_duration(cur_dur)}`)" if cur_dur else ""
            embed.add_field(name="Now Playing", value=f"{cur_title}{cur_dur_str}", inline=False)

        total_duration = sum((item.get("duration") or 0) for item in self.items)
        embed.set_footer(
            text=(
                f"Page {self.page + 1}/{self.total_pages} • {len(self.items)} track(s) • "
                f"Total: {format_duration(total_duration)} • Loop: {self.loop_mode.value} • "
                f"Autoplay: {'on' if self.autoplay else 'off'}"
            )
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


class SearchSelect(discord.ui.Select):
    def __init__(self, parent_view: "SearchSelectView", results: list[dict]):
        options = []
        for idx, item in enumerate(results[:5]):
            title = (item.get("title") or "Unknown Title")[:100]
            dur_str = format_duration(item.get("duration") or 0)
            uploader = item.get("uploader") or "YouTube"
            desc = f"{dur_str} • {uploader}"[:100]
            options.append(discord.SelectOption(label=title, value=str(idx), description=desc))

        super().__init__(placeholder="Choose a track to play...", min_values=1, max_values=1, options=options)
        self.parent_view = parent_view

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.parent_view.requester_id:
            await interaction.response.send_message(
                "Only the user who ran `/search` can select a track.",
                ephemeral=True,
            )
            return

        chosen = dict(self.parent_view.results[int(self.values[0])])
        self.disabled = True
        await interaction.response.defer()
        await interaction.edit_original_response(
            content=f"Selected: **{chosen.get('title', 'Unknown')}**",
            view=self.parent_view,
        )
        await self.parent_view.cog.enqueue_resolved_tracks(
            interaction,
            [chosen],
            play_next=False,
            already_deferred=True,
        )


class SearchSelectView(discord.ui.View):
    """Dropdown selector for `/search` YouTube results."""

    def __init__(self, cog, requester_id: int, results: list[dict]):
        super().__init__(timeout=60)
        self.cog = cog
        self.requester_id = requester_id
        self.results = results
        self.add_item(SearchSelect(self, results))
