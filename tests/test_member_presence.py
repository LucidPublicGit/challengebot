"""Departures change public visibility, never retained challenge data."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.db import db_session, init_db, utcnow_iso
from app.services import attempts as att


@pytest.fixture
def members(tmp_path):
    path = str(tmp_path / 'members.sqlite')
    init_db(path)
    # Re-running initialization must preserve migrated presence state.
    init_db(path)
    now = utcnow_iso()
    with db_session() as conn:
        conn.execute(
            "INSERT INTO challenge_defs(id,year,tier,number,title,goal_kind,goal_amount) "
            "VALUES('c1',2026,'easy',1,'Test','pages',10)"
        )
        # Legacy attempts may not have corresponding user records.
        for uid in ('1', '2', '3'):
            conn.execute(
                "INSERT INTO attempts(discord_id,challenge_id,status,started_at,ends_at) "
                "VALUES(?,'c1','completed',?,?)", (uid, now, now)
            )
    from app.services.lifecycle import ensure_catalog_records
    from app.services.badges import publish_rosters
    with db_session() as conn:
        ensure_catalog_records(conn)
        publish_rosters(conn)
    att.link_tadoku('1', 'saved-tadoku-id', 'Saved name')
    return path


def test_departure_and_return_preserve_history_and_recalculate_rank(members):
    before = att.challenge_points('1')
    att.reconcile_guild_members({'2', '3'})
    assert {r['discord_id'] for r in att.top_completers(2)} == {'2', '3'}
    assert att.leaderboard_standing('2')['ranked'] == 2
    assert att.leaderboard_standing('1') == {'points': before, 'rank': None, 'ranked': 2}
    assert att.total_completions() == 3
    assert att.total_completions(present_only=True) == 2
    assert att.get_user('1')['tadoku_user_id'] == 'saved-tadoku-id'

    # Ordinary admin/user reads and updates must not restore departed users.
    att.ensure_user('1', 'Updated name')
    init_db(members)
    assert not att.guild_present('1')
    att.set_guild_present('1', True)
    assert len(att.top_completers()) == 3
    assert att.leaderboard_standing('1')['rank'] == 1
    assert att.challenge_points('1') == before


def test_all_departed_have_no_public_completions(members):
    att.reconcile_guild_members(set())
    assert att.top_completers() == []
    assert att.total_completions(present_only=True) == 0
    assert att.total_completions() == 3
    att.reconcile_guild_members({'1', '2', '3'})
    assert len(att.top_completers()) == 3


def test_membership_events_and_complete_cache_only(members, monkeypatch):
    from app import bot as bot_module
    from app.bot import ChallengeBot

    monkeypatch.setattr(bot_module, 'get_settings', lambda: SimpleNamespace(discord_guild_id='10'))
    guild = SimpleNamespace(id=10, unavailable=False, chunked=False,
                            members=[SimpleNamespace(id=2), SimpleNamespace(id=3)])
    bot = SimpleNamespace(get_guild=lambda gid: guild)
    bot._is_challenge_guild = lambda g: ChallengeBot._is_challenge_guild(bot, g)
    ChallengeBot._sync_guild_members(bot)
    assert att.guild_present('1')  # Incomplete cache must not hide anyone.
    guild.chunked = True
    guild.unavailable = True
    ChallengeBot._sync_guild_members(bot)
    assert att.guild_present('1')
    guild.unavailable = False
    ChallengeBot._sync_guild_members(bot)
    assert not att.guild_present('1')
    asyncio.run(ChallengeBot.on_member_join(bot, SimpleNamespace(id=1, guild=guild)))
    assert att.guild_present('1')
    asyncio.run(ChallengeBot.on_member_remove(bot, SimpleNamespace(id=1, guild=SimpleNamespace(id=99))))
    assert att.guild_present('1')
    asyncio.run(ChallengeBot.on_member_remove(bot, SimpleNamespace(id=1, guild=guild)))
    assert not att.guild_present('1')


def test_departed_users_skip_status_poll_and_reminders(members, monkeypatch):
    from app import bot as bot_module
    from app.bot import ChallengeBot

    att.set_guild_present('1', False)
    monkeypatch.setattr(bot_module.prog_svc, 'list_active_attempts',
                        lambda: [{'id': 1, 'discord_id': '1'}])
    monkeypatch.setattr(bot_module, '_runtime', lambda: {})
    collect = AsyncMock(side_effect=AssertionError('departed user polled'))
    monkeypatch.setattr(bot_module.prog_svc, 'collect_status_events_for_attempt', collect)
    assert asyncio.run(ChallengeBot._run_status_updates(SimpleNamespace())) == 0
    assert asyncio.run(ChallengeBot._run_final_hour_reminders(SimpleNamespace())) == 0
    collect.assert_not_called()
