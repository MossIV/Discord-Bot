import asyncio
import importlib.metadata
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
import requests

from bot.cogs.fun import (
    FunCog,
    _list_voicelines,
    get_dad,
    get_meme,
    get_yeah_nah,
    setup,
)
from tests.conftest import (
    make_guild,
    make_interaction,
    make_member,
    make_voice_channel,
    make_voice_client,
)


def test_http_fetch_helpers_success_and_errors():
    meme_resp = MagicMock()
    meme_resp.json.return_value = {"url": "https://img.example/meme.png"}
    with patch("bot.cogs.fun.requests.get", return_value=meme_resp):
        assert asyncio.run(get_meme()) == "https://img.example/meme.png"

    bad_meme = MagicMock()
    bad_meme.json.return_value = {"title": "no url"}
    with patch("bot.cogs.fun.requests.get", return_value=bad_meme):
        with pytest.raises(ValueError):
            asyncio.run(get_meme())

    dad_resp = MagicMock()
    dad_resp.json.return_value = {"joke": "I used to hate facial hair, then it grew on me."}
    with patch("bot.cogs.fun.requests.get", return_value=dad_resp):
        assert "grew on me" in asyncio.run(get_dad())

    bad_dad = MagicMock()
    bad_dad.json.return_value = {}
    with patch("bot.cogs.fun.requests.get", return_value=bad_dad):
        with pytest.raises(ValueError):
            asyncio.run(get_dad())

    yn_resp = MagicMock()
    yn_resp.json.return_value = {"answer": "yes", "image": "https://yesno.wtf/assets/yes.gif"}
    with patch("bot.cogs.fun.requests.get", return_value=yn_resp):
        assert asyncio.run(get_yeah_nah()) == ["yes", "https://yesno.wtf/assets/yes.gif"]

    bad_yn = MagicMock()
    bad_yn.json.return_value = {"answer": "yes"}
    with patch("bot.cogs.fun.requests.get", return_value=bad_yn):
        with pytest.raises(ValueError):
            asyncio.run(get_yeah_nah())

    err_resp = MagicMock()
    err_resp.raise_for_status.side_effect = requests.HTTPError("500")
    with patch("bot.cogs.fun.requests.get", return_value=err_resp):
        with pytest.raises(requests.HTTPError):
            asyncio.run(get_meme())


def test_list_voicelines_and_autocomplete(tmp_path, monkeypatch, fun_cog):
    missing = tmp_path / "missing"
    monkeypatch.setattr("bot.cogs.fun.VOICELINES_DIR", missing)
    assert _list_voicelines() == []

    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    (clips_dir / "z_clip.mp3").write_bytes(b"1")
    (clips_dir / "a_clip.m4a").write_bytes(b"2")
    (clips_dir / "readme.txt").write_text("ignore")
    (clips_dir / "subdir.mp3").mkdir()
    monkeypatch.setattr("bot.cogs.fun.VOICELINES_DIR", clips_dir)

    assert _list_voicelines() == ["a_clip.m4a", "z_clip.mp3"]

    interaction = make_interaction()
    clip_choices = asyncio.run(fun_cog._clip_autocomplete(interaction, "Z_"))
    assert [c.value for c in clip_choices] == ["z_clip.mp3"]

    intro_choices = asyncio.run(fun_cog._intro_autocomplete(interaction, ""))
    assert [c.value for c in intro_choices] == ["default", "a_clip.m4a", "z_clip.mp3"]

    # Verify 25-item cap
    for i in range(30):
        (clips_dir / f"extra_{i:02d}.wav").write_bytes(b"x")
    capped = asyncio.run(fun_cog._clip_autocomplete(interaction, "extra"))
    assert len(capped) == 25


