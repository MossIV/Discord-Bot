import asyncio
from pathlib import Path
import time
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from bot.cogs.music import (
    HISTORY_MAX_ITEMS,
    MusicCog,
    setup,
)
from bot.queue import LoopMode
from bot.ui import NowPlayingView, QueuePaginationView
from tests.conftest import (
    make_guild,
    make_interaction,
    make_member,
    make_text_channel,
    make_voice_channel,
    make_voice_client,
    sample_track,
)


def _http_exc(cls=discord.HTTPException):
    resp = MagicMock()
    resp.status = 400
    resp.reason = "Bad Request"
    return cls(resp, "mock error")


def test_state_and_timing_helpers(music_cog, mock_bot, monkeypatch):
    q1 = music_cog._ensure_queue(1)
    assert music_cog._ensure_queue(1) is q1

    for i in range(HISTORY_MAX_ITEMS + 3):
        music_cog._push_history(1, {"id": str(i), "title": f"Song {i}", "_prefetched_url": "x"})
    assert len(music_cog.history[1]) == HISTORY_MAX_ITEMS
    assert music_cog.history[1][0]["id"] == "3"
    assert "_prefetched_url" not in music_cog.history[1][-1]

    clock = {"now": 100.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["now"])

    assert music_cog._get_elapsed(1) is None
    music_cog.track_started_at[1] = 100.0
    clock["now"] = 115.0
    assert music_cog._get_elapsed(1) == 15.0

    music_cog._mark_paused(1)
    music_cog._mark_paused(1)  # Idempotent while already paused
    clock["now"] = 125.0
    assert music_cog._get_elapsed(1) == 15.0

    music_cog._mark_resumed(1)
    clock["now"] = 130.0
    assert music_cog._get_elapsed(1) == 20.0


def test_safe_send_delete_np_presence_and_build_np_embed(music_cog, mock_bot):
    async def scenario():
        assert await music_cog._safe_send(None, "hi") is None

        chan = make_text_channel()
        await music_cog._safe_send(chan, "hello")
        chan.send.assert_awaited_once_with(content="hello")

        chan.send.side_effect = _http_exc()
        assert await music_cog._safe_send(chan, "fail") is None

        msg = MagicMock()
        msg.delete = AsyncMock(side_effect=_http_exc(discord.NotFound))
        music_cog.now_playing_msgs[1] = msg
        await music_cog._delete_now_playing_msg(1)
        msg.delete.assert_awaited_once()
        assert 1 not in music_cog.now_playing_msgs

        mock_bot.is_ready.return_value = False
        await music_cog._update_presence()
        mock_bot.change_presence.assert_not_awaited()

        mock_bot.is_ready.return_value = True
        await music_cog._update_presence()
        assert mock_bot.change_presence.call_args.kwargs["activity"].name == "/play"

        music_cog.current_track[1] = sample_track(title="Playing Now")
        await music_cog._update_presence()
        assert mock_bot.change_presence.call_args.kwargs["activity"].name == "Playing Now"

        assert music_cog.build_np_embed(999) is None
        vc = make_voice_client(paused=True)
        guild = make_guild(guild_id=1, voice_client=vc)
        mock_bot._guild_map[1] = guild
        music_cog.volumes[1] = 0.75
        music_cog.loop_modes[1] = LoopMode.TRACK
        music_cog.autoplay_enabled[1] = True
        music_cog.track_started_at[1] = time.monotonic() - 10

        embed = music_cog.build_np_embed(1, include_elapsed=True)
        assert embed is not None
        assert embed.author.name == "Paused"
        assert "Volume: 75%" in embed.footer.text

    asyncio.run(scenario())


