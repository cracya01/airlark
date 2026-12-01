"""Entry point: python -m airlark -c config.toml"""

import argparse
import logging

from .bot import Airlark
from .config import load


def main() -> None:
    ap = argparse.ArgumentParser(prog="airlark")
    ap.add_argument("-c", "--config", default="config.toml")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    app = Airlark(load(args.config)).build()
    app.run_polling()


if __name__ == "__main__":
    main()
