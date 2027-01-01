"""Short-lived conversation context. Never accept prior answers from the browser."""
import secrets
import time
from threading import Lock

from . import rag

_threads = {}
_lock = Lock()


def load(token, scope):
    if not token:
        return []
    with _lock:
        item = _threads.get(token)
    if not item:
        return []
    expires, original, turns = item
    if expires <= time.monotonic() or original != scope or not visible(scope[0], turns):
        return []
    return turns


def visible(uid, turns):
    return rag.still_visible(uid, [{"file_id": fid} for turn in turns for fid in turn[2]])


def remember(scope, previous, question, answer, hits):
    token = secrets.token_urlsafe(24)
    # Keep all contributing IDs even as earlier turns drop out of the prompt.
    ids = {h["file_id"] for h in hits}
    for turn in previous:
        ids.update(turn[2])
    turns = previous[-1:] + [(question[:350], answer[:450], ids)]
    now = time.monotonic()
    with _lock:
        for key, item in list(_threads.items()):
            if item[0] <= now:
                del _threads[key]
        if len(_threads) >= 256:
            _threads.pop(next(iter(_threads)))
        _threads[token] = now + 1800, scope, turns
    return token
