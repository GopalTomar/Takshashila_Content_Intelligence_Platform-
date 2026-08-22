"""Logging: one rotating file, one console stream, and quiet third-party libraries."""
from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

_CONFIGURED = False

# These libraries log at INFO on every HTTP call or model load, which buries our own
# messages. They are raised to WARNING unless TCIP_VERBOSE_LIBS is set.
NOISY_LIBRARIES = (
    "httpx",
    "httpcore",
    "urllib3",
    "urllib3.connectionpool",
    "requests",
    "huggingface_hub",
    "huggingface_hub.utils._http",
    "filelock",
    "sentence_transformers",
    "sentence_transformers.base.model",
    "sentence_transformers.SentenceTransformer",
    "transformers",
    "faiss",
    "faiss.loader",
    # pypdf logs an ERROR for every unusual font encoding and a WARNING for every
    # slightly malformed cross-reference. Real-world government PDFs trigger hundreds
    # per file; none of it is actionable, and the extracted text is unaffected.
    "pypdf",
    "pypdf._reader",
    "pypdf._cmap",
    "pypdf._writer",
    "pypdf.generic",
    "PyPDF2",
    "apscheduler",
    "apscheduler.scheduler",
    "apscheduler.executors.default",
    "matplotlib",
    "PIL",
    "asyncio",
    "watchdog",
)


def _configure() -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return

    from config.settings import settings

    settings.ensure_dirs()
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    formatter = logging.Formatter("%(asctime)s | %(levelname)-8s | %(name)s | %(message)s")

    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    file_handler = RotatingFileHandler(
        Path(settings.log_dir) / "tcip.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    if not os.environ.get("TCIP_VERBOSE_LIBS"):
        for name in NOISY_LIBRARIES:
            logging.getLogger(name).setLevel(logging.WARNING)
        # sentence-transformers emits a deprecation warning on every model load.
        import warnings

        warnings.filterwarnings("ignore", category=FutureWarning, module="sentence_transformers")

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    _configure()
    return logging.getLogger(name)
