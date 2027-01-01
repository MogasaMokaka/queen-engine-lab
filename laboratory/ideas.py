"""What the laboratory tries, and when an idea has won or is closed.

An idea has at most three attempts. An attempt is a row of matches against the newest approved version;
the first one that is not won ends it. After three attempts without success the idea is closed for good.
An attempt that wins everything makes its idea a winner: that waits for the owner, nothing goes live.

Idea A: half of the search threads use a second network of ours.
Idea B: an endgame network takes over when few pieces are left. Its networks come from Kaggle.
Both ideas were seen in MoruMori (github.com/VSHT3/MoruMori-1); the code and the networks are our own.
"""

MOST_ATTEMPTS = 3
TITLES = {"A": "different networks on threads", "B": "endgame network", "C": "threats as inputs"}
PHONE_NODES = 684_126  # what the phone looks at in a move, as in the live phone match
# How fast 8 threads with two networks are on ARM beside 8 threads with one (laboratory/speed.json).
TWO_NETWORKS_SPEED = 1.0
# Ours, nearly as strong as the live one. The first has the same data and another error curve, the second
# is from an earlier family, the third is the newest, with lessons from our mistakes.
SECOND = ("leela-20-1024-25.nn", "leela-8-1024-25.nn", "leela-22-1024-25.nn")
CHOICE_GAMES = 3000


def sprt(tc: str, threads: int, size: int, most: int) -> dict:
    """Ends when one answer is 20 times as likely: no gain, or a gain of 5 Elo."""
    return {"rule": "sprt", "gain": [0, 5], "tc": tc, "threads": threads, "hash": size, "max": most}


def fixed(rule: str, tc: str, threads: int, size: int, games: int) -> dict:
    """All games are played. "win": better by more than the margin; "not worse": as for the live phone."""
    return {"rule": rule, "tc": tc, "threads": threads, "hash": size, "max": games}


STAGES = {
    "A": (
        ("fast4", "fast, 4 threads", sprt("5+0.05", 4, 64, 6000)),
        ("fast8", "fast, 8 threads", sprt("8+0.08", 8, 64, 4000)),
        ("long", "long, 4 threads", fixed("win", "20+0.2", 4, 128, 2000)),
        ("phone", "phone speed, 8 threads", fixed("not worse", "nodes", 8, 128, 2000)),
    ),
    "B": (
        ("fast", "fast", sprt("3+0.03", 1, 16, 10_000)),
        ("long", "long", fixed("win", "60+0.6", 1, 64, 3000)),
        ("phone", "phone speed", fixed("not worse", "nodes", 1, 64, 2000)),
    ),
}
CHOICE = fixed("choice", "3+0.03", 1, 16, CHOICE_GAMES)
PROOF = fixed("choice", "1+0.01", 1, 16, 20)  # the whole way with a handful of games; counts for nothing


def add_nodes(match: dict) -> dict:
    if match["tc"] == "nodes":
        speed = TWO_NETWORKS_SPEED if match["threads"] > 1 else 1.0
        match |= {"tc": "inf", "a_nodes": round(PHONE_NODES * speed), "b_nodes": PHONE_NODES}
    return match


def match(name: str, title: str, rules: dict, new: list[str]) -> dict:
    return add_nodes({"name": name, "title": title, **rules, "new": new})


def threads_matches(attempt: int) -> list[dict]:
    new = [f"Second Network File={SECOND[attempt - 1]}"]
    return [match(f"L_A{attempt}_{n}", t, rules, new) for n, t, rules in STAGES["A"]]


def endgame_choices(attempt: int, networks: list[dict]) -> list[dict]:
    """One match for each network and border: {"file", "borders"}."""
    out = []
    for net in networks:
        for border in net["borders"]:
            new = [f"Endgame Network File={net['file']}", f"Endgame Pieces={border}"]
            word = f"{net['file'].split('.')[0].split('-')[-1]}_{border}"
            title = f"up to {border} pieces, {net['title']}"
            out.append(match(f"L_B{attempt}_choice_{word}", title, CHOICE, new))
    return out


def endgame_matches(attempt: int, new: list[str]) -> list[dict]:
    return [match(f"L_B{attempt}_{n}", t, rules, new) for n, t, rules in STAGES["B"]]


def next_match(idea: str, state: dict, results: dict[str, dict], networks: dict) -> dict | None:
    """The match this idea needs now, or None: it is over, or it waits for networks. Notes in `state`
    what follows from finished matches; `results` has the verdict of each finished match by its name."""
    s = state.setdefault(idea, {"state": "open", "attempt": 1, "failed": []})
    while s["state"] == "open":
        number, chosen = s["attempt"], []
        if idea == "A":
            matches = threads_matches(number)
        else:
            nets = networks.get(str(number))
            if nets is None:
                return None
            if not nets:  # the training failed for good
                fail(s, f"training {number}")
                continue
            choices = endgame_choices(number, nets)
            for m in choices:
                if m["name"] not in results:
                    return m
            chosen = max(choices, key=lambda m: results[m["name"]]["elo"])["new"]
            if results[best_of(choices, results)]["elo"] <= 0:
                fail(s, best_of(choices, results))
                continue
            matches = endgame_matches(number, chosen)
        open_ones = [m for m in matches if m["name"] not in results]
        lost = [m["name"] for m in matches if m["name"] in results and not results[m["name"]]["won"]]
        if lost:
            fail(s, lost[0])
        elif open_ones:
            return open_ones[0]
        else:
            s |= {"state": "won", "new": matches[0]["new"], "matches": [m["name"] for m in matches]}
    return None


def best_of(choices: list[dict], results: dict[str, dict]) -> str:
    return max((m["name"] for m in choices), key=lambda n: results[n]["elo"])


def fail(s: dict, name: str) -> None:
    s["failed"].append(name)
    if s["attempt"] >= MOST_ATTEMPTS:
        s["state"] = "closed"
    else:
        s["attempt"] += 1
