"""The background work, in order. Finished jobs are skipped, so the list can grow."""

import json
import os
from dataclasses import dataclass, field
from datetime import datetime

from bot.settings import TZ
from lab import book_test, wide_test
from lab.match import RESULTS, ROOT, TOOLS, WORK
from lab.promote import most_threads, threads_so_far


@dataclass
class Job:
    name: str
    title: str  # plain words for Telegram
    module: str  # run as python -m MODULE ARGS
    args: list[str] = field(default_factory=list)
    games: int = 0  # for progress and time left; 0 when unknown
    parallel: bool = True  # takes --concurrency
    folder: str = ""  # where its games are, when not in the folder of its own name

    @property
    def games_in(self) -> str:
        return self.folder or self.name


PART_A = "../queen-tools/builds/part-a.exe"
STYLE_BUILD = "../queen-tools/builds/queen-2b53cb688439.exe"  # used by matches A, B and C
PART_B = "../queen-tools/builds/part-b.exe"  # can load a book from a file
OWN = f"Book File={(ROOT / 'data' / 'own_book.txt').as_posix()}"
PLAIN = "OwnBook=false"


def match(
    name: str, title: str, a: list[str], b: list[str], engine: str = PART_A, *more: str, games: int = 400
) -> Job:
    args = [name, "--a-cmd", engine, "--b-cmd", engine, "--games", str(games), "--tc", "2+0.02"]
    return Job(name, title, "lab.match", [*args, *more, "--a", *a, "--b", *b], games)


HALF = ["Style Develop=18", "Style Space=1", "Style Near=2", "Style Support=4", "Style Castle=15"]

TIME_B = "../queen-tools/builds/time-b.exe"  # own time plan, and playing on when ahead


def versus(name: str, title: str, tc: str, cap: int, *more: str, games: int = 400, plan: bool = True) -> Job:
    """New engine against the first live one, at a tenth or so of the real clock. `cap` is the
    live version's fixed limit for one move in milliseconds, scaled down with the clock.
    With plan=False both use the old fixed limit, so only the playing differs."""
    old = f"Max Move Time={cap}"
    new = [PLAIN] if plan else [PLAIN, old]
    args = [name, "--a-cmd", TIME_B, "--b-cmd", PART_A, "--games", str(games), "--tc", tc]
    return Job(name, title, "lab.match", [*args, *more, "--a", *new, "--b", PLAIN, old], games)


BASE = "../queen-tools/builds/base-5.exe"
# These need this laptop: its heat, its eight cores, its clock on Lichess. All others can run on GitHub.
LAPTOP = ("T_threads_", "C_", "L_", "live_heat", "P_power", "P_build")
# At 3 seconds a game (folder P_power_match, 62 games) the fixed time that is kept back made the real
# thinking times differ 2.4 times instead of 1.74, so that match does not count. This is the second one.
MATCH, MATCH_GAMES = "P_power_match_slow", 1_000
REPORT = RESULTS / "king_defence" / "report.json"
TABLES = ";".join((TOOLS / "syzygy" / k).as_posix() for k in ("wdl", "dtz"))
ROUNDS = 10
ENDINGS = ["--openings", "endings.epd", "--part", "endgames only"]


def sprt(name: str, title: str, new: list[str], *more: str, build: str = BASE) -> Job:
    """One change alone, new against old, until the answer is clear. A proven change is then
    kept, and becomes part of the next live version (see lab/promote.py)."""
    args = [name, build, build, "--title", title, *more]
    return Job(name, title, "lab.sprt", [*args, "--a", *new] if new else args)


def switch(name: str, title: str, *more: str) -> Job:
    return sprt(f"S_{name.lower()}", title, [f"P {name}=1"], *more)


def on_laptop(name: str) -> bool:
    return name.startswith(LAPTOP)


def threads(n: int, most: int) -> Job:
    """Against the best number of threads so far, with a longer clock: threads need time."""
    before = threads_so_far()
    title = f"{n} processor threads instead of {before}"
    more = ["--tc", "3+0.03", "--max", str(most), "--b", f"Threads={before}"]
    return sprt(
        f"T_threads_{n}", title, [f"Threads={n}", "Hash=64"], *more, "Hash=64", "--live", f"Threads={n}"
    )


