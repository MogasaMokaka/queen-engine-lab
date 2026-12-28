"""Starts the official lichess-bot client with our rules hooked in.

The client's files are not changed. Only its main process is hooked: the games
themselves run in the client's own worker processes, untouched.
"""

import contextlib
import functools
import logging
import os
import random
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for folder in (os.environ.get("LICHESS_BOT_DIR", str(ROOT.parent / "lichess-bot")), str(ROOT)):
    if folder not in sys.path:
        sys.path.insert(0, folder)
# Must win over the client's file of the same name, in worker processes too.
sys.path.insert(0, str(ROOT / "bot" / "client"))

from lib import lichess_bot, matchmaking, model  # noqa: E402
from lib.lichess import stop  # noqa: E402
from lib.timer import Timer, seconds  # noqa: E402

from bot import arena, matching, rules, schedule  # noqa: E402
from bot.lichess import Lichess, start_computer_game  # noqa: E402
from bot.power import battery, normal_priority, use_cores  # noqa: E402
from bot.settings import (  # noqa: E402
    BOT_GAMES_PER_DAY,
    CHALLENGES_PER_DAY,
    LIVE_CORES,
    RECENT_BOTS,
    SECONDS_AFTER_GAME,
    SECONDS_BETWEEN_CHALLENGES,
    SECONDS_FOR_ANSWER,
    STATE,
)
from bot.store import Store  # noqa: E402

log = logging.getLogger("queen-rules")


