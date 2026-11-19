"""Tests for the PlatformAPIHandler

Copyright PolyAI Limited
"""

import json
import os
import unittest
from unittest.mock import patch

import requests

from poly.handlers.platform_api import (
    ACCOUNTS_URL,
    PlatformAPIError,
    PlatformAPIHandler,
)
from poly.tests.testing_utils import make_mock_response
from poly.utils.request_context import running_command
from poly.version import __version__


class JwtAuthedAccountAndKeyCalls(unittest.TestCase):
    """Tests for the JWT-authenticated account/key methods used by `poly apikey`."""

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_authorise_sends_bearer_and_default_source(self, mock_make_request):
        """authorise() keeps sending the Bearer header and the default 'adk' source."""
        PlatformAPIHandler.authorise("studio", "jwt-token")

        args, kwargs = mock_make_request.call_args
        self.assertEqual(args[0], "studio")
        self.assertEqual(args[1], "/jupiter/v1/authorise")
        self.assertEqual(args[2], "GET")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer jwt-token")
        self.assertEqual(kwargs["headers"]["X-Poly-Source"], "adk")

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_get_accounts_internal_hits_expected_url(self, mock_make_request):
        """get_accounts_internal() GETs /jupiter/v2/accounts with Bearer auth."""
        mock_make_request.return_value = [{"id": "acc-1"}]

        result = PlatformAPIHandler.get_accounts_internal("studio", "jwt-token")

        args, kwargs = mock_make_request.call_args
        self.assertEqual(args[0], "studio")
        self.assertEqual(args[1], "/jupiter/v2/accounts")
        self.assertEqual(args[2], "GET")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer jwt-token")
        self.assertEqual(kwargs["headers"]["X-Poly-Source"], "adk")
        self.assertEqual(result, [{"id": "acc-1"}])

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_get_accounts_internal_sends_given_source(self, mock_make_request):
        """get_accounts_internal() sends the caller-supplied X-Poly-Source."""
        PlatformAPIHandler.get_accounts_internal("studio", "jwt-token", source="apikey")

        kwargs = mock_make_request.call_args.kwargs
        self.assertEqual(kwargs["headers"]["X-Poly-Source"], "apikey")

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_create_account_api_key_internal_posts_name(self, mock_make_request):
        """create_account_api_key_internal() POSTs {"name": ...} to the api-keys endpoint."""
        mock_make_request.return_value = {"key": "sk-new", "name": ""}

        result = PlatformAPIHandler.create_account_api_key_internal(
            "studio", "jwt-token", "acc-1", "cli-generated-key"
        )

        args, kwargs = mock_make_request.call_args
        self.assertEqual(args[0], "studio")
        self.assertEqual(args[1], "/jupiter/v2/accounts/acc-1/api-keys")
        self.assertEqual(args[2], "POST")
        self.assertEqual(kwargs["data"], {"name": "cli-generated-key"})
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer jwt-token")
        self.assertEqual(result, {"key": "sk-new", "name": ""})

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_create_account_api_key_internal_sends_groups_and_expiry_when_set(
        self, mock_make_request
    ):
        """api_groups and expires_at are sent only when given, expiry as ISO 8601."""
        from datetime import UTC, datetime

        expires_at = datetime(2027, 2, 13, 10, 0, tzinfo=UTC)
        cases = {
            "groups": ({"api_groups": ["models"]}, {"api_groups": ["models"]}),
            "expiry": (
                {"expires_at": expires_at},
                {"expires_at": "2027-02-13T10:00:00+00:00"},
            ),
            "both": (
                {"api_groups": ["models"], "expires_at": expires_at},
                {"api_groups": ["models"], "expires_at": "2027-02-13T10:00:00+00:00"},
            ),
            "neither": ({"api_groups": None, "expires_at": None}, {}),
        }
        for name, (kwargs, extra) in cases.items():
            with self.subTest(case=name):
                PlatformAPIHandler.create_account_api_key_internal(
                    "studio", "jwt-token", "acc-1", "k", **kwargs
                )

                self.assertEqual(mock_make_request.call_args.kwargs["data"], {"name": "k", **extra})

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_list_account_api_keys_internal_gets_the_api_keys_endpoint(self, mock_make_request):
        """list_account_api_keys_internal() GETs the account's api-keys with JWT auth."""
        mock_make_request.return_value = [{"key_prefix": "sk-a", "key_suffix": "7890"}]

        result = PlatformAPIHandler.list_account_api_keys_internal(
            "studio", "jwt-token", "acc-1", source="apikey"
        )

        args, kwargs = mock_make_request.call_args
        self.assertEqual(args[1:], ("/jupiter/v2/accounts/acc-1/api-keys", "GET"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer jwt-token")
        self.assertEqual(kwargs["headers"]["X-Poly-Source"], "apikey")
        self.assertEqual(result, [{"key_prefix": "sk-a", "key_suffix": "7890"}])

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_create_account_api_key_internal_sends_given_source(self, mock_make_request):
        """create_account_api_key_internal() sends the caller-supplied X-Poly-Source."""
        PlatformAPIHandler.create_account_api_key_internal(
            "studio", "jwt-token", "acc-1", "cli-generated-key", source="apikey"
        )

        kwargs = mock_make_request.call_args.kwargs
        self.assertEqual(kwargs["headers"]["X-Poly-Source"], "apikey")


class GetBaseUrl(unittest.TestCase):
    """Tests for PlatformAPIHandler.get_base_url region mapping."""

    def test_standard_regions_map_to_expected_urls(self):
        """Each known region resolves to its standard API base URL."""
        expected = {
            "dev": "https://api.dev.poly.ai",
            "staging": "https://api.staging.poly.ai",
            "euw-1": "https://api.eu.poly.ai",
            "uk-1": "https://api.uk.poly.ai",
            "us-1": "https://api.us.poly.ai",
            "studio": "https://api.studio.poly.ai",
        }
        for region, url in expected.items():
            self.assertEqual(PlatformAPIHandler.get_base_url(region), url)

    def test_unknown_region_raises_value_error(self):
        """An unrecognised region raises ValueError."""
        with self.assertRaises(ValueError):
            PlatformAPIHandler.get_base_url("mars-1")

    def test_call_bridge_url_is_on_the_regional_api_host(self):
        self.assertEqual(
            PlatformAPIHandler.get_call_bridge_url("us-1"),
            "https://api.us.poly.ai/webrtc-bridge",
        )
        with self.assertRaises(ValueError):
            PlatformAPIHandler.get_call_bridge_url("mars-1")


class CallBridgeRequestsTest(unittest.TestCase):
    """Tests for the voice call requests to the WebRTC bridge."""

    @patch("requests.request")
    def test_create_call_authorizes_with_the_studio_token(self, mock_request):
        mock_request.return_value = make_mock_response(200, {"callId": "LOCAL-1"})

        result = PlatformAPIHandler.create_call("us-1", "studio-token", {"mode": "voice-agent"})

        self.assertEqual(result, {"callId": "LOCAL-1"})
        kwargs = mock_request.call_args.kwargs
        self.assertEqual(kwargs["method"], "POST")
        self.assertEqual(kwargs["url"], "https://api.us.poly.ai/webrtc-bridge/api/v1/call")
        headers = kwargs["headers"]
        self.assertEqual(headers["Authorization"], "Bearer studio-token")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["X-Poly-Source"], "adk")
        self.assertTrue(headers["X-PolyAI-Correlation-Id"].startswith("adk-"))
        self.assertNotIn("X-API-KEY", headers)
        self.assertEqual(json.loads(kwargs["data"]), {"mode": "voice-agent"})

    @patch("requests.request")
    def test_signaling_step_authorizes_with_the_call_token(self, mock_request):
        mock_request.return_value = make_mock_response(200, {"sdp": "answer"})

        result = PlatformAPIHandler.post_call_signaling(
            "us-1", "/api/v1/call/LOCAL-1/sdp", "call-token", {"sdp": "offer"}
        )

        self.assertEqual(result, {"sdp": "answer"})
        kwargs = mock_request.call_args.kwargs
        self.assertEqual(
            kwargs["url"], "https://api.us.poly.ai/webrtc-bridge/api/v1/call/LOCAL-1/sdp"
        )
        self.assertEqual(kwargs["headers"]["X-Call-Token"], "call-token")
        self.assertEqual(json.loads(kwargs["data"]), {"sdp": "offer"})

    @patch("requests.request")
    def test_delete_call_escapes_the_call_id(self, mock_request):
        mock_request.return_value = make_mock_response(204)

        PlatformAPIHandler.delete_call("us-1", "LOCAL/1", "call-token")

        kwargs = mock_request.call_args.kwargs
        self.assertEqual(kwargs["method"], "DELETE")
        self.assertEqual(
            kwargs["url"], "https://api.us.poly.ai/webrtc-bridge/api/v1/call/LOCAL%2F1"
        )
        self.assertEqual(kwargs["headers"]["X-Call-Token"], "call-token")
        self.assertEqual(kwargs["headers"]["X-Poly-Source"], "adk")
        self.assertNotIn("X-API-KEY", kwargs["headers"])


class CreateChat(unittest.TestCase):
    """Tests for chat creation request payloads."""

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_standard_chat_includes_sip_headers(self, mock_make_request):
        sip_headers = {"X-Customer-ID": "12345"}

        PlatformAPIHandler.create_chat(
            "uk-1",
            "ACCOUNT-123",
            "PROJECT-123",
            sip_headers=sip_headers,
        )

        self.assertEqual(mock_make_request.call_args.kwargs["data"]["sip_headers"], sip_headers)

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_draft_chat_includes_sip_headers(self, mock_make_request):
        sip_headers = {"X-Customer-ID": "12345"}

        PlatformAPIHandler.create_draft_chat(
            "uk-1",
            "ACCOUNT-123",
            "PROJECT-123",
            "artifact-version",
            "lambda-version",
            sip_headers=sip_headers,
        )

        self.assertEqual(mock_make_request.call_args.kwargs["data"]["sip_headers"], sip_headers)


class MakeRequest(unittest.TestCase):
    """Tests for PlatformAPIHandler.make_request HTTP behaviour."""

    @patch("requests.request")
    def test_plain_value_error_is_redacted_only_for_sensitive_requests(self, mock_request):
        response = make_mock_response()
        decoder_error = ValueError("private decoder detail")
        response.json.side_effect = decoder_error
        mock_request.return_value = response

        with self.assertRaises(ValueError) as caught:
            PlatformAPIHandler.make_request("studio", "/x", headers={})
        self.assertIs(caught.exception, decoder_error)
        with self.assertRaisesRegex(ValueError, "^The API returned invalid secret metadata[.]$"):
            PlatformAPIHandler.make_request("studio", "/x", sensitive=True, headers={})

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_default_headers_include_api_key_and_adk_metadata(self, mock_request, _mock_key):
        """Default headers carry the API key, an adk correlation id, and the source."""
        mock_request.return_value = make_mock_response(200, json_body={"ok": True})

        PlatformAPIHandler.make_request("studio", "/adk/v1/accounts")

        headers = mock_request.call_args.kwargs["headers"]
        self.assertEqual(headers["X-API-KEY"], "secret-key")
        self.assertTrue(headers["X-PolyAI-Correlation-Id"].startswith("adk-"))
        self.assertEqual(headers["X-Poly-Source"], "adk")
        self.assertEqual(headers["User-Agent"], f"polyai-adk/{__version__}")
        self.assertNotIn("X-Poly-Command", headers)
        self.assertEqual(headers["Content-Type"], "application/json")

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_post_body_is_json_encoded(self, mock_request, _mock_key):
        """POST data is serialised to a JSON string in the request body."""
        mock_request.return_value = make_mock_response(200, json_body={})

        PlatformAPIHandler.make_request("studio", "/x", method="POST", data={"name": "abc"})

        sent = mock_request.call_args.kwargs["data"]
        self.assertEqual(json.loads(sent), {"name": "abc"})

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_204_returns_empty_dict(self, mock_request, _mock_key):
        """A 204 No Content response returns an empty dict without parsing JSON."""
        mock_request.return_value = make_mock_response(204)

        self.assertEqual(PlatformAPIHandler.make_request("studio", "/x"), {})

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_client_error_raises_platform_api_error(self, mock_request, _mock_key):
        """A 4xx response raises PlatformAPIError."""
        mock_request.return_value = make_mock_response(404, json_body={"error": "nope"})

        with self.assertRaises(PlatformAPIError) as raised:
            PlatformAPIHandler.make_request("studio", "/x")

        self.assertEqual(raised.exception.response.status_code, 404)
        self.assertIsInstance(raised.exception.__cause__, requests.HTTPError)

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request", side_effect=requests.ConnectionError("no network"))
    def test_unreachable_platform_raises_platform_api_error(self, _mock_request, _mock_key):
        """A request that gets no response raises PlatformAPIError with no response."""
        with self.assertRaises(PlatformAPIError) as raised:
            PlatformAPIHandler.make_request("studio", "/x")

        self.assertIsNone(raised.exception.response)
        self.assertIn("no network", str(raised.exception))

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_server_error_raises_platform_api_error(self, mock_request, _mock_key):
        """A 5xx response raises PlatformAPIError."""
        mock_request.return_value = make_mock_response(500, json_body={"error": "boom"})

        with self.assertRaises(PlatformAPIError):
            PlatformAPIHandler.make_request("studio", "/x")

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_undecodable_json_raises_value_error(self, mock_request, _mock_key):
        """A 200 response with an unparseable body raises ValueError."""
        mock_request.return_value = make_mock_response(200, json_body=None, content=b"<html>")

        with self.assertRaises(ValueError):
            PlatformAPIHandler.make_request("studio", "/x")


class GetAccessibleRegions(unittest.TestCase):
    """Tests for PlatformAPIHandler.get_accessible_regions."""

    @patch("poly.utils.credentials.any_credentials_exist", return_value=True)
    @patch("poly.handlers.platform_api.PlatformAPIHandler.get_accounts")
    def test_returns_accessible_regions_in_input_order(self, mock_get_accounts, _mock_creds):
        """Regions returning accounts are kept; exceptions are swallowed; order preserved."""

        def fake_get_accounts(region):
            if region == "us-1":
                return {"acc-1": "Account One"}
            if region == "uk-1":
                raise requests.HTTPError("forbidden")
            if region == "euw-1":
                return {"acc-2": "Account Two"}
            return {}  # region with no accounts is not accessible

        mock_get_accounts.side_effect = fake_get_accounts

        result = PlatformAPIHandler.get_accessible_regions(["us-1", "uk-1", "euw-1", "studio"])

        self.assertEqual(result, ["us-1", "euw-1"])

    @patch("poly.utils.credentials.any_credentials_exist", return_value=False)
    @patch("poly.handlers.platform_api.PlatformAPIHandler.get_accounts")
    def test_missing_credentials_raises_value_error(self, mock_get_accounts, _mock_creds):
        """When no credentials exist, the probe raises a ValueError that points at `poly login`."""
        with self.assertRaises(ValueError) as ctx:
            PlatformAPIHandler.get_accessible_regions(["studio"])

        self.assertIn("No ADK key found.", str(ctx.exception))
        self.assertIn("Run `poly login` to sign in, or export", str(ctx.exception))
        self.assertNotIn("'studio'", str(ctx.exception))
        mock_get_accounts.assert_not_called()


class GetAccounts(unittest.TestCase):
    """Tests for PlatformAPIHandler.get_accounts."""

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_only_active_accounts_with_id_and_name_are_returned(self, mock_make_request):
        """Inactive accounts and accounts missing id/name are filtered out."""
        mock_make_request.return_value = [
            {"id": "a1", "name": "Active One", "active": True},
            {"id": "a2", "name": "Inactive", "active": False},
            {"id": "a3", "active": True},  # missing name
            {"name": "No Id", "active": True},  # missing id
        ]

        accounts = PlatformAPIHandler.get_accounts("studio")

        self.assertEqual(accounts, {"a1": "Active One"})
        mock_make_request.assert_called_once_with("studio", ACCOUNTS_URL, "GET")

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_non_list_response_raises_value_error(self, mock_make_request):
        """A response that is not a list raises ValueError."""
        mock_make_request.return_value = {"unexpected": "shape"}

        with self.assertRaises(ValueError):
            PlatformAPIHandler.get_accounts("studio")


class GetAccountsRefusedKey(unittest.TestCase):
    """A refused POLY_API_KEY at the accounts call, the first call most commands make."""

    def setUp(self):
        patch.dict(os.environ, {"POLY_API_KEY": "account-key"}, clear=True).start()
        patch("poly.utils.credentials.load_api_key_from_credential_file", return_value=None).start()
        self.request = patch("requests.request").start()
        self.addCleanup(patch.stopall)

    def test_401_and_403_say_the_fix(self):
        for status in (401, 403):
            with self.subTest(status):
                self.request.return_value = make_mock_response(status)

                with self.assertRaises(PlatformAPIError) as ctx:
                    PlatformAPIHandler.get_accounts("studio")

                message = str(ctx.exception)
                self.assertIn("The key in POLY_API_KEY was refused", message)
                self.assertIn("poly login --region", message)
                self.assertNotIn("account-key", message)
                # The status stays on the error, for the command's outcome event.
                self.assertEqual(ctx.exception.response.status_code, status)

    def test_other_errors_are_unchanged(self):
        self.request.return_value = make_mock_response(500)

        with self.assertRaises(PlatformAPIError) as ctx:
            PlatformAPIHandler.get_accounts("studio")

        self.assertNotIn("POLY_API_KEY", str(ctx.exception))

    def test_keys_from_other_sources_keep_the_platform_error(self):
        os.environ["POLY_ADK_KEY"] = "adk-key"
        self.request.return_value = make_mock_response(401)

        with self.assertRaises(PlatformAPIError) as ctx:
            PlatformAPIHandler.get_accounts("studio")

        self.assertNotIn("POLY_API_KEY", str(ctx.exception))


class GetAccountsWithKey(unittest.TestCase):
    """Tests for PlatformAPIHandler.get_accounts_with_key."""

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_authenticates_with_the_given_key_not_the_on_disk_credential(self, mock_make_request):
        """The explicit key is sent as X-API-KEY, bypassing retrieve_api_key entirely."""
        mock_make_request.return_value = [{"id": "a1", "name": "Active One", "active": True}]

        accounts = PlatformAPIHandler.get_accounts_with_key("studio", "explicit-key-123")

        self.assertEqual(accounts, {"a1": "Active One"})
        _, kwargs = mock_make_request.call_args
        self.assertEqual(kwargs["headers"]["X-API-KEY"], "explicit-key-123")

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_non_list_response_raises_value_error(self, mock_make_request):
        """A response that is not a list raises ValueError, same as get_accounts."""
        mock_make_request.return_value = {"unexpected": "shape"}

        with self.assertRaises(ValueError):
            PlatformAPIHandler.get_accounts_with_key("studio", "explicit-key-123")


class GetProjects(unittest.TestCase):
    """Tests for PlatformAPIHandler.get_projects."""

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_returns_id_to_name_mapping(self, mock_make_request):
        """Projects with an id and name are mapped id -> name."""
        mock_make_request.return_value = {
            "projects": [
                {"id": "p1", "name": "Project One"},
                {"id": "p2", "name": "Project Two"},
                {"id": "p3"},  # missing name is skipped
            ]
        }

        projects = PlatformAPIHandler.get_projects("studio", "acc-1")

        self.assertEqual(projects, {"p1": "Project One", "p2": "Project Two"})


class UpdateProject(unittest.TestCase):
    """Tests for PlatformAPIHandler.update_project."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_patches_the_project_with_the_given_fields(self, mock_request, _mock_key):
        """The patch is sent as the JSON body of a PATCH to the project's URL."""
        mock_request.return_value = make_mock_response(200, json_body={"id": "proj1"})

        PlatformAPIHandler.update_project(
            "studio", "acc1", "proj1", {"config": {"deployment_mode": "simple"}}
        )

        sent = mock_request.call_args.kwargs
        self.assertEqual(sent["method"], "PATCH")
        self.assertEqual(
            sent["url"], "https://api.studio.poly.ai/adk/v1/accounts/acc1/projects/proj1"
        )
        self.assertEqual(json.loads(sent["data"]), {"config": {"deployment_mode": "simple"}})

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_returns_the_updated_project(self, mock_request, _mock_key):
        """The platform's response body is returned to the caller."""
        updated = {"id": "proj1", "config": {"deployment_mode": "simple"}}
        mock_request.return_value = make_mock_response(200, json_body=updated)

        result = PlatformAPIHandler.update_project(
            "studio", "acc1", "proj1", {"config": {"deployment_mode": "simple"}}
        )

        self.assertEqual(result, updated)

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_rejected_update_raises_platform_api_error(self, mock_request, _mock_key):
        """A refused update (e.g. no permission) raises PlatformAPIError."""
        mock_request.return_value = make_mock_response(403, json_body={"error": "forbidden"})

        with self.assertRaises(PlatformAPIError):
            PlatformAPIHandler.update_project(
                "studio", "acc1", "proj1", {"config": {"deployment_mode": "simple"}}
            )


class GetConversationAudio(unittest.TestCase):
    """Tests for PlatformAPIHandler.get_conversation_audio."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.get")
    def test_returns_raw_audio_bytes(self, mock_get, _mock_key):
        """The raw response content is returned as bytes."""
        mock_get.return_value = make_mock_response(200, content=b"RIFF-audio-data")

        audio = PlatformAPIHandler.get_conversation_audio("studio", "agent-1", "conv-1")

        self.assertEqual(audio, b"RIFF-audio-data")

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.get")
    def test_error_status_raises_platform_api_error(self, mock_get, _mock_key):
        """A failing audio request raises PlatformAPIError."""
        mock_get.return_value = make_mock_response(404, content=b"not found")

        with self.assertRaises(PlatformAPIError):
            PlatformAPIHandler.get_conversation_audio("studio", "agent-1", "conv-1")


class ListAudioCache(unittest.TestCase):
    """Tests for PlatformAPIHandler.list_audio_cache."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_sends_limit_offset_and_sort_params(self, mock_request, _mock_key):
        """limit/offset/sort are forwarded as query params when provided."""
        mock_request.return_value = make_mock_response(
            200, json_body={"entries": [], "total_count": 0}
        )

        PlatformAPIHandler.list_audio_cache(
            "studio", "agent-1", limit=20, offset=5, sort="hit_count:desc"
        )

        params = mock_request.call_args.kwargs["params"]
        self.assertEqual(params, {"limit": 20, "offset": 5, "sort": "hit_count:desc"})

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_omits_sort_when_not_provided(self, mock_request, _mock_key):
        """sort is left out of the query params entirely when None."""
        mock_request.return_value = make_mock_response(
            200, json_body={"entries": [], "total_count": 0}
        )

        PlatformAPIHandler.list_audio_cache("studio", "agent-1")

        params = mock_request.call_args.kwargs["params"]
        self.assertNotIn("sort", params)


class GetAudioCacheFile(unittest.TestCase):
    """Tests for PlatformAPIHandler.get_audio_cache_file."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.get")
    def test_returns_raw_audio_bytes(self, mock_get, _mock_key):
        """The raw response content is returned as bytes."""
        mock_get.return_value = make_mock_response(200, content=b"RIFF-audio-data")

        audio = PlatformAPIHandler.get_audio_cache_file("studio", "agent-1", "entry-1")

        self.assertEqual(audio, b"RIFF-audio-data")

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.get")
    def test_error_status_raises_platform_api_error(self, mock_get, _mock_key):
        """A failing file request raises PlatformAPIError."""
        mock_get.return_value = make_mock_response(404, content=b"not found")

        with self.assertRaises(PlatformAPIError):
            PlatformAPIHandler.get_audio_cache_file("studio", "agent-1", "entry-1")


class UpdateAudioCacheFile(unittest.TestCase):
    """Tests for PlatformAPIHandler.update_audio_cache_file."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_sends_raw_bytes_with_wav_content_type(self, mock_request, _mock_key):
        """The raw audio bytes are sent as the body with a WAV content type."""
        mock_request.return_value = make_mock_response(204)

        PlatformAPIHandler.update_audio_cache_file(
            "studio", "agent-1", "entry-1", b"RIFF-new-audio", filename="clip.wav"
        )

        call = mock_request.call_args
        self.assertEqual(call.kwargs["method"], "PATCH")
        self.assertEqual(call.kwargs["data"], b"RIFF-new-audio")
        self.assertEqual(call.kwargs["headers"]["Content-Type"], "audio/wav")
        self.assertEqual(call.kwargs["headers"]["X-Filename"], "clip.wav")

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_omits_filename_header_when_not_provided(self, mock_request, _mock_key):
        """X-Filename is left out of headers entirely when no filename is given."""
        mock_request.return_value = make_mock_response(204)

        PlatformAPIHandler.update_audio_cache_file("studio", "agent-1", "entry-1", b"data")

        self.assertNotIn("X-Filename", mock_request.call_args.kwargs["headers"])

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_error_status_raises_platform_api_error(self, mock_request, _mock_key):
        """A failing update raises PlatformAPIError."""
        mock_request.return_value = make_mock_response(400, json_body={"error": "too big"})

        with self.assertRaises(PlatformAPIError):
            PlatformAPIHandler.update_audio_cache_file("studio", "agent-1", "entry-1", b"data")


class UpdateAudioCacheDetails(unittest.TestCase):
    """Tests for PlatformAPIHandler.update_audio_cache_details."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_sends_multipart_file_and_settings(self, mock_request, _mock_key):
        """The audio bytes and JSON-encoded settings are sent as multipart form data."""
        mock_request.return_value = make_mock_response(204)

        PlatformAPIHandler.update_audio_cache_details(
            "studio",
            "agent-1",
            "entry-1",
            b"RIFF-new-audio",
            {"text": "hello", "config": {"stability": 0.5}},
            filename="clip.wav",
        )

        call = mock_request.call_args
        self.assertEqual(call.kwargs["method"], "PUT")
        self.assertEqual(call.kwargs["files"]["file"][0], "clip.wav")
        self.assertEqual(call.kwargs["files"]["file"][1], b"RIFF-new-audio")
        sent_settings = json.loads(call.kwargs["data"]["settings"])
        self.assertEqual(sent_settings, {"text": "hello", "config": {"stability": 0.5}})

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_error_status_raises_platform_api_error(self, mock_request, _mock_key):
        """A failing update raises PlatformAPIError."""
        mock_request.return_value = make_mock_response(400, json_body={"error": "bad settings"})

        with self.assertRaises(PlatformAPIError):
            PlatformAPIHandler.update_audio_cache_details(
                "studio", "agent-1", "entry-1", b"data", {"text": "hi", "config": {}}
            )


class DeleteAudioCacheEntry(unittest.TestCase):
    """Tests for PlatformAPIHandler.delete_audio_cache_entry."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_sends_delete_to_entry_endpoint(self, mock_request, _mock_key):
        """DELETE is sent to the entry-specific endpoint."""
        mock_request.return_value = make_mock_response(200, json_body={"success": True})

        result = PlatformAPIHandler.delete_audio_cache_entry("studio", "agent-1", "entry-1")

        self.assertEqual(mock_request.call_args.kwargs["method"], "DELETE")
        self.assertIn("/agents/agent-1/audio-cache/entry-1", mock_request.call_args.kwargs["url"])
        self.assertEqual(result, {"success": True})


class BulkDeleteAudioCache(unittest.TestCase):
    """Tests for PlatformAPIHandler.bulk_delete_audio_cache."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_sends_ids_in_body(self, mock_request, _mock_key):
        """The list of IDs is JSON-encoded into the request body."""
        mock_request.return_value = make_mock_response(
            200, json_body={"deleted": ["1", "2"], "failed": []}
        )

        result = PlatformAPIHandler.bulk_delete_audio_cache("studio", "agent-1", ["1", "2"])

        sent = json.loads(mock_request.call_args.kwargs["data"])
        self.assertEqual(sent, {"ids": ["1", "2"]})
        self.assertEqual(result, {"deleted": ["1", "2"], "failed": []})


class SynthesizeAudioCache(unittest.TestCase):
    """Tests for PlatformAPIHandler.synthesize_audio_cache."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_returns_raw_audio_bytes(self, mock_request, _mock_key):
        """The raw response content is returned as bytes."""
        mock_request.return_value = make_mock_response(200, content=b"RIFF-preview-audio")

        audio = PlatformAPIHandler.synthesize_audio_cache(
            "studio", "agent-1", "entry-1", "hello there", {"stability": 0.5}
        )

        self.assertEqual(audio, b"RIFF-preview-audio")

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_includes_language_when_provided(self, mock_request, _mock_key):
        """language is included in the JSON body only when provided."""
        mock_request.return_value = make_mock_response(200, content=b"audio")

        PlatformAPIHandler.synthesize_audio_cache(
            "studio", "agent-1", "entry-1", "hi", {}, language="en-US"
        )

        sent = json.loads(mock_request.call_args.kwargs["data"])
        self.assertEqual(sent["language"], "en-US")

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_error_status_raises_platform_api_error(self, mock_request, _mock_key):
        """A failing synthesis request raises PlatformAPIError."""
        mock_request.return_value = make_mock_response(422, json_body={"error": "bad text"})

        with self.assertRaises(PlatformAPIError):
            PlatformAPIHandler.synthesize_audio_cache("studio", "agent-1", "entry-1", "hi", {})


class GetCustomMetrics(unittest.TestCase):
    """Tests for PlatformAPIHandler.get_custom_metrics."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_returns_list_directly(self, mock_request, _mock_key):
        """When the API returns a bare list, it is returned as-is."""
        metrics = [{"name": "SCORE", "type": "int"}]
        mock_request.return_value = make_mock_response(200, json_body=metrics)

        result = PlatformAPIHandler.get_custom_metrics("studio", "acc1", "proj1")

        self.assertEqual(result, metrics)

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_extracts_from_metrics_key(self, mock_request, _mock_key):
        """When the API wraps the list in a 'metrics' key, it is unwrapped."""
        metrics = [{"name": "SCORE", "type": "int"}]
        mock_request.return_value = make_mock_response(200, json_body={"metrics": metrics})

        result = PlatformAPIHandler.get_custom_metrics("studio", "acc1", "proj1")

        self.assertEqual(result, metrics)


class CreateCustomMetric(unittest.TestCase):
    """Tests for PlatformAPIHandler.create_custom_metric."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_posts_data_to_correct_endpoint(self, mock_request, _mock_key):
        """create_custom_metric sends a POST with the metric payload."""
        mock_request.return_value = make_mock_response(200, json_body={"name": "SCORE"})

        data = {"name": "SCORE", "type": "int"}
        PlatformAPIHandler.create_custom_metric("studio", "acc1", "proj1", data)

        call_kwargs = mock_request.call_args
        self.assertEqual(call_kwargs.kwargs["method"], "POST")
        self.assertIn("/custom-metrics", call_kwargs.kwargs["url"])


class TriggerTestRun(unittest.TestCase):
    """Tests for PlatformAPIHandler.trigger_test_run."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_sends_the_select_shape(self, mock_request, _mock_key):
        """The body uses select, not the legacy testCaseIds that drops other fields."""
        mock_request.return_value = make_mock_response(200, json_body={"id": "run-1"})

        PlatformAPIHandler.trigger_test_run("studio", "proj1", ["tc-1", "tc-2"], "main")

        call_kwargs = mock_request.call_args.kwargs
        self.assertEqual(call_kwargs["method"], "POST")
        self.assertIn("/v1/agents/proj1/testing/test-runs/trigger", call_kwargs["url"])
        self.assertEqual(
            json.loads(call_kwargs["data"]),
            {"branchId": "main", "select": {"mode": "testIds", "testIds": ["tc-1", "tc-2"]}},
        )

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_includes_the_run_name_when_given(self, mock_request, _mock_key):
        """A name is sent alongside the selection."""
        mock_request.return_value = make_mock_response(200, json_body={"id": "run-1"})

        PlatformAPIHandler.trigger_test_run(
            "studio", "proj1", ["tc-1"], "main", name="Pre-release check · booking flow"
        )

        body = json.loads(mock_request.call_args.kwargs["data"])
        self.assertEqual(body["name"], "Pre-release check · booking flow")


class UpdateCustomMetric(unittest.TestCase):
    """Tests for PlatformAPIHandler.update_custom_metric."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_patches_correct_metric(self, mock_request, _mock_key):
        """update_custom_metric sends a PATCH to the metric-specific URL."""
        mock_request.return_value = make_mock_response(200, json_body={"name": "SCORE"})

        PlatformAPIHandler.update_custom_metric("studio", "acc1", "proj1", "SCORE", {"api": True})

        call_kwargs = mock_request.call_args
        self.assertEqual(call_kwargs.kwargs["method"], "PATCH")
        self.assertIn("/custom-metrics/SCORE", call_kwargs.kwargs["url"])


class ExportCustomMetrics(unittest.TestCase):
    """Tests for PlatformAPIHandler.export_custom_metrics."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_requests_yaml_format(self, mock_request, _mock_key):
        """export_custom_metrics hits the export endpoint with a GET."""
        yaml_body = b"SCORE:\n  type: int\n"
        mock_request.return_value = make_mock_response(200, content=yaml_body)

        PlatformAPIHandler.export_custom_metrics("studio", "acc1", "proj1")

        call_kwargs = mock_request.call_args
        self.assertEqual(call_kwargs.kwargs["method"], "GET")
        self.assertIn("/export", call_kwargs.kwargs["url"])


class ImportCustomMetrics(unittest.TestCase):
    """Tests for PlatformAPIHandler.import_custom_metrics."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_sends_multipart_upload(self, mock_request, _mock_key):
        """import_custom_metrics POSTs a multipart file upload."""
        mock_request.return_value = make_mock_response(
            200, json_body={"metadata": {"created": [], "ignored": []}}
        )

        PlatformAPIHandler.import_custom_metrics("studio", "acc1", "proj1", "SCORE:\n  type: int\n")

        call_kwargs = mock_request.call_args
        self.assertIn("/import", call_kwargs.kwargs["url"])
        self.assertIn("yaml", call_kwargs.kwargs.get("files", {}))


class PreviewMetricsImport(unittest.TestCase):
    """Tests for PlatformAPIHandler.preview_metrics_import."""

    @patch.object(PlatformAPIHandler, "get_custom_metrics")
    def test_computes_set_diff(self, mock_get):
        """Correctly partitions local vs remote metric names."""
        mock_get.return_value = [{"name": "EXISTING"}, {"name": "REMOTE_ONLY"}]

        result = PlatformAPIHandler.preview_metrics_import(
            "studio", "acc1", "proj1", {"EXISTING", "NEW_ONE"}
        )

        self.assertEqual(result["would_create"], ["NEW_ONE"])
        self.assertEqual(result["would_skip"], ["EXISTING"])
        self.assertEqual(result["remote_only"], ["REMOTE_ONLY"])


class ListFunctions(unittest.TestCase):
    """Tests for PlatformAPIHandler.list_functions."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_returns_the_raw_function_list(self, mock_request, _mock_key):
        """The endpoint returns a bare array, not a {"functions": [...]} wrapper."""
        payload = [{"id": "fn-1", "name": "my_func"}]
        mock_request.return_value = make_mock_response(200, json_body=payload)

        result = PlatformAPIHandler.list_functions("studio", "agent-1", "branch-1")

        self.assertEqual(result, payload)
        self.assertEqual(mock_request.call_args.kwargs["method"], "GET")
        url = mock_request.call_args.kwargs["url"]
        self.assertIn("/agents/agent-1/branches/branch-1/functions", url)


class ExecuteFunction(unittest.TestCase):
    """Tests for PlatformAPIHandler.execute_function."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_wraps_args_in_body_and_returns_result(self, mock_request, _mock_key):
        """Arguments are wrapped in an "args" object and the result is returned."""
        payload = {"body": {"ok": True}, "logs": ["line"], "runtime": 12}
        mock_request.return_value = make_mock_response(200, json_body=payload)

        result = PlatformAPIHandler.execute_function(
            "studio", "agent-1", "branch-1", "fn-1", {"x": 1}
        )

        self.assertEqual(result, payload)
        self.assertEqual(json.loads(mock_request.call_args.kwargs["data"]), {"args": {"x": 1}})
        self.assertIn("/functions/fn-1/execute", mock_request.call_args.kwargs["url"])


class ValidateFunctions(unittest.TestCase):
    """Tests for the functions validate endpoint."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_validate_returns_valid_and_issues(self, mock_request, _mock_key):
        """Validate returns the raw {"valid": ..., "issues": [...]} payload."""
        payload = {"valid": False, "issues": [{"type": "syntax_error", "function_id": "fn-1"}]}
        mock_request.return_value = make_mock_response(200, json_body=payload)

        result = PlatformAPIHandler.validate_functions("studio", "agent-1", "branch-1")

        self.assertEqual(result, payload)
        self.assertIn("/functions/validate", mock_request.call_args.kwargs["url"])


def _make_request_headers() -> dict:
    """Call make_request with the network mocked and return the headers it sent."""
    with (
        patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key"),
        patch("requests.request") as mock_request,
    ):
        mock_request.return_value = make_mock_response(200, json_body={})
        PlatformAPIHandler.make_request("studio", "/adk/v1/accounts")
        return mock_request.call_args.kwargs["headers"]


def _get_conversation_audio_headers() -> dict:
    """Call get_conversation_audio with the network mocked and return the headers it sent."""
    with (
        patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key"),
        patch("requests.get") as mock_get,
    ):
        mock_get.return_value = make_mock_response(200, content=b"audio")
        PlatformAPIHandler.get_conversation_audio("studio", "agent-1", "conv-1")
        return mock_get.call_args.kwargs["headers"]


def _get_audio_cache_file_headers() -> dict:
    """Call get_audio_cache_file with the network mocked and return the headers it sent."""
    with (
        patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key"),
        patch("requests.get") as mock_get,
    ):
        mock_get.return_value = make_mock_response(200, content=b"audio")
        PlatformAPIHandler.get_audio_cache_file("studio", "agent-1", "entry-1")
        return mock_get.call_args.kwargs["headers"]


def _update_audio_cache_file_headers() -> dict:
    """Call update_audio_cache_file with the network mocked and return the headers it sent."""
    with (
        patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key"),
        patch("requests.request") as mock_request,
    ):
        mock_request.return_value = make_mock_response(204)
        PlatformAPIHandler.update_audio_cache_file("studio", "agent-1", "entry-1", b"audio")
        return mock_request.call_args.kwargs["headers"]


def _update_audio_cache_details_headers() -> dict:
    """Call update_audio_cache_details with the network mocked and return the headers it sent."""
    with (
        patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key"),
        patch("requests.request") as mock_request,
    ):
        mock_request.return_value = make_mock_response(204)
        PlatformAPIHandler.update_audio_cache_details(
            "studio", "agent-1", "entry-1", b"audio", {"text": "hi", "config": {}}
        )
        return mock_request.call_args.kwargs["headers"]


def _synthesize_audio_cache_headers() -> dict:
    """Call synthesize_audio_cache with the network mocked and return the headers it sent."""
    with (
        patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key"),
        patch("requests.request") as mock_request,
    ):
        mock_request.return_value = make_mock_response(200, content=b"audio")
        PlatformAPIHandler.synthesize_audio_cache("studio", "agent-1", "entry-1", "hi", {})
        return mock_request.call_args.kwargs["headers"]


# Every handler method that builds its own request headers, mapped to a helper that
# invokes it against a mocked transport and hands back the headers it tried to send.
HEADER_BUILDING_METHODS = {
    "make_request": _make_request_headers,
    "get_conversation_audio": _get_conversation_audio_headers,
    "get_audio_cache_file": _get_audio_cache_file_headers,
    "update_audio_cache_file": _update_audio_cache_file_headers,
    "update_audio_cache_details": _update_audio_cache_details_headers,
    "synthesize_audio_cache": _synthesize_audio_cache_headers,
}


class UserEmailHeader(unittest.TestCase):
    """Tests that ADK_COMMAND_USER_OVERRIDE is forwarded as the X-PolyAI-Email header."""

    def test_override_email_is_sent_by_every_request(self):
        """Every method that builds headers attributes the request to the override email."""
        for method_name, send_request in HEADER_BUILDING_METHODS.items():
            with (
                self.subTest(method=method_name),
                patch.dict(os.environ, {"ADK_COMMAND_USER_OVERRIDE": "dev@poly.ai"}),
            ):
                self.assertEqual(send_request()["X-PolyAI-Email"], "dev@poly.ai")

    def test_email_header_omitted_when_override_unset(self):
        """With no override set, no method sends an X-PolyAI-Email header at all."""
        for method_name, send_request in HEADER_BUILDING_METHODS.items():
            with (
                self.subTest(method=method_name),
                patch.dict(os.environ, {}, clear=True),
            ):
                self.assertNotIn("X-PolyAI-Email", send_request())


class ExperimentCalls(unittest.TestCase):
    """Tests for the PlatformAPIHandler experiment endpoints."""

    BASE = "/adk/v1/accounts/acc-1/projects/proj-1/experiments"

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_create_experiment_posts_single_variant_version(self, mock_make_request):
        """Create sends the name and a one-element versions list for the variant."""
        PlatformAPIHandler.create_experiment("eu", "acc-1", "proj-1", "v2", "br-v2", 30)

        mock_make_request.assert_called_once_with(
            "eu",
            self.BASE,
            "POST",
            data={"name": "v2", "versions": [{"branch_id": "br-v2", "traffic_percentage": 30}]},
        )

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_list_experiments_sends_only_given_params(self, mock_make_request):
        """Limit and offset are only sent as query params when provided."""
        PlatformAPIHandler.list_experiments("eu", "acc-1", "proj-1", limit=5, offset=10)
        PlatformAPIHandler.list_experiments("eu", "acc-1", "proj-1")

        first, second = mock_make_request.call_args_list
        self.assertEqual(first.kwargs["params"], {"limit": 5, "offset": 10})
        self.assertEqual(second.kwargs["params"], {})
        self.assertEqual(first.args, ("eu", self.BASE, "GET"))

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_get_experiment_sends_get_to_experiment_url(self, mock_make_request):
        """Get hits the single-experiment URL with no body."""
        mock_make_request.return_value = {"id": "exp-1"}

        result = PlatformAPIHandler.get_experiment("eu", "acc-1", "proj-1", "exp-1")

        mock_make_request.assert_called_once_with("eu", f"{self.BASE}/exp-1", "GET")
        self.assertEqual(result, {"id": "exp-1"})

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_end_experiment_posts_chosen_branch_to_end_url(self, mock_make_request):
        """End posts the winning branch ID to the experiment's /end endpoint."""
        PlatformAPIHandler.end_experiment("eu", "acc-1", "proj-1", "exp-1", "br-v2")
        PlatformAPIHandler.end_experiment(
            "eu", "acc-1", "proj-1", "exp-1", "br-v2", acknowledge_active_experiment=True
        )

        for call, acknowledged in zip(mock_make_request.call_args_list, (False, True)):
            self.assertEqual(call.args, ("eu", f"{self.BASE}/exp-1/end", "POST"))
            self.assertEqual(
                call.kwargs["data"],
                {"winning_branch_id": "br-v2", "acknowledge_active_experiment": acknowledged},
            )

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_update_experiment_patches_only_given_fields(self, mock_make_request):
        """Update omits fields that weren't provided so they stay unchanged."""
        PlatformAPIHandler.update_experiment("eu", "acc-1", "proj-1", "exp-1", name="renamed")
        PlatformAPIHandler.update_experiment(
            "eu", "acc-1", "proj-1", "exp-1", branch_id="br-v2", traffic_percentage=40
        )

        first, second = mock_make_request.call_args_list
        self.assertEqual(first.args, ("eu", f"{self.BASE}/exp-1", "PATCH"))
        self.assertEqual(first.kwargs["data"], {"name": "renamed"})
        self.assertEqual(
            second.kwargs["data"],
            {"versions": [{"branch_id": "br-v2", "traffic_percentage": 40}]},
        )

    def test_update_experiment_traffic_without_branch_id_raises(self):
        """The API nests traffic under a versions entry, so branch_id can't be omitted."""
        with self.assertRaises(ValueError):
            PlatformAPIHandler.update_experiment(
                "eu", "acc-1", "proj-1", "exp-1", traffic_percentage=40
            )

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_list_experiments_converts_camel_case_response(self, mock_make_request):
        """Sourcerer responds with camelCase; the rest of ADK expects snake_case."""
        mock_make_request.return_value = {
            "experiments": [
                {
                    "id": "exp-1",
                    "endedAt": None,
                    "createdAt": "2026-01-01T00:00:00Z",
                    "versions": [
                        {"branchId": "br-main", "kind": "control", "trafficPercentage": 70},
                    ],
                }
            ]
        }

        result = PlatformAPIHandler.list_experiments("eu", "acc-1", "proj-1")

        version = result["experiments"][0]["versions"][0]
        self.assertEqual(result["experiments"][0]["ended_at"], None)
        self.assertEqual(result["experiments"][0]["created_at"], "2026-01-01T00:00:00Z")
        self.assertEqual(version["branch_id"], "br-main")
        self.assertEqual(version["traffic_percentage"], 70)



class ModelLists(unittest.TestCase):
    """Tests for the language model and ASR model list calls."""

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_get_llm_models_gets_llm_models_route(self, mock_make_request):
        """The language model list is a GET on /v1/llm-models in the given region."""
        mock_make_request.return_value = [{"id": "MODEL-1"}]

        result = PlatformAPIHandler.get_llm_models("us-1")

        self.assertEqual(result, [{"id": "MODEL-1"}])
        mock_make_request.assert_called_once_with("us-1", "/v1/llm-models", "GET")

    @patch("poly.handlers.platform_api.PlatformAPIHandler.make_request")
    def test_get_asr_models_gets_asr_models_route(self, mock_make_request):
        """The ASR model list is a GET on /v1/asr-models in the given region."""
        mock_make_request.return_value = [{"id": "ASR-1"}]

        result = PlatformAPIHandler.get_asr_models("euw-1")

        self.assertEqual(result, [{"id": "ASR-1"}])
        mock_make_request.assert_called_once_with("euw-1", "/v1/asr-models", "GET")


class CommandHeader(unittest.TestCase):
    """Requests made while a ``poly`` command runs name it in X-Poly-Command."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_api_key_and_jwt_requests_name_the_command(self, mock_request, _mock_key):
        """Both auth styles carry the command; a JWT request keeps its own source."""
        mock_request.return_value = make_mock_response(200, json_body={"ok": True})

        with running_command("branch", "list"):
            PlatformAPIHandler.make_request("studio", "/adk/v1/accounts")
            api_key_headers = mock_request.call_args.kwargs["headers"]
            PlatformAPIHandler.get_accounts_internal("studio", "jwt-token", source="apikey")
            jwt_headers = mock_request.call_args.kwargs["headers"]

        self.assertEqual(api_key_headers["X-Poly-Command"], "branch list")
        self.assertEqual(jwt_headers["X-Poly-Command"], "branch list")
        self.assertEqual(jwt_headers["X-Poly-Source"], "apikey")
        self.assertEqual(jwt_headers["User-Agent"], f"polyai-adk/{__version__}")


if __name__ == "__main__":
    unittest.main()


class RealtimeProbe(unittest.TestCase):
    """Tests for PlatformAPIHandler.realtime_probe_internal, one model turn as SSE."""

    KEY = "sk-probe-key-31f9c2"

    def setUp(self):
        self.post = patch("requests.post").start()
        self.addCleanup(patch.stopall)

    def _stream(self, *events, status: int = 200, raw: list[str] | None = None):
        """A streamed response whose lines are the SSE frames for `events`."""
        response = make_mock_response(status)
        lines = []
        for event in events:
            lines += [f"data: {json.dumps(event)}", ""]
        response.iter_lines.return_value = (raw or []) + lines
        response.__enter__ = lambda self_: response
        response.__exit__ = lambda *args: False
        self.post.return_value = response
        return response

    def _call(self, **kwargs):
        return PlatformAPIHandler.realtime_probe_internal(
            "studio", "jwt-token", "acc-1", self.KEY, source="apikey", **kwargs
        )

    def test_joins_the_transcript_and_ignores_audio(self):
        self._stream(
            {"event": "session", "session_id": "s-1", "first_token_ms": None},
            {"event": "transcript.delta", "text": "Hello "},
            {"event": "audio.delta", "pcm16": "AAAA"},
            {"event": "transcript.delta", "text": "there."},
            {"event": "done", "status": "completed", "first_token_ms": 412, "duration_ms": 900},
        )

        result = self._call()

        self.assertEqual(
            result, {"outcome": "success", "reply": "Hello there.", "first_token_ms": 412}
        )

    def test_posts_the_key_in_the_body_with_jwt_auth(self):
        self._stream({"event": "done", "first_token_ms": 5})

        self._call()

        call = self.post.call_args
        self.assertEqual(
            call.args[0],
            "https://api.studio.poly.ai/jupiter/v2/accounts/acc-1/developer-home/realtime-probe",
        )
        self.assertEqual(json.loads(call.kwargs["data"]), {"api_key": self.KEY})
        headers = call.kwargs["headers"]
        self.assertEqual(headers["Authorization"], "Bearer jwt-token")
        self.assertEqual(headers["X-Poly-Source"], "apikey")
        self.assertNotIn(self.KEY, json.dumps(headers))
        self.assertTrue(call.kwargs["stream"])

    def test_error_event_returns_its_code(self):
        for code, expected in (
            ("invalid_key", "invalid_key"),
            ("timeout", "timeout"),
            ("unavailable", "unavailable"),
            ("model_error", "model_error"),
            ("something_new", "model_error"),
        ):
            with self.subTest(code=code):
                self._stream(
                    {"event": "transcript.delta", "text": "Hel"},
                    {"event": "error", "code": code, "message": "no"},
                )

                result = self._call()

                self.assertEqual(result["outcome"], expected)
                self.assertEqual(result["reply"], "Hel")
                self.assertIsNone(result["first_token_ms"])

    def test_skips_lines_that_are_not_events(self):
        self._stream(
            {"event": "done", "first_token_ms": 7},
            raw=[": keep-alive", "data: not json", "data: [1, 2]", "event: ignored"],
        )

        self.assertEqual(self._call()["outcome"], "success")

    def test_refused_request_raises(self):
        for status in (403, 429):
            with self.subTest(status=status):
                self._stream(status=status)

                with self.assertRaises(PlatformAPIError):
                    self._call()

    def test_stream_that_ends_early_raises(self):
        self._stream({"event": "transcript.delta", "text": "Hel"})

        with self.assertRaises(requests.ConnectionError):
            self._call()

    def test_turn_past_the_deadline_times_out(self):
        self._stream(
            {"event": "transcript.delta", "text": "Hel"},
            {"event": "done", "first_token_ms": 7},
        )

        with patch("poly.handlers.platform_api.time.monotonic", side_effect=[0, 30, 30, 30]):
            with self.assertRaises(requests.Timeout):
                self._call(timeout=25)

    def test_key_never_logged(self):
        self._stream({"event": "done", "first_token_ms": 7})

        with self.assertLogs("poly.handlers.platform_api", level="DEBUG") as logs:
            self._call()

        self.assertNotIn(self.KEY, "\n".join(logs.output))