def quick_gains() -> list[Job]:
    clock = ["C_reserve", "--build", BASE, "--games", "1000", "--speed", "10", "--cores", "0", "7"]
    clock += ["--title", "Clock: less time kept back", "--new", "P CLOCK_RESERVE=115", "P CLOCK_LEAST=55"]
    again = ["--tc", "3+0.03", "--max", "1500", "--b", "Threads=1", "Hash=64", "--live", "Threads=2"]
    return [
        # Played on the laptop and again on GitHub, to see whether both agree.
        sprt("check_threads_2", "GitHub check: 2 threads instead of 1", ["Threads=2", "Hash=64"], *again),
        threads(2, 1500),
        threads(4, 1000),
        Job("C_reserve", "Clock: less time kept back", "lab.real_clock", clock),
        # How many threads can the live bot use without getting too hot?
        Job("live_heat", "Practice run: temperature of the live bot", "lab.live_heat", parallel=False),
        # The best processor speed and number of threads, then against today's live setup.
        Job("P_power", "Laptop: speed and heat of each setting", "lab.power_test", ["measure"]),
        # Before the match, so that it is played by the engine that may go live.
        Job("P_build", "Laptop: building and checking the new version", "lab.checkup", ["--build"], 0, False),
        Job(
            "P_power_match",
            "Laptop: best setting against today's",
            "lab.power_test",
            ["match"],
            MATCH_GAMES,
            folder=MATCH,
        ),
        switch("BUCKETS", "Hash table: four places for each position"),
        sprt("H_hash_4x", "Four times the hash table", ["Hash=4"], "--b", "Hash=1", "--live", "Hash=512"),
        sprt("Y_tables", "Endgame tables with 3 to 5 pieces", [f"Syzygy Path={TABLES}"], *ENDINGS),
        sprt("S_check_extension", "Search: no extra move after every check", ["P CHECK_EXTENSION=0"]),
        switch("QS_HASH", "Search: stored move first in captures"),
        # Only when the laptop stays cool with 4: the live bot could not use 6 otherwise.
        *([threads(6, 600)] if most_threads() >= 4 else []),
    ]


def king_fixes() -> list[Job]:
    """The fix for the largest group of mistakes is tested first."""
    tuned = sprt(
        "K_king_tuned",
        "King defence: numbers learned from Stockfish's scores",
        [],
        "--a-file",
        str(RESULTS / "king_defence" / "tuned.txt"),
    )
    care = sprt("K_king_care", "King defence: no skipped moves under attack", ["P KING_CARE=1"])
    centre = sprt("K_king_centre", "King defence: castle in time", ["P KING_CENTRE=40"])
    first = {"castling": centre, "pruning": care, "late": care}
    groups = json.loads(REPORT.read_text(encoding="utf-8"))["groups"] if REPORT.exists() else {}
    order = [first.get(g, tuned) for g in sorted(groups, key=groups.get, reverse=True)]
    return list({j.name: j for j in [*order, tuned, care, centre]}.values())


def network_round(n: int) -> list[Job]:
    title, more = f"Our own network, round {n}", ["--round", str(n)]
    file = (WORK / "network" / f"round-{n}" / "network.nn").as_posix()
    if "QUEEN_RESULTS" in os.environ:  # on GitHub: from the repository
        file = (RESULTS / "network" / f"network-{n}.nn").as_posix()
    # On GitHub the machine that plays the games also scores them.
    scoring = [Job(f"nn_teach_{n}", f"{title}: Stockfish scores the positions", "lab.nn", ["teach", *more])]
    if "QUEEN_RESULTS" in os.environ:
        scoring = []
    return [
        Job(f"nn_data_{n}", f"{title}: playing training games", "lab.nn", ["data", *more]),
        *scoring,
        Job(f"nn_train_{n}", f"{title}: training", "lab.nn", ["train", *more]),
        sprt(f"N_network_{n}", title, [f"Network File={file}"]),
    ]


def learning_round(n: int) -> list[Job]:
    """A network round that also learns from our lost games, see lab/hard.py."""
    title, more = f"Our own network, round {n}", ["--round", str(n)]
    find = Job(f"hard_{n}", f"{title}: learning from lost games", "lab.hard", ["hard", *more])
    check = Job(f"learned_{n}", f"{title}: did it learn from them?", "lab.hard", ["learned", *more])
    data, *between, match = network_round(n)
    return [find, data, *between, check, match]


# The same networks with larger scores: the scale was found with nearly all pieces on the board.
OTHER_SIZES = {
    "17": "Leela network 17: trained from the start on both data sources mixed",
    "18": "Leela network 18: network 3 trained on with the new data",
    "19": "Leela network 19: network 3 trained on with both data sources mixed",
    "11": "Leela network 9 once more, with scores 19% larger",
    "12": "Leela network 3 once more, with scores 18% larger",
    "13": "Leela network 9 once more, with scores 40% larger",
    "14": "Leela network 9 once more, the scores of each game phase matched",
}