def test_cleanup_guild_playback_and_graceful_shutdown(music_cog, mock_bot):
    async def scenario():
        player_task = asyncio.create_task(asyncio.sleep(10))
        inactivity_task = asyncio.create_task(asyncio.sleep(10))
        np_msg = MagicMock()
        np_msg.delete = AsyncMock()
        chan = make_text_channel()

        music_cog.player_tasks[1] = player_task
        music_cog.inactivity_tasks[1] = inactivity_task
        music_cog._ensure_queue(1).append(sample_track())
        music_cog.text_channels[1] = chan
        music_cog.auto_paused[1] = True
        music_cog.current_track[1] = sample_track()
        music_cog.track_started_at[1] = 1.0
        music_cog.track_paused_at[1] = 2.0
        music_cog.track_paused_total[1] = 0.5
        music_cog._push_history(1, sample_track())
        music_cog.skip_history_once.add(1)
        music_cog.skip_track_loop_once.add(1)
        music_cog.seen_video_ids[1] = {"abc"}
        music_cog.now_playing_msgs[1] = np_msg

        vc = make_voice_client(guild=make_guild(guild_id=1))
        mock_bot.voice_clients = [vc]

        await music_cog.graceful_shutdown()
        await asyncio.sleep(0)

        chan.send.assert_awaited_once()
        vc.disconnect.assert_awaited_once_with(force=True)
        assert player_task.cancelled()
        assert inactivity_task.cancelled()
        assert 1 not in music_cog.queues
        assert 1 not in music_cog.current_track
        assert 1 not in music_cog.history
        np_msg.delete.assert_awaited_once()

    asyncio.run(scenario())


def test_ensure_voice_connection_paths(music_cog):
    async def scenario():
        i_no_vc = make_interaction(user=make_member(voice_channel=None))
        assert await music_cog.ensure_voice_connection(i_no_vc) is None
        assert "need to be in a voice channel" in i_no_vc.followup.send.call_args.args[0]

        chan1 = make_voice_channel(name="Room 1")
        new_vc = make_voice_client(channel=chan1)
        chan1.connect = AsyncMock(return_value=new_vc)
        g1 = make_guild(voice_client=None)
        i_connect = make_interaction(guild=g1, user=make_member(user_id=77, voice_channel=chan1))

        with patch.object(music_cog, "startup", AsyncMock()) as mock_startup:
            res = await music_cog.ensure_voice_connection(i_connect)
        assert res is new_vc
        mock_startup.assert_awaited_once_with(new_vc, user_id=77)

        same_vc = make_voice_client(channel=chan1)
        g2 = make_guild(voice_client=same_vc)
        i_same = make_interaction(guild=g2, user=make_member(voice_channel=chan1))
        assert await music_cog.ensure_voice_connection(i_same) is same_vc

        chan2 = make_voice_channel(name="Room 2", members=[make_member(bot=False)])
        busy_vc = make_voice_client(channel=chan2, playing=True)
        g3 = make_guild(voice_client=busy_vc)
        i_busy = make_interaction(guild=g3, user=make_member(voice_channel=chan1))
        assert await music_cog.ensure_voice_connection(i_busy) is None
        assert "currently playing in **Room 2**" in i_busy.followup.send.call_args.args[0]

        chan_empty = make_voice_channel(name="Empty", members=[make_member(bot=True)])
        idle_vc = make_voice_client(channel=chan_empty, playing=True)
        g4 = make_guild(voice_client=idle_vc)
        i_move = make_interaction(guild=g4, user=make_member(voice_channel=chan1))
        assert await music_cog.ensure_voice_connection(i_move) is idle_vc
        idle_vc.move_to.assert_awaited_once_with(chan1)

    asyncio.run(scenario())


