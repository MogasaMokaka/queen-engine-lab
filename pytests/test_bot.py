import random
import time
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from bot import messages, rules, telegram
from bot.lichess import describe
from bot.settings import TZ, read_env, save_env
from bot.store import Store, local_day
from bot.telegram import Notifier, Telegram, answer, handle_updates
from pytests.samples import WIN, export

NOON = datetime(2026, 12, 30, 12, tzinfo=TZ).timestamp()  # a Wednesday


class FakeLichess:
    def __init__(self, *games):
        self.games = {g["id"]: g for g in games}

    def game(self, game_id):
        return self.games[game_id]

    def games_since(self, _user, _since):
        return list(self.games)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "bot.db"


@pytest.fixture
def store(path):
    s = Store(path)
    s.set("first_run", NOON - 40 * 86_400)
    yield s
    s.close()


def add(store, *games):
    for g in games:
        store.add_game(g["id"], "?", done=1)
        store.update_game(g["id"], **describe(g, "me"))


def test_win_message_matches_the_requested_layout(store):
    add(
        store,
        export("a", NOON, winner="black", status="resign"),
        export("b", NOON + 1, winner=None, status="draw"),
        export("c", NOON + 2),
        export("d", NOON + 3),
        export("e", NOON + 4),
    )
    text = messages.game_end(store, store.game("e"))
    assert text == "\n".join(
        [
            "✅ WON vs SomeBot (bot, 1850)",
            "Checkmate in 4 moves",
            "Rating: 1912 (+6)",
            "Queen out: move 2",
            "",
            "📊 Today",
            "Games: 5",
            "Won: 3",
            "Lost: 1",
            "Drawn: 1",
            "Win rate: 60%",
            "Streak: 3 wins",
            "",
            "🔗 https://lichess.org/e",
        ]
    )


def test_loss_draw_casual_and_time(store):
    add(
        store,
        export("l", NOON, white="other", status="outoftime", diff=-7),
        export(
            "d", NOON + 1, winner=None, status="draw", moves="1. Nf3 Nf6 2. Ng1 Ng8 3. Nf3 Nf6 4. Ng1 Ng8"
        ),
        export("c", NOON + 2, bot=False, rated=False),
    )
    loss = messages.game_end(store, store.game("l"))
    assert loss.startswith("❌ LOST") and "We ran out of time" in loss and "(-7)" in loss
    assert store.game("l")["lost_on_time"] == 1
    draw = messages.game_end(store, store.game("d"))
    assert draw.startswith("🤝 DREW") and "Draw by repetition" in draw and "never moved" in draw
    casual = messages.game_end(store, store.game("c"))
    assert "Ann (human, 1850)" in casual and "casual" in casual


def test_aborted_games_do_not_count(store):
    add(store, export("x", NOON, winner=None, status="aborted", moves="1. e4"), export("w", NOON))
    assert "Games: 1\n" in messages.today(store, local_day(NOON))
    assert "does not count" in messages.game_end(store, store.game("x"))


def test_restart_in_the_middle_of_the_day_keeps_the_score(path):
    first = Store(path)
    add(first, export("a", NOON), export("b", NOON + 9, winner="black"))
    first.close()
    again = Store(path)
    again.add_game("a", "SomeBot")  # the start event arrives a second time
    add(again, export("b", NOON + 9, winner="black"), export("c", NOON + 20))
    text = messages.today(again, local_day(NOON))
    assert "Games: 3\nWon: 2\nLost: 1\nDrawn: 0\nWin rate: 67%\nStreak: 1 win" in text
    again.close()


def test_day_changes_at_midnight_of_the_laptop(store):
    midnight = datetime(2026, 12, 31, tzinfo=TZ).timestamp()
    add(store, export("a", midnight - 1), export("b", midnight))
    assert "Games: 1\n" in messages.today(store, date(2026, 12, 30))
    assert "Games: 1\n" in messages.today(store, date(2026, 12, 31))