def leela_networks() -> list[Job]:
    """Networks trained on Kaggle from public Leela games, see kaggle/ and lab/convert.py. Named
    leela-NUMBER-WIDTH-RESULT.nn: the result's weight in per cent."""
    jobs = []
    for file in sorted((RESULTS / "network").glob("leela-*.nn"), key=lambda f: int(f.stem.split("-")[1])):
        _, number, width, weight = file.stem.split("-")
        title = f"Leela network {number}: {width} wide, game result {weight}%"
        title = OTHER_SIZES.get(number, title)
        jobs.append(sprt(f"N_leela_{number}", title, [f"Network File={file.as_posix()}"]))
        if number == "9":
            # It lost, but its scores in endgames are a quarter smaller than those of network 3.
            title = "Leela network 9 once more, counted fully in endgames"
            full = [f"Network File={file.as_posix()}", "P NET_MATERIAL=0"]
            jobs.append(sprt("N_leela_9_full", title, full))
        if number == "11":
            title = "Leela network 9 once more, scores 19% larger and counted fully in endgames"
            full = [f"Network File={file.as_posix()}", "P NET_MATERIAL=0"]
            jobs.append(sprt("N_leela_11_full", title, full))
    return jobs


def duels() -> list[Job]:
    """Two of our networks directly against each other, all else equal: asked for by the training loop in
    cloud/results/network/duels.json. Only an answer: a duel never makes a new version."""
    file, home = RESULTS / "network" / "duels.json", RESULTS / "network"
    rows = json.loads(file.read_text(encoding="utf-8")) if file.exists() else []
    jobs = []
    for d in rows:
        if (home / d["a"]).is_file() and (home / d["b"]).is_file():
            a, b = (f"Network File={(home / d[x]).as_posix()}" for x in "ab")
            more = ("--max", "2000", "--fixed", "--b", b)
            jobs.append(sprt(d["name"], d["title"], [a], *more))
    return jobs


def own_book() -> list[Job]:
    """The owner, 29 December: a small sound book, used only if it gains; see lab/book_test.py."""
    title = "Our own opening book against no book"
    job = Job(book_test.NAME, title, "lab.book_test", ["book"], book_test.GAMES)
    return [job] if book_test.ready() else []


def bigger_book() -> list[Job]:
    """After the wider book won: a larger one of the same kind against it."""
    t = wide_test.BIG
    return [Job(t.name, t.title, "lab.wide_test", ["wide"], wide_test.GAMES)] if t.ready() else []


def wider_book() -> list[Job]:
    """The owner, 29 December: after Leela's networks and the long match; see lab/wide_test.py."""
    job = Job(wide_test.NAME, wide_test.TITLE, "lab.wide_test", ["wide"], wide_test.GAMES)
    return [job] if wide_test.ready() else []


def full_strength(version: str) -> Job:
    title = f"Version {version} against full-strength Stockfish"
    return Job(f"F_stockfish_{version}", title, "lab.full", ["full", version], 100)


def clock_plans() -> list[Job]:
    """The owner, 29 December: a clock that follows the position, before the hash tests."""
    from lab import clock_test as c

    if not c.ready():
        return []
    sizes = {180: c.MOST, 300: c.ALSO}
    return [
        Job(f"{c.NAME}_{b}", f"Smarter clock in {b // 60}+0", "lab.clock_test", ["clock", str(b)], n)
        for b, n in sizes.items()
        if c.plans(b)  # nothing for 5+0 before a plan is proven in 3+0
    ]


def short_games() -> list[Job]:
    """What decides our 3+0 games. The planner, 30 December: right after the networks."""
    from lab import short_test as s

    if not s.ready():
        return []
    return [
        Job(n, title, "lab.short_test", ["short"], s.clock_of(n)[2]) for n, (title, *_) in s.TESTS.items()
    ]


def bigger_hash() -> list[Job]:
    from lab import hash_test as h

    out = []
    for n in h.SIZES:
        title = f"Hash table: {n} MB instead of {h.TODAY}, 3-minute games"
        out.append(Job(h.name(n), title, "lab.hash_test", ["hash", str(n)], h.GAMES))
    return [*out, Job("H_hash_choice", "Hash table: the best size", "lab.hash_test", ["choose"])]


def wide_network(n: int) -> list[Job]:
    """The same positions, a network twice as wide: slower, but does it see more?"""
    title = f"Our own network, round {n}, twice as wide"
    file = (RESULTS / "network" / f"network-wide-{n}.nn").as_posix()
    if "QUEEN_RESULTS" not in os.environ:
        file = (WORK / "network" / f"round-{n}" / "network-wide.nn").as_posix()
    return [
        Job(f"nn_train_wide_{n}", f"{title}: training", "lab.nn", ["train", "--wide", "--round", str(n)]),
        sprt(f"N_wide_{n}", title, [f"Network File={file}"]),
    ]


def search_numbers() -> list[Job]:
    from lab import tuning

    title, first = "Search: learning numbers for the new network", tuning.SERIES + 1
    rounds = [
        Job(f"tuning_{n}", f"{title}, round {n % 10}", "lab.tuning", ["numbers", "--round", str(n)])
        for n in range(first, first + tuning.ROUNDS)
    ]
    title = "Search: numbers learned with the new network"
    return [*rounds, sprt("S_numbers_leela", title, [], "--a-file", str(tuning.tuned(first)))]


