"""Tournaments of one Lichess team, for bots: join them, play them, report them.

What Lichess expects of a bot (checked on 28 December 2026 in its documentation and source):
- Every bot game counts towards the 100 a day, tournament games too, so games are kept for them.
- A bot is only paired while it asks for a game: POST join with pairMeAsap, valid for about a
  minute. At most 30 joins in 10 minutes. Seen on 29 December 2026: as long as we have joined we
  can be paired without asking, even during another game. So we step out until that game ends.
- The first move must come within 16 seconds (bullet) to 25 seconds (rapid).

`Arena.run` is a thread inside the Lichess client's process. The plan is kept in the store,
so other processes, and the bot after a restart, know it as well.
"""

import logging
import threading
import time
from datetime import datetime

import requests

from bot.messages import opponent
from bot.power import battery
from bot.settings import LICHESS, NEVER, PLAY_FROM, PLAY_UNTIL, TEAM, TZ
from bot.store import Store, best_win

log = logging.getLogger("queen-arena")
QUIET = 5 * 60  # seconds before the start: from now on no other games
REMIND = 30 * 60
LOOK = 30 * 60  # how often to look for new tournaments
ASK_AGAIN = 45  # seconds; a request to be paired is valid for about a minute
ASK_LEAST = 21  # never more than 30 requests in 10 minutes
STEP_OUT = 60  # before the start, if a game from before is still going on
LAST_GAMES = 15 * 60  # a game may end this long after the tournament


def link(event: dict) -> str:
    return f"{LICHESS}/tournament/{event['id']}"


def read(raw: dict) -> dict:
    """The parts of Lichess's answer we need, times in seconds."""
    variant = raw.get("variant")
    start = raw["startsAt"] / 1000
    return {
        "id": raw["id"],
        "name": raw["fullName"].removesuffix(" Arena"),
        "clock": [raw["clock"]["limit"], raw["clock"]["increment"]],
        "variant": variant.get("key") if isinstance(variant, dict) else variant,
        "start": start,
        "end": start + 60 * raw["minutes"],
    }


def fits(event: dict) -> bool:
    """Standard chess, all of it inside our playing hours, and a clock we can play."""
    start, end = (datetime.fromtimestamp(event[k], TZ) for k in ("start", "end"))
    evening = start.replace(hour=PLAY_UNTIL, minute=0, second=0, microsecond=0)
    in_hours = start.hour >= PLAY_FROM and end <= evening
    return event["variant"] == "standard" and in_hours and tuple(event["clock"]) not in NEVER


def most_games(event: dict) -> int:
    """More games than anyone will play. In a 3+0 hour of this team the most was 16."""
    base, extra = event["clock"]
    return round((event["end"] - event["start"]) / (base + 40 * extra + 30)) + 2


def pairing_ends(event: dict) -> float:
    return event["end"] - max(30, min(event["clock"][0] / 2, 120))


def planned(store: Store) -> list[dict]:
    """Tournaments we have joined and that are not over, the next one first."""
    events = store.get("arenas", {}).values()
    return sorted((e for e in events if e.get("joined") and not e.get("over")), key=lambda e: e["start"])


def running(store: Store, now: float | None = None) -> dict | None:
    now = now or time.time()
    return next((e for e in planned(store) if e["start"] <= now < e["end"]), None)


def quiet(store: Store, now: float | None = None) -> dict | None:
    """The tournament for which all other games wait now."""
    now = now or time.time()
    return next((e for e in planned(store) if e["start"] - QUIET <= now < e["end"]), None)


def minutes_free(store: Store, now: float | None = None) -> float:
    """Until the next tournament begins."""
    now = now or time.time()
    return min((e["start"] - now for e in planned(store) if e["end"] > now), default=1e9) / 60


def reserved(store: Store, now: float | None = None) -> int:
    """Bot games to keep for the tournaments of the next 24 hours."""
    now = now or time.time()
    total = 0
    for e in planned(store):
        if e["end"] > now and e["start"] < now + 86_400:
            played = len(store.where("arena=?", (e["id"],)))
            share = (e["end"] - max(now, e["start"])) / (e["end"] - e["start"])
            total += max(0, min(most_games(e) - played, round(most_games(e) * share) + 1))
    return total


def clock_time(t: float) -> str:
    return f"{datetime.fromtimestamp(t, TZ):%H:%M}"


