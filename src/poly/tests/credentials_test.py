"""Tests for ADK key resolution and the missing-key message.

Copyright PolyAI Limited
"""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from poly.utils import credentials
from poly.utils.credentials import (
    _missing_key_message,
    credential_source,
    matching_key_records,
    raise_if_no_credentials,
    refused_key_hint,
    retrieve_api_key,
)


class _CredentialsTestCase(unittest.TestCase):
    """Isolated credential file and a clean environment for every test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.credentials_path = os.path.join(self.tmp.name, "credentials.json")
        patch.object(credentials, "CREDENTIALS_FILE_PATH", self.credentials_path).start()
        patch.dict(os.environ, {}, clear=True).start()

    def tearDown(self):
        patch.stopall()
        self.tmp.cleanup()

    def write_credentials(self, content) -> None:
        with open(self.credentials_path, "w", encoding="utf-8") as f:
            if isinstance(content, str):
                f.write(content)
            else:
                json.dump(content, f)


class MissingKeyMessageTest(_CredentialsTestCase):
    """The message raised when no ADK key resolves for a region."""

    def test_missing_key_message_names_region_and_sources(self):
        """What is missing, how `poly login` fixes it, and the CI alternative, in that order."""
        with self.assertRaises(ValueError) as ctx:
            retrieve_api_key("uk-1")

        message = str(ctx.exception)
        self.assertEqual(
            message,
            "No ADK key found for region 'uk'. ADK commands need an ADK key, which "
            "`poly login` creates and saves to ~/.poly/credentials.json. Run "
            "`poly login --region uk` to sign in to that region, or export an account API "
            "key for that region as POLY_API_KEY. "
            "(CI or scripts: set POLY_ADK_KEY or POLY_ADK_KEY_UK instead.)",
        )
        self.assertNotIn("PAT", message)
        self.assertNotIn("Personal Access Token", message)
        self.assertNotIn("environment variable is not set", message)

    def test_missing_key_message_lists_other_regions_in_credentials_file(self):
        """A key stored for another region is named, with a `--region` suggestion."""
        self.write_credentials({"studio": "stored-studio-key"})

        with self.assertRaises(ValueError) as ctx:
            retrieve_api_key("uk-1")

        message = str(ctx.exception)
        self.assertIn(
            "You already have an ADK key for: studio — re-run with `--region studio` "
            "if that is the workspace you meant.",
            message,
        )
        # Sentence order: how to get it, then what you already have, then the CI clause.
        self.assertLess(message.index("Run `poly login --region uk`"), message.index("You already"))
        self.assertLess(message.index("You already"), message.index("(CI or scripts"))

    def test_missing_key_message_lists_other_regions_from_env_vars(self):
        """A per-region env var for another region counts as a key you already have."""
        os.environ["POLY_ADK_KEY_US"] = "us-env-key"
        os.environ["POLY_ADK_KEY_STUDIO"] = "studio-env-key"

        with self.assertRaises(ValueError) as ctx:
            retrieve_api_key("euw-1")

        message = str(ctx.exception)
        self.assertIn("You already have an ADK key for: us, studio", message)
        self.assertIn("re-run with `--region <one of those>`", message)

    def test_missing_key_message_combines_file_and_env_var_regions(self):
        """Both sources are walked once; the requested region is never listed as 'other'."""
        self.write_credentials({"studio": "stored", "uk-1": ""})
        os.environ["POLY_ADK_KEY_EUW"] = "eu-env-key"

        with self.assertRaises(ValueError) as ctx:
            retrieve_api_key("uk-1")

        self.assertIn("You already have an ADK key for: eu, studio", str(ctx.exception))

    def test_missing_key_message_omits_other_regions_when_file_empty_or_absent(self):
        """No other-region sentence when there is nothing to point at."""
        with self.assertRaises(ValueError) as ctx:
            retrieve_api_key("uk-1")
        self.assertNotIn("You already have", str(ctx.exception))

        self.write_credentials({})
        with self.assertRaises(ValueError) as ctx:
            retrieve_api_key("uk-1")
        self.assertNotIn("You already have", str(ctx.exception))

    def test_missing_key_message_ignores_unparseable_credentials_file(self):
        """A corrupt credentials file contributes nothing instead of crashing the message."""
        self.write_credentials("{not json")

        with self.assertRaises(ValueError) as ctx:
            retrieve_api_key("uk-1")

        self.assertNotIn("You already have", str(ctx.exception))

    def test_missing_key_message_uses_generic_env_var_for_unknown_region(self):
        """A region with no suffix mapping falls back to a placeholder in the CI clause."""
        message = _missing_key_message("nowhere-9")
        self.assertIn("No ADK key found for region 'nowhere-9'.", message)
        self.assertIn("set POLY_ADK_KEY or POLY_ADK_KEY_<REGION> instead", message)


class ResolutionOrderTest(_CredentialsTestCase):
    """The lookup order: file, per-region env var, generic env var, account API key."""

    def test_credentials_file_still_wins(self):
        self.write_credentials({"uk-1": "stored-key"})
        os.environ["POLY_ADK_KEY_UK"] = "per-region-env-key"
        os.environ["POLY_ADK_KEY"] = "generic-env-key"

        self.assertEqual(retrieve_api_key("uk-1"), "stored-key")

    def test_per_region_env_var_still_wins(self):
        os.environ["POLY_ADK_KEY_UK"] = "per-region-env-key"
        os.environ["POLY_ADK_KEY"] = "generic-env-key"

        self.assertEqual(retrieve_api_key("uk-1"), "per-region-env-key")

    def test_generic_env_var_wins_over_account_api_key(self):
        os.environ["POLY_ADK_KEY"] = "generic-env-key"
        os.environ["POLY_API_KEY"] = "account-key"

        self.assertEqual(retrieve_api_key("uk-1"), "generic-env-key")

    def test_account_api_key_is_the_last_fallback(self):
        """A developer with only the account API key can run ADK commands."""
        os.environ["POLY_API_KEY"] = "account-key"

        self.assertEqual(retrieve_api_key("uk-1"), "account-key")

    def test_file_and_per_region_env_var_win_over_account_api_key(self):
        os.environ["POLY_API_KEY"] = "account-key"
        os.environ["POLY_ADK_KEY_UK"] = "per-region-env-key"
        self.assertEqual(retrieve_api_key("uk-1"), "per-region-env-key")

        self.write_credentials({"uk-1": "stored-key"})
        self.assertEqual(retrieve_api_key("uk-1"), "stored-key")

    def test_missing_key_is_still_a_value_error(self):
        with self.assertRaises(ValueError):
            retrieve_api_key("uk-1")


class RaiseIfNoCredentialsTest(_CredentialsTestCase):
    """The region-less check used before a region has been chosen."""

    def test_raise_if_no_credentials_says_any_region(self):
        with self.assertRaises(ValueError) as ctx:
            raise_if_no_credentials()

        message = str(ctx.exception)
        self.assertTrue(message.startswith("No ADK key found. ADK commands need an ADK key"))
        self.assertIn(
            "Run `poly login` to sign in, or export an account API key as POLY_API_KEY.", message
        )
        self.assertNotIn("--region", message)
        self.assertIn("set POLY_ADK_KEY or POLY_ADK_KEY_<REGION> instead", message)

    def test_raise_if_no_credentials_is_silent_with_only_account_api_key(self):
        os.environ["POLY_API_KEY"] = "account-key"
        raise_if_no_credentials()

    def test_raise_if_no_credentials_is_silent_when_any_key_exists(self):
        self.write_credentials({"studio": "stored-key"})
        raise_if_no_credentials()

        self.write_credentials({})
        os.environ["POLY_ADK_KEY_US"] = "per-region-env-key"
        raise_if_no_credentials()

        del os.environ["POLY_ADK_KEY_US"]
        os.environ["POLY_ADK_KEY"] = "generic-env-key"
        raise_if_no_credentials()


class MatchingKeyRecordsTest(unittest.TestCase):
    """Matching a secret against a key list that only carries its first and last four characters."""

    KEY = "abcd-secret-wxyz"

    def test_record_with_matching_prefix_and_suffix_matches(self):
        record = {"id": "k1", "key_prefix": "abcd", "key_suffix": "wxyz"}

        self.assertEqual(matching_key_records(self.KEY, [record]), [record])

    def test_prefix_or_suffix_alone_does_not_match(self):
        records = [
            {"key_prefix": "abcd", "key_suffix": "0000"},
            {"key_prefix": "0000", "key_suffix": "wxyz"},
        ]

        self.assertEqual(matching_key_records(self.KEY, records), [])

    def test_every_match_is_returned(self):
        records = [
            {"id": "k1", "key_prefix": "abcd", "key_suffix": "wxyz"},
            {"id": "k2", "key_prefix": "abcd", "key_suffix": "wxyz"},
        ]

        self.assertEqual([r["id"] for r in matching_key_records(self.KEY, records)], ["k1", "k2"])

    def test_entries_that_are_not_dicts_are_skipped(self):
        record = {"key_prefix": "abcd", "key_suffix": "wxyz"}

        self.assertEqual(matching_key_records(self.KEY, ["junk", None, record]), [record])


if __name__ == "__main__":
    unittest.main()


class RefusedKeyHintTest(_CredentialsTestCase):
    """The fix shown when the platform refuses a key taken from POLY_API_KEY."""

    def test_credential_source_follows_the_resolution_order(self):
        self.assertIsNone(credential_source("uk-1"))

        os.environ["POLY_API_KEY"] = "account-key"
        self.assertEqual(credential_source("uk-1"), "POLY_API_KEY")

        os.environ["POLY_ADK_KEY"] = "generic-env-key"
        self.assertEqual(credential_source("uk-1"), "POLY_ADK_KEY")

        os.environ["POLY_ADK_KEY_UK"] = "per-region-env-key"
        self.assertEqual(credential_source("uk-1"), "POLY_ADK_KEY_UK")

        self.write_credentials({"uk-1": "stored-key"})
        self.assertEqual(credential_source("uk-1"), "~/.poly/credentials.json")

    def test_hint_names_the_key_region_and_fixes(self):
        os.environ["POLY_API_KEY"] = "account-key"

        hint = refused_key_hint("uk-1")

        shown = credentials.region_display_name("uk-1")
        self.assertIn(f"The key in POLY_API_KEY was refused for region '{shown}'.", hint)
        self.assertIn("Models API only can't run the ADK", hint)
        self.assertIn(f"`poly login --region {shown}`", hint)
        self.assertNotIn("account-key", hint)

    def test_no_hint_for_other_sources(self):
        """Keys from poly login or POLY_ADK_KEY* keep the platform's own error."""
        os.environ["POLY_API_KEY"] = "account-key"
        os.environ["POLY_ADK_KEY"] = "generic-env-key"
        self.assertIsNone(refused_key_hint("uk-1"))

        del os.environ["POLY_ADK_KEY"]
        self.write_credentials({"uk-1": "stored-key"})
        self.assertIsNone(refused_key_hint("uk-1"))

    def test_no_hint_without_a_key(self):
        self.assertIsNone(refused_key_hint("uk-1"))