def test_fun_simple_commands(fun_cog):
    async def scenario():
        i1 = make_interaction()
        await fun_cog.ping.callback(fun_cog, i1)
        i1.response.send_message.assert_awaited_once_with("pong!")

        with patch("bot.cogs.fun.get_meme", AsyncMock(return_value="https://meme.test/1.jpg")):
            i2 = make_interaction()
            await fun_cog.meme.callback(fun_cog, i2)
            i2.response.defer.assert_awaited_once()
            i2.followup.send.assert_awaited_once_with("https://meme.test/1.jpg")

        with patch("bot.cogs.fun.get_meme", AsyncMock(side_effect=RuntimeError("boom"))):
            i3 = make_interaction()
            await fun_cog.meme.callback(fun_cog, i3)
            assert "couldn't fetch a meme" in i3.followup.send.call_args.args[0]

        with patch("bot.cogs.fun.get_dad", AsyncMock(return_value="Dad joke!")):
            i4 = make_interaction()
            await fun_cog.dadjoke.callback(fun_cog, i4)
            i4.followup.send.assert_awaited_once_with("Dad joke!")

        with patch("bot.cogs.fun.get_dad", AsyncMock(side_effect=RuntimeError("boom"))):
            i5 = make_interaction()
            await fun_cog.dadjoke.callback(fun_cog, i5)
            assert "couldn't fetch a dad joke" in i5.followup.send.call_args.args[0]

        with patch("bot.cogs.fun.get_yeah_nah", AsyncMock(return_value=["no", "https://gif"])):
            i6 = make_interaction()
            await fun_cog.yayornay.callback(fun_cog, i6)
            assert i6.followup.send.await_count == 2

        with patch("bot.cogs.fun.get_yeah_nah", AsyncMock(side_effect=RuntimeError("boom"))):
            i7 = make_interaction()
            await fun_cog.yayornay.callback(fun_cog, i7)
            assert "couldn't fetch an answer" in i7.followup.send.call_args.args[0]

    asyncio.run(scenario())


def test_status_command_variants(fun_cog, mock_bot):
    async def scenario():
        guild = make_guild(guild_id=1)
        music_cog = MagicMock()
        music_cog.current_track = {1: {"title": "Active Song"}}
        mock_bot._cog_map["MusicCog"] = music_cog
        mock_bot.voice_clients = [MagicMock()]
        mock_bot.latency = 0.052

        i1 = make_interaction(guild=guild)
        with patch("bot.cogs.fun.importlib.metadata.version", return_value="0.1.6"):
            await fun_cog.status.callback(fun_cog, i1)

        embed = i1.response.send_message.call_args.kwargs["embed"]
        assert isinstance(embed, discord.Embed)
        fields = {f.name: f.value for f in embed.fields}
        assert fields["Ping"] == "52 ms"
        assert fields["Voice Connections"] == "1"
        assert "0.1.6" in fields["Versions"]
        assert fields["Now Playing"] == "Active Song"

        mock_bot.latency = float("nan")
        mock_bot._cog_map.pop("MusicCog", None)
        i2 = make_interaction(guild=guild)
        with patch(
            "bot.cogs.fun.importlib.metadata.version",
            side_effect=importlib.metadata.PackageNotFoundError("davey"),
        ):
            await fun_cog.status.callback(fun_cog, i2)

        embed2 = i2.response.send_message.call_args.kwargs["embed"]
        fields2 = {f.name: f.value for f in embed2.fields}
        assert fields2["Ping"] == "N/A"
        assert "not installed" in fields2["Versions"]
        assert "Now Playing" not in fields2

    asyncio.run(scenario())


def test_voiceline_command(tmp_path, monkeypatch, fun_cog, mock_bot):
    async def scenario():
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        monkeypatch.setattr("bot.cogs.fun.VOICELINES_DIR", empty_dir)
        i_empty = make_interaction()
        await fun_cog.voiceline.callback(fun_cog, i_empty, None)
        assert i_empty.response.send_message.call_args.kwargs["ephemeral"] is True
        assert "No voiceline clips" in i_empty.response.send_message.call_args.args[0]

        clips_dir = tmp_path / "clips"
        clips_dir.mkdir()
        (clips_dir / "1.m4a").write_bytes(b"audio")
        (clips_dir / "special.m4a").write_bytes(b"audio")
        monkeypatch.setattr("bot.cogs.fun.VOICELINES_DIR", clips_dir)

        i_list = make_interaction()
        await fun_cog.voiceline.callback(fun_cog, i_list, None)
        assert "1.m4a" in i_list.response.send_message.call_args.args[0]

        i_unknown = make_interaction()
        await fun_cog.voiceline.callback(fun_cog, i_unknown, "nope.m4a")
        assert "Unknown clip" in i_unknown.response.send_message.call_args.args[0]

        i_no_vc = make_interaction(user=make_member(voice_channel=None))
        await fun_cog.voiceline.callback(fun_cog, i_no_vc, "1.m4a")
        assert "need to be in a voice channel" in i_no_vc.response.send_message.call_args.args[0]

        vc_chan = make_voice_channel()
        i_no_cog = make_interaction(user=make_member(voice_channel=vc_chan))
        await fun_cog.voiceline.callback(fun_cog, i_no_cog, "1.m4a")
        assert "Music module is unavailable" in i_no_cog.response.send_message.call_args.args[0]

        music_cog = MagicMock()
        music_cog.play_local_clip = AsyncMock()
        music_cog.check_inactivity_and_schedule = AsyncMock()
        mock_bot._cog_map["MusicCog"] = music_cog

        busy_vc = make_voice_client(channel=vc_chan, playing=True)
        busy_guild = make_guild(voice_client=busy_vc)
        i_busy = make_interaction(guild=busy_guild, user=make_member(voice_channel=vc_chan))
        await fun_cog.voiceline.callback(fun_cog, i_busy, "1.m4a")
        assert "currently playing" in i_busy.response.send_message.call_args.args[0]

        # Fresh connect path
        new_vc = make_voice_client(channel=vc_chan)
        vc_chan.connect = AsyncMock(return_value=new_vc)
        idle_guild = make_guild(voice_client=None)
        i_ok = make_interaction(guild=idle_guild, user=make_member(voice_channel=vc_chan))
        await fun_cog.voiceline.callback(fun_cog, i_ok, "special.m4a")
        vc_chan.connect.assert_awaited_once()
        music_cog.play_local_clip.assert_awaited_once_with(new_vc, clips_dir / "special.m4a")
        music_cog.check_inactivity_and_schedule.assert_awaited_once_with(idle_guild, i_ok.channel)

        # Move to user channel path
        other_chan = make_voice_channel(name="Other")
        existing_vc = make_voice_client(channel=other_chan, playing=False, paused=False)
        move_guild = make_guild(voice_client=existing_vc)
        i_move = make_interaction(guild=move_guild, user=make_member(voice_channel=vc_chan))
        await fun_cog.voiceline.callback(fun_cog, i_move, "1.m4a")
        existing_vc.move_to.assert_awaited_once_with(vc_chan)

    asyncio.run(scenario())


