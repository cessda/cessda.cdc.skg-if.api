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
import difflib
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import requests

from cessda_skgif_api.cache.cache import AsyncTTLCache, CacheFetchError
from cessda_skgif_api.cache.cessda_topic_vocab import (
    cessda_topic_vocab_cache,
    load_cessda_topic_vocab,
)
from cessda_skgif_api.models.skgif import Identifier
from cessda_skgif_api.transformers.study_transformer import (
    _download_data_access_mappings,
    aggregate_funding,
    build_biblio,
    build_contributions,
    extract_access_rights,
    extract_dates,
    extract_identifiers,
    extract_titles_and_abstracts,
    normalize_classification_scheme,
    select_preferred_language_entries,
    transform_classifications_to_topics,
    transform_study_to_skgif_product,
)
from cessda_skgif_api.utils.constants import PRODUCT_TYPE_RESEARCH_DATA
from cessda_skgif_api.utils.helpers import wrap_jsonld

_cache_patchers = []
_tmpdir = None


def setUpModule():
    """Apply cache isolation for all tests in this module."""
    global _cache_patchers, _tmpdir
    _tmpdir = tempfile.TemporaryDirectory()
    test_cessda = Path(_tmpdir.name) / "test_cessda_topic_classification_vocab_cache.json"

    _cache_patchers = [
        # Redirect cache files to temp paths
        patch.object(cessda_topic_vocab_cache, "cache_file", test_cessda),
        # Disable disk I/O for the duration of this module
        patch.object(cessda_topic_vocab_cache, "save_to_disk", MagicMock()),
        patch.object(cessda_topic_vocab_cache, "load_from_disk", MagicMock()),
    ]
    for p in _cache_patchers:
        p.start()

    # Clear the new in-memory structures so each module starts “fresh”
    cessda_topic_vocab_cache._entries = {}
    cessda_topic_vocab_cache._groups_ts = {}


def tearDownModule():
    """Remove patches and temp files after ALL tests in this module."""
    for patcher in _cache_patchers:
        patcher.stop()

    if _tmpdir:
        _tmpdir.cleanup()


def compare_json_structures(expected, actual):
    expected_str = json.dumps(expected, sort_keys=True, indent=2)
    actual_str = json.dumps(actual, sort_keys=True, indent=2)

    if expected_str != actual_str:
        diff = difflib.unified_diff(
            expected_str.splitlines(),
            actual_str.splitlines(),
            fromfile="expected",
            tofile="actual",
            lineterm="",
        )
        return "\n".join(diff)
    return None


def clean_dict(d):
    if isinstance(d, dict):
        return {
            k: clean_dict(v)
            for k, v in d.items()
            if not (k == "local_identifier" and isinstance(v, str) and v.startswith("otf__"))
        }
    elif isinstance(d, list):
        return [clean_dict(item) for item in d]
    else:
        return d


def load_json(file_path):
    with open(file_path, "r", encoding="utf-8") as f:
        return json.load(f)


