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
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from cessda_skgif_api.cache import cessda_topic_vocab as topic_vocab
from cessda_skgif_api.cache.cache import AsyncTTLCache


class TestTopicVocabFallback(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cache = AsyncTTLCache(
            cache_file=Path(self.temp_dir.name, "vocab.json"),
            ttl_seconds=1,
            group_fn=lambda language: language,
        )
        self.cache_patch = patch.object(topic_vocab, "cessda_topic_vocab_cache", self.cache)
        self.cache_patch.start()

    async def asyncTearDown(self):
        self.cache_patch.stop()
        self.temp_dir.cleanup()

    async def test_first_run_failure_returns_empty_and_enters_cooldown(self):
        fetch = AsyncMock(side_effect=TimeoutError("upstream timeout"))

        with (
            patch.object(topic_vocab, "_fetch_cessda_topic_vocab", fetch),
            self.assertLogs("cessda_skgif_api.cache.cessda_topic_vocab", level="WARNING") as logs,
        ):
            first_result = await topic_vocab.load_cessda_topic_vocab("en")
            second_result = await topic_vocab.load_cessda_topic_vocab("en")

        self.assertEqual(first_result, {})
        self.assertEqual(second_result, {})
        fetch.assert_awaited_once_with("en")
        self.assertIn("vocabulary for 'en' is unavailable", logs.output[0])

    async def test_expired_cache_is_returned_when_refresh_fails(self):
        stale_vocab = {"T1": {"title": "Topic", "uri": "https://example.test/T1"}}
        self.cache._entries["en"] = stale_vocab
        self.cache._groups_ts["en"] = 0
        self.cache.save_to_disk("en")
        self.cache._entries.clear()
        self.cache._groups_ts.clear()
        fetch = AsyncMock(side_effect=TimeoutError("upstream timeout"))

        with (
            patch.object(topic_vocab, "_fetch_cessda_topic_vocab", fetch),
            self.assertLogs("cessda_skgif_api.cache.cache", level="WARNING") as logs,
        ):
            await topic_vocab.preload_vocabs(["en"])

        self.assertEqual(self.cache.get_in_memory("en"), stale_vocab)
        fetch.assert_awaited_once_with("en")
        self.assertIn("timed out; using stale value", logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)

    async def test_preload_continues_if_no_cached_vocabulary_exists(self):
        fetch = AsyncMock(side_effect=TimeoutError("upstream timeout"))

        with (
            patch.object(topic_vocab, "_fetch_cessda_topic_vocab", fetch),
            self.assertLogs("cessda_skgif_api.cache.cache", level="ERROR") as logs,
        ):
            await topic_vocab.preload_vocabs(["en"])

        self.assertIsNone(self.cache.get_in_memory("en"))
        fetch.assert_awaited_once_with("en")
        self.assertIn("Preloading cache key 'en' failed", logs.output[0])

    async def test_http_timeout_uses_stale_cache_without_traceback(self):
        stale_vocab = {"T1": {"title": "Topic", "uri": "https://example.test/T1"}}
        self.cache._entries["en"] = stale_vocab
        self.cache._groups_ts["en"] = 0

        with (
            patch.object(topic_vocab, "_fetch_cessda_topic_vocab", side_effect=httpx.ReadTimeout("timed out")),
            self.assertLogs("cessda_skgif_api.cache.cache", level="WARNING") as logs,
        ):
            result = await topic_vocab.load_cessda_topic_vocab("en")

        self.assertEqual(result, stale_vocab)
        self.assertIn("timed out; using stale value", logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)

    async def test_fetch_has_an_overall_timeout(self):
        async def wait_forever(_language):
            await asyncio.Event().wait()

        fetch = AsyncMock(side_effect=wait_forever)

        with (
            patch.object(topic_vocab, "VOCAB_FETCH_TIMEOUT_SECONDS", 0.001),
            patch.object(topic_vocab, "_fetch_cessda_topic_vocab", fetch),
            self.assertLogs("cessda_skgif_api.cache.cessda_topic_vocab", level="WARNING") as logs,
        ):
            result = await topic_vocab.load_cessda_topic_vocab("en")

        self.assertEqual(result, {})
        fetch.assert_awaited_once_with("en")
        self.assertIn("vocabulary for 'en' is unavailable", logs.output[0])

    async def test_fetch_can_take_longer_than_three_seconds(self):
        vocab = {"T1": {"title": "Topic", "uri": "https://example.test/T1"}}

        async def slow_fetch(_language):
            await asyncio.sleep(3.1)
            return vocab

        with patch.object(topic_vocab, "_fetch_cessda_topic_vocab", side_effect=slow_fetch):
            result = await topic_vocab.load_cessda_topic_vocab("sl")

        self.assertEqual(result, vocab)