class Hooks:
    def __init__(self) -> None:
        self.store = Store()
        self.waiting: list = []  # challenges in the queue, seen on the last pass
        self.games = None
        self.asked: tuple[dict, matching.Choice] | None = None  # our open challenge
        self.other_game: tuple[dict, matching.Choice] | None = None  # second try after a refusal
        self.ticking = None  # the queue our own pings go to
        self.second_try = False  # the open challenge follows a refusal by the same bot
        self.nobody = False  # no bot fits at this moment
        self.bots: list[dict] = []
        self.bots_time = -1e9
        self.dice = random.Random()
        self.wait_until = 0.0  # a moment for Lichess after we took a challenge back
        self.last_stream = time.monotonic()  # when Lichess last sent anything
        self.idle_since: float | None = None  # when we last became free to play
        self.tournament_games: dict[str, str] = {}
        self.computer = Lichess(os.environ.get("LICHESS_BOT_TOKEN", ""))

    def blocked(self, store: Store | None = None) -> str:
        store = store or self.store
        return rules.blocked_because(
            bool(store.get("paused")),
            battery(STATE / "test-battery"),
            bool(store.get("stopping")),
            bool(store.get("restart_client")),
            schedule.training(store),
        )

    def heartbeat(self) -> None:
        if time.monotonic() - self.last_stream > 60:
            return  # our own pings do not prove that we are connected
        self.store.set(
            "heartbeat",
            {
                "time": time.time(),
                "games": self.games.game_ids() if self.games is not None else [],
                "battery": battery(STATE / "test-battery"),
                "pid": os.getpid(),
            },
        )

    def install(self) -> None:
        self.wrap(lichess_bot, "accept_challenges", self.accept)
        self.wrap(lichess_bot, "start_game_thread", self.game_started)
        self.wrap(lichess_bot, "next_event", self.event)
        self.wrap(model.Challenge, "is_supported_time_control", self.right_clock)
        cls = matchmaking.Matchmaking
        self.wrap(cls, "__init__", self.set_timers)
        self.wrap(cls, "challenge", self.next_opponent)
        self.wrap(cls, "should_create_challenge", self.may_challenge)
        self.wrap(cls, "choose_opponent", self.choose)
        self.wrap(cls, "declined_challenge", self.declined)
        self.wrap(cls, "accepted_challenge", self.accepted)
        self.wrap(cls, "create_challenge", self.sent_challenge)

    @staticmethod
    def wrap(owner, name: str, hook) -> None:
        original = getattr(owner, name)

        @functools.wraps(original)
        def replacement(*args, **kw):
            return hook(original, *args, **kw)

        setattr(owner, name, replacement)

    @staticmethod
    def right_clock(original, challenge, config):
        """Declined with Lichess's own polite "time control" answer when it is not one of ours."""
        return original(challenge, config) and rules.clock_allowed(challenge.base, challenge.increment)

    def event(self, original, control_queue):
        if self.ticking is not control_queue:  # a new one after every reconnection
            self.ticking = control_queue
            self.last_stream = time.monotonic()
            threading.Thread(target=self.tick, args=(control_queue,), daemon=True).start()
        event = original(control_queue)
        if event and not event.get("ours"):
            self.last_stream = time.monotonic()
        elif time.monotonic() - self.last_stream > 60:
            # The client watches for this too, but our own pings hide the silence from it.
            log.error("Nothing from Lichess for 60 seconds. Connecting again.")
            stop.restart = True
        if event.get("type") == "local_game_done":
            self.store.update_game(event["game"]["id"], done=1)
        return event

    def tick(self, control_queue) -> None:
        """Lichess sends something every 7 seconds only. While we look for a game the client
        must look around more often."""
        while self.ticking is control_queue:
            time.sleep(1)
            try:
                if (self.games is None or self.asked or not self.games) and control_queue.empty():
                    control_queue.put_nowait({"type": "ping", "ours": True})
            except Exception:
                return  # the client is closing

    def game_started(self, original, active_games, game_id, opponent_name, args, pool):
        name = opponent_name.split()[-1] if opponent_name else "?"
        known: dict = {"opponent_is_bot": 1} if model.Player.is_bot_name(name) else {}
        if game_id in self.tournament_games:
            known["arena"] = self.tournament_games.pop(game_id)
        self.store.add_game(game_id, name, **known)
        return original(active_games, game_id, opponent_name, args, pool)

    def accept(self, original, li, queue, active_games, max_games, max_bot_games):
        self.games = active_games
        self.heartbeat()
        why = self.blocked()
        event = arena.quiet(self.store)
        if why == "restarting" and active_games:
            return None  # challenges wait the few seconds a new engine needs
        keep = []
        for c in list(queue) if why != "restarting" else []:
            limit = c.challenger.is_bot and not self.bot_games_left()
            long = matching.minutes(c.base, c.increment) > arena.minutes_free(self.store)
            if why or limit or event or long:
                reason = "a tournament" if event or long else "enough bot games today"
                log.info("Declining %s: %s", c, why or reason)
                try:
                    li.decline_challenge(c.id, reason="later")
                except Exception as e:
                    log.info("Could not decline %s: %s", c.id, type(e).__name__)
            else:
                keep.append(c)
        streaker = rules.human_on_a_streak(self.store.recent_opponents(5))
        queue[:] = rules.order(keep, streaker)
        self.waiting = list(queue)
        if why in {"stopping", "restarting"} and not active_games:
            log.info("Leaving between games: %s", why)
            if why == "stopping" and (now := arena.running(self.store)):
                # The team asks bots to leave the tournament before they shut down.
                with contextlib.suppress(Exception):
                    self.computer.request("POST", f"/api/tournament/{now['id']}/withdraw")
            stop.terminated = True
            stop.restart = False
            return None
        if why:
            return None
        return original(li, queue, active_games, max_games, max_bot_games)

    def take_back(self, matchmaker, active_games) -> None:
        matchmaker.li.cancel(matchmaker.challenge_id)
        matchmaker.discard_challenge(matchmaker.challenge_id, active_games)
        self.asked = None
        # It may have been accepted at the last moment: let that news arrive first.
        self.wait_until = time.monotonic() + 2

    def may_challenge(self, original, matchmaker, active_games):
        human_waits = any(not c.challenger.is_bot for c in self.waiting)
        no_games = self.blocked() or arena.quiet(self.store)
        if matchmaker.challenge_id and (human_waits or no_games):
            # Take back our own open challenge so a human does not have to wait for it.
            self.take_back(matchmaker, active_games)
        elif matchmaker.challenge_id and matchmaker.last_challenge_created_delay.is_expired():
            if self.asked:
                bot, choice = self.asked
                log.info("No answer from %s", bot["username"])
                self.store.add_answer(bot["username"], choice.clock, choice.rated, "silent")
            self.take_back(matchmaker, active_games)
        if matchmaker.challenge_id or time.monotonic() < self.wait_until:
            return False
        ready = original(matchmaker, active_games)
        return ready and self.bots_possible() and not self.waiting and not no_games

    @staticmethod
    def set_timers(original, matchmaker, *args, **kw):
        """The client's config cannot go below one minute; Lichess allows more."""
        original(matchmaker, *args, **kw)
        matchmaker.last_game_ended_delay = Timer(seconds(SECONDS_AFTER_GAME))
        matchmaker.min_wait_time = seconds(SECONDS_BETWEEN_CHALLENGES)
        matchmaker.last_challenge_created_delay = Timer(seconds(SECONDS_FOR_ANSWER))

    def gap(self) -> float:
        """Minutes from one bot game to the next that make our daily games last until the evening."""
        return matching.minutes_between(self.bot_games_left(), schedule.seconds_of_play_left())

    def bot_games_left(self) -> int:
        """Today's games against bots, without those kept for tournaments."""
        used = self.store.bot_games_last_day() + arena.reserved(self.store)
        return max(0, BOT_GAMES_PER_DAY - used)

    def bots_possible(self) -> bool:
        if not self.bot_games_left():
            return False
        last = self.store.where("computer=0 ORDER BY started_at DESC LIMIT 1")
        since = time.time() - last[0]["started_at"] if last else 1e9
        left = schedule.seconds_of_play_left()
        return matching.may_send(
            self.store.challenges_last_day(), CHALLENGES_PER_DAY, left
        ) and not matching.must_wait(self.gap(), since)

    def next_opponent(self, original, matchmaker, active_games, queue, max_bot_games):
        """Runs on every pass of the client's loop: maybe the computer, otherwise a bot."""
        playing = [g for g in active_games.game_ids() if g != matchmaker.challenge_id]
        if playing or self.waiting or self.blocked() or arena.minutes_free(self.store) < 10:
            self.idle_since = None  # a computer game takes up to 10 minutes
        elif self.idle_since is None:
            self.idle_since = time.monotonic()
        if self.idle_since is not None and rules.time_for_computer(
            time.monotonic() - self.idle_since, self.store.computer_games_last_day()
        ):
            if matchmaker.challenge_id:
                self.take_back(matchmaker, active_games)
                return None  # look again next time, in case it was accepted just now
            if time.monotonic() < self.wait_until:
                return None
            return self.play_computer(active_games)
        original(matchmaker, active_games, queue, max_bot_games)
        if self.nobody:
            # The client would wait a minute now.
            self.nobody = False
            matchmaker.rate_limit_timer = Timer(seconds(10))
        return None

    def play_computer(self, active_games) -> None:
        level = rules.computer_level(self.store.counted(computer=True))
        self.idle_since = None  # whatever happens, wait before trying again
        try:
            game_id = start_computer_game(self.computer, level)
        except Exception as e:
            log.warning("Could not start a computer game: %s", type(e).__name__)
            return
        name = f"Computer level {level}"
        log.info("Playing %s: %s", name, game_id)
        self.store.add_game(game_id, name, opponent_is_bot=1, computer=level)
        active_games.add_queued_game(game_id, name)

    def longest(self) -> float:
        """Minutes a game may take: it must end before a tournament, and nearly by 23:00."""
        return min(schedule.seconds_of_play_left() / 60 + 5, arena.minutes_free(self.store))

    def choose(self, original, matchmaker):
        """A free bot, and the game it will most likely accept."""
        found, self.other_game = self.other_game, None
        self.second_try = found is not None
        if not found:
            try:
                found = self.free_bot(matchmaker)
            except Exception as e:
                log.warning("Could not look for free bots: %s", type(e).__name__)
        self.asked = found
        if not found:
            self.nobody = True
            return None, 0, 0, 0, "standard", "rated"
        bot, choice = found
        name, mode = bot["username"], "rated" if choice.rated else "casual"
        log.info("Asking %s for %s %s", name, matching.clock_name(*choice.clock), mode)
        return name, *choice.clock, 0, "standard", mode

    def free_bot(self, matchmaker) -> tuple[dict, matching.Choice] | None:
        now = time.time()
        if time.monotonic() - self.bots_time > 120:
            self.bots, self.bots_time = self.computer.bots(), time.monotonic()
        memory = matching.Memory.read(self.store.answers())
        strength = rules.strength(self.store.counted(self.store.get("fresh_start", 0)))
        skip = {r["opponent"].lower() for r in self.store.recent_opponents(RECENT_BOTS)}
        skip |= {matchmaker.username().lower()}
        skip |= {b["username"].lower() for b in self.bots if matchmaker.in_block_list(b["username"])}
        found = []
        for wide in (False, True):
            found = matching.candidates(
                self.bots, memory, strength, skip, now, self.longest(), self.gap(), wide, self.dice
            )[:100]
            if found:
                busy = self.computer.busy([b["username"] for b, _ in found])
                found = [x for x in found if x[0]["username"].lower() not in busy]
            log.info("%s bots are free, wide range: %s", len(found), wide)
            if len(found) >= matching.FEW:
                break
        return matching.pick(found, self.dice)

    def declined(self, original, matchmaker, event, active_games):
        c = event["challenge"]
        if self.asked and c["id"] == matchmaker.challenge_id:
            (bot, choice), self.asked = self.asked, None
            reason = c.get("declineReasonKey", "generic").lower()
            self.store.add_answer(bot["username"], choice.clock, choice.rated, reason)
            if not self.second_try:
                memory = matching.Memory.read(self.store.answers())
                last = memory.of(bot["username"])[-1]
                other = matching.follow_up(bot, memory, last, time.time(), self.longest())
                self.other_game = (bot, other) if other else None
        return original(matchmaker, event, active_games)

    def accepted(self, original, matchmaker, event, active_games):
        game = event["game"]
        rival = (game.get("opponent") or {}).get("username", "").lower()
        ours = game["id"] == matchmaker.challenge_id or (
            self.asked and not matchmaker.challenge_id and rival == self.asked[0]["username"].lower()
        )
        if self.asked and ours:
            (bot, choice), self.asked = self.asked, None
            self.store.add_answer(bot["username"], choice.clock, choice.rated, "yes")
        self.other_game = None
        if tournament := game.get("tournamentId"):
            self.tournament_games[game["id"]] = tournament
        return original(matchmaker, event, active_games)

    def sent_challenge(self, original, matchmaker, username, *args, **kw):
        self.store.challenge_sent()
        model.Player.bot_names.add(username)  # opponents come from the list of online bots
        challenge_id = original(matchmaker, username, *args, **kw)
        if not challenge_id:
            # Lichess was slow to answer: the challenge may be open all the same. Give it time
            # to be accepted or to end, so that two bots never accept at once.
            self.wait_until = time.monotonic() + SECONDS_FOR_ANSWER
        return challenge_id


if __name__ == "__main__":
    # Our own processor cores, and more right to them than anything in the background.
    # One core for each search thread, and one for Windows and the client.
    with_threads = int((Store().get("engine_options") or {}).get("Threads", 1))
    use_cores(LIVE_CORES[0], min(7, max(LIVE_CORES[1], with_threads)))
    normal_priority()
    hooks = Hooks()
    hooks.install()
    arena.start(
        os.environ.get("LICHESS_BOT_TOKEN", ""),
        hooks.blocked,
        lambda: hooks.games.game_ids() if hooks.games is not None else [],
        Lichess,
    )
    lichess_bot.start_program()