def test_start_is_edited_into_result_exactly_once(store):
    now = time.time()
    game = export("g", now)
    running = {k: v for k, v in game.items() if k not in {"winner"}} | {"status": "started"}
    tg, li = Telegram("t", "1"), FakeLichess(running)
    n = Notifier(store, tg, li, "me")
    n.next_catch_up = float("inf")
    store.add_game("g", "SomeBot")
    for _ in range(3):
        n.announce_starts()
        n.finish_games()
    assert [m for m, _ in tg.outbox] == ["sendMessage"]
    assert "https://lichess.org/g" in tg.outbox[0][1]["text"]
    li.games["g"] = game
    store.update_game("g", done=1)
    for _ in range(3):
        n.finish_games()
    assert [m for m, _ in tg.outbox] == ["sendMessage", "editMessageText"]
    assert tg.outbox[1][1]["message_id"] == 1
    assert tg.outbox[1][1]["text"].startswith("✅ WON")


def test_catch_up_counts_missed_games_once_and_stays_quiet(store):
    old = export("m", time.time() - 5 * 3600)
    tg = Telegram("t", "1")
    n = Notifier(store, tg, FakeLichess(old), "me")
    for _ in range(3):
        n.next_catch_up = 0
        n.catch_up()
        n.announce_starts()
        n.finish_games()
    assert len(store.counted()) == 1
    assert tg.outbox == []


def test_unreachable_telegram_keeps_the_result_for_later(store, monkeypatch):
    add(store, export("g", time.time()))
    tg = Telegram("t", "1")
    n = Notifier(store, tg, FakeLichess(), "me")
    monkeypatch.setattr(tg, "send", lambda _text: None)
    n.finish_games()
    assert store.game("g")["end_sent"] == 0
    monkeypatch.setattr(tg, "send", lambda _text: 0)  # unclear: may have arrived
    n.finish_games()
    assert store.game("g")["end_sent"] == 1


def test_summaries_on_time_late_and_never_twice(store):
    add(store, export("a", NOON), export("b", NOON - 86_400, bot=False, rating=2000))
    tg = Telegram("t", "1")
    n = Notifier(store, tg, None, "me")
    store.set("summary:weekly:2026-12-27", True)
    n.summaries(datetime(2026, 12, 30, 20, 59, tzinfo=TZ))  # yesterday's was missed
    n.summaries(datetime(2026, 12, 30, 21, 0, tzinfo=TZ))
    n.summaries(datetime(2026, 12, 30, 23, 0, tzinfo=TZ))
    n.summaries(datetime(2026, 12, 31, 8, 0, tzinfo=TZ))
    texts = [p["text"] for _, p in tg.outbox]
    assert [t.split("\n")[0] for t in texts] == [
        "🌙 Daily summary, 29 Dec 2026",
        "🌙 Daily summary, 30 Dec 2026",
    ]
    assert "Humans: 1 game" in texts[0] and "Best win: Ann (human, 2000)" in texts[0]
    assert "Bots: 1 game (1 won" in texts[1] and "Rating blitz: 1906 at the start, 1912 now (+6)" in texts[1]
    assert "🏆 All time\nGames: 2" in texts[1]
    n.summaries(datetime(2027, 1, 3, 21, 0, tzinfo=TZ))  # Sunday
    weekly = [p["text"] for _, p in tg.outbox if p["text"].startswith("📅")]
    assert len(weekly) == 1 and "Games: 2" in weekly[0] and "Best day: Tuesday" in weekly[0]


def test_scores_show_the_current_version_beside_the_total(store):
    add(store, export("a", NOON, winner="black"), export("b", NOON + 1, winner="white"))
    store.set("version", {"name": "2"})
    add(store, export("c", NOON + 2, winner="black"))
    day = local_day(NOON)
    won, lost = (len([r for r in store.counted() if r["result"] == x]) for x in ("win", "loss"))
    own = store.game("c")["result"] == "win"
    for text in (messages.today_command(store, day), messages.daily_summary(store, day)):
        assert "(total | version 2 only)" in text and "Games: 3 | 1" in text
        assert f"Won: {won} | {int(own)}" in text and f"Lost: {lost} | {int(not own)}" in text
    assert "Version 2: 1 game (" in messages.daily_summary(store, day)
    assert "version" not in messages.game_end(store, store.game("c"))


