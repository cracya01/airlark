"""Entry point: python -m airlark -c config.toml [--log-file airlark.log]"""

import argparse
import logging
import logging.handlers

from .bot import Airlark
from .config import load

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def main() -> None:
    ap = argparse.ArgumentParser(prog="airlark")
    ap.add_argument("-c", "--config", default="config.toml")
    ap.add_argument("--log-file", help="write logs to this file (rotated at 5 MB, 3 kept) instead of stderr")
    args = ap.parse_args()
    handlers = None
    if args.log_file:
        handlers = [logging.handlers.RotatingFileHandler(
            args.log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")]
    logging.basicConfig(level=logging.INFO, format=FORMAT, handlers=handlers)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    app = Airlark(load(args.config)).build()
    app.run_polling()


if __name__ == "__main__":
    main()
