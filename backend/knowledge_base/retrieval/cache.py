"""Only immutable token sequences are shared. Authorization always precedes lookup."""

from collections import OrderedDict
from hashlib import blake2b
from sys import getsizeof
from threading import Lock

from backend.core.config import settings

type Key = tuple[str, str, int, str, str, bytes]
type Tokens = tuple[str, ...]


class TokenCache:
    def __init__(self) -> None:
        self.lock = Lock()
        self.entries: OrderedDict[Key, tuple[Tokens, int]] = OrderedDict()
        self.size = self.epoch = self.evictions = 0

    def snapshot(self):
        with self.lock:
            return self.epoch, self.size, self.evictions

    def invalidate(self, *versions: str | None):
        with self.lock:
            # One generation also guards requests whose first lookup follows invalidation.
            self.epoch += 1
            for key in list(self.entries):
                if not versions or key[1] in versions:
                    self.size -= self.entries.pop(key)[1]

    def get(self, row, revision, text, epoch, tokenize):
        if not settings.bm25_cache_bytes or not settings.bm25_cache_entries:
            return tuple(tokenize(text)), False
        namespace = settings.database_url or str(settings.data_dir)
        key = (
            namespace,
            row.version_id,
            revision,
            row.evidence_id,
            "bigram-v1",
            blake2b(text.encode(), digest_size=16).digest(),
        )
        with self.lock:
            if key in self.entries and epoch == self.epoch:
                self.entries.move_to_end(key)
                return self.entries[key][0], True
        value = tuple(tokenize(text))
        size = (
            getsizeof(key)
            + sum(map(getsizeof, key))
            + getsizeof(value)
            + sum(map(getsizeof, value))
            + getsizeof((value, 0))
            + 128
        )
        with self.lock:
            if (
                epoch == self.epoch
                and key not in self.entries
                and size <= settings.bm25_cache_bytes
                and settings.bm25_cache_entries
            ):
                self.entries[key] = value, size
                self.size += size
                while (
                    self.size > settings.bm25_cache_bytes
                    or len(self.entries) > settings.bm25_cache_entries
                ):
                    self.size -= self.entries.popitem(last=False)[1][1]
                    self.evictions += 1
        return value, False


token_cache = TokenCache()
