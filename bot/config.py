"""Builds the lichess-bot configuration from the client's own current default file."""

from pathlib import Path

import yaml

from bot.settings import BASE, CLIENT, EXTRA, GAMES, LIVE_ENGINE, QUEEN_STYLE, STATE


def build(rated: bool, threads: int = 1, live: Path = LIVE_ENGINE, options: dict | None = None) -> dict:
    """`rated` stays False until the first casual test games went well. The token is not written here."""
    config = yaml.safe_load((CLIENT / "config.yml.default").read_text(encoding="utf-8"))
    config["token"] = "from-environment"
    engine = config["engine"]
    engine.update(dir=str(live.parent), name=live.name, protocol="uci", ponder=True)
    engine["draw_or_resign"].update(resign_enabled=False, offer_draw_enabled=False)
    engine["uci_options"] = {
        "Move Overhead": 100,
        "Threads": threads,
        "Hash": 128,
        "QueenStyle": QUEEN_STYLE,
        "OwnBook": False,
        **(options or {}),  # changes that won their test
    }
    engine["homemade_options"] = {}
    # The engine itself allows for the measured delay; see client/extra_game_handlers.py.
    config["move_overhead"] = 50
    config["quit_after_all_games_finish"] = True
    config["pgn_directory"] = str(GAMES)
    modes = ["casual", "rated"] if rated else ["casual"]
    config["challenge"].update(
        concurrency=1,
        sort_by="first",
        preference="human",
        accept_bot=True,
        only_bot=False,
        min_base=BASE[0],
        max_base=BASE[1],
        min_increment=EXTRA[0],
        max_increment=EXTRA[1],
        bullet_requires_increment=False,
        variants=["standard"],
        time_controls=["bullet", "blitz", "rapid", "classical"],
        modes=modes,
    )
    config["greeting"] = {
        "hello": "Hi {opponent}! Good luck, have fun!",
        "goodbye": "Good game!",
        "hello_spectators": "",
        "goodbye_spectators": "",
    }
    config["matchmaking"].update(
        allow_matchmaking=True,
        allow_during_games=False,
        challenge_variant="standard",
        challenge_timeout=1,
        # Who is asked, and for which game, is decided in bot/matching.py.
        challenge_initial_time=[180],
        challenge_increment=[0],
        challenge_mode="rated" if rated else "casual",
        challenge_filter="none",
    )
    return config


def write(rated: bool, threads: int = 1, live: Path = LIVE_ENGINE, options: dict | None = None) -> Path:
    path = STATE / "lichess-bot.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(build(rated, threads, live, options), sort_keys=False), encoding="utf-8")
    return path
