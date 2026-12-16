# Copyright CESSDA ERIC 2026

# Licensed under the Apache License, Version 2.0 (the "License"); you may not
# use this file except in compliance with the License.
# You may obtain a copy of the License at
# http://www.apache.org/licenses/LICENSE-2.0

# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import asyncio
import fcntl
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Generic, TypeVar

from cessda_skgif_api.utils.atomic_file import write_json_atomic

T = TypeVar("T")

_logger = logging.getLogger(__name__)


class CacheFetchError(Exception):
    """Raised when a key is not cached and cannot currently be fetched."""


class AsyncTTLCache(Generic[T]):
    """
    Soft-expiring async TTL cache with grouped timestamps:

    - Never clears the entire cache automatically.
    - Always appends/fetches a missing key (even if cache is "fresh").
    - Refreshes the requested key when its group's timestamp has elapsed.
    - Persists to disk: entries + per-group timestamps.
    - Sync accessor returns RAM-only (stale or fresh), no I/O.

    Disk layout (JSON):
    {
      "entries": { "<key>": <value>, ... },
      "groups_ts": { "<group>": <unix_ts>, ... }
    }
    """

    def __init__(
        self,
        cache_file: Path,
        ttl_seconds: int = 24 * 3600,
        group_fn: Callable[[str], str] | None = None,
        retry_seconds: int = 300,
    ):
        self.cache_file = cache_file
        self.ttl = ttl_seconds
        self.retry_seconds = retry_seconds

        # Decide which group a key belongs to:
        # - If None: default to the key itself (per-key freshness)
        self.group_fn = group_fn or (lambda key: key)

        # In-memory state
        self._entries: dict[str, T] = {}
        self._groups_ts: dict[str, float] = {}
        self._retry_after: dict[str, float] = {}
        self._lock = asyncio.Lock()

    # ---------- Persistence ----------

    def load_from_disk(self) -> None:
        if not self.cache_file.exists():
            return

        try:
            raw = json.loads(self.cache_file.read_text())

            if isinstance(raw, dict):
                self._entries = raw.get("entries", {}) or {}
                self._groups_ts = raw.get("groups_ts", {}) or {}

        except (OSError, json.JSONDecodeError) as exc:
            print(f"[Cache] Error loading disk cache: {exc}")

    def save_to_disk(self, key: str) -> None:
        try:
            lock_path = self.cache_file.with_name(f"{self.cache_file.name}.lock")
            with lock_path.open("a") as lock_file:
                fcntl.flock(lock_file, fcntl.LOCK_EX)
                try:
                    try:
                        with self.cache_file.open(encoding="utf-8") as file:
                            payload = json.load(file)
                    except FileNotFoundError:
                        payload = {}
                    except json.JSONDecodeError:
                        _logger.warning("Ignoring unreadable cache file %s", self.cache_file, exc_info=True)
                        payload = {}

                    if not isinstance(payload, dict):
                        raise ValueError("Cache file must contain a JSON object")
                    entries = payload.setdefault("entries", {})
                    groups_ts = payload.setdefault("groups_ts", {})
                    if not isinstance(entries, dict) or not isinstance(groups_ts, dict):
                        raise ValueError("Cache entries and group timestamps must be JSON objects")

                    group = self.group_fn(key)
                    entries[key] = self._entries[key]
                    groups_ts[group] = max(float(groups_ts.get(group, 0.0)), self._groups_ts[group])
                    write_json_atomic(self.cache_file, payload)
                finally:
                    fcntl.flock(lock_file, fcntl.LOCK_UN)

        except (OSError, TypeError, ValueError) as exc:
            _logger.warning("Error saving disk cache %s: %s", self.cache_file, exc, exc_info=True)

    # ---------- Main async accessor ----------

    async def get(
        self,
        key: str,
        fetcher: Callable[[str], Awaitable[T]],
    ) -> T:
        """
        Return cached entry for `key`.

        - If key is present and group's TTL not expired -> return current value.
        - If key is missing -> fetch and append (always).
        - If group's TTL expired -> re-fetch the requested key, overwrite,
          update group's timestamp.
        - If the fetch fails -> return the stale value when one exists,
          otherwise raise CacheFetchError. The key is not re-fetched until
          `retry_seconds` have passed.
        """
        async with self._lock:
            now = time.time()
            group = self.group_fn(key)

            group_ts = float(self._groups_ts.get(group, 0.0))
            group_expired = (now - group_ts) > self.ttl

            has_key = key in self._entries

            if has_key and not group_expired:
                # Fresh enough for this group: return current value
                return self._entries[key]

            if now < self._retry_after.get(key, 0.0):
                if has_key:
                    return self._entries[key]
                raise CacheFetchError(f"Fetching '{key}' failed recently; retry later")

            # Missing OR group expired: fetch and store this key
            try:
                value = await fetcher(key)
            except Exception as exc:
                self._retry_after[key] = now + self.retry_seconds

                if has_key:
                    if isinstance(exc, TimeoutError):
                        _logger.warning("Refreshing cache key '%s' timed out; using stale value", key)
                    else:
                        _logger.warning("Refreshing cache key '%s' failed; using stale value", key, exc_info=True)
                    return self._entries[key]

                raise CacheFetchError(f"Fetching '{key}' failed") from exc

            self._retry_after.pop(key, None)
            self._entries[key] = value

            # Bump the group's timestamp to "now"
            self._groups_ts[group] = now

            self.save_to_disk(key)

            return value

    async def preload(
        self,
        keys: list[str],
        fetcher: Callable[[str], Awaitable[T]],
    ) -> None:
        """
        Warm the cache:

        - Load existing entries from disk.
        - Ensure the provided keys exist (fetch as needed). Keys that cannot
          be fetched are skipped so startup is not blocked by the upstream.
        """
        self.load_from_disk()

        for key in keys:
            try:
                await self.get(key, fetcher)
            except CacheFetchError:
                _logger.exception("Preloading cache key '%s' failed", key)

    # ---------- Sync, in-memory read ----------

    def get_in_memory(self, key: str) -> T | None:
        """
        Synchronous, read-only access to whatever is currently in RAM.
        """
        return self._entries.get(key)