def searching() -> list[Job]:
    return [
        switch("SINGULAR", "Search: look deeper at the only good move"),
        switch("CORRECTION", "Search: learn from wrong static scores"),
        switch("CAPTURE_HISTORY", "Search: better order of captures"),
        switch("RESEARCH_DEPTH", "Search: smarter second looks"),
        switch("HISTORY_PRUNING", "Search: skip moves that kept failing"),
        switch("LMR_CUT", "Search: less depth where a refutation is expected"),
        switch("CLOCK_BY_WORK", "Clock: more time for hard decisions"),
        switch("PROBCUT", "Search: trust very good captures sooner"),
        switch("FOLLOW_MORE", "Search: remember plans four half moves long"),
        switch("LMR_TAKE", "Search: less depth when a capture is best"),
        switch("PRUNE_BY_REAL_DEPTH", "Search: skip quiet moves by their real depth"),
        switch("RAZOR", "Search: give up hopeless lines sooner"),
        switch("RFP_HALF", "Search: careful scores far above the target"),
        switch("CORRECTION_MOVES", "Search: learn wrong scores by the last moves too"),
        switch("HISTORY_PAWNS", "Search: remember moves by pawn structure"),
        switch("HISTORY_BY_SCORE", "Search: learn from what a move does to the score"),
        switch("LESS_AFTER_BEST", "Search: less depth once a good move is found"),
        switch("NULL_CUT", "Search: pass only where a cutoff is expected"),
        switch("LMR_CAPTURES", "Search: less depth for late captures"),
        switch("HISTORY_BY_TABLE", "Search: reward stored refutations"),
        switch("NET_MATERIAL", "Evaluation: the network counts less in endgames"),
        switch("FADE", "Evaluation: a lead fades without progress"),
    ]


IDEAS = "../queen-tools/builds/ideas-1.exe"  # its own program, so that version 4 stays as it is


def laptop_ideas() -> list[Job]:
    """The owner, 29 December: the laptop is free, so it tests these one after the other. No title
    in the command: a pass is reported, but joins a version only with the next build of the engine.
    Without a clear answer GitHub goes on with them."""
    ideas = (
        ("refuted", "less depth after many refuted moves", "P REFUTED=1"),
        ("history_danger", "learn moves to and from attacked squares apart", "P HISTORY_DANGER=1"),
        ("keep_line", "more care where a main line once went", "P KEEP_LINE=1"),
        ("singular_six", "test the only good move sooner", "P SINGULAR_FROM=6"),
    )
    if not (ROOT / IDEAS).exists():
        return []
    return [
        Job(f"L_{n}", f"Search: {title}", "lab.sprt", [f"L_{n}", IDEAS, IDEAS, "--max", "3000", "--a", new])
        for n, title, new in ideas
    ]


def margins() -> list[Job]:
    """The numbers that depend on the network's scores were found with a network of ours that was
    much weaker. Do they still fit the ones from Leela data? On the laptop, one after the other."""
    tests = (
        ("full_weight", "the network counts fully in endgames", ["P NET_MATERIAL=0"]),
        ("rfp_less", "stop sooner when far above the target", ["P RFP_MARGIN=62"]),
        ("rfp_more", "stop later when far above the target", ["P RFP_MARGIN=100"]),
        ("futility_less", "skip hopeless quiet moves sooner", ["P FUTILITY_BASE=70", "P FUTILITY_STEP=70"]),
        ("futility_more", "skip hopeless quiet moves later", ["P FUTILITY_BASE=130", "P FUTILITY_STEP=115"]),
    )
    return [
        Job(
            f"L_new_{n}",
            f"New network: {title}",
            "lab.sprt",
            [f"L_new_{n}", BASE, BASE, "--max", "3000", "--a", *x],
        )
        for n, title, x in tests
    ]


def open_questions() -> list[Job]:
    """Fixed choices of the search that no match has ever looked at. On the laptop, with the network
    that is live; a pass is played again on GitHub."""
    tests = (
        ("null_more", "search less deep after passing", "P NULL_BASE=4"),
        ("checks_plain", "no extra depth for checks", "P CHECK_EXTENSION=0"),
        ("history_step_less", "skip moves with a bad record sooner", "P HISTORY_STEP=700"),
        ("history_step_more", "skip moves with a bad record later", "P HISTORY_STEP=2000"),
        ("singular_eight", "test the only good move later", "P SINGULAR_FROM=8"),
        ("qs_hash", "stored moves in the capture search", "P QS_HASH=1"),
        ("aspiration", "a narrower search window", "P ASPIRATION=11"),
        ("null_less", "search deeper after passing", "P NULL_BASE=2"),
        ("see_quiet_less", "skip quiet moves that lose material sooner", "P SEE_QUIET=40"),
        ("see_capture_less", "skip losing captures sooner", "P SEE_CAPTURE=80"),
    )
    return [
        Job(
            f"L_open_{n}",
            f"Search: {title}",
            "lab.sprt",
            [f"L_open_{n}", BASE, BASE, "--max", "3000", "--a", x],
        )
        for n, title, x in tests
    ]


