"""Which bots we ask, for which games, and how challenges end. Nothing is sent."""

import random
import sys
import time
from types import SimpleNamespace

import pytest

from bot import config, matching, rules, schedule
from bot.matching import GAMES, Memory, Offer
from bot.settings import CLIENT
from bot.store import Store

NOW = time.time()


def bot(name="rival", bullet=(100, 2500), blitz=(100, 2500), rapid=(100, 2500)):
    games = {"bullet": bullet, "blitz": blitz, "rapid": rapid}
    return {"username": name, "perfs": {k: {"games": g, "rating": r} for k, (g, r) in games.items()}}


def remember(*offers):
    m = Memory()
    for name, clock, rated, answer, ago in offers:
        m.offers.setdefault(name, []).append(Offer(clock, rated, answer, NOW - ago))
    return m


def test_clocks_we_accept():
    for c in GAMES:
        assert rules.clock_allowed(*c)
    assert rules.clock_allowed(60, 5) and rules.clock_allowed(420, 4) and rules.clock_allowed(120, 0)
    for c in [(60, 0), (30, 1), (1801, 0), (180, 21), (None, None), (0, 5)]:
        assert not rules.clock_allowed(*c)
    c = config.build(rated=True)["challenge"]
    assert set(c["modes"]) == {"rated", "casual"}
    assert {matching.speed(*g) for g in GAMES} == set(c["time_controls"])


def test_rated_first_and_what_a_bot_took_before():
    assert all(c.rated for c in matching.best_games(bot(), Memory(), NOW))
    m = remember(("rival", (600, 5), True, "yes", 100))
    assert matching.best_games(bot(), m, NOW)[0].clock == (600, 5)
    only_bullet = bot(blitz=(0, 0), rapid=(0, 0))
    assert {c.clock for c in matching.best_games(only_bullet, Memory(), NOW)} == {(60, 1), (120, 1)}
    # Refused for being rated: only casual from now on.
    m = remember(("rival", (180, 0), True, "casual", 100))
    assert not any(c.rated for c in matching.best_games(bot(), m, NOW))
    # Too fast: only longer games.
    m = remember(("rival", (180, 2), True, "toofast", 100))
    assert (180, 0) not in {c.clock for c in matching.best_games(bot(), m, NOW)}


def test_one_other_game_after_a_refusal():
    def second(answer, rated=True):
        last = ("rival", (180, 0), rated, answer, 0)
        m = remember(last)
        return matching.follow_up(bot(), m, m.of("rival")[-1], NOW)

    assert (second("casual").clock, second("casual").rated) == ((180, 0), False)
    other = second("timecontrol")
    assert other.clock != (180, 0) and other.rated
    assert not second("generic").rated
    assert second("tooslow") is None  # only bullet is quicker, and that has a rule of its own
    assert second("later") is None and second("nobot") is None


def test_bots_that_cost_time_are_left_alone():
    def alone(*answers):
        return matching.leave_alone([Offer((180, 0), True, a, NOW - ago) for a, ago in answers], NOW)

    assert alone(("silent", 60)) and not alone(("silent", 4 * 3600))
    assert alone(("silent", 50_000), ("silent", 4 * 3600))
    assert alone(("nobot", 10 * 86_400)) and not alone(("later", 4000))
    assert alone(("generic", 70), ("timecontrol", 60)) and not alone(("generic", 60))
    assert not alone(("yes", 70), ("generic", 60))