def test_enqueue_from_input_and_enqueue_resolved_tracks(music_cog):
    async def scenario():
        guild = make_guild(guild_id=10, voice_client=make_voice_client())
        chan = make_text_channel()
        user = make_member(user_id=50, name="alice", display_name="Alice", voice_channel=make_voice_channel())
        guild.voice_client.channel = user.voice.channel

        with (
            patch.object(music_cog, "start_player_task_if_needed", AsyncMock()),
            patch.object(music_cog, "check_inactivity_and_schedule", AsyncMock()),
        ):
            # Spotify URL + single track
            i1 = make_interaction(guild=guild, user=user, channel=chan)
            sp_track = sample_track(id="", title="Artist - Song", webpage_url="ytsearch:Artist Song")
            with patch("bot.cogs.music.resolve_spotify_url", AsyncMock(return_value=[sp_track])) as mock_sp:
                await music_cog.play.callback(music_cog, i1, "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT")
            mock_sp.assert_awaited_once()
            assert len(music_cog._ensure_queue(10)) == 1

            # playnext with multi-track (>10 tracks)
            i2 = make_interaction(guild=guild, user=user, channel=chan)
            many = [sample_track(id=f"m{idx}", title=f"Track {idx}") for idx in range(12)]
            with patch("bot.cogs.music.extract_tracks_from_url", AsyncMock(return_value=many)):
                await music_cog.playnext.callback(music_cog, i2, "https://www.youtube.com/playlist?list=PL1")
            snap = music_cog._ensure_queue(10).snapshot()
            assert snap[0]["id"] == "m0"
            assert snap[11]["id"] == "m11"
            assert snap[12]["title"] == "Artist - Song"
            assert "...and 2 more" in i2.followup.send.call_args.args[0]

            # Search query path
            i3 = make_interaction(guild=guild, user=user, channel=chan)
            with patch(
                "bot.cogs.music.extract_tracks_from_url",
                AsyncMock(return_value=[sample_track(id="q1", title="Queried")]),
            ) as mock_ext:
                await music_cog._enqueue_from_input(i3, "chill beats", play_next=False)
            mock_ext.assert_awaited_once_with("ytsearch:chill beats")

            # Error paths for URL and search query
            i4 = make_interaction(guild=guild, user=user, channel=chan)
            with patch("bot.cogs.music.extract_tracks_from_url", AsyncMock(side_effect=RuntimeError("bad url"))):
                await music_cog._enqueue_from_input(i4, "https://youtu.be/bad")
            assert "Failed to retrieve info for: https://youtu.be/bad" in i4.followup.send.call_args.args[0]

            i5 = make_interaction(guild=guild, user=user, channel=chan)
            with patch("bot.cogs.music.extract_tracks_from_url", AsyncMock(side_effect=RuntimeError("bad search"))):
                await music_cog._enqueue_from_input(i5, "broken query")
            assert "Failed to retrieve info for search query" in i5.followup.send.call_args.args[0]

    asyncio.run(scenario())


def test_search_nowplaying_and_queue_commands(music_cog):
    async def scenario():
        guild = make_guild(guild_id=1)

        # /search error, empty, success
        i_err = make_interaction(guild=guild)
        with patch("bot.cogs.music.search_youtube", AsyncMock(side_effect=RuntimeError("fail"))):
            await music_cog.search.callback(music_cog, i_err, "lofi")
        assert "Failed to search YouTube" in i_err.followup.send.call_args.args[0]

        i_empty = make_interaction(guild=guild)
        with patch("bot.cogs.music.search_youtube", AsyncMock(return_value=[])):
            await music_cog.search.callback(music_cog, i_empty, "lofi")
        assert "No results found" in i_empty.followup.send.call_args.args[0]

        i_ok = make_interaction(guild=guild)
        with patch(
            "bot.cogs.music.search_youtube",
            AsyncMock(return_value=[sample_track(id="1", title="Found Song", uploader="Ch")]),
        ):
            await music_cog.search.callback(music_cog, i_ok, "lofi")
        assert "Found Song" in i_ok.followup.send.call_args.kwargs["embed"].description

        # /nowplaying empty vs playing
        i_np_empty = make_interaction(guild=guild)
        await music_cog.nowplaying.callback(music_cog, i_np_empty)
        assert "Nothing is currently playing" in i_np_empty.response.send_message.call_args.args[0]

        music_cog.current_track[1] = sample_track(title="NP Track")
        i_np = make_interaction(guild=guild)
        await music_cog.nowplaying.callback(music_cog, i_np)
        assert isinstance(i_np.response.send_message.call_args.kwargs["view"], NowPlayingView)

        # /queue empty, single page, multi-page
        music_cog.current_track.pop(1)
        i_q_empty = make_interaction(guild=guild)
        await music_cog.show_queue.callback(music_cog, i_q_empty)
        assert "currently empty" in i_q_empty.response.send_message.call_args.args[0]

        q = music_cog._ensure_queue(1)
        q.append(sample_track(title="Single"))
        i_q_single = make_interaction(guild=guild)
        await music_cog.show_queue.callback(music_cog, i_q_single)
        assert "view" not in i_q_single.response.send_message.call_args.kwargs

        for idx in range(12):
            q.append(sample_track(id=str(idx), title=f"Song {idx}"))
        i_q_multi = make_interaction(guild=guild)
        await music_cog.show_queue.callback(music_cog, i_q_multi)
        assert isinstance(i_q_multi.response.send_message.call_args.kwargs["view"], QueuePaginationView)

    asyncio.run(scenario())