def health(store: Store, now: float) -> list[str]:
    """What could spoil the tournament, looked at half an hour before."""
    lab, beat = store.get("lab", {}), store.get("heartbeat", {})
    (unplugged, percent), heat = battery(), lab.get("temperature")
    warm = heat is not None and now - lab.get("time", 0) < 180
    used, connected = store.bot_games_last_day(), now - beat.get("time", 0) < 90
    fine = {True: "✅", False: "⚠️"}
    return [
        f"{fine[connected]} Internet: {'connected' if connected else 'NOT connected to Lichess'}",
        f"{fine[not unplugged]} Charger: {'NOT plugged in' if unplugged else 'plugged in'}, {percent}%",
        f"{fine[warm and heat <= 85]} Temperature: {f'{heat:.0f} °C' if warm else 'not known'}",
        f"{fine[used + most_games_left(store, now) <= 100]} Bot games in 24 hours: {used} of 100",
    ]


def most_games_left(store: Store, now: float) -> int:
    return min((most_games(e) for e in planned(store) if e["end"] > now), default=0)


def reminder(event: dict, now: float, checks: list[str] | None = None) -> str:
    return "\n".join(
        [
            f"⏰ Tournament in {max(1, round((event['start'] - now) / 60))} minutes",
            f"🏆 {event['name']}",
            f"{clock_time(event['start'])} to {clock_time(event['end'])}. I have joined.",
            *(checks or []),
            "",
            f"👀 {link(event)}",
        ]
    )


def standing(data: dict, name: str) -> dict | None:
    """Our line in Lichess's answer, or None if we are not in the table."""
    players = data.get("standing", {}).get("players", [])
    ours = next((p for p in players if p["name"].lower() == name.lower()), None)
    if not ours:
        return None
    return {"rank": ours["rank"], "score": ours["score"], "players": data["nbPlayers"]}


def results(store: Store, event: dict) -> str:
    rows = store.where("arena=? AND result IN ('win','draw','loss')", (event["id"],))
    n = {r: sum(x["result"] == r for x in rows) for r in ("win", "draw", "loss")}
    return f"{len(rows)} games: {n['win']} won, {n['draw']} drawn, {n['loss']} lost"


def live_text(store: Store, event: dict, place: dict) -> str:
    return "\n".join(
        [
            f"🏆 {event['name']}, now playing",
            f"Position: {place['rank']} of {place['players']}",
            f"Points: {place['score']}",
            results(store, event),
            f"Until {clock_time(event['end'])}",
            "",
            f"👀 {link(event)}",
        ]
    )


def final_text(store: Store, event: dict, place: dict | None) -> str:
    lines = [f"🏁 Tournament over: {event['name']}"]
    if place:
        lines += [f"Final place: {place['rank']} of {place['players']}", f"Points: {place['score']}"]
    rows = store.where("arena=? ORDER BY ended_at", (event["id"],))
    if not place:
        why = "Lichess did not show me our final place." if rows else "I did not play, so I have no place."
        lines.append(why)
    lines.append(results(store, event))
    if best := best_win(rows):
        lines += ["", f"🥇 Best win: {opponent(best)}", f"{LICHESS}/{best['id']}"]
    if lost := [r for r in rows if r["result"] == "loss"]:
        lines += ["", "❌ Lost:", *[f"• {opponent(r)}: {LICHESS}/{r['id']}" for r in lost]]
        lines.append("Why they were lost follows in a message of its own.")
    return "\n".join([*lines, "", f"🔗 {link(event)}"])