def test_range_and_choice():
    def rated(name, r):
        return bot(name, (100, r), (100, r), (100, r))

    bots = [rated("low", 1990), rated("weak", 2210), rated("a", 2310), rated("b", 2550), rated("c", 2790)]
    bots += [rated("high", 2860), rated("me", 2355)]
    found = matching.candidates(bots, Memory(), {"me"}, NOW)
    assert {b["username"] for b, _ in found} == {"a", "b", "c"}
    # Nobody accepted for two minutes: weaker ones too, but never below 2000.
    more = matching.candidates(bots, Memory(), {"me"}, NOW, weaker=True)
    assert {b["username"] for b, _ in more} == {"weak", "a", "b", "c"}
    # First only rated games with the clocks the owner likes best.
    memory = remember(("a", (180, 0), True, "casual", 90_000))
    first = matching.candidates(bots, memory, {"me"}, NOW, first=True)
    assert {b["username"] for b, _ in first} == {"b", "c"}
    assert all(c.rated and c.clock in matching.FIRST_GAMES for _, c in first)
    trial = matching.candidates(bots, Memory(), {"me"}, NOW, first=True, only=(180, 0))
    assert {c.clock for _, c in trial} == {(180, 0)} and all(c.rated for _, c in trial)
    # Mostly 2400 to 2700, also when a bot outside has accepted before.
    dice = random.Random(1)
    liked = remember(("a", (300, 3), True, "yes", 100))
    found = matching.candidates(bots, liked, {"me"}, NOW)
    names = [matching.pick(found, dice)[0]["username"] for _ in range(300)]
    assert 210 < names.count("b") < 270 and {"a", "c"} < set(names) and matching.pick([], dice) is None
    # The weaker ones only when no one in our range is left.
    assert all(matching.pick(more, dice)[0]["username"] != "weak" for _ in range(50))
    assert matching.pick([x for x in more if x[0]["username"] == "weak"], dice)
    # The range follows our rating up, never down.
    assert matching.Range.at(2455) == matching.Range(2400, 2950, 2500, 2800)
    assert matching.Range.at(2300) == matching.Range.at(None) == matching.Range()
    # Close to 23:00 only short games.
    late = matching.candidates(bots, Memory(), {"me"}, NOW, longest=6)
    assert GAMES[late[0][1].clock] <= 6


def test_yesterdays_games_come_back():
    fifteen = 15 * 3600
    times = [NOW - 86_400 + 4 * 3600] * 40 + [NOW - 60]
    assert matching.coming_back(times, fifteen, NOW) == 40
    assert matching.coming_back(times, 3 * 3600, NOW) == 0
    # This morning: 30 left now and 40 more later is one every 13 minutes, not every 30.
    assert not matching.must_wait(matching.minutes_between(30 + 40, fifteen), 0)


def test_after_two_computer_games_a_bot_comes_first(client):
    c = client
    for i in range(2):
        c.store.add_game(f"k{i}", "Computer level 8", opponent_is_bot=1, computer=8)
    played = []
    c.hooks.play_computer = lambda games: played.append(1)
    c.hooks.idle_since = time.monotonic() - 9_999
    c.hooks.free_bots = 5
    c.m.challenge(c.games, [], 1)
    assert not played and len(c.sent) == 1 and c.sent[0][1]["rated"]


def test_two_minutes_for_our_range_then_weaker_bots_then_the_computer(client):
    c, now = client, time.monotonic()
    weak = {"bullet": (100, 2200), "blitz": (100, 2200), "rapid": (100, 2200)}
    c.hooks.computer.bots = lambda: [bot("weak", **weak)]
    played = []
    c.hooks.play_computer = lambda games: played.append(1)
    c.m.challenge(c.games, [], 1)
    assert not c.sent and not played  # only a weaker bot is there: not yet
    c.m.rate_limit_timer = c.launch.Timer()
    c.hooks.idle_since = c.hooks.looking_since = now - 125
    c.m.challenge(c.games, [], 1)
    assert not played and [x[0] for x in c.sent] == ["weak"]
    c.hooks.looking_since = now - 185
    c.m.challenge(c.games, [], 1)
    assert c.sent[-1] == ("cancel", "c1") and not played  # first our open challenge is taken back
    c.hooks.wait_until = 0
    c.m.challenge(c.games, [], 1)
    assert played