def test_playback_control_commands(music_cog):
    async def scenario():
        vc = make_voice_client(playing=True, paused=False)
        raw_audio = MagicMock(spec=discord.AudioSource)
        raw_audio.is_opus.return_value = False
        vc.source = discord.PCMVolumeTransformer(raw_audio, volume=1.0)
        guild = make_guild(guild_id=1, voice_client=vc)

        # /pause & /resume
        i_pause = make_interaction(guild=guild)
        await music_cog.pause.callback(music_cog, i_pause)
        vc.pause.assert_called_once()
        assert 1 in music_cog.track_paused_at

        vc.is_playing.return_value = False
        vc.is_paused.return_value = True
        i_resume = make_interaction(guild=guild)
        await music_cog.resume.callback(music_cog, i_resume)
        vc.resume.assert_called_once()
        assert 1 not in music_cog.track_paused_at

        # /pause & /resume when inactive
        vc.is_paused.return_value = False
        i_no_pause = make_interaction(guild=guild)
        await music_cog.pause.callback(music_cog, i_no_pause)
        assert i_no_pause.response.send_message.call_args.kwargs["ephemeral"] is True

        i_no_resume = make_interaction(guild=guild)
        await music_cog.resume.callback(music_cog, i_no_resume)
        assert i_no_resume.response.send_message.call_args.kwargs["ephemeral"] is True

        # /volume get and set
        i_vol_get = make_interaction(guild=guild)
        await music_cog.volume.callback(music_cog, i_vol_get, None)
        assert "100%" in i_vol_get.response.send_message.call_args.args[0]

        i_vol_set = make_interaction(guild=guild)
        await music_cog.volume.callback(music_cog, i_vol_set, 50)
        assert music_cog.volumes[1] == 0.5
        assert vc.source.volume == 0.5

        # /skip
        vc.is_playing.return_value = True
        i_skip = make_interaction(guild=guild)
        await music_cog.skip.callback(music_cog, i_skip)
        assert 1 in music_cog.skip_track_loop_once
        vc.stop.assert_called_once()

        # /back (playing -> pushes current + prev, sets flags, stops)
        music_cog.current_track[1] = sample_track(id="cur", title="Current")
        music_cog._push_history(1, sample_track(id="prev", title="Previous"))
        i_back = make_interaction(guild=guild)
        await music_cog.back.callback(music_cog, i_back)
        assert [t["id"] for t in music_cog._ensure_queue(1).snapshot()[:2]] == ["prev", "cur"]
        assert 1 in music_cog.skip_history_once

        # /back idle & empty history
        music_cog._ensure_queue(1).clear()
        vc.is_playing.return_value = False
        vc.is_paused.return_value = False
        music_cog._push_history(1, sample_track(id="prev2", title="Prev Idle"))
        i_back_idle = make_interaction(guild=guild)
        with patch.object(music_cog, "start_player_task_if_needed", AsyncMock()) as mock_start:
            await music_cog.back.callback(music_cog, i_back_idle)
        mock_start.assert_awaited_once()
        assert music_cog._ensure_queue(1).peek()["id"] == "prev2"

        i_back_empty = make_interaction(guild=guild)
        await music_cog.back.callback(music_cog, i_back_empty)
        assert "no previous track" in i_back_empty.response.send_message.call_args.args[0]

        # /replay playing & idle
        music_cog._ensure_queue(1).clear()
        vc.is_playing.return_value = True
        music_cog.current_track[1] = sample_track(id="rep", title="Replay Me")
        i_rep_play = make_interaction(guild=guild)
        await music_cog.replay.callback(music_cog, i_rep_play)
        assert music_cog._ensure_queue(1).peek()["id"] == "rep"

        music_cog._ensure_queue(1).clear()
        vc.is_playing.return_value = False
        music_cog._push_history(1, sample_track(id="last", title="Last Played"))
        i_rep_idle = make_interaction(guild=guild)
        with patch.object(music_cog, "start_player_task_if_needed", AsyncMock()) as mock_start:
            await music_cog.replay.callback(music_cog, i_rep_idle)
        mock_start.assert_awaited_once()
        assert music_cog._ensure_queue(1).peek()["id"] == "last"

        # /leave: regular user, creator "mossv", and disconnected
        i_leave = make_interaction(guild=guild, user=make_member(name="alice"))
        with patch.object(music_cog, "cleanup_guild_playback", AsyncMock()) as mock_clean:
            await music_cog.leave.callback(music_cog, i_leave)
        vc.disconnect.assert_awaited_once()
        mock_clean.assert_awaited_once_with(1)
        assert "alice Onii Sama" in i_leave.response.send_message.call_args.args[0]

        i_creator = make_interaction(guild=guild, user=make_member(name="mossv"))
        with patch.object(music_cog, "cleanup_guild_playback", AsyncMock()):
            await music_cog.leave.callback(music_cog, i_creator)
        assert "My Creator" in i_creator.response.send_message.call_args.args[0]

        guild_no_vc = make_guild(guild_id=1, voice_client=None)
        i_leave_none = make_interaction(guild=guild_no_vc)
        await music_cog.leave.callback(music_cog, i_leave_none)
        assert i_leave_none.response.send_message.call_args.kwargs["ephemeral"] is True

    asyncio.run(scenario())


