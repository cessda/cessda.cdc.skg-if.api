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

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pymongo.uri_parser import parse_uri

from cessda_skgif_api.db import mongodb
from cessda_skgif_api.db.mongodb import build_uri


class TestBuildUri(unittest.TestCase):
    def test_build_uri_escapes_reserved_characters_in_credentials(self):
        config = SimpleNamespace(
            mongodb_username="user@cessda",
            mongodb_password="pa/ss:w@rd %",
            mongodb_server="mongo:27017",
            mongodb_database="skgif",
        )

        with patch.object(mongodb, "_config", config):
            parsed = parse_uri(mongodb.build_uri())

        self.assertEqual(parsed["username"], "user@cessda")
        self.assertEqual(parsed["password"], "pa/ss:w@rd %")
        self.assertEqual(parsed["database"], "skgif")

    def test_build_uri_percent_encodes_reserved_credential_characters(self):
        config = SimpleNamespace(
            mongodb_username="user/name",
            mongodb_password="p@ss/word:?#[]",
            mongodb_server="mongo.example.test:27017",
            mongodb_database="catalogue",
        )

        with patch.object(mongodb, "_config", config):
            uri = build_uri()

        self.assertEqual(
            uri,
            "mongodb://user%2Fname:p%40ss%2Fword%3A%3F%23%5B%5D@mongo.example.test:27017/catalogue",
        )