def second_chance() -> list[Job]:
    """Ideas that brought nothing with our old network. The one from Leela data judges much better,
    so they are tested once more, the most promising first. A pass is played again on GitHub."""
    ideas = (
        ("CORRECTION_MOVES", 1, "learn wrong scores by the last moves too"),
        ("HISTORY_PAWNS", 1, "remember moves by pawn structure"),
        ("LMR_CUT", 1, "less depth where a refutation is expected"),
        ("NULL_CUT", 1, "pass only where a cutoff is expected"),
        ("CAPTURE_HISTORY", 1, "better order of captures"),
        ("PROBCUT", 1, "trust very good captures sooner"),
        ("RFP_HALF", 1, "careful scores far above the target"),
        ("RAZOR", 1, "give up hopeless lines sooner"),
        ("PRUNE_BY_REAL_DEPTH", 1, "skip quiet moves by the depth they would really get"),
        ("LMR_CAPTURES", 1, "less depth for late captures too"),
        ("FOLLOW_MORE", 1, "learn which moves work after our move before the last"),
        ("HISTORY_BY_TABLE", 1, "learn from stored moves that refute at once"),
        ("HISTORY_BY_SCORE", 1, "judge quiet moves by what they do to the score"),
        ("RESEARCH_DEPTH", 1, "choose the depth of the second look by the score"),
        ("FADE", 1, "scores shrink while nothing happens"),
    )
    more = ("--max", "3000", "--a")
    return [
        Job(
            f"L_again_{n.lower()}",
            f"Again: {title}",
            "lab.sprt",
            [f"L_again_{n.lower()}", BASE, BASE, *more, f"P {n}={v}"],
        )
        for n, v, title in ideas
    ]


def proven_here() -> list[Job]:
    """What passed on the laptop. GitHub plays it again, on its own: only then it can join a version.
    Found there: the only move +18.8 +- 13.6 (1,220 games), last moves +39.7 +- 26.9 (360 games).
    Not decided there, but worth a longer look: passing +6.6 +- 8.4 (3,000 games)."""
    most = ("--max", "12000")
    return [
        sprt("S_singular_six", "Search: test the only good move sooner", ["P SINGULAR_FROM=6"], *most),
        sprt(
            "S_again_correction_moves",
            "Search: learn wrong scores by the last moves too",
            ["P CORRECTION_MOVES=1"],
            *most,
        ),
        # +22.8 +- 16.2 in 870 games.
        sprt(
            "S_history_step_more",
            "Search: skip moves with a bad record later",
            ["P HISTORY_STEP=2000"],
            *most,
        ),
        sprt("S_again_null_cut", "Search: pass only where a cutoff is expected", ["P NULL_CUT=1"], *most),
    ]


def newest_ideas() -> list[Job]:
    """The owner, 29 December: longer memory in the search, next to the bigger networks."""
    most = ("--max", "12000")
    return [
        sprt("S_follow_long", "Search: longer memory, three to six half moves", ["P FOLLOW_LONG=3"], *most),
        switch("EARLY_HISTORY", "Search: own memory for the first moves", *most),
        switch("HINDSIGHT", "Search: correct the depth in hindsight", *most),
        switch("TRIPLE", "Search: three steps deeper for the only move", *most),
        switch("HISTORY_DANGER", "Search: learn moves to and from attacked squares apart", *most),
        sprt("S_follow_three", "Search: memory of three half moves", ["P FOLLOW_LONG=1"], *most),
    ]