def test_queue_manipulation_and_mode_commands(music_cog):
    async def scenario():
        guild = make_guild(guild_id=5)
        q = music_cog._ensure_queue(5)

        # /shuffle too short vs enough
        q.append(sample_track(id="1", title="One"))
        i_shuf_short = make_interaction(guild=guild)
        await music_cog.shuffle.callback(music_cog, i_shuf_short)
        assert "at least 2" in i_shuf_short.response.send_message.call_args.args[0]

        q.append(sample_track(id="2", title="Two"))
        q.append(sample_track(id="3", title="Three"))
        i_shuf = make_interaction(guild=guild)
        await music_cog.shuffle.callback(music_cog, i_shuf)
        assert "Shuffled **3**" in i_shuf.response.send_message.call_args.args[0]

        # /loop get and set
        i_loop_get = make_interaction(guild=guild)
        await music_cog.loop.callback(music_cog, i_loop_get, None)
        assert "off" in i_loop_get.response.send_message.call_args.args[0]

        choice = MagicMock()
        choice.value = "queue"
        i_loop_set = make_interaction(guild=guild)
        await music_cog.loop.callback(music_cog, i_loop_set, choice)
        assert music_cog.loop_modes[5] == LoopMode.QUEUE

        # /autoplay toggle
        i_ap1 = make_interaction(guild=guild)
        await music_cog.autoplay.callback(music_cog, i_ap1)
        assert music_cog.autoplay_enabled[5] is True
        i_ap2 = make_interaction(guild=guild)
        await music_cog.autoplay.callback(music_cog, i_ap2)
        assert music_cog.autoplay_enabled[5] is False

        # /remove valid and invalid
        q.clear()
        q.append(sample_track(id="a", title="A"))
        q.append(sample_track(id="b", title="B"))
        q.append(sample_track(id="c", title="C"))

        i_rem_bad = make_interaction(guild=guild)
        await music_cog.remove_track.callback(music_cog, i_rem_bad, 0)
        assert i_rem_bad.response.send_message.call_args.kwargs["ephemeral"] is True

        i_rem = make_interaction(guild=guild)
        await music_cog.remove_track.callback(music_cog, i_rem, 2)
        assert [t["id"] for t in q.snapshot()] == ["a", "c"]

        # /move invalid and valid
        i_move_bad = make_interaction(guild=guild)
        await music_cog.move_track.callback(music_cog, i_move_bad, 1, 5)
        assert i_move_bad.response.send_message.call_args.kwargs["ephemeral"] is True

        i_move = make_interaction(guild=guild)
        await music_cog.move_track.callback(music_cog, i_move, 2, 1)
        assert [t["id"] for t in q.snapshot()] == ["c", "a"]

        # /clear populated and empty
        i_clear = make_interaction(guild=guild)
        await music_cog.clear_queue.callback(music_cog, i_clear)
        assert len(q) == 0
        assert "Cleared 2" in i_clear.response.send_message.call_args.args[0]

        i_clear_empty = make_interaction(guild=guild)
        await music_cog.clear_queue.callback(music_cog, i_clear_empty)
        assert "already empty" in i_clear_empty.response.send_message.call_args.args[0]

    asyncio.run(scenario())


