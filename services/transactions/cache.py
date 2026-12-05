"""A cache of query results. With no size limit it grows until the instance runs out."""

from collections import OrderedDict

ENTRY_KB = 512
# Safety cap so an unlimited cache can never eat a whole laptop.
CACHE_CAP_ENTRIES = 1024 * 1024 // ENTRY_KB  # 1024 MB


class QueryCache:
    def __init__(self, max_entries: int) -> None:
        self.max_entries = max_entries  # 0 means no limit
        self.entries: OrderedDict[str, bytes] = OrderedDict()

    def add(self, key: str) -> None:
        if self.max_entries == 0 and len(self.entries) >= CACHE_CAP_ENTRIES:
            return
        # b"x" * n really writes every byte, so the process memory goes up.
        self.entries[key] = b"x" * (ENTRY_KB * 1024)
        if self.max_entries and len(self.entries) > self.max_entries:
            self.entries.popitem(last=False)  # drop the oldest