def owner_ideas() -> list[Job]:
    """The owner's own ideas that still had no answer on 30 December. Traps: both sides defend the
    same clearly worse positions, one with the switch. Early draws: a repetition counts as a
    little worse than level while the board is still full. The endgame switches are from 28
    December, in games that start as endgames: that shows small gains much sooner."""
    from lab import short_test as s
    from lab import weaker

    bad = ["--openings", "trap_starts.epd", "--part", "from worse positions"]
    title = "Dislike of early draws in level positions"
    return [
        switch("TRAP", "Traps when clearly worse", "--max", "6000", *bad),
        *(
            Job(n, t, "lab.short_test", ["short"], s.clock_of(n)[2])
            for n, (t, *_) in s.TWO_SPEED_TESTS.items()
        ),
        sprt("S_draw_dislike", title, ["P DRAW_DISLIKE=15"], "--max", "6000"),
        # 30 December, from the game against S1hn: never give a pawn away because "it is a draw anyway".
        sprt("S_draw_keep", "Endgame: keep the material when it is a draw", ["P DRAW_KEEP=20"], *ENDINGS),
        *(Job(n, title, "lab.weaker", ["weaker"], weaker.GAMES) for n, (title, _) in weaker.TESTS.items()),
        switch("KING_PAWNS", "Endgame: active king near the pawns", *ENDINGS),
        switch("RUNNER", "Endgame: pawns nobody can catch", *ENDINGS),
        switch("TRADE_EXTENSION", "Endgame: check trades into pawn endings", *ENDINGS),
        sprt(
            "S_trade_extension_long",
            "Endgame: check trades into pawn endings (confirmation, more games)",
            ["P TRADE_EXTENSION=1"],
            "--max",
            "6000",
            *ENDINGS,
        ),
        switch("KPK", "Endgame: exact king and pawn table", *ENDINGS),
        switch("NO_GOING_BACK", "Endgame: no repeating when ahead", *ENDINGS),
        *bigger_hash(),  # 512 MB was no better, 0.0 +- 11.7
    ]


def this_week() -> str:
    year, week, _ = datetime.now(TZ).isocalendar()
    return f"{year}-{week:02}"


def exam_away_queue() -> list[Job]:
    """2 to 4 weeks of unattended cloud work while the owner's PC is off for exams (30 Dec 2026).

    Order requested by owner:
      a) automatic tuning of search numbers with Network 21, in rounds, with a real match each round;
      b) best open/undecided search ideas, each as one fair SPRT test;
      c) finding weaknesses: Stockfish-scored misjudged positions saved permanently in cloud/results/;
      d) regular Stockfish strength benchmarks.
    """
    from lab import tuning

    most = ("--max", "6000")
    out: list[Job] = []
    # a) Two rounds of automatic search-number tuning with the best proven network (Network 21)
    for base_round, label in ((21, "r1"), (31, "r2")):
        for k in range(tuning.ROUNDS):
            n = base_round + k
            out.append(
                Job(
                    f"tuning_{n}",
                    f"Search tuning (Network 21, {label}), round {k + 1}",
                    "lab.tuning",
                    ["numbers", "--round", str(n)],
                )
            )
        out.append(
            sprt(
                f"S_numbers_net21_{label}",
                f"Search: numbers tuned with Network 21 ({label})",
                [],
                "--a-file",
                str(tuning.tuned(base_round)),
            )
        )
    # b) Best undecided / open search ideas, each as one fair confirmation SPRT test
    out += [
        sprt(
            "S_away_correction_moves",
            "Search: learn wrong scores by last moves (retest)",
            ["P CORRECTION_MOVES=1"],
            *most,
        ),
        sprt(
            "S_away_history_pawns",
            "Search: remember moves by pawn structure (retest)",
            ["P HISTORY_PAWNS=1"],
            *most,
        ),
        sprt(
            "S_away_null_cut",
            "Search: pass only where a cutoff is expected (retest)",
            ["P NULL_CUT=1"],
            *most,
        ),
        sprt(
            "S_away_lmr_cut",
            "Search: less depth where a refutation is expected (retest)",
            ["P LMR_CUT=1"],
            *most,
        ),
        sprt(
            "S_away_clock_by_work",
            "Clock: more time for hard decisions (retest)",
            ["P CLOCK_BY_WORK=1"],
            *most,
        ),
        sprt("S_away_qs_hash", "Search: stored move first in captures (retest)", ["P QS_HASH=1"], *most),
    ]
    # c) Collect misjudged positions scored by Stockfish permanently in cloud/results/network/worst-*.txt.gz
    for n in (11, 12, 13):
        out.append(
            Job(
                f"hard_{n}",
                f"Weaknesses round {n}: Stockfish-scored hard positions",
                "lab.hard",
                ["hard", "--round", str(n)],
            )
        )
    # d) Regular Stockfish benchmarks to track real strength over the 2-4 weeks
    out.append(full_strength("7"))
    for wk in ("2027-01", "2027-02", "2027-03", "2027-04"):
        out.append(Job(f"weekly_{wk}", f"Stockfish benchmark ({wk})", "lab.weekly", [wk]))
    return out


def _options_from_json(path: str, fallback: dict) -> list[str]:
    from pathlib import Path as _P

    p = ROOT / path
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    opts = data.get("options") or data.get("live_options") or fallback
    out = []
    for k, v in opts.items():
        if k == "Network File":
            out.append(f"Network File={(RESULTS / 'network' / _P(str(v)).name).as_posix()}")
        elif k == "Own Book File":
            out.append(f"Own Book File={(ROOT / 'lab' / _P(str(v)).name).as_posix()}")
        elif k == "Syzygy Path":
            out.append(f"Syzygy Path={TABLES}")
        else:
            out.append(f"{k}={v}")
    return out