def test_now_playing_button_handlers(music_cog, mock_bot):
    async def scenario():
        vc = make_voice_client(playing=True, paused=False)
        guild = make_guild(guild_id=1, voice_client=vc)
        mock_bot._guild_map[1] = guild
        music_cog.current_track[1] = sample_track(title="Active")
        view = NowPlayingView(music_cog, guild_id=1)

        # Pause then resume
        i_pr = make_interaction(guild=guild)
        await music_cog.handle_pause_resume_button(i_pr, view)
        vc.pause.assert_called_once()
        i_pr.response.edit_message.assert_awaited_once()

        vc.is_playing.return_value = False
        vc.is_paused.return_value = True
        i_pr2 = make_interaction(guild=guild)
        await music_cog.handle_pause_resume_button(i_pr2, view)
        vc.resume.assert_called_once()

        # Loop cycle: off -> track -> queue -> off
        for expected in (LoopMode.TRACK, LoopMode.QUEUE, LoopMode.OFF):
            i_loop = make_interaction(guild=guild)
            await music_cog.handle_loop_button(i_loop, view)
            assert music_cog.loop_modes[1] == expected

        # Shuffle
        i_shuf_fail = make_interaction(guild=guild)
        await music_cog.handle_shuffle_button(i_shuf_fail, view)
        assert i_shuf_fail.response.send_message.call_args.kwargs["ephemeral"] is True

        music_cog._ensure_queue(1).append(sample_track(id="1"))
        music_cog._ensure_queue(1).append(sample_track(id="2"))
        i_shuf_ok = make_interaction(guild=guild)
        await music_cog.handle_shuffle_button(i_shuf_ok, view)
        i_shuf_ok.response.edit_message.assert_awaited_once()

        # Autoplay
        i_ap = make_interaction(guild=guild)
        await music_cog.handle_autoplay_button(i_ap, view)
        assert music_cog.autoplay_enabled[1] is True

        # Skip
        vc.is_playing.return_value = True
        vc.is_paused.return_value = False
        i_skip = make_interaction(guild=guild)
        await music_cog.handle_skip_button(i_skip)
        vc.stop.assert_called_once()

        # Back
        music_cog._push_history(1, sample_track(id="prev", title="Prev"))
        i_back = make_interaction(guild=guild)
        await music_cog.handle_back_button(i_back)
        assert music_cog._ensure_queue(1).peek()["id"] == "prev"

        # Leave
        i_leave = make_interaction(guild=guild)
        with patch.object(music_cog, "cleanup_guild_playback", AsyncMock()) as mock_clean:
            await music_cog.handle_leave_button(i_leave)
        vc.disconnect.assert_awaited_once()
        mock_clean.assert_awaited_once_with(1)

    asyncio.run(scenario())


def test_inactivity_and_voice_state_update(music_cog, mock_bot):
    async def scenario():
        bot_member = mock_bot.user
        human = make_member(user_id=200, bot=False)
        vc_channel = make_voice_channel(members=[bot_member])
        vc = make_voice_client(channel=vc_channel, playing=True, paused=False)
        text_chan = make_text_channel()
        guild = make_guild(guild_id=11, voice_client=vc, text_channels=[text_chan])
        bot_member.guild = guild
        human.guild = guild

        # Bot disconnected triggers cleanup
        before = MagicMock(channel=vc_channel)
        after = MagicMock(channel=None)
        with patch.object(music_cog, "cleanup_guild_playback", AsyncMock()) as mock_clean:
            await music_cog.on_voice_state_update(bot_member, before, after)
        mock_clean.assert_awaited_once_with(11)

        # Last human leaves -> auto-pauses and schedules timeout
        sleep_gate = asyncio.Event()
        real_sleep = asyncio.sleep

        async def fake_sleep(seconds):
            if seconds == 0:
                await real_sleep(0)
                return
            await sleep_gate.wait()

        with patch("bot.cogs.music.asyncio.sleep", side_effect=fake_sleep):
            await music_cog.on_voice_state_update(human, MagicMock(channel=vc_channel), MagicMock(channel=None))
            vc.pause.assert_called_once()
            assert music_cog.auto_paused[11] is True
            assert 11 in music_cog.inactivity_tasks

            # Human rejoins -> cancels timeout and resumes
            vc_channel.members = [bot_member, human]
            vc.is_playing.return_value = False
            vc.is_paused.return_value = True
            await music_cog.check_inactivity_and_schedule(guild, text_chan)
            await asyncio.sleep(0)
            vc.resume.assert_called_once()
            assert 11 not in music_cog.inactivity_tasks

        # Timeout fires when still empty -> sends message, disconnects, cleans up
        vc_channel.members = [bot_member]
        vc.is_playing.return_value = True
        vc.is_paused.return_value = False
        with (
            patch("bot.cogs.music.asyncio.sleep", AsyncMock()),
            patch.object(music_cog, "cleanup_guild_playback", AsyncMock()) as mock_clean2,
        ):
            await music_cog.check_inactivity_and_schedule(guild, text_chan)
            task = music_cog.inactivity_tasks[11]
            await task
        text_chan.send.assert_awaited()
        vc.disconnect.assert_awaited_once()
        mock_clean2.assert_awaited_once_with(11)

    asyncio.run(scenario())