def test_old_games_get_their_version(path):
    s = Store(path)
    s.add_game("old", "x", started_at=100.0)
    s.add_game("new", "x", started_at=300.0)
    s.db.execute("ALTER TABLE games DROP COLUMN version")  # a database from before
    s.set("swapped_at", 200.0)
    s.set("version", {"name": "2"})
    s.set("previous_version", {"name": "1"})
    s.close()
    s = Store(path)
    assert (s.game("old")["version"], s.game("new")["version"]) == ("1", "2")
    s.close()


def test_no_summary_for_days_before_the_bot_existed(store):
    store.set("first_run", datetime(2026, 12, 30, 22, tzinfo=TZ).timestamp())
    tg = Telegram("t", "1")
    Notifier(store, tg, None, "me").summaries(datetime(2026, 12, 31, 8, tzinfo=TZ))
    assert tg.outbox == []


def update(n, text, chat=1, sender=None, kind="private", when=None):
    return {
        "update_id": n,
        "message": {
            "chat": {"id": chat, "type": kind},
            "from": {"id": sender or chat},
            "text": text,
            "date": when or time.time(),
        },
    }


def test_commands_only_for_the_owner(store):
    tg = Telegram("t", "1")
    handle_updates(store, tg, [update(5, "/pause", chat=2), update(6, "/pause", chat=1, sender=2)])
    handle_updates(store, tg, [update(7, "/pause", chat=-9, sender=1, kind="group")])
    handle_updates(store, tg, [update(8, "/pause", when=time.time() - 7200)])
    assert tg.outbox == [] and not store.get("paused")
    assert store.get("update_offset") == 9
    handle_updates(store, tg, [update(9, "/pause")])
    assert store.get("paused") and tg.outbox[0][1]["chat_id"] == "1"


def test_every_command_answers(store):
    add(store, export("a", time.time()))
    wanted = {
        "/status": "Not connected",
        "/today": "📊 Today",
        "/stats": "📈 Stats",
        "/alltime": "🏆 All time",
        "/last": "✅ WON",
        "/pause": "Paused",
        "/resume": "Playing again",
        "/other": "/alltime",
    }
    for command, text in wanted.items():
        assert text in answer(store, command), command
    assert not store.get("paused")


def test_chat_id_is_never_guessed(monkeypatch):
    tg = Telegram("t", "")
    found = {"result": [update(1, "hi", chat=5), update(2, "hi", chat=-7, kind="group")]}
    monkeypatch.setattr(tg, "call", lambda *a, **k: found)
    assert telegram.find_chat_id(tg) == "5"
    found["result"].append(update(3, "hi", chat=6))
    with pytest.raises(RuntimeError):
        telegram.find_chat_id(tg)


def challenge(i, name, bot=False):
    return SimpleNamespace(id=i, challenger=SimpleNamespace(name=name, is_bot=bot))


def test_who_plays_next():
    queue = [challenge(1, "BotA", True), challenge(2, "Ann"), challenge(3, "Bob")]
    assert [c.id for c in rules.order(queue, None)] == [2, 3, 1]
    assert [c.id for c in rules.order(queue, "ann")] == [3, 1, 2]
    assert [c.id for c in rules.order([queue[1]], "ann")] == [2]
    games = [{"opponent": "Ann", "opponent_is_bot": 0}] * 5
    assert rules.human_on_a_streak(games) == "ann"
    assert rules.human_on_a_streak(games[:4]) is None
    assert rules.human_on_a_streak([{"opponent": "x", "opponent_is_bot": 1}, *games]) is None


def test_reasons_not_to_play():
    plugged = (False, 20)
    assert rules.blocked_because(False, plugged, False) == ""
    assert rules.blocked_because(True, (True, 10), True) == "stopping"
    assert rules.blocked_because(True, plugged, False) == "paused"
    assert rules.blocked_because(False, (True, 41), False) == ""
    assert rules.blocked_because(False, (True, 40), False) == "battery is low"
    assert rules.may_play_bot(89) and not rules.may_play_bot(90)