def daily_queued_tests(queued_path=None) -> list[Job]:
    """Phase 5: load REAL runnable test jobs from queued_tests.json.

    Uses one canonical format (`name`, `title`, `options_a`, `options_b`, `tc`,
    `max_games`, optional `fixed`, `a_nodes`, `b_nodes`). Bad entries are skipped
    with a warning so one malformed item can never break the queue or daily-learn.
    """
    import sys

    path = queued_path if queued_path is not None else (RESULTS / "daily" / "queued_tests.json")
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"WARNING: could not read {path}: {exc}", file=sys.stderr)
        return []
    if not isinstance(raw, list):
        print(f"WARNING: {path} is not a list; skipping queued tests", file=sys.stderr)
        return []

    out: list[Job] = []
    for idx, spec in enumerate(raw):
        if not isinstance(spec, dict):
            print(f"WARNING: skipping bad queued_tests.json entry #{idx} (not an object)", file=sys.stderr)
            continue
        missing = [k for k in ("name", "title", "options_a", "options_b") if k not in spec]
        if missing:
            print(
                f"WARNING: skipping bad queued_tests.json entry #{idx} ({spec.get('name', '?')}): "
                f"missing {missing}",
                file=sys.stderr,
            )
            continue
        opts_a, opts_b = spec["options_a"], spec["options_b"]
        if not isinstance(opts_a, list) or not isinstance(opts_b, list):
            print(
                f"WARNING: skipping bad queued_tests.json entry #{idx} ({spec['name']}): "
                "options_a/options_b must be lists",
                file=sys.stderr,
            )
            continue
        extra: list[str] = [
            "--tc",
            str(spec.get("tc", "10+0.1")),
            "--max",
            str(spec.get("max_games", 1080)),
        ]
        if spec.get("fixed"):
            extra.append("--fixed")
        if spec.get("a_nodes") is not None:
            extra.extend(["--a-nodes", str(spec["a_nodes"])])
        if spec.get("b_nodes") is not None:
            extra.extend(["--b-nodes", str(spec["b_nodes"])])
        extra.extend(["--b", *[str(x) for x in opts_b]])
        out.append(sprt(str(spec["name"]), str(spec["title"]), [str(x) for x in opts_a], *extra))
    return out


def phase8_queue() -> list[Job]:
    """Point 6: Normal long match (60+0.6, exact 3000 games, cloud/final.json vs live v6)
    plus exact phone-speed NPS-limited matches (1,102,703 for 512 net; 684,126 for 1024 net).
    """
    net512 = (RESULTS / "network" / "leela-1-512-10.nn").as_posix()
    net1024 = (RESULTS / "network" / "leela-3-1024-10.nn").as_posix()
    v7_opts = _options_from_json(
        "cloud/final.json",
        {
            "Network File": "leela-21-1024-25.nn",
            "OwnBook": "true",
            "Own Book File": "big_book.txt",
            "Hash": 512,
        },
    )
    v6_opts = _options_from_json(
        "cloud/laptop.json",
        {
            "Network File": "leela-3-1024-10.nn",
            "OwnBook": "true",
            "Own Book File": "wide_book.txt",
            "Hash": 128,
        },
    )
    return [
        sprt(
            "Z_long_v7_vs_v6_3000",
            "Version 7 (cloud/final.json) vs live Version 6 (60+0.6, exact 3000 games)",
            v7_opts,
            "--tc",
            "60+0.6",
            "--max",
            "3000",
            "--fixed",
            "--b",
            *v6_opts,
        ),
        sprt(
            "Z_phone_v7_vs_v6_2000",
            "Version 7 vs Version 6 at phone speed (684,126 nodes/move, 2000 games)",
            v7_opts,
            "--a-nodes",
            "684126",
            "--b-nodes",
            "684126",
            "--max",
            "2000",
            "--fixed",
            "--b",
            *v6_opts,
        ),
        sprt(
            "D_phone_512_vs_1024_phone",
            "Phone speed: 512 net (1,102,703 nps) vs 1024 net (684,126 nps), 2000 games",
            [f"Network File={net512}", "Hash=128"],
            "--a-nodes",
            "1102703",
            "--b-nodes",
            "684126",
            "--max",
            "2000",
            "--fixed",
            "--b",
            f"Network File={net1024}",
            "Hash=128",
        ),
    ]


