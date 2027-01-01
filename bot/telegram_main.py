"""Entry point of the Telegram process."""

import logging

from bot.power import lower_priority
from bot.supervisor import rotating_log
from bot.telegram import main

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, handlers=[rotating_log("telegram")])
    logging.getLogger("urllib3").setLevel(logging.ERROR)  # its warnings can contain the bot token
    lower_priority()
    main()