def test_env_file_keeps_other_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("A=1\nTELEGRAM_CHAT_ID=\nB=x=y\n", encoding="utf-8")
    save_env("TELEGRAM_CHAT_ID", "42", env)
    assert read_env(env) == {"A": "1", "TELEGRAM_CHAT_ID": "42", "B": "x=y"}


def test_queen_facts_come_from_the_moves():
    row = describe(export("q", NOON, moves=WIN), "me")
    assert (row["queen_move"], row["queen_out_by_6"], row["castled"]) == (2, 1, 0)


def test_computer_games_are_shown_apart(store):
    add(store, export("a", NOON), export("b", NOON + 5, winner="black", level=6, rated=False))
    text = messages.game_end(store, store.game("b"))
    assert text.startswith("❌ LOST vs 🖥 Computer level 6")
    assert "Games: 1\nWon: 1\nLost: 0" in text and "Win rate: 100%" in text
    assert "🖥 Computer: 1 game (0 won, 1 lost, 0 drawn) (not in the score)" in text
    summary = messages.daily_summary(store, local_day(NOON))
    assert "Bots: 1 game (1 won" in summary and "🖥 Computer: 1 game" in summary
    assert messages.last_game(store) == text
    assert "Computer" not in messages.today(store, date(2026, 12, 29))


def test_when_the_computer_steps_in():
    assert not rules.time_for_computer(119, 0)
    assert rules.time_for_computer(120, 0)
    # Twice in a row at most while bots can be asked, once while many are free.
    assert rules.time_for_computer(120, 0, 1, 3) and not rules.time_for_computer(9_999, 0, 2, 3)
    assert rules.time_for_computer(120, 0, 0, 30) and not rules.time_for_computer(9_999, 0, 1, 30)
    assert rules.time_for_computer(120, 0, 5, 0)
    rows = [{"computer": 8}, {"computer": 8}, {"computer": 0}, {"computer": 8}]
    assert rules.computers_in_a_row(rows) == 2 and rules.computers_in_a_row(rows[:1]) == 1
    assert not rules.time_for_computer(9_999, 18)


def test_limits_count_a_rolling_day(store):
    now = time.time()
    store.add_game("old", "x", opponent_is_bot=1, started_at=now - 86_500)
    store.add_game("new", "y", opponent_is_bot=1)
    store.add_game("pc", "z", opponent_is_bot=1, computer=6)
    assert store.bot_games_last_day() == 1 and store.computer_games_last_day() == 1
    store.set("challenges", [now - 90_000, now - 50])
    store.challenge_sent()
    assert len(store.challenges_last_day()) == 2


def result(points, rating):
    return {"result": {1: "win", 0.5: "draw", 0: "loss"}[points], "opponent_rating": rating}


def test_a_paused_bot_still_changes_its_engine():
    assert rules.blocked_because(True, (False, 100), False, restarting=True) == "restarting"
    assert rules.blocked_because(True, (False, 100), True, restarting=True) == "stopping"
    assert rules.blocked_because(True, (False, 100), False) == "paused"


def test_opponents_start_near_our_rating_and_rise_quickly():
    assert rules.strength([], 2261) == 2261 and rules.strength([]) == 2050
    five = rules.strength([result(1, 2261 + 60 * n) for n in range(5)], 2261)
    assert five > 2550  # five wins: much stronger opponents at once
    assert rules.strength([result(0, 2050)] * 5) < 1850
    assert rules.strength([result(0, None)] * 5) == 2050  # unrated opponents say nothing


def test_strength_settles_where_we_score_half():
    dice, played = random.Random(3), []
    for _ in range(300):
        now = rules.strength(played)
        opponent = now + dice.randint(-250, 250)
        won = dice.random() < 1 / (1 + 10 ** ((opponent - 2320) / 400))
        played.append(result(int(won), opponent))
    ends = [rules.strength(played[:n]) for n in range(150, 300)]
    assert abs(sum(ends) / len(ends) - 2320) < 90
