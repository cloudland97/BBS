"""Recent upstream responses, written to logs/upstream_samples/ when an upstream alert fires, so
the next session reads what the source returned instead of reproducing the outage."""

import asyncio
import itertools
import json
import logging
import re
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import aiohttp

from config import KST
from utils.log_redact import redact
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)

_DIR = Path(__file__).resolve().parent.parent / "logs" / "upstream_samples"
_BODY_MAX = 64 * 1024
_KEEP_FILES = 30
_WINDOW_S = 180.0
_recent: deque[dict] = deque(maxlen=40)
# Telegram carries the operator's chat and a token in its path; a token endpoint answers with one.
_SKIP_HOSTS = {"api.telegram.org"}
_NO_BODY_MARKS = ("oauth", "token")
_WITHHELD = "<withheld>"
_file_seq = itertools.count()


# A raise in a trace callback fails the request it is tracing, so each one swallows its own.
async def _on_start(_session, ctx, params) -> None:
    ctx.sample = None
    try:
        url = params.url
        if url.host in _SKIP_HOSTS:
            return
        ctx.sample = {
            "at": time.time(),
            "method": params.method,
            "url": str(url),
            "status": None,
            "error": None,
            "withheld": any(mark in url.path.lower() for mark in _NO_BODY_MARKS),
            # None until read() hands the body over: a body that timed out mid-read stays None.
            "body": None,
        }
        _recent.append(ctx.sample)
    except Exception as e:
        logger.debug("upstream sample start failed: %s %s", type(e).__name__, e)


async def _on_end(_session, ctx, params) -> None:
    try:
        if ctx.sample is not None:
            ctx.sample["status"] = params.response.status
    except Exception as e:
        logger.debug("upstream sample end failed: %s %s", type(e).__name__, e)


async def _on_chunk(_session, ctx, params) -> None:
    try:
        sample = ctx.sample
        if sample is None or sample["withheld"]:
            return
        if sample["body"] is None:
            sample["body"] = bytearray()
        body = sample["body"]
        if len(body) < _BODY_MAX:
            body += params.chunk[: _BODY_MAX - len(body)]
    except Exception as e:
        logger.debug("upstream sample chunk failed: %s %s", type(e).__name__, e)


async def _on_exception(_session, ctx, params) -> None:
    try:
        if ctx.sample is not None:
            ctx.sample["error"] = type(params.exception).__name__
    except Exception as e:
        logger.debug("upstream sample exception failed: %s %s", type(e).__name__, e)


def trace_config() -> aiohttp.TraceConfig:
    config = aiohttp.TraceConfig()
    config.on_request_start.append(_on_start)
    config.on_request_end.append(_on_end)
    config.on_response_chunk_received.append(_on_chunk)
    config.on_request_exception.append(_on_exception)
    return config


def _write(source: str, detail: str, requests: list[dict]) -> None:
    _DIR.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9]+", "-", source).strip("-")[:40] or "source"
    # The counter keeps two alerts of one second (or two Korean-only sources) in separate files.
    path = _DIR / f"{datetime.now(KST):%Y%m%d-%H%M%S}-{next(_file_seq):03d}_{name}.json"
    payload = {
        "source": source,
        "detail": redact(detail),
        "requests": [
            {
                **r,
                "url": redact(r["url"]),
                "body": redact(r["body"].decode("utf-8", "replace"))
                if isinstance(r["body"], bytes)
                else r["body"],
            }
            for r in requests
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    for old in sorted(_DIR.glob("*.json"))[:-_KEEP_FILES]:
        old.unlink(missing_ok=True)
    logger.info("response sample saved (%s, %d requests): %s", source, len(requests), path.name)


def _snapshot() -> list[dict]:
    cutoff = time.time() - _WINDOW_S
    return [
        {
            "at": datetime.fromtimestamp(s["at"], KST).strftime("%H:%M:%S"),
            "method": s["method"],
            "url": s["url"],
            "status": s["status"],
            "error": s["error"],
            "body": _WITHHELD
            if s["withheld"]
            else (None if s["body"] is None else bytes(s["body"])),
        }
        for s in list(_recent)
        if s["at"] >= cutoff
    ]


def dump(source: str, detail: str) -> None:
    try:
        requests = _snapshot()
        if requests:
            fire_and_forget(
                asyncio.to_thread(_write, source, detail, requests), f"upstream_sample:{source}"
            )
    except Exception as e:
        logger.warning("response sample not saved (%s): %s %s", source, type(e).__name__, e)