def v7_audit_queue() -> list[Job]:
    """Small proof fixed match (Item 1) + 6 useful non-duplicate Version 7 tests (Item 3)."""
    v7_opts = _options_from_json(
        "cloud/final.json",
        {
            "Network File": "leela-21-1024-25.nn",
            "OwnBook": "true",
            "Own Book File": "big_book.txt",
            "Hash": 512,
        },
    )
    v6_opts = _options_from_json(
        "cloud/laptop.json",
        {
            "Network File": "leela-3-1024-10.nn",
            "OwnBook": "true",
            "Own Book File": "wide_book.txt",
            "Hash": 128,
        },
    )
    return [
        # Item 1 proof: tiny fixed match (exact 40 games) proving --fixed never stops early
        # and that side B is pure v6.
        sprt(
            "Z_proof_fixed_v7_vs_v6_40",
            "Proof: exact 40 fixed games, v7 vs pure v6 (Side B isolated)",
            v7_opts,
            "--tc",
            "1+0.02",
            "--max",
            "40",
            "--fixed",
            "--b",
            *v6_opts,
        ),
        # Smaller king safety changes (v7 base: KING_DANGER=90, KING_HOLE=16)
        sprt(
            "T_v7_king_danger_98",
            "v7 king safety: small nudge KING_DANGER=98 vs 90",
            ["P KING_DANGER=98"],
            "--max",
            "1080",
        ),
        sprt(
            "T_v7_king_hole_20",
            "v7 king safety: pawn shield KING_HOLE=20 vs 16",
            ["P KING_HOLE=20"],
            "--max",
            "1080",
        ),
        # Clock settings at exact phone speed (684,126 nodes/move)
        sprt(
            "T_v7_phone_clock_share_22",
            "Phone speed: CLOCK_SHARE=22 vs 26 (more time on hard moves)",
            ["P CLOCK_SHARE=22"],
            "--a-nodes",
            "684126",
            "--b-nodes",
            "684126",
            "--max",
            "1080",
        ),
        sprt(
            "T_v7_phone_clock_early_16",
            "Phone speed: CLOCK_EARLY=16 vs 10 (save more opening clock)",
            ["P CLOCK_EARLY=16"],
            "--a-nodes",
            "684126",
            "--b-nodes",
            "684126",
            "--max",
            "1080",
        ),
        # Search settings at exact phone speed (684,126 nodes/move)
        sprt(
            "T_v7_phone_aspiration_14",
            "Phone speed: ASPIRATION=14 vs 10 (fewer re-searches)",
            ["P ASPIRATION=14"],
            "--a-nodes",
            "684126",
            "--b-nodes",
            "684126",
            "--max",
            "1080",
        ),
        sprt(
            "T_v7_phone_rfp_46",
            "Phone speed: RFP_MARGIN=46 vs 39 (safer pruning margin)",
            ["P RFP_MARGIN=46"],
            "--a-nodes",
            "684126",
            "--b-nodes",
            "684126",
            "--max",
            "1080",
        ),
    ]


JOBS: list[Job] = [
    # 1. Fixes from the code review and quick gains, biggest likely gain first.
    *quick_gains(),
    # 2. King defence: study, learn, prove.
    Job("KD_study", "King defence: comparing us with Stockfish", "lab.king_defence", ["study"]),
    Job("KD_labels", "King defence: Stockfish scores our positions", "lab.king_defence", ["labels"]),
    Job("KD_tune", "King defence: learning the numbers", "lab.king_defence", ["tune"]),
    *king_fixes(),
    # 3. Our own network, with Stockfish's scores as teacher: the largest gain to hope for. What
    # follows is then tested together with it.
    *network_round(1),
    # 4. Search, with our own versions of known ideas.
    *network_round(2),
    *network_round(3),
    *network_round(4),
    *wide_network(4),
    *network_round(5),
    *network_round(6),
    # The owner, 29 December: full-strength Stockfish, then learn from the lost games.
    full_strength("3"),
    *learning_round(7),
    # The owner, 29 December: Leela's networks first, then what may join version 4 this evening.
    *leela_networks(),
    *duels(),
    *short_games(),
    *owner_ideas(),
    *bigger_book(),
    *proven_here(),
    *own_book(),
    *search_numbers(),
    *wider_book(),
    *clock_plans(),  # about six hours, so the shorter tests go first
    *newest_ideas(),
    *laptop_ideas(),
    *margins(),
    *second_chance(),
    *open_questions(),
    *searching(),
    # 5. The last of the endgames.
    switch("HASH_FIFTY", "Endgame: respect the 50-move limit", *ENDINGS),
    # 6. More of the network, and every week again how strong we are.
    *[job for n in range(8, ROUNDS + 1) for job in learning_round(n)],
    Job(f"weekly_{this_week()}", "Weekly test against Stockfish", "lab.weekly", [this_week()]),
    # 7. Unattended 2-4 week exam queue (Network 21 tuning, open search retests, hard positions,
    # Stockfish benchmarks).
    *exam_away_queue(),
    # 8. Phase 8 queue: exact 60+0.6 long match + exact phone-speed NPS matches.
    *phase8_queue(),
    # 9. Automatically queued real tests from repeating daily mistakes (Phase 5).
    *daily_queued_tests(),
    # 10. Fixed-match proof + Version 7 king safety / phone-speed clock & search tests.
    *v7_audit_queue(),
]