def test_startup_custom_intro_and_random_fallback(tmp_path, monkeypatch, music_cog, stats_db):
    async def scenario():
        clips_dir = tmp_path / "voicelines"
        clips_dir.mkdir()
        for name in ("1.m4a", "2.m4a", "3.m4a", "special.m4a", "custom.m4a"):
            (clips_dir / name).write_bytes(b"audio")
        monkeypatch.setattr("bot.cogs.music.VOICELINES_DIR", clips_dir)

        vc = make_voice_client(guild=make_guild(guild_id=1))
        stats_db.set_user_intro(1, 42, "custom.m4a")

        with patch.object(music_cog, "play_local_clip", AsyncMock()) as mock_play:
            await music_cog.startup(vc, user_id=42)
        mock_play.assert_awaited_once_with(vc, clips_dir / "custom.m4a")

        with (
            patch("bot.cogs.music.random.choices", return_value=[clips_dir / "2.m4a"]),
            patch.object(music_cog, "play_local_clip", AsyncMock()) as mock_play2,
        ):
            await music_cog.startup(vc, user_id=999)
        mock_play2.assert_awaited_once_with(vc, Path(clips_dir / "2.m4a"))

    asyncio.run(scenario())


def test_player_loop_playback_loop_modes_prefetch_and_autoplay(music_cog, stats_db):
    async def scenario():
        vc = make_voice_client()
        loop = asyncio.get_running_loop()

        def instant_play(source, after=None):
            vc.source = source
            if after:
                loop.call_soon(after, None)

        vc.play.side_effect = instant_play
        text_chan = make_text_channel()
        guild = make_guild(guild_id=1, voice_client=vc)

        q = music_cog._ensure_queue(1)
        # Track 1: lazy metadata enriched from get_fresh_stream_url
        q.append(
            {
                "id": "",
                "title": "Lazy Track",
                "duration": 0,
                "webpage_url": "ytsearch:Lazy Track",
                "thumbnail": None,
                "requested_by": "Alice",
                "requested_by_id": 10,
            }
        )
        # Track 2: fresh prefetched URL reused
        q.append(
            {
                "id": "t2",
                "title": "Prefetched Track",
                "duration": 120,
                "webpage_url": "https://youtu.be/t2",
                "thumbnail": None,
                "requested_by": "Bob",
                "requested_by_id": 20,
                "_prefetched_url": "https://cdn.example/prefetched.m4a",
                "_prefetched_meta": {},
                "_prefetched_at": time.monotonic(),
            }
        )

        music_cog.autoplay_enabled[1] = True
        related_track = sample_track(id="rel1", title="Autoplay Hit", duration=180)
        autoplay_done = asyncio.Event()

        async def fake_related(vid, seen):
            if vid == "t2":
                autoplay_done.set()
                return related_track
            return None

        # Stop autoplay loop cleanly after autoplay track plays by disabling autoplay once rel1 plays
        call_count = {"n": 0}

        async def fake_stream(target):
            call_count["n"] += 1
            if target == "https://www.youtube.com/watch?v=rel1":
                music_cog.autoplay_enabled[1] = False
                autoplay_done.set()
            return "https://cdn.example/stream.m4a", {
                "id": "t1",
                "duration": 210,
                "title": "Lazy Track",
                "webpage_url": "https://www.youtube.com/watch?v=t1",
                "thumbnail": "https://img/t1.jpg",
            }

        fake_audio = MagicMock(spec=discord.AudioSource)
        fake_audio.is_opus.return_value = False
        with (
            patch("bot.cogs.music.get_fresh_stream_url", side_effect=fake_stream),
            patch("bot.cogs.music.get_related_track", side_effect=fake_related),
            patch("bot.cogs.music.discord.FFmpegPCMAudio", return_value=fake_audio),
        ):
            await music_cog.start_player_task_if_needed(guild, text_chan)
            await asyncio.wait_for(autoplay_done.wait(), timeout=2.0)
            # Let the autoplay track finish playing
            for _ in range(20):
                await asyncio.sleep(0.01)
                if not q and 1 not in music_cog.current_track:
                    break
            await music_cog.cleanup_guild_playback(1)
            await asyncio.sleep(0)

        top = stats_db.get_top_tracks(1, limit=10)
        titles = {row[0] for row in top}
        assert {"Lazy Track", "Prefetched Track", "Autoplay Hit"}.issubset(titles)

    asyncio.run(scenario())


