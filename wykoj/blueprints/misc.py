import asyncio
import logging
from typing import Optional

import ujson as json
from aiohttp import ClientConnectorError, ClientTimeout, ServerDisconnectedError
from aiohttp_retry import ExponentialRetry, RetryClient
from quart import Blueprint, Response, redirect, request, url_for, current_app
from quart_auth import current_user
from tortoise import Tortoise

import wykoj
from wykoj.api import JudgeAPI
from wykoj.config import on_vercel
from wykoj.tortoise_config import TORTOISE_CONFIG

logger = logging.getLogger(__name__)
misc = Blueprint("misc", __name__)

_db_locks = {}


def _create_session() -> RetryClient:
    # ClientSession has to be initiated in async function
    retry_options = ExponentialRetry(
        attempts=3, exceptions=[TimeoutError, ClientConnectorError, ServerDisconnectedError]
    )
    return RetryClient(
        json_serialize=json.dumps,  # ujson
        raise_for_status=True,
        timeout=ClientTimeout(total=5),
        retry_options=retry_options
    )


def _get_session() -> RetryClient:
    """The app's HTTP session, created lazily if serving hooks did not run."""
    session = getattr(current_app, "session", None)
    if session is None:
        session = _create_session()
        current_app.session = session
    return session


async def ensure_db() -> None:
    """Initialise Tortoise even if the ASGI server never sent lifespan startup."""
    if getattr(Tortoise, "_inited", False):
        return
    loop = asyncio.get_running_loop()
    lock = _db_locks.get(id(loop))
    if lock is None:
        lock = asyncio.Lock()
        _db_locks[id(loop)] = lock
    async with lock:
        if not getattr(Tortoise, "_inited", False):
            await Tortoise.init(config=TORTOISE_CONFIG)


@misc.route("/favicon.ico")
async def favicon() -> Response:
    """Favicon redirect: /favicon.ico -> /static/favicon.ico"""
    return redirect(url_for("static", filename="favicon.ico"), 301)


@misc.before_app_request
async def clear_trailing_slashes() -> Optional[Response]:
    if request.path != "/" and request.path.endswith("/"):
        return redirect(request.path.rstrip("/"))


@misc.before_app_request
async def ensure_runtime() -> None:
    """Serverless-safe initialisation (normally done by serving hooks)."""
    await ensure_db()
    _get_session()


@misc.before_app_request
async def resolve_current_user() -> None:
    """Retrieve current user from database if user is authenticated."""
    await current_user.resolve()


@misc.before_app_serving
async def init_session() -> None:
    _get_session()


@misc.after_app_serving
async def close_session() -> None:
    session = getattr(current_app, "session", None)
    if session is not None:
        await session.close()
        current_app.session = None


@misc.before_app_serving
async def check_judge_status_forever() -> None:
    # Serverless functions cannot keep a background loop alive between
    # requests; in that mode JudgeAPI.ensure_status() checks lazily instead.
    if on_vercel():
        return

    async def _check_judge_status_forever() -> None:
        while True:
            await JudgeAPI.update_status()
            await asyncio.sleep(60)

    current_app.add_background_task(_check_judge_status_forever)