def test_games_and_challenges_last_until_the_evening():
    eleven = 12 * 3600
    assert matching.minutes_between(72, eleven) == 10
    assert not matching.must_wait(10, 0)
    assert matching.must_wait(30, 60) and not matching.must_wait(30, 1801)
    assert matching.must_wait(matching.minutes_between(0, eleven), 5000)
    many = [NOW - i for i in range(30)]
    assert not matching.may_send(many, 180, eleven, NOW)
    assert matching.may_send([NOW - 5000 - i for i in range(100)], 180, eleven, NOW)
    assert not matching.may_send([NOW - 5000] * 180, 180, eleven, NOW)
    # With time to fill, longer games come first.
    assert GAMES[matching.best_games(bot(), Memory(), NOW, gap=20)[0].clock] >= 13
    assert 0 < schedule.seconds_of_play_left() <= 86_400


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Our hooks around the real client code, with a pretend Lichess."""
    if not (CLIENT / "lib").exists():
        pytest.skip("the client is not installed")
    monkeypatch.setattr(sys, "path", list(sys.path))
    from bot import launch

    store = Store(tmp_path / "x.db")
    monkeypatch.setattr(launch, "Store", lambda: store)
    monkeypatch.setattr(launch, "battery", lambda *_: (False, 100))
    monkeypatch.setattr(launch.schedule, "training", lambda *_: False)
    monkeypatch.setattr(launch.schedule, "seconds_of_play_left", lambda *_: 36_000)
    sent = []

    class Li:
        def challenge(self, name, params):
            sent.append((name, params))
            return {"id": f"c{len(sent)}"}

        def cancel(self, challenge_id):
            sent.append(("cancel", challenge_id))

        def get_profile(self):
            return {"username": "me", "perfs": {}}

    from lib.config import Configuration

    hooks = launch.Hooks()
    hooks.computer = SimpleNamespace(bots=lambda: [bot(n) for n in "abcdefghij"], busy=lambda names: {"a"})
    originals = {}
    cls = launch.matchmaking.Matchmaking
    for owner in (cls, launch.lichess_bot, launch.model.Challenge):
        originals[owner] = dict(vars(owner))
    hooks.install()
    conf = Configuration(config.build(rated=True))
    conf.matchmaking.config.update(opponent_allow_list=[], block_list=[], online_block_list=[])
    conf.matchmaking.config.update(challenge_decliner_file_name="", challenge_days=[None])
    m = cls(Li(), conf, {"username": "me", "perfs": {}})
    games = launch.lichess_bot.ActiveGames([], [])
    hooks.games = games
    past = launch.Timer()  # already over
    m.last_game_ended_delay = m.last_challenge_created_delay = past
    m.min_wait_time = launch.seconds(-1)
    yield SimpleNamespace(hooks=hooks, m=m, games=games, sent=sent, store=store, launch=launch)
    for owner, names in originals.items():
        for name, value in names.items():
            if vars(owner).get(name) is not value:
                setattr(owner, name, value)
    store.close()


def refuse(c, reason):
    who = {"name": "x", "title": "BOT", "id": "x"}
    challenge = {
        "id": c.m.challenge_id,
        "rated": c.sent[-1][1]["rated"],
        "variant": {"key": "standard"},
        "perf": {"name": "Blitz"},
        "speed": "blitz",
        "timeControl": {"limit": 180, "increment": 0},
        "challenger": {**who, "name": "me"},
        "destUser": who,
        "color": "white",
        "declineReason": "No.",
        "declineReasonKey": reason,
    }
    c.m.declined_challenge({"challenge": challenge}, c.games)


def test_refusal_second_offer_then_another_bot(client):
    c = client
    c.m.challenge(c.games, [], 1)
    name, params = c.sent[-1]
    assert name != "a" and params["rated"]
    refuse(c, "casual")
    c.m.challenge(c.games, [], 1)
    assert c.sent[-1][0] == name and not c.sent[-1][1]["rated"]
    refuse(c, "generic")
    c.m.challenge(c.games, [], 1)
    assert c.sent[-1][0] not in {name, "a"} and len(c.sent) == 3
    assert [r["answer"] for r in c.store.answers()] == ["casual", "generic"]


def test_silence_is_taken_back_and_remembered(client):
    c = client
    c.m.challenge(c.games, [], 1)
    name = c.sent[-1][0]
    c.m.last_challenge_created_delay = c.launch.Timer(c.launch.seconds(15))
    c.m.challenge(c.games, [], 1)
    assert len(c.sent) == 1  # still waiting for the answer
    c.m.last_challenge_created_delay = c.launch.Timer()
    c.m.challenge(c.games, [], 1)
    assert c.sent[-1] == ("cancel", "c1") and not c.games
    c.m.challenge(c.games, [], 1)
    assert len(c.sent) == 2  # a moment for a late acceptance
    c.hooks.wait_until = 0
    c.m.challenge(c.games, [], 1)
    assert c.sent[-1][0] != name and c.store.answers()[0]["answer"] == "silent"


def test_an_accepted_game_is_remembered(client):
    c = client
    c.m.challenge(c.games, [], 1)
    c.m.accepted_challenge({"game": {"id": "c1"}}, c.games)
    assert c.store.answers()[0]["answer"] == "yes" and c.hooks.asked is None


def test_a_challenge_without_an_id_is_waited_for(client, monkeypatch):
    c = client

    def slow(name, params):
        c.sent.append((name, params))
        raise TimeoutError

    monkeypatch.setattr(c.m.li, "challenge", slow)
    c.m.challenge(c.games, [], 1)
    c.m.challenge(c.games, [], 1)
    assert len(c.sent) == 1
    c.m.accepted_challenge({"game": {"id": "zz", "opponent": {"username": c.sent[0][0]}}}, c.games)
    assert c.store.answers()[0]["answer"] == "yes"


def test_a_bot_without_games_left_costs_no_time(client, monkeypatch):
    from datetime import timedelta

    c = client

    def full(name, params):
        c.sent.append((name, params))
        limit = {"opponent_is_rate_limited": True, "rate_limit_timeout": timedelta(seconds=9_000)}
        return {"error": f"{name} played 100 games", "bot_is_rate_limited": False, **limit}

    monkeypatch.setattr(c.m.li, "challenge", full)
    c.m.challenge(c.games, [], 1)
    c.m.challenge(c.games, [], 1)
    first, second = (name for name, _ in c.sent)
    assert first != second and [r["answer"] for r in c.store.answers()] == ["full", "full"]
    offer = [Offer((180, 0), True, "full", NOW)]
    assert matching.leave_alone(offer, NOW) and not matching.leave_alone(offer, NOW + 4 * 3600)


def test_our_own_pings_do_not_hide_a_lost_connection(client, monkeypatch):
    h, stop = client.hooks, client.launch.stop
    monkeypatch.setattr(stop, "restart", False)
    monkeypatch.setattr(h, "tick", lambda queue: None)
    queue = object()
    h.event(lambda q: {"type": "ping"}, queue)
    h.event(lambda q: {"type": "ping", "ours": True}, queue)
    assert not stop.restart
    h.last_stream -= 61
    client.store.set("heartbeat", None)
    h.heartbeat()
    h.event(lambda q: {"type": "ping", "ours": True}, queue)
    assert stop.restart and client.store.get("heartbeat") is None


def plan(store, start, minutes=60):
    event = {"id": "PZ99YuUb", "name": "A", "clock": [180, 0], "variant": "standard"}
    event |= {"start": start, "end": start + 60 * minutes}
    store.set("arenas", {event["id"]: {**event, "joined": True}})


def test_the_client_waits_for_the_tournament(client):
    c = client
    # Some time before: only games that end in time, even if they take twice as long as usual.
    plan(c.store, time.time() + 14 * 60)
    c.m.challenge(c.games, [], 1)
    limit, increment = c.sent[0][1]["clock.limit"], c.sent[0][1]["clock.increment"]
    assert c.launch.matching.minutes(limit, increment) <= 7
    # Five minutes before: the open challenge is taken back and nobody else is asked.
    plan(c.store, time.time() + 290)
    c.m.challenge(c.games, [], 1)
    assert c.sent[-1] == ("cancel", "c1")
    c.hooks.wait_until = 0
    c.m.challenge(c.games, [], 1)
    c.hooks.next_opponent(lambda *_: None, c.m, c.games, [], 1)
    assert len(c.sent) == 2 and c.hooks.idle_since is None
    # A tournament game is marked, and other challenges are declined.
    declined = []
    li = SimpleNamespace(decline_challenge=lambda i, reason: declined.append((i, reason)))
    other = SimpleNamespace(id="h", challenger=SimpleNamespace(is_bot=False, name="h"), base=180, increment=0)
    c.hooks.accept(lambda *_: None, li, [other], c.games, 1, 1)
    assert declined == [("h", "later")]
    c.m.accepted_challenge({"game": {"id": "t1", "tournamentId": "PZ99YuUb"}}, c.games)
    c.hooks.game_started(lambda *_: None, c.games, "t1", "BOT x", {}, None)
    assert c.store.game("t1")["arena"] == "PZ99YuUb"
    # Over: back to normal.
    plan(c.store, time.time() - 3700)
    c.m.challenge(c.games, [], 1)
    assert c.sent[-1][0] != "cancel" and len(c.sent) == 3


def test_a_casual_trial_never_asks_for_a_rated_game():
    bots = [bot("a"), bot("b")]
    memory = remember(("b", (180, 2), False, "rated", 60))
    for _ in range(20):
        dice = random.Random()
        found = matching.candidates(bots, memory, {"me"}, NOW, first=True, dice=dice, casual=True)
        assert found and all(not c.rated and c.clock in matching.FIRST_GAMES for _, c in found)
        assert all(c.clock != (180, 2) for b, c in found if b["username"] == "b")


def test_only_our_own_casual_games_pass_a_pause(tmp_path):
    if not CLIENT.exists():
        pytest.skip("the client is not here")
    from bot import launch

    s = Store(tmp_path / "c.db")
    hooks = launch.Hooks.__new__(launch.Hooks)
    s.set("paused", True)
    assert hooks.blocked_for_us(s) and hooks.blocked(s)
    schedule.allow_casual(s, 3, 30)
    assert hooks.blocked(s) and not hooks.blocked_for_us(s)
    s.set("restart_client", True)
    assert hooks.blocked_for_us(s) == "restarting"
    s.close()


def test_the_speed_that_is_behind_comes_next():
    def day(hour, games, ahead=False, bullet=True):
        played, seen = {}, []
        for _ in range(games):
            kind = matching.next_speed(played, hour, ahead, bullet)
            played[kind] = played.get(kind, 0) + 1
            seen.append(kind)
        return played, seen

    assert day(9, 12, ahead=True)[0] == {"blitz": 6, "rapid": 6}
    assert day(15, 17)[0] == {"classical": 1, "blitz": 8, "rapid": 4, "bullet": 4}
    assert "classical" not in day(15, 12, ahead=True)[0]
    assert "bullet" not in day(15, 12, bullet=False)[0]
    # This morning: seven blitz games are behind us, so rapid catches up first.
    assert matching.next_speed({"blitz": 7}, 6, True, False) == "rapid"


def test_the_client_asks_for_the_speed_that_is_due(client, monkeypatch):
    c = client
    everything = {s: {"games": 90, "rating": 2500, "prov": False} for s in matching.CLOCKS}
    bots = [{"username": n, "perfs": everything} for n in "bcdefgh"]
    c.hooks.computer.bots = lambda: bots
    for speed, clocks in matching.CLOCKS.items():
        monkeypatch.setattr(c.hooks, "due", lambda speed=speed: speed)
        c.hooks.looking_since = None
        found = c.hooks.free_bot(c.m)
        assert found[1].clock in clocks and found[1].rated
    # Nobody plays classical: a usual blitz game instead, never a bullet game that is not allowed.
    few = {k: v for k, v in everything.items() if k != "classical"}
    c.hooks.computer.bots = lambda: [{"username": n, "perfs": few} for n in "bcdefgh"]
    c.hooks.bots_time = -1e9
    assert c.hooks.free_bot(c.m)[1].clock in matching.FIRST_GAMES


def test_bullet_stops_after_a_loss_on_time(client):
    c = client
    assert not c.hooks.bullet_safe() and not c.hooks.speed_open("bullet", 120, 1)
    c.store.set("bullet_from", 100)
    assert c.hooks.bullet_safe()
    c.store.add_game("old", "x", started_at=50, speed="bullet", lost_on_time=1)
    assert c.hooks.bullet_safe()
    c.store.add_game("new", "x", started_at=150, speed="bullet", lost_on_time=1)
    assert not c.hooks.bullet_safe()


def test_only_two_classical_games_a_day(client):
    c = client
    assert c.hooks.speed_open("classical", 1800, 20) and c.hooks.speed_open("blitz", 300, 3)
    for name in ("k1", "k2"):
        c.store.add_game(name, "x", opponent_is_bot=1, computer=0, clock="30+0", speed="classical")
    assert c.hooks.played_today() == {"classical": 2}
    assert not c.hooks.speed_open("classical", 1800, 20)


def test_only_blitz_until_blocks_non_blitz(client):
    import time

    c = client
    c.store.set("only_blitz_until", time.time() + 3600)
    assert c.hooks.speed_open("blitz", 300, 0)
    assert c.hooks.speed_open("blitz", 180, 2)
    assert not c.hooks.speed_open("rapid", 600, 5)
    assert not c.hooks.speed_open("classical", 900, 10)
    assert not c.hooks.speed_open("bullet", 60, 1)
    assert c.hooks.due() == "blitz"


def test_pre_arena_window_only_5_0_and_3_2_then_cutoff(client):
    import time

    c = client
    now = time.time()
    c.store.set(
        "pre_arena_window",
        {"until": now + 3600, "cutoff": now + 1800, "clocks": [[300, 0], [180, 2]], "keep_games": 15},
    )
    assert c.hooks.speed_open("blitz", 300, 0)
    assert c.hooks.speed_open("blitz", 180, 2)
    assert not c.hooks.speed_open("blitz", 300, 3)
    assert not c.hooks.speed_open("blitz", 180, 0)
    assert not c.hooks.speed_open("rapid", 600, 0)
    assert not c.hooks.speed_open("rapid", 600, 5)
    assert not c.hooks.speed_open("classical", 900, 10)
    assert not c.hooks.speed_open("bullet", 60, 1)
    assert c.hooks.due() == "blitz"
    # After cutoff (12:35), accept and start nothing.
    c.store.set(
        "pre_arena_window",
        {"until": now + 3600, "cutoff": now - 10, "clocks": [[300, 0], [180, 2]], "keep_games": 15},
    )
    assert not c.hooks.speed_open("blitz", 300, 0)
    assert c.hooks.blocked_for_us() == "tournament soon"
    # After until (13:00), normal rules return automatically.
    c.store.set(
        "pre_arena_window",
        {"until": now - 1, "cutoff": now - 10, "clocks": [[300, 0], [180, 2]], "keep_games": 15},
    )
    assert c.hooks.speed_open("blitz", 300, 3)
    assert c.hooks.speed_open("rapid", 600, 5)
    assert c.hooks.blocked_for_us() != "tournament soon"