def test_player_loop_track_and_queue_loop_and_stream_error(music_cog):
    async def scenario():
        vc = make_voice_client()
        loop = asyncio.get_running_loop()
        vc.play.side_effect = lambda source, after=None: loop.call_soon(after, None) if after else None
        text_chan = make_text_channel()
        guild = make_guild(guild_id=2, voice_client=vc)

        q = music_cog._ensure_queue(2)
        q.append(sample_track(id="err", title="Broken Track"))
        q.append(sample_track(id="ok", title="Good Track"))
        music_cog.loop_modes[2] = LoopMode.TRACK

        played_targets = []
        finished = asyncio.Event()

        async def fake_stream(target):
            played_targets.append(target)
            if "err" in target:
                raise RuntimeError("no stream")
            if len(played_targets) >= 3:
                # Disable track loop on second play of "Good Track"
                music_cog.skip_track_loop_once.add(2)
                finished.set()
            return "https://cdn.example/good.m4a", sample_track(id="ok")

        fake_audio = MagicMock(spec=discord.AudioSource)
        fake_audio.is_opus.return_value = False
        with (
            patch("bot.cogs.music.get_fresh_stream_url", side_effect=fake_stream),
            patch("bot.cogs.music.discord.FFmpegPCMAudio", return_value=fake_audio),
        ):
            await music_cog.start_player_task_if_needed(guild, text_chan)
            await asyncio.wait_for(finished.wait(), timeout=2.0)
            await asyncio.sleep(0.02)
            await music_cog.cleanup_guild_playback(2)
            await asyncio.sleep(0)

        assert any(
            "Could not retrieve stream" in (c.kwargs.get("content") or (c.args[0] if c.args else ""))
            for c in text_chan.send.call_args_list
        )
        assert played_targets.count("https://www.youtube.com/watch?v=ok") == 2

    asyncio.run(scenario())


def test_player_loop_queue_mode_and_play_local_clip(tmp_path, music_cog):
    async def scenario():
        vc = make_voice_client()
        loop = asyncio.get_running_loop()
        vc.play.side_effect = lambda source, after=None: loop.call_soon(after, None) if after else None
        text_chan = make_text_channel()
        guild = make_guild(guild_id=3, voice_client=vc)

        fake_audio = MagicMock(spec=discord.AudioSource)
        fake_audio.is_opus.return_value = False
        clip_path = tmp_path / "clip.m4a"
        clip_path.write_bytes(b"audio")
        with patch("bot.cogs.music.discord.FFmpegPCMAudio", return_value=fake_audio):
            await music_cog.play_local_clip(vc, clip_path)
        vc.play.assert_called_once()

        q = music_cog._ensure_queue(3)
        q.append(sample_track(id="q1", title="Queue 1"))
        q.append(sample_track(id="q2", title="Queue 2"))
        music_cog.loop_modes[3] = LoopMode.QUEUE

        seen_targets = []
        done = asyncio.Event()

        async def fake_stream(target):
            seen_targets.append(target)
            if len(seen_targets) >= 3:
                music_cog.loop_modes[3] = LoopMode.OFF
                done.set()
            return "https://cdn.example/q.m4a", sample_track(id="q1")

        with (
            patch("bot.cogs.music.get_fresh_stream_url", side_effect=fake_stream),
            patch("bot.cogs.music.discord.FFmpegPCMAudio", return_value=fake_audio),
        ):
            await music_cog.start_player_task_if_needed(guild, text_chan)
            await asyncio.wait_for(done.wait(), timeout=2.0)
            await asyncio.sleep(0.02)
            await music_cog.cleanup_guild_playback(3)
            await asyncio.sleep(0)

        assert seen_targets[:3] == [
            "https://www.youtube.com/watch?v=q1",
            "https://www.youtube.com/watch?v=q2",
            "https://www.youtube.com/watch?v=q1",
        ]

    asyncio.run(scenario())


def test_music_cog_setup(mock_bot):
    asyncio.run(setup(mock_bot))
    mock_bot.add_cog.assert_awaited_once()
    added_cog = mock_bot.add_cog.call_args.args[0]
    assert isinstance(added_cog, MusicCog)
