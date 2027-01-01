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
from datetime import datetime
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
from bot.power import battery, normal_priority, one_thread_each  # noqa: E402
from bot.settings import (  # noqa: E402
    BOT_GAMES_PER_DAY,
    CHALLENGES_PER_DAY,
    COMPUTER_LEVEL,
    COMPUTERS_IN_A_ROW,
    RECENT_BOTS,
    SECONDS_AFTER_GAME,
    SECONDS_BEFORE_COMPUTER,
    SECONDS_BETWEEN_CHALLENGES,
    SECONDS_FOR_ANSWER,
    SECONDS_FOR_OUR_RANGE,
    SECONDS_FOR_WEAKER,
    STATE,
    TZ,
)
from bot.store import Store, day_bounds, local_day  # noqa: E402
from bot.supervisor import write_config  # noqa: E402

log = logging.getLogger("queen-rules")
SECONDS_FOR_A_SPEED = 90  # looking for the speed that is due; then the usual blitz games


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
        self.answered = False  # Lichess refused our last challenge at once
        self.free_bots = 0  # how many we could ask, when we last looked
        self.looking_since: float | None = None  # when we began to look for the next bot
        self.weaker = False  # nobody in our range accepted in time: weaker bots may be asked too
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

    def pre_window(self, now: float | None = None) -> dict | None:
        now = time.time() if now is None else now
        win = self.store.get("pre_arena_window")
        return win if win and now < float(win.get("until", 0)) else None

    def blocked_for_us(self, store: Store | None = None) -> str:
        """For games we ask for ourselves: a few casual ones may be allowed during a pause."""
        store = store or self.store
        win = store.get("pre_arena_window")
        if win and float(win.get("cutoff", 0)) <= time.time() < float(win.get("until", 0)):
            return "tournament soon"
        why = self.blocked(store)
        return "" if why in {"paused", "training hours"} and schedule.casual(store) else why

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
        self.wrap(cls, "handle_challenge_error_response", self.not_possible)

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
            long = 2 * matching.minutes(c.base, c.increment) > arena.minutes_free(self.store)
            speed = matching.speed(c.base, c.increment)
            enough = not self.speed_open(speed, c.base, c.increment)
            if why or limit or event or long or enough:
                reason = "a tournament" if event or long else "enough bot games today"
                reason = f"no {speed} now" if enough else reason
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
        no_games = self.blocked_for_us() or arena.quiet(self.store)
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
        left = schedule.seconds_of_play_left()
        back = matching.coming_back(self.store.bot_game_times(), left)
        return matching.minutes_between(self.bot_games_left() + back, left)

    def in_a_row(self) -> int:
        return rules.computers_in_a_row(self.store.recent_opponents(5))

    def bot_games_left(self) -> int:
        """Today's games against bots, without those kept for tournaments."""
        keep = arena.reserved(self.store)
        if win := self.pre_window():
            keep = max(keep, int(win.get("keep_games", 0)))
        used = self.store.bot_games_last_day() + keep
        return max(0, BOT_GAMES_PER_DAY - used)

    def bots_possible(self) -> bool:
        if not self.bot_games_left():
            return False
        last = self.store.where("computer=0 ORDER BY started_at DESC LIMIT 1")
        since = time.time() - last[0]["started_at"] if last else 1e9
        left = schedule.seconds_of_play_left()
        if not matching.may_send(self.store.challenges_last_day(), CHALLENGES_PER_DAY, left):
            return False
        # After two computer games a bot comes next, even when that is a little early.
        return self.in_a_row() >= COMPUTERS_IN_A_ROW or not matching.must_wait(self.gap(), since)

    def bots_to_ask(self) -> int:
        """Free bots that Lichess's daily limits still let us ask."""
        used_up = len(self.store.challenges_last_day()) >= CHALLENGES_PER_DAY
        return 0 if used_up or not self.bot_games_left() else self.free_bots

    def next_opponent(self, original, matchmaker, active_games, queue, max_bot_games):
        """Runs on every pass of the client's loop: maybe the computer, otherwise a bot."""
        playing = [g for g in active_games.game_ids() if g != matchmaker.challenge_id]
        quiet_win = bool((win := self.pre_window()) and time.time() >= float(win.get("cutoff", 0)))
        if playing or self.waiting or self.blocked() or quiet_win or arena.minutes_free(self.store) < 10:
            self.idle_since = None  # a computer game takes up to 10 minutes
            self.looking_since, self.weaker = None, False
        elif self.idle_since is None:
            self.idle_since = time.monotonic()
        idle = time.monotonic() - self.idle_since if self.idle_since is not None else 0
        if idle >= SECONDS_BEFORE_COMPUTER and self.weaker_bots_next():
            idle = 0  # they get a minute before the computer
        if self.idle_since is not None and rules.time_for_computer(
            idle,
            self.store.computer_games_last_day(),
            self.in_a_row(),
            self.bots_to_ask(),
            matching.FEW,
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

    def weaker_bots_next(self) -> bool:
        """Two minutes for the bots in our range, then one for weaker ones, then the computer."""
        if not self.bots_possible():
            return False
        looked = time.monotonic() - (self.looking_since or time.monotonic())
        nobody = self.weaker and not self.free_bots
        return looked < SECONDS_FOR_OUR_RANGE + (0 if nobody else SECONDS_FOR_WEAKER)

    def our_range(self) -> matching.Range:
        """Moves up with our Lichess rating in blitz."""
        rows = self.store.where(
            "computer=0 AND rated=1 AND speed='blitz' AND rating IS NOT NULL ORDER BY ended_at DESC LIMIT 1"
        )
        return matching.Range.at(rows[0]["rating"] if rows else None)

    def play_computer(self, active_games) -> None:
        level = COMPUTER_LEVEL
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
        """Minutes a game may take: it must end before a tournament, even if it takes twice as
        long as usual, and nearly by 23:00."""
        return min(schedule.seconds_of_play_left() / 60 + 5, arena.minutes_free(self.store) / 2)

    def played_today(self) -> dict[str, int]:
        """Our rated games against bots since midnight, by speed, without tournaments."""
        start = day_bounds(local_day(time.time()))[0]
        rows = self.store.where(
            "computer=0 AND arena IS NULL AND opponent_is_bot=1 AND started_at >= ? AND clock IS NOT NULL",
            (start,),
        )
        found: dict[str, int] = {}
        for r in rows:
            base, _, increment = r["clock"].partition("+")
            kind = matching.speed(round(60 * float(base)), int(increment or 0))
            found[kind] = found.get(kind, 0) + 1
        return found

    def bullet_safe(self) -> bool:
        """Only after the clock was checked for it, and no more once a bullet game was lost on time."""
        since = self.store.get("bullet_from")
        if not since:
            return False
        rows = self.store.where("speed='bullet' AND lost_on_time=1 AND started_at >= ?", (since,))
        return not rows

    def speed_open(self, speed: str, base: int, increment: int) -> bool:
        """For challenges of others: is this speed fine now?"""
        if win := self.pre_window():
            if time.time() >= float(win.get("cutoff", 0)):
                return False
            allowed = {tuple(c) for c in win.get("clocks", [])}
            return (base, increment) in allowed
        if time.time() < float(self.store.get("only_blitz_until") or 0) and speed != "blitz":
            return False
        if speed == "bullet":
            return self.bullet_safe()
        if speed == "classical":
            ends = matching.minutes(base, increment) <= schedule.seconds_of_play_left() / 60
            return ends and self.played_today().get(speed, 0) <= matching.CLASSICAL_A_DAY
        return True

    def due(self) -> str:
        """The speed to ask for now."""
        if self.pre_window():
            return "blitz"
        if time.time() < float(self.store.get("only_blitz_until") or 0):
            return "blitz"
        if time.monotonic() - (self.looking_since or time.monotonic()) > SECONDS_FOR_A_SPEED:
            return "blitz"
        now = datetime.now(TZ)
        ahead = any(e["start"] < now.timestamp() + 9 * 3600 for e in arena.planned(self.store))
        ahead = ahead or bool(arena.running(self.store))
        return matching.next_speed(self.played_today(), now.hour, ahead, self.bullet_safe())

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
        wanted = self.our_range()
        self.looking_since = self.looking_since or time.monotonic()
        self.weaker = time.monotonic() - self.looking_since >= SECONDS_FOR_OUR_RANGE
        skip = {r["opponent"].lower() for r in self.store.recent_opponents(RECENT_BOTS)}
        skip |= {matchmaker.username().lower()}
        skip |= {b["username"].lower() for b in self.bots if matchmaker.in_block_list(b["username"])}
        trial = self.store.get("trial_clock") or {}  # {"clock": [180, 0], "until": time}
        only = tuple(trial["clock"]) if now < trial.get("until", 0) else None
        win = self.pre_window(now)
        if win and (clocks := win.get("clocks")):
            # Mostly the first clock (5+0, 3 of 4 tries), occasionally the second (3+2).
            only = tuple(clocks[0]) if len(clocks) == 1 or self.dice.random() < 0.75 else tuple(clocks[1])
        casual = bool(self.blocked())  # we ask all the same: these are the casual games of a pause
        found, speed = [], "blitz" if only or casual else self.due()
        safe = {c for s, some in matching.CLOCKS.items() if s != "bullet" or self.bullet_safe() for c in some}
        safe |= {(180, 0)}
        if win and (clocks := win.get("clocks")):
            allowed_win = {tuple(c) for c in clocks}
            safe = allowed_win
        # Rated games of the speed that is due, then the usual blitz clocks, then any game.
        for kind in dict.fromkeys([speed, "blitz", ""]):
            first = bool(kind)
            gap = 0 if first else self.gap()
            found = matching.candidates(
                self.bots,
                memory,
                skip,
                now,
                self.longest(),
                gap,
                first,
                only,
                wanted,
                self.weaker,
                self.dice,
                casual,
                matching.CLOCKS[kind] if first else safe,
            )
            found = found[:100]
            if found:
                busy = self.computer.busy([b["username"] for b, _ in found])
                found = [x for x in found if x[0]["username"].lower() not in busy]
            low = matching.LOWEST if self.weaker else wanted.low
            what = "casual blitz" if casual else f"rated {kind}" if first else "any game"
            log.info("%s bots from %s to %s are free, %s", len(found), low, wanted.high, what)
            if found or casual:
                break
        self.free_bots = len(found)
        return matching.pick(found, self.dice, wanted)

    def declined(self, original, matchmaker, event, active_games):
        c = event["challenge"]
        if self.asked and c["id"] == matchmaker.challenge_id:
            (bot, choice), self.asked = self.asked, None
            reason = c.get("declineReasonKey", "generic").lower()
            self.store.add_answer(bot["username"], choice.clock, choice.rated, reason)
            if not self.second_try and not self.blocked():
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

    def not_possible(self, original, matchmaker, response, username):
        """Lichess said no at once, mostly because that bot has played its 100 games for today."""
        self.answered = True
        if self.asked and response.get("opponent_is_rate_limited"):
            bot, choice = self.asked
            log.info("%s has no games left today", bot["username"])
            self.store.add_answer(bot["username"], choice.clock, choice.rated, "full")
        self.asked = None
        return original(matchmaker, response, username)

    def sent_challenge(self, original, matchmaker, username, *args, **kw):
        self.store.challenge_sent()
        self.answered = False
        model.Player.bot_names.add(username)  # opponents come from the list of online bots
        challenge_id = original(matchmaker, username, *args, **kw)
        if not challenge_id and not self.answered:
            # Lichess was slow to answer: the challenge may be open all the same. Give it time
            # to be accepted or to end, so that two bots never accept at once.
            self.wait_until = time.monotonic() + SECONDS_FOR_ANSWER
        return challenge_id


if __name__ == "__main__":
    # A core of its own for each search thread. No test runs while we play, so all cores are free.
    one_thread_each()
    normal_priority()
    hooks = Hooks()
    write_config(hooks.store)  # by the rules of now: the supervisor may have started long ago
    hooks.install()
    arena.start(
        os.environ.get("LICHESS_BOT_TOKEN", ""),
        hooks.blocked,
        lambda: hooks.games.game_ids() if hooks.games is not None else [],
        Lichess,
    )
    lichess_bot.start_program()
