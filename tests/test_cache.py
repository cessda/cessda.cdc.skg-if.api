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
import json
import multiprocessing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cessda_skgif_api.cache.cache import AsyncTTLCache


def _write_cache_entry(cache_path, key, barrier):
    cache = AsyncTTLCache(cache_file=Path(cache_path))

    async def fetch(_key):
        barrier.wait(timeout=10)
        return {"value": key}

    asyncio.run(cache.get(key, fetch))


class TestCachePersistence(unittest.TestCase):
    def test_concurrent_processes_preserve_all_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.json"
            context = multiprocessing.get_context("spawn")
            keys = ["en", "de", "fr", "fi"]
            barrier = context.Barrier(len(keys))
            processes = [context.Process(target=_write_cache_entry, args=(path, key, barrier)) for key in keys]

            try:
                for process in processes:
                    process.start()
                for process in processes:
                    process.join(timeout=20)
                self.assertEqual([process.exitcode for process in processes], [0] * len(keys))
            finally:
                for process in processes:
                    if process.is_alive():
                        process.terminate()
                        process.join()

            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["entries"], {key: {"value": key} for key in keys})
            self.assertEqual(set(saved["groups_ts"]), set(keys))

    def test_failed_replace_preserves_previous_cache_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.json"
            original = {"entries": {"en": {"value": "original"}}, "groups_ts": {"en": 1}}
            path.write_text(json.dumps(original), encoding="utf-8")
            cache = AsyncTTLCache(cache_file=path)

            async def fetch(_key):
                return {"value": "new"}

            with (
                patch("cessda_skgif_api.utils.atomic_file.os.replace", side_effect=OSError("replace failed")),
                self.assertLogs("cessda_skgif_api.cache.cache", level="WARNING") as logs,
            ):
                result = asyncio.run(cache.get("de", fetch))

            self.assertEqual(result, {"value": "new"})
            self.assertIn("Error saving disk cache", logs.output[0])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), original)
            self.assertEqual(list(path.parent.glob(f".{path.name}.*.tmp")), [])
