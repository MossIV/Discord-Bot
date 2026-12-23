import asyncio
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import discord

from bot.queue import LoopMode
from bot.ui import (
    NowPlayingView,
    QueuePaginationView,
    SearchSelect,
    SearchSelectView,
    build_now_playing_embed,
)
from tests.conftest import make_interaction, make_member, sample_track


def test_build_now_playing_embed_variants():
    long_title = "A" * 300
    track = sample_track(
        title=long_title,
        duration=200,
        webpage_url="https://www.youtube.com/watch?v=abc123",
        thumbnail="https://i.ytimg.com/vi/abc123/hqdefault.jpg",
        requested_by="Alice",
    )

    playing_embed = build_now_playing_embed(
        track,
        loop_mode=LoopMode.TRACK,
        volume_pct=85,
        autoplay=True,
        queue_len=4,
        paused=False,
        elapsed_s=100.0,
    )
    assert len(playing_embed.title) == 256
    assert playing_embed.url == "https://www.youtube.com/watch?v=abc123"
    assert playing_embed.color == discord.Color.blurple()
    assert playing_embed.author.name == "Now Playing"
    assert playing_embed.thumbnail.url == "https://i.ytimg.com/vi/abc123/hqdefault.jpg"
    field_names = [f.name for f in playing_embed.fields]
    assert "Progress" in field_names
    assert "Requested by" in field_names
    assert "Volume: 85% • Loop: track • Autoplay: on • Up next: 4" in playing_embed.footer.text

    minimal_track = {
        "title": "Minimal",
        "duration": 90,
        "webpage_url": "ytsearch:minimal",
        "thumbnail": None,
    }
    paused_embed = build_now_playing_embed(
        minimal_track,
        loop_mode=LoopMode.OFF,
        volume_pct=100,
        autoplay=False,
        queue_len=0,
        paused=True,
        elapsed_s=None,
    )
    assert paused_embed.author.name == "Paused"
    assert paused_embed.color == discord.Color.orange()
    assert paused_embed.url is None
    assert paused_embed.thumbnail.url is None
    assert [f.name for f in paused_embed.fields] == ["Duration"]
    assert paused_embed.fields[0].value == "`1m 30s`"

    zero_dur_embed = build_now_playing_embed(
        {"title": "Stream", "duration": 0},
        loop_mode=LoopMode.QUEUE,
        volume_pct=100,
        autoplay=False,
        queue_len=1,
    )
    assert zero_dur_embed.fields == []


def test_now_playing_view_button_delegation():
    async def scenario():
        cog = MagicMock()
        cog.handle_back_button = AsyncMock()
        cog.handle_pause_resume_button = AsyncMock()
        cog.handle_skip_button = AsyncMock()
        cog.handle_leave_button = AsyncMock()
        cog.handle_loop_button = AsyncMock()
        cog.handle_shuffle_button = AsyncMock()
        cog.handle_autoplay_button = AsyncMock()

        view = NowPlayingView(cog, guild_id=42)
        interaction = make_interaction()

        await view.back_button.callback(interaction)
        cog.handle_back_button.assert_awaited_once_with(interaction)

        await view.pause_resume_button.callback(interaction)
        cog.handle_pause_resume_button.assert_awaited_once_with(interaction, view)

        await view.skip_button.callback(interaction)
        cog.handle_skip_button.assert_awaited_once_with(interaction)

        await view.leave_button.callback(interaction)
        cog.handle_leave_button.assert_awaited_once_with(interaction)

        await view.loop_button.callback(interaction)
        cog.handle_loop_button.assert_awaited_once_with(interaction, view)

        await view.shuffle_button.callback(interaction)
        cog.handle_shuffle_button.assert_awaited_once_with(interaction, view)

        await view.autoplay_button.callback(interaction)
        cog.handle_autoplay_button.assert_awaited_once_with(interaction, view)

    asyncio.run(scenario())


def test_queue_pagination_view():
    async def scenario():
        empty_view = QueuePaginationView(1, [], None)
        assert empty_view.total_pages == 1
        assert empty_view.prev_button.disabled is True
        assert empty_view.next_button.disabled is True
        empty_embed = empty_view.build_embed()
        assert empty_embed.description == "No upcoming tracks in queue."

        items = [sample_track(id=str(i), title=f"Song {i}", duration=60) for i in range(1, 16)]
        current = sample_track(id="0", title="Current Song", duration=120)
        view = QueuePaginationView(1, items, current, loop_mode=LoopMode.QUEUE, autoplay=True)

        assert view.total_pages == 2
        assert view.page == 0
        assert view.prev_button.disabled is True
        assert view.next_button.disabled is False

        page1 = view.build_embed()
        assert "`1.` Song 1" in page1.description
        assert "`10.` Song 10" in page1.description
        assert "`11.`" not in page1.description
        assert page1.fields[0].name == "Now Playing"
        assert "Current Song (`2m 0s`)" in page1.fields[0].value
        assert "Page 1/2 • 15 track(s) • Total: 15m 0s • Loop: queue • Autoplay: on" in page1.footer.text

        interaction = make_interaction()
        await view.next_button.callback(interaction)
        assert view.page == 1
        assert view.prev_button.disabled is False
        assert view.next_button.disabled is True
        interaction.response.edit_message.assert_awaited_once()
        edited_embed = interaction.response.edit_message.call_args.kwargs["embed"]
        assert "`11.` Song 11" in edited_embed.description

        interaction2 = make_interaction()
        await view.prev_button.callback(interaction2)
        assert view.page == 0
        assert view.prev_button.disabled is True
        assert view.next_button.disabled is False

        huge_items = [sample_track(title="X" * 500, duration=10) for _ in range(10)]
        huge_view = QueuePaginationView(1, huge_items, None)
        huge_embed = huge_view.build_embed()
        assert len(huge_embed.description) <= 4000
        assert huge_embed.description.endswith("...")

    asyncio.run(scenario())


def test_search_select_view_permissions_and_selection():
    async def scenario():
        cog = MagicMock()
        cog.enqueue_resolved_tracks = AsyncMock()
        results = [
            sample_track(id=str(i), title=f"Result {i} " + ("Z" * 110), duration=60 * i, uploader=f"Channel {i}")
            for i in range(1, 7)
        ]

        view = SearchSelectView(cog, requester_id=100, results=results)
        select = view.children[0]
        assert isinstance(select, SearchSelect)
        assert len(select.options) == 5
        assert all(len(opt.label) <= 100 for opt in select.options)

        other_user_interaction = make_interaction(user=make_member(user_id=200))
        await select.callback(other_user_interaction)
        other_user_interaction.response.send_message.assert_awaited_once()
        assert other_user_interaction.response.send_message.call_args.kwargs["ephemeral"] is True
        cog.enqueue_resolved_tracks.assert_not_awaited()

        requester_interaction = make_interaction(user=make_member(user_id=100))
        with patch.object(SearchSelect, "values", new_callable=PropertyMock, return_value=["1"]):
            await select.callback(requester_interaction)

        assert select.disabled is True
        requester_interaction.response.defer.assert_awaited_once()
        requester_interaction.edit_original_response.assert_awaited_once()
        cog.enqueue_resolved_tracks.assert_awaited_once()
        call_args = cog.enqueue_resolved_tracks.call_args
        assert call_args.args[0] is requester_interaction
        assert call_args.args[1] == [results[1]]
        assert call_args.kwargs == {"play_next": False, "already_deferred": True}

    asyncio.run(scenario())
