"""The few Lichess requests we make outside the official client, one at a time."""

import io
import threading
import time
from datetime import timedelta

import chess
import chess.pgn
import requests

from bot.settings import LICHESS, USER_AGENT
from lab.stats import queen_game

UNCOUNTED = {"aborted", "noStart", "unknownFinish"}
RUNNING = {"created", "started"}


class BadToken(Exception):
    """Lichess refused the token."""


class Lichess:
    def __init__(self, token: str) -> None:
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        self.lock = threading.Lock()
        self.wait_until = 0.0
        self.backoff = 60

    def request(self, method: str, path: str, **kw) -> requests.Response:
        with self.lock:
            if (left := self.wait_until - time.monotonic()) > 0:
                raise requests.ConnectionError(f"rate limited, {left:.0f} s left")
            r = self.session.request(method, LICHESS + path, timeout=15, **kw)
            if r.status_code == 429:
                # At least a minute, and longer every time it happens again.
                self.wait_until = time.monotonic() + self.backoff
                self.backoff = min(self.backoff * 2, 3600)
            elif r.ok:
                self.backoff = 60
        if r.status_code == 401:
            raise BadToken("Lichess does not accept the token")
        r.raise_for_status()
        return r

    def account(self) -> dict:
        return self.request("GET", "/api/account").json()

    def game(self, game_id: str) -> dict:
        params = {"pgnInJson": "true", "clocks": "false", "evals": "false", "opening": "false"}
        headers = {"Accept": "application/json"}
        return self.request("GET", f"/game/export/{game_id}", params=params, headers=headers).json()

    def busy(self, names: list[str]) -> set[str]:
        """Of these players, the ones that are offline or in a game now."""
        params = {"ids": ",".join(n.lower() for n in names[:100])}
        found = self.request("GET", "/api/users/status", params=params).json()
        free = {x["id"] for x in found if x.get("online") and not x.get("playing")}
        return {n.lower() for n in names} - free

    def bots(self) -> list[dict]:
        r = self.request("GET", "/api/bot/online", params={"nb": 512})
        return [requests.models.complexjson.loads(x) for x in r.text.splitlines() if x.strip()]

    def games_since(self, username: str, since_ms: int) -> list[str]:
        """IDs of our finished games since a moment, to catch up after a break."""
        params = {"since": since_ms, "max": 100, "moves": "false"}
        headers = {"Accept": "application/x-ndjson"}
        r = self.request("GET", f"/api/games/user/{username}", params=params, headers=headers)
        return [requests.models.complexjson.loads(x)["id"] for x in r.text.splitlines() if x.strip()]


def start_computer_game(li: Lichess, level: int) -> str:
    """Start a 5+0 game against Lichess's own computer. Returns the game ID."""
    form = {
        "level": level,
        "clock.limit": 300,
        "clock.increment": 0,
        "color": "random",
        "variant": "standard",
    }
    return li.request("POST", "/api/challenge/ai", data=form).json()["id"]


def clock_text(clock: dict | None) -> str:
    if not clock:
        return "no clock"
    minutes = clock["initial"] / 60
    return f"{minutes:g}+{clock['increment']}"


def draw_reason(board: chess.Board) -> str:
    if board.is_stalemate():
        return "Stalemate"
    if board.is_insufficient_material():
        return "Draw, not enough pieces to mate"
    if board.is_repetition(3):
        return "Draw by repetition"
    if board.is_fifty_moves():
        return "Draw by the 50-move rule"
    return "Draw by agreement"


def describe(data: dict, me: str) -> dict:
    """Turn a Lichess game export into the fields of a `games` row."""
    if not me or not me.strip():
        raise ValueError("LICHESS_USERNAME is empty; refusing to guess colour")
    white = data["players"]["white"]
    is_white = white.get("user", {}).get("name", "").lower() == me.lower()
    mine, other = (white, data["players"]["black"]) if is_white else (data["players"]["black"], white)
    user = other.get("user", {})
    level = other.get("aiLevel") or 0
    fields = {
        "opponent": f"Computer level {level}" if level else user.get("name", "Anonymous"),
        "opponent_is_bot": int(bool(level) or user.get("title") == "BOT"),
        "computer": level,
        "opponent_rating": other.get("rating"),
        "colour": "white" if is_white else "black",
        "speed": data.get("speed"),
        "clock": clock_text(data.get("clock")),
        "rated": int(bool(data.get("rated"))),
        "started_at": data["createdAt"] / 1000,
    }
    if data.get("tournament"):
        fields["arena"] = data["tournament"]
    status = data["status"]
    if status in RUNNING:
        return fields
    fields |= {"ended_at": data["lastMoveAt"] / 1000, "done": 1, "lost_on_time": 0}
    game = chess.pgn.read_game(io.StringIO(data.get("pgn", "") or f"*\n{data.get('moves', '')}"))
    board = game.end().board()
    plies = len(board.move_stack)
    fields["moves"] = (plies + 1) // 2
    winner = data.get("winner")
    if status in UNCOUNTED or (plies < 2 and not winner):
        return fields | {"result": "aborted", "ending": "Aborted"}
    result = "draw" if not winner else "win" if (winner == "white") == is_white else "loss"
    loser = "We" if result == "loss" else "Opponent"
    if result == "draw":
        ending = "Draw, time ran out but no mate possible" if status == "outoftime" else draw_reason(board)
    else:
        ending = {
            "mate": "Checkmate",
            "resign": f"{loser} resigned",
            "outoftime": f"{loser} ran out of time",
            "timeout": f"{loser} left the game",
        }.get(status, f"Ended by {status}")
    fields |= {"result": result, "ending": ending}
    fields["lost_on_time"] = int(result == "loss" and status in {"outoftime", "timeout"})
    diff = mine.get("ratingDiff")
    fields["rating_diff"] = diff
    if mine.get("rating") is not None:
        fields["rating"] = mine["rating"] + (diff or 0)
    game.headers["White"], game.headers["Black"] = ("me", "other") if is_white else ("other", "me")
    queen = queen_game(game, "me")
    fields |= {
        "queen_move": queen.first_move,
        "queen_out_by_6": int(queen.out_by_6),
        "castled": int(queen.castled),
    }
    return fields


def short_time(seconds: float) -> str:
    return str(timedelta(seconds=int(seconds)))