def test_setintro_toptracks_and_stats_commands(tmp_path, monkeypatch, fun_cog, stats_db):
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    (clips_dir / "special.m4a").write_bytes(b"audio")
    monkeypatch.setattr("bot.cogs.fun.VOICELINES_DIR", clips_dir)

    async def scenario():
        guild = make_guild(guild_id=7, name="Guild Seven")
        user = make_member(user_id=55, name="alice")

        # Empty stats/toptracks
        i_top_empty = make_interaction(guild=guild, user=user)
        await fun_cog.toptracks.callback(fun_cog, i_top_empty)
        assert "No playback history" in i_top_empty.response.send_message.call_args.args[0]

        i_stats_empty = make_interaction(guild=guild, user=user)
        await fun_cog.stats.callback(fun_cog, i_stats_empty)
        assert "No playback stats" in i_stats_empty.response.send_message.call_args.args[0]

        # setintro unknown, valid, default, None
        i_bad = make_interaction(guild=guild, user=user)
        await fun_cog.setintro.callback(fun_cog, i_bad, "missing.m4a")
        assert "Unknown clip" in i_bad.response.send_message.call_args.args[0]

        i_set = make_interaction(guild=guild, user=user)
        await fun_cog.setintro.callback(fun_cog, i_set, "special.m4a")
        assert stats_db.get_user_intro(7, 55) == "special.m4a"

        i_reset = make_interaction(guild=guild, user=user)
        await fun_cog.setintro.callback(fun_cog, i_reset, "default")
        assert stats_db.get_user_intro(7, 55) is None

        stats_db.set_user_intro(7, 55, "special.m4a")
        i_none = make_interaction(guild=guild, user=user)
        await fun_cog.setintro.callback(fun_cog, i_none, None)
        assert stats_db.get_user_intro(7, 55) is None

        # Populate stats_db and test populated toptracks & stats
        stats_db.record_play(7, 55, "Alice", "Linked Song", "https://youtu.be/1")
        stats_db.record_play(7, 55, "Alice", "Linked Song", "https://youtu.be/1")
        stats_db.record_play(7, 56, "Bob", "Plain Song", None)

        i_top = make_interaction(guild=guild, user=user)
        await fun_cog.toptracks.callback(fun_cog, i_top)
        top_embed = i_top.response.send_message.call_args.kwargs["embed"]
        assert "[Linked Song](https://youtu.be/1)" in top_embed.description
        assert "Plain Song" in top_embed.description

        i_stats = make_interaction(guild=guild, user=user)
        await fun_cog.stats.callback(fun_cog, i_stats)
        stats_embed = i_stats.response.send_message.call_args.kwargs["embed"]
        fields = {f.name: f.value for f in stats_embed.fields}
        assert fields["Total Plays"] == "3"
        assert fields["Unique Tracks"] == "2"
        assert "Alice" in fields["Top Requesters"]

    asyncio.run(scenario())


def test_fun_cog_setup(mock_bot):
    asyncio.run(setup(mock_bot))
    mock_bot.add_cog.assert_awaited_once()
    added_cog = mock_bot.add_cog.call_args.args[0]
    assert isinstance(added_cog, FunCog)
