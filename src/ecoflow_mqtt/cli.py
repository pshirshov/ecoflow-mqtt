"""Command-line entry points for the EcoFlow MQTT bridge."""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from .config import load_config


def _common_parser(description: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=description)
    p.add_argument("-c", "--config", default=None,
                   help="path to config.json (default: $ECOFLOW_MQTT_CONFIG, "
                        "./config.json, /etc/ecoflow-mqtt/config.json, ...)")
    return p


def bridge_main(argv: list[str] | None = None) -> int:
    args = _common_parser("EcoFlow Delta 3 Plus -> MQTT bridge daemon").parse_args(argv)
    cfg = load_config(args.config)
    logging.basicConfig(
        level=getattr(logging, str(cfg["log_level"]).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from .bridge import run_bridge
    try:
        asyncio.run(run_bridge(cfg))
    except KeyboardInterrupt:
        pass
    return 0


def read_main(argv: list[str] | None = None) -> int:
    args = _common_parser("EcoFlow one-shot BLE reader").parse_args(argv)
    cfg = load_config(args.config)
    from .reader import read
    try:
        return asyncio.run(read(cfg))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(bridge_main())
