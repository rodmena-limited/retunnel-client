"""Logging and shared state for the command-line interface."""

from __future__ import annotations

import logging
import sys
from typing import TextIO

import click


class FlushingStreamHandler(logging.StreamHandler[TextIO]):
    """StreamHandler that flushes after every emit for real-time output."""

    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        self.flush()


def setup_logging(
    level: str = "INFO",
    log_file: str | None = None,
    quiet: bool = False,
) -> logging.Logger:
    """Set up logging with proper flushing and stderr output."""
    logger = logging.getLogger("retunnel")
    logger.setLevel(level.upper())

    # Clear existing handlers
    logger.handlers.clear()

    # --quiet/--json suppress chatter, never errors: a scripted user must
    # still see a reconnect failure or a refused subdomain on stderr.
    console = FlushingStreamHandler(sys.stderr)
    console.setLevel(logging.WARNING if quiet else level.upper())
    console.setFormatter(
        logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s",
            datefmt="%H:%M:%S",
        )
    )
    logger.addHandler(console)

    if log_file:
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter(
                "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        logger.addHandler(file_handler)

    return logger


class Context:
    """CLI context for sharing state."""

    def __init__(self) -> None:
        self.quiet: bool = False
        self.json_output: bool = False
        self.log_level: str = "INFO"
        self.log_file: str | None = None
        self.insecure: bool = False


pass_context = click.make_pass_decorator(Context, ensure=True)