class TestHelperFunctions(unittest.TestCase):
    def test_extract_identifiers(self):
        doc = {
            "identifiers": [
                {"agency": " DOI ", "identifier": "10.1234/Example", "language": "en"},
                {"agency": "doi", "identifier": "10.1234/Example", "language": "fi"},
                {"agency": "URN", "identifier": "URN:NBN:Example", "language": "fi"},
                {"agency": "FSD", "identifier": "FSD1000", "language": "fi"},
            ]
        }
        ids = extract_identifiers(doc)
        self.assertEqual(
            [identifier.model_dump() for identifier in ids],
            [
                {"scheme": "doi", "value": "10.1234/Example"},
                {"scheme": "urn", "value": "URN:NBN:Example"},
                {"scheme": "fsd", "value": "FSD1000"},
            ],
        )

    def test_identifier_schemes_are_normalized(self):
        for scheme in ("DOI", "ORCID", " RoR ", "HANDLE", "URN", "CESSDA_Topic_Classification"):
            with self.subTest(scheme=scheme):
                identifier = Identifier(scheme=scheme, value="Value/Case")
                self.assertEqual(identifier.model_dump(), {"scheme": scheme.strip().lower(), "value": "Value/Case"})

    def test_extract_titles_and_abstracts(self):
        doc = {
            "study_titles": [{"study_title": "Title", "language": "en"}],
            "abstracts": [{"abstract": "Abstract", "language": "en"}],
        }
        titles, abstracts = extract_titles_and_abstracts(doc)
        self.assertIn("en", titles)
        self.assertIn("en", abstracts)

    def test_extract_dates(self):
        doc = {
            "distribution_dates": [{"distribution_date": "2020-01-01"}],
            "collection_periods": [{"collection_period": "2019", "language": "en"}],
        }
        dates = extract_dates(doc)
        self.assertIn("publication", dates)
        self.assertIn("collected", dates)

    def test_aggregate_funding(self):
        doc = {"grant_numbers": [{"grant_number": "G123", "agency": "Agency"}]}
        funding = aggregate_funding(doc)
        self.assertEqual(len(funding), 1)
        self.assertEqual(funding[0].grant_number, "G123")

    def test_build_contributions(self):
        doc = {
            "principal_investigators": [
                {
                    "principal_investigator": "Alice Smith",
                    "organization": "University A",
                    "external_link": "0000-0001-2345-6789",
                    "external_link_title": "orcid",
                }
            ]
        }
        contributions = build_contributions(doc)
        self.assertIsNotNone(contributions)
        self.assertEqual(contributions[0].by.name, "Alice Smith")
        self.assertEqual(contributions[0].by.identifiers[0].scheme, "orcid")

    def test_build_biblio(self):
        doc = {"_direct_base_url": "https://archivdv.soc.cas.cz/oai"}
        biblio = build_biblio(doc)
        self.assertIsNotNone(biblio.in_)
        self.assertEqual(biblio.hosting_data_source.name, "Czech Social Science Data Archive")

    def test_select_preferred_language_entries_empty_and_fallback(self):
        self.assertEqual(select_preferred_language_entries([]), [])
        entries = [{"language": "fi", "value": "X"}]
        result = select_preferred_language_entries(entries)
        self.assertEqual(result[0]["language"], "fi")

    def test_normalize_classification_scheme_variations(self):
        self.assertEqual(
            normalize_classification_scheme("CESSDA Topic Classification"),
            "CESSDA_Topic_Classification",
        )
        self.assertEqual(normalize_classification_scheme("Some Scheme"), "Some_Scheme")
        self.assertIsNone(normalize_classification_scheme(None))

    @patch("cessda_skgif_api.cache.cessda_topic_vocab.httpx.AsyncClient.get")
    def test_load_cessda_topic_vocab_mocked(self, mock_get):
        # Prepare mock response
        mock_resp = MagicMock()
        mock_resp.json.return_value = [
            {
                "notation": "T1",
                "title": "Topic",
                "uri": "https://fake/[CODE]",
                "id": 123,
            }
        ]
        mock_resp.raise_for_status = lambda: None
        mock_get.return_value = mock_resp

        # Reset cache between tests
        cessda_topic_vocab_cache._cache = {"timestamp": 0, "entries": {}}

        # Run async function in plain unittest
        vocab = asyncio.run(load_cessda_topic_vocab("en"))

        self.assertIn("T1", vocab)
        self.assertEqual(vocab["T1"]["title"], "Topic")
        self.assertTrue(vocab["T1"]["uri"].endswith("/123"))

    @patch("cessda_skgif_api.cache.cessda_topic_vocab.httpx.AsyncClient.get")
    def test_load_cessda_topic_vocab_unavailable_returns_empty_and_backs_off(self, mock_get):
        mock_get.side_effect = httpx.ConnectTimeout("timed out")

        with self.assertLogs("cessda_skgif_api.cache.cessda_topic_vocab", level="WARNING") as logs:
            vocab = asyncio.run(load_cessda_topic_vocab("xx"))
            vocab_again = asyncio.run(load_cessda_topic_vocab("xx"))

        self.assertEqual(vocab, {})
        self.assertEqual(vocab_again, {})
        mock_get.assert_called_once()
        self.assertIn("vocabulary for 'xx' is unavailable", logs.output[0])

    def test_async_ttl_cache_returns_stale_value_when_refresh_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = AsyncTTLCache(cache_file=Path(tmp) / "cache.json", ttl_seconds=0)

            async def ok(_key):
                return {"value": 1}

            async def failing(_key):
                raise httpx.HTTPStatusError("502", request=MagicMock(), response=MagicMock())

            async def run():
                await cache.get("en", ok)
                return await cache.get("en", failing)

            with self.assertLogs("cessda_skgif_api.cache.cache", level="WARNING") as logs:
                self.assertEqual(asyncio.run(run()), {"value": 1})
            self.assertIn("Refreshing cache key 'en' failed; using stale value", logs.output[0])

    def test_async_ttl_cache_raises_when_nothing_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = AsyncTTLCache(cache_file=Path(tmp) / "cache.json")

            async def failing(_key):
                raise httpx.ReadTimeout("timed out")

            with self.assertRaises(CacheFetchError):
                asyncio.run(cache.get("en", failing))

    def test_transform_classifications_to_topics_empty_and_unknown_scheme(self):
        # Patch sync accessor used inside transformer
        with patch("cessda_skgif_api.transformers.study_transformer.get_cached_vocab") as mock_vocab:
            # Simulate failure or missing vocab
            mock_vocab.return_value = {}

            topics = transform_classifications_to_topics([])
            assert topics == []

            classifications = [
                {
                    "system_name": "Unknown",
                    "uri": "u",
                    "description": "desc",
                    "language": "en",
                }
            ]

            topics = transform_classifications_to_topics(classifications)

            # Should produce exactly one TopicLite with fallback behavior
            assert len(topics) == 1

    def test_build_contributions_org_and_agent(self):
        doc_org = {"principal_investigators": [{"principal_investigator": "OrgName", "external_link_title": "ror"}]}
        contributions_org = build_contributions(doc_org)
        self.assertEqual(contributions_org[0].by.__class__.__name__, "OrganisationLite")
        doc_agent = {"principal_investigators": [{"principal_investigator": "AgentName"}]}
        contributions_agent = build_contributions(doc_agent)
        self.assertEqual(contributions_agent[0].by.__class__.__name__, "Agent")

    def test_build_biblio_fallback_logic(self):
        doc = {"publishers": [{"publisher": "Fallback Publisher", "language": "en"}]}
        biblio = build_biblio(doc)
        self.assertEqual(biblio.hosting_data_source.name, "Fallback Publisher")

    def test_aggregate_funding_empty_and_dedup(self):
        self.assertIsNone(aggregate_funding({}))
        doc = {
            "grant_numbers": [{"grant_number": "G1", "agency": "A"}],
            "funding_agencies": [{"grant_number": "G1", "agency": "A"}],
        }
        funding = aggregate_funding(doc)
        self.assertEqual(len(funding), 1)

    def _patch_access_mapping_state(self, mapping_path: Path):
        module = "cessda_skgif_api.transformers.study_transformer"
        patchers = [
            patch(f"{module}.data_access_mapping_file_path", str(mapping_path)),
            patch(f"{module}._data_access_mappings", None),
            patch(f"{module}._data_access_mapping_retry_at", 0.0),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    @patch("cessda_skgif_api.transformers.study_transformer.requests.get")
    def test_extract_access_rights_mocked_mapping(self, mock_get):
        fake_mapping = {"FSD": {"dataRestrctnXPath": [{"content": "Open", "accessCategory": "open"}]}}
        mock_get.return_value.json.return_value = fake_mapping
        mock_get.return_value.raise_for_status = lambda: None

        with tempfile.TemporaryDirectory() as tmp:
            mapping_path = Path(tmp) / "data_access_mappings.json"
            self._patch_access_mapping_state(mapping_path)
            doc = {
                "distributors": [{"abbreviation": "FSD", "language": "en"}],
                "data_access": [{"data_access": "Open", "language": "en"}],
            }

            self.assertEqual(extract_access_rights(doc)["status"], "open")
            self.assertEqual(extract_access_rights(doc)["status"], "open")

            mock_get.assert_called_once()
            self.assertEqual(json.loads(mapping_path.read_text(encoding="utf-8")), fake_mapping)

    @patch("cessda_skgif_api.transformers.study_transformer.requests.get")
    def test_extract_access_rights_failed_download_is_not_persisted(self, mock_get):
        mock_get.return_value.raise_for_status.side_effect = requests.HTTPError("503 Service Unavailable")

        with tempfile.TemporaryDirectory() as tmp:
            mapping_path = Path(tmp) / "data_access_mappings.json"
            self._patch_access_mapping_state(mapping_path)
            doc = {"data_access": [{"data_access": "Open", "language": "en"}]}

            with self.assertLogs("cessda_skgif_api.transformers.study_transformer", level="ERROR") as logs:
                self.assertEqual(extract_access_rights(doc), {"description": "Open"})
                self.assertEqual(extract_access_rights(doc), {"description": "Open"})
            self.assertIn("Failed to download data access mappings", logs.output[0])

            # Retried only after the back-off delay, and nothing invalid is written
            mock_get.assert_called_once()
            self.assertFalse(mapping_path.exists())

    @patch("cessda_skgif_api.transformers.study_transformer.requests.get")
    def test_extract_access_rights_replaces_invalid_mapping_file(self, mock_get):
        fake_mapping = {"FSD": {"dataRestrctnXPath": [{"content": "Open", "accessCategory": "open"}]}}
        mock_get.return_value.json.return_value = fake_mapping
        mock_get.return_value.raise_for_status = lambda: None

        with tempfile.TemporaryDirectory() as tmp:
            mapping_path = Path(tmp) / "data_access_mappings.json"
            mapping_path.write_text("<html>503 Service Unavailable</html>", encoding="utf-8")
            self._patch_access_mapping_state(mapping_path)
            doc = {
                "distributors": [{"abbreviation": "FSD", "language": "en"}],
                "data_access": [{"data_access": "Open", "language": "en"}],
            }

            with self.assertLogs("cessda_skgif_api.transformers.study_transformer", level="WARNING") as logs:
                self.assertEqual(extract_access_rights(doc)["status"], "open")
            self.assertIn("Ignoring unreadable data access mapping file", logs.output[0])
            self.assertEqual(json.loads(mapping_path.read_text(encoding="utf-8")), fake_mapping)

    @patch("cessda_skgif_api.transformers.study_transformer.requests.get")
    def test_concurrent_access_mapping_downloads_use_separate_temporary_files(self, mock_get):
        mappings = {"FSD": {"dataRestrctnXPath": []}}
        mock_get.return_value.json.return_value = mappings
        barrier = threading.Barrier(2)
        original_replace = os.replace
        temp_paths = []

        def replace_after_both_writes(source, destination):
            temp_paths.append(source)
            barrier.wait(timeout=10)
            original_replace(source, destination)

        with tempfile.TemporaryDirectory() as tmp:
            mapping_path = Path(tmp) / "data_access_mappings.json"
            self._patch_access_mapping_state(mapping_path)
            with (
                patch("cessda_skgif_api.utils.atomic_file.os.replace", side_effect=replace_after_both_writes),
                self.assertNoLogs("cessda_skgif_api.transformers.study_transformer", level="ERROR"),
                ThreadPoolExecutor(max_workers=2) as executor,
            ):
                futures = [executor.submit(_download_data_access_mappings) for _ in range(2)]
                self.assertEqual([future.result(timeout=15) for future in futures], [mappings, mappings])

            self.assertEqual(len(set(temp_paths)), 2)
            self.assertEqual(json.loads(mapping_path.read_text(encoding="utf-8")), mappings)
            self.assertEqual(list(mapping_path.parent.glob(f".{mapping_path.name}.*.tmp")), [])

    def test_transform_study_to_skgif_product_minimal(self):
        doc = {"_aggregator_identifier": "X"}
        with patch(
            "cessda_skgif_api.transformers.study_transformer.extract_access_rights",
            return_value={"status": "open"},
        ):
            product = transform_study_to_skgif_product(doc)
            self.assertEqual(product.product_type, PRODUCT_TYPE_RESEARCH_DATA)


class TestSKGIFTransformer(unittest.TestCase):
    def test_transformation_output(self):
        """
        Tests complete product transformation using mocked CESSDA lookup.
        """
        with (
            patch(
                "cessda_skgif_api.transformers.study_transformer.product_base_url",
                "https://datacatalogue.cessda.eu/detail",
            ),
            patch("cessda_skgif_api.transformers.study_transformer.get_cached_vocab") as mock_get_cached_vocab,
        ):
            # Mock CESSDA vocab by language
            mock_get_cached_vocab.side_effect = [
                {
                    "SocialStratificationAndGroupings.Youth": {
                        "title": "Youth",
                        "uri": "",
                    }
                },  # en
                {
                    "SocialStratificationAndGroupings.Youth": {
                        "title": "Nuoret",
                        "uri": "",
                    }
                },  # fi
            ]

            # Load fixtures
            base_dir = Path(__file__).parent
            input_file = base_dir / "kuha_output.json"
            expected_file = base_dir / "product_study_example.jsonld"

            self.assertTrue(input_file.exists(), f"{input_file} does not exist.")
            self.assertTrue(expected_file.exists(), f"{expected_file} does not exist.")

            input_data = load_json(input_file)
            expected_output = clean_dict(load_json(expected_file))

            # Transform
            raw_output = transform_study_to_skgif_product(input_data).model_dump(by_alias=True, exclude_none=True)
            actual_output = clean_dict(wrap_jsonld([raw_output]))

            # Compare
            diff = compare_json_structures(expected_output, actual_output)
            if diff:
                print("\nDifferences:\n", diff)
                self.fail("Transformed output does not match expected output.")