class Arena:
    """All requests to Lichess about tournaments, one after the other in its own thread."""

    def __init__(self, store: Store, li, public, name: str, blocked, games) -> None:
        self.store, self.li, self.name = store, li, name
        self.public = public  # requests without our token
        self.blocked = blocked  # why we may not play now, or ""
        self.games = games  # the games in progress
        self.next_look = 0.0
        self.asked = self.last_asked = self.seen = -1e9
        self.was_playing = False
        self.away = False  # we have paused in the tournament

    def change(self, event: dict, **fields) -> None:
        events = self.store.get("arenas", {})
        events[event["id"]] = {**event, **events.get(event["id"], {}), **fields}
        event.update(fields)
        self.store.set("arenas", events)

    def post(self, path: str, **form) -> bool:
        """False if Lichess says no. Anything else that goes wrong is raised."""
        try:
            self.li.request("POST", path, data=form)
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code not in {400, 403}:
                raise
            log.warning("Lichess refused %s: %s", path, e.response.text[:200])
            return False
        return True

    def look(self, now: float) -> None:
        """Join every tournament that fits and is still to come."""
        if not self.store.get("in_team"):
            self.store.set("in_team", self.post(f"/team/{TEAM}/join"))
            log.info("Joining the team %s: %s", TEAM, self.store.get("in_team"))
        # Team pages are public. With our token Lichess would want one more permission.
        r = self.public.request("GET", f"/api/team/{TEAM}/arena", params={"max": 30})
        found = [read(requests.models.complexjson.loads(x)) for x in r.text.splitlines() if x.strip()]
        known = self.store.get("arenas", {})
        for event in found:
            old = known.get(event["id"])
            if old and old.get("joined"):
                if (old["start"], old["end"]) != (event["start"], event["end"]):
                    self.change(old, start=event["start"], end=event["end"])  # it was moved
                continue
            open_now = fits(event) and now < pairing_ends(event)
            if open_now and self.post(f"/api/tournament/{event['id']}/join"):
                log.info("Joined %s: %s", event["id"], event["name"])
                self.change(event, joined=True)
            elif open_now:
                self.store.set("in_team", False)  # perhaps that is why: join the team again
        listed = {e["id"] for e in found}
        for event in planned(self.store):
            if event["start"] > now and event["id"] not in listed:
                log.info("%s was taken off the list", event["id"])
                self.change(event, over=True)

    def leave(self, event: dict) -> None:
        self.away = True
        log.info("Pausing in %s", event["id"])
        self.post(f"/api/tournament/{event['id']}/withdraw")

    def step(self, now: float) -> None:
        for event in planned(self.store):
            if event["start"] - REMIND <= now < event["start"] and not event.get("reminded"):
                self.change(event, reminded=True)
                self.store.alert(f"arena:{event['id']}:soon", reminder(event, now, health(self.store, now)))
        event = quiet(self.store, now)
        if event and now >= event["start"] - STEP_OUT and not self.away and self.other_game(event):
            self.leave(event)
        if event := running(self.store, now):
            self.play(event, now)
        for event in planned(self.store):
            if now >= event["end"] + 5:
                self.finish(event, now)
        if now >= self.next_look and not quiet(self.store, now):
            self.next_look = now + 300  # sooner again if this fails
            self.look(now)
            self.next_look = now + LOOK

    def other_game(self, event: dict) -> bool:
        """A game of ours that began before the tournament is still going on."""
        rows = [self.store.game(g) for g in self.games()]
        return any(r and not r["arena"] and r["started_at"] < event["start"] for r in rows)

    def play(self, event: dict, now: float) -> None:
        playing = bool(self.games())
        why = self.blocked()
        if playing:
            self.asked = -1e9  # the request ended with the pairing
        elif why == "restarting":
            pass
        elif why:
            if not self.away:
                self.leave(event)
        elif now < pairing_ends(event) and self.time_to_ask(now):
            self.last_asked = now
            if self.post(f"/api/tournament/{event['id']}/join", pairMeAsap="true"):
                self.asked, self.away = now, False
        if now - self.seen >= 60 or (self.was_playing and not playing):
            self.seen = now
            if place := self.place(event)[1]:
                text = live_text(self.store, event, place)
                self.store.set("arena_live", {"id": event["id"], **place, "text": text})
        self.was_playing = playing

    def place(self, event: dict) -> tuple[dict, dict | None]:
        """Lichess's answer and our line in it. The table comes in pages of ten."""
        path = f"/api/tournament/{event['id']}"
        data = self.li.request("GET", path).json()
        ours, page = standing(data, self.name), 2
        while not ours and (page - 1) * 10 < data["nbPlayers"] and page <= 10:
            ours = standing(self.li.request("GET", path, params={"page": page}).json(), self.name)
            page += 1
        return data, ours

    def time_to_ask(self, now: float) -> bool:
        return now - self.asked >= ASK_AGAIN and now - self.last_asked >= ASK_LEAST

    def finish(self, event: dict, now: float) -> None:
        """The final place, after our last game has ended and is in our own list."""
        late = now > event["end"] + LAST_GAMES
        open_games = self.store.where("arena=? AND result IS NULL", (event["id"],))
        if not late and (self.games() or open_games):
            return
        data, place = self.place(event)
        if not data.get("isFinished") and not late:
            return
        self.change(event, over=True)
        self.away = False
        self.store.alert(f"arena:{event['id']}:end", final_text(self.store, event, place))

    def run(self) -> None:
        while True:
            try:
                self.step(time.time())
            except Exception as e:
                # The next try is a few seconds away; the token must never reach the log.
                code = getattr(getattr(e, "response", None), "status_code", "")
                log.warning("Tournament step failed: %s %s", type(e).__name__, code)
                time.sleep(10)
            time.sleep(3)


def start(token: str, blocked, games, make_li) -> None:
    """In a thread with its own database and Lichess connections."""

    def work() -> None:
        store, li = Store(), make_li(token)
        name = ""
        while not name:
            try:
                name = li.account()["username"]
            except Exception as e:
                log.warning("Not connected yet: %s", type(e).__name__)
                time.sleep(20)
        Arena(store, li, make_li(""), name, lambda: blocked(store), games).run()

    threading.Thread(target=work, daemon=True, name="arena").start()
