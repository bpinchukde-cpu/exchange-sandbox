"""Run the sandbox: ``python -m exchange_sandbox --port 8765``."""

import argparse

import uvicorn

from .app import create_app
from .state import Settings


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="exchange-sandbox", description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--rate-limit", type=int, default=50, help="weight per window per key")
    parser.add_argument("--rate-window", type=float, default=10.0, help="window length, seconds")
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args(argv)

    settings = Settings(rate_limit=args.rate_limit, rate_window_s=args.rate_window)
    uvicorn.run(create_app(settings), host=args.host, port=args.port, log_level=args.log_level)


if __name__ == "__main__":
    main()
