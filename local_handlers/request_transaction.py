#!/usr/bin/env python3
"""Storage locking for request handlers that load, change, and save records."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Any

from flask import request


@contextmanager
def request_transaction(*stores: Any) -> Iterator[None]:
    """Hold the storage lock of each store while a write request is handled.

    GET requests only read, so they are not locked. Stores are locked in path
    order, so handlers using the same stores cannot deadlock each other.

    Args:
        stores: Domain stores exposing ``store.path`` and ``transaction()``.

    Raises:
        TimeoutError: A lock could not be acquired in time.
    """
    if request.method == "GET":
        yield
        return

    # Receive the whole body first so a slow client cannot hold the lock.
    request.form  # pylint: disable=pointless-statement
    with ExitStack() as held_locks:
        for domain_store in sorted(stores, key=_lock_order):
            held_locks.enter_context(domain_store.transaction())
        yield


def _lock_order(domain_store: Any) -> str:
    """Return the resolved data directory, which identifies the lock."""
    return str(domain_store.store.path.parent.resolve())
