"""Sample games shaped like Lichess exports."""

WIN = "1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7#"


def export(
    game_id,
    ended,
    white="me",
    winner="white",
    status="mate",
    moves=WIN,
    bot=True,
    diff=6,
    rated=True,
    rating=1850,
    level=0,
):
    mine = {"user": {"name": "me", "title": "BOT"}, "rating": 1906, "ratingDiff": diff}
    other = {"user": {"name": "SomeBot" if bot else "Ann"}, "rating": rating}
    if level:
        other = {"aiLevel": level}
    elif bot:
        other["user"]["title"] = "BOT"
    if not rated:
        mine.pop("ratingDiff")
    data = {
        "id": game_id,
        "rated": rated,
        "speed": "blitz",
        "status": status,
        "createdAt": (ended - 300) * 1000,
        "lastMoveAt": ended * 1000,
        "clock": {"initial": 180, "increment": 2},
        "players": {"white": mine, "black": other} if white == "me" else {"white": other, "black": mine},
        "pgn": f'[Event "x"]\n\n{moves} *\n',
    }
    if winner:
        data["winner"] = winner
    return data
