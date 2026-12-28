"""One-time, irreversible upgrade of the Lichess account to a BOT account.

Refuses unless the token belongs to LICHESS_USERNAME and the account has no games.
"""

import sys

from bot.lichess import Lichess
from bot.settings import read_env


def main() -> int:
    env = read_env()
    li = Lichess(env["LICHESS_TOKEN"])
    account = li.account()
    if account.get("title") == "BOT":
        print("Already a BOT account.")
        return 0
    same = account["username"].lower() == env["LICHESS_USERNAME"].lower()
    games = account.get("count", {}).get("all")
    print(f"token belongs to LICHESS_USERNAME: {same}; games played: {games}")
    if not same or games != 0:
        print("Not upgraded.")
        return 1
    print(li.request("POST", "/api/bot/account/upgrade").json())
    print("title now:", li.account().get("title"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
