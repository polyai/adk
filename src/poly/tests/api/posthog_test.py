"""Tests for the PostHog handler: feature flags and event capture.

Copyright PolyAI Limited
"""

import json
import os
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

from poly.handlers import posthog as posthog_module
from poly.handlers import telemetry_sender, usage_data
from poly.handlers.posthog import (
    TELEMETRY_OPT_OUT_ENV_VARS,
    PosthogHandler,
    capture_event,
    get_posthog_client,
    get_user_identity,
)


class IsFeatureEnabledTest(unittest.TestCase):
    """Tests for PosthogHandler.is_feature_enabled."""

    def setUp(self):
        self.client = MagicMock()
        self.client_patcher = patch(
            "poly.handlers.posthog.get_posthog_client", return_value=self.client
        )
        self.client_patcher.start()
        self.identity_patcher = patch(
            "poly.handlers.posthog.get_user_identity", return_value="test-user"
        )
        self.identity_patcher.start()

    def tearDown(self):
        patch.stopall()

    def test_returns_flag_value_when_evaluated(self):
        """A resolved flag is returned as-is, for both True and False."""
        for value in (True, False):
            with self.subTest(value=value):
                self.client.feature_enabled.return_value = value

                result = PosthogHandler.is_feature_enabled(
                    region="studio", key="some-flag", default=not value
                )

                self.assertEqual(result, value)

    def test_returns_default_when_flag_is_unresolved(self):
        """A None result means PostHog could not evaluate the flag, so default wins."""
        self.client.feature_enabled.return_value = None

        for default in (True, False):
            with self.subTest(default=default):
                result = PosthogHandler.is_feature_enabled(
                    region="studio", key="some-flag", default=default
                )

                self.assertEqual(result, default)

    def test_returns_default_when_evaluation_raises(self):
        """Any exception from the client is swallowed and the default returned.

        The 1s request timeout means a slow or unreachable PostHog must never
        take down a gated CLI command.
        """
        self.client.feature_enabled.side_effect = RuntimeError("connection reset")

        for default in (True, False):
            with self.subTest(default=default):
                result = PosthogHandler.is_feature_enabled(
                    region="studio", key="some-flag", default=default
                )

                self.assertEqual(result, default)

    def test_returns_default_when_client_is_unavailable(self):
        """A falsy client short-circuits to the default without evaluating."""
        with patch("poly.handlers.posthog.get_posthog_client", return_value=None):
            result = PosthogHandler.is_feature_enabled(
                region="studio", key="some-flag", default=True
            )

        self.assertTrue(result)

    def test_passes_key_identity_and_project_group(self):
        """The flag key, distinct_id and project group are forwarded to PostHog.

        The project group key is namespaced by cluster: project ids are minted
        per-cluster, and several clusters share one PostHog project, so a bare
        id matches no group. Conditions match on the properties, so those are
        sent too.
        """
        self.client.feature_enabled.return_value = True

        PosthogHandler.is_feature_enabled(
            region="studio",
            key="deployment-simplification",
            default=False,
            project_id="proj-1",
            account_id="acct-1",
        )

        self.client.feature_enabled.assert_called_once_with(
            "deployment-simplification",
            distinct_id="test-user",
            groups={"cluster": "plg-us-1-prod", "project": "plg-us-1-prod/proj-1"},
            group_properties={
                "cluster": {"cluster": "plg-us-1-prod", "env": "plg"},
                "project": {
                    "project_id": "proj-1",
                    "cluster": "plg-us-1-prod",
                    "env": "plg",
                    "account_id": "acct-1",
                },
            },
            send_feature_flag_events=False,
        )

    def test_omits_account_id_when_unknown(self):
        """An absent account leaves the stored property alone; an empty one fails
        an exact condition."""
        self.client.feature_enabled.return_value = True

        PosthogHandler.is_feature_enabled(
            region="studio", key="some-flag", default=False, project_id="proj-1"
        )

        project_properties = self.client.feature_enabled.call_args.kwargs["group_properties"][
            "project"
        ]
        self.assertNotIn("account_id", project_properties)

    def test_non_production_regions_send_their_own_env(self):
        """The env property separates the two deployments sharing a cluster key."""
        self.client.feature_enabled.return_value = True

        PosthogHandler.is_feature_enabled(
            region="staging", key="some-flag", default=False, project_id="proj-1"
        )

        properties = self.client.feature_enabled.call_args.kwargs["group_properties"]
        self.assertEqual(properties["cluster"]["env"], "staging")

    def test_region_is_mapped_to_cluster_env(self):
        """Studio is the PLG deployment; unlisted regions are production."""
        self.client.feature_enabled.return_value = True

        for region, expected_env in (
            ("dev", "dev"),
            ("staging", "staging"),
            ("studio", "plg"),
            ("us-1", "prod"),
        ):
            with self.subTest(region=region):
                PosthogHandler.is_feature_enabled(region=region, key="some-flag", default=False)

                self.assertEqual(
                    self.client.feature_enabled.call_args.kwargs["group_properties"]["cluster"][
                        "env"
                    ],
                    expected_env,
                )

    def test_omits_project_group_when_no_project_id(self):
        """Without a project id only the cluster group is sent."""
        self.client.feature_enabled.return_value = True

        PosthogHandler.is_feature_enabled(region="studio", key="some-flag", default=False)

        self.assertEqual(
            self.client.feature_enabled.call_args.kwargs["groups"], {"cluster": "plg-us-1-prod"}
        )

    def test_region_is_mapped_to_posthog_cluster(self):
        """Regions with a cluster alias are translated; others pass through unchanged."""
        self.client.feature_enabled.return_value = True

        for region, expected_cluster in (
            ("dev", "apollo"),
            ("staging", "staging"),
            ("studio", "plg-us-1-prod"),
            ("us-1", "us-1"),
        ):
            with self.subTest(region=region):
                PosthogHandler.is_feature_enabled(region=region, key="some-flag", default=False)

                self.assertEqual(
                    self.client.feature_enabled.call_args.kwargs["groups"]["cluster"],
                    expected_cluster,
                )


class PosthogKeyForRegionTest(unittest.TestCase):
    """Tests for which PostHog project a region's flags are read from."""

    def test_production_regions_use_the_production_project(self):
        for region in ("us-1", "uk-1", "euw-1"):
            with self.subTest(region=region):
                self.assertEqual(
                    posthog_module.posthog_key_for_region(region),
                    posthog_module.POSTHOG_KEY_PROD,
                )

    def test_non_production_regions_use_the_non_production_project(self):
        for region in ("dev", "staging"):
            with self.subTest(region=region):
                self.assertEqual(
                    posthog_module.posthog_key_for_region(region),
                    posthog_module.POSTHOG_KEY_NON_PROD,
                )

    def test_region_is_matched_case_insensitively(self):
        self.assertEqual(
            posthog_module.posthog_key_for_region("DEV"),
            posthog_module.POSTHOG_KEY_NON_PROD,
        )

    def test_an_unknown_region_uses_the_production_project(self):
        """Non-prod is the exception; anything else reads production.

        The non-production project has rollouts at 100%, so defaulting there
        would report every flag as enabled.
        """
        for region in ("", "studio", "something-new"):
            with self.subTest(region=region):
                self.assertEqual(
                    posthog_module.posthog_key_for_region(region),
                    posthog_module.POSTHOG_KEY_PROD,
                )


class GetPosthogClientTest(unittest.TestCase):
    """Tests for the per-project PostHog client cache."""

    def setUp(self):
        self.original_clients = dict(posthog_module._clients)
        posthog_module._clients.clear()

    def tearDown(self):
        posthog_module._clients.clear()
        posthog_module._clients.update(self.original_clients)

    def test_client_is_constructed_once_per_project_and_reused(self):
        """One client per PostHog project, built on first use."""
        with patch("posthog.Posthog") as mock_posthog_cls:
            first = get_posthog_client("us-1")
            second = get_posthog_client("uk-1")

        self.assertIs(first, second)
        mock_posthog_cls.assert_called_once()

    def test_regions_in_different_projects_get_different_clients(self):
        """A session touching both environments must not share one client."""
        with patch("posthog.Posthog", side_effect=lambda **kwargs: MagicMock()):
            production = get_posthog_client("us-1")
            non_production = get_posthog_client("dev")

        self.assertIsNot(production, non_production)

    def test_client_is_built_with_the_region_project_key(self):
        with patch("posthog.Posthog") as mock_posthog_cls:
            get_posthog_client("us-1")

        self.assertEqual(
            mock_posthog_cls.call_args.kwargs["project_api_key"],
            posthog_module.POSTHOG_KEY_PROD,
        )

    def test_client_is_configured_with_a_request_timeout(self):
        """A feature-flag read is bounded so the CLI cannot hang on PostHog."""
        with patch("posthog.Posthog") as mock_posthog_cls:
            get_posthog_client("us-1")

        timeout = mock_posthog_cls.call_args.kwargs["feature_flags_request_timeout_seconds"]
        self.assertEqual(timeout, posthog_module.FEATURE_FLAGS_REQUEST_TIMEOUT_SECONDS)

    def test_client_sends_events_inline_with_a_bounded_timeout(self):
        """Events are sent in the calling thread, so nothing is left to flush or hang at exit."""
        with patch("posthog.Posthog") as mock_posthog_cls:
            get_posthog_client("us-1")

        kwargs = mock_posthog_cls.call_args.kwargs
        self.assertTrue(kwargs["sync_mode"])
        self.assertEqual(kwargs["timeout"], posthog_module.CAPTURE_REQUEST_TIMEOUT_SECONDS)


class GetUserIdentityTest(unittest.TestCase):
    """Tests for get_user_identity, the PostHog distinct_id source."""

    def test_identity_is_the_local_username(self):
        """The distinct_id is the OS username, so rollouts bucket per developer."""
        with patch("getpass.getuser", return_value="ada"):
            self.assertEqual(get_user_identity(), "ada")


class CaptureEventTest(unittest.TestCase):
    """Tests for capture_event, the fire-and-forget analytics capture helper."""

    def setUp(self):
        self.client = MagicMock()
        self.client_patcher = patch(
            "poly.handlers.posthog.get_posthog_client", return_value=self.client
        )
        self.client_patcher.start()
        # The developer running the suite may have opted out themselves.
        env = {k: v for k, v in os.environ.items() if k not in TELEMETRY_OPT_OUT_ENV_VARS}
        patch.dict(os.environ, env, clear=True).start()

    def tearDown(self):
        patch.stopall()

    def test_sends_event_with_distinct_id_and_properties(self):
        """A capture call is forwarded to the region's client with the given fields."""
        from poly.handlers.posthog import capture_event

        sent = capture_event("studio", "apikey_signup", {"source": "apikey"}, "acc-1")

        self.assertTrue(sent)
        self.client.capture.assert_called_once_with(
            event="apikey_signup",
            distinct_id="acc-1",
            properties={"source": "apikey"},
        )

    def test_unknown_region_lands_in_the_production_project(self):
        """Before a region is chosen, events go to the production PostHog project."""
        from poly.handlers.posthog import capture_event

        with patch("poly.handlers.posthog.get_posthog_client") as mock_get_client:
            capture_event(None, "setup_started", {}, "anon:1")

        mock_get_client.assert_called_once_with("")

    def test_client_failure_is_swallowed_and_reported(self):
        """A slow or unreachable PostHog must never fail the caller."""
        from poly.handlers.posthog import capture_event

        self.client.capture.side_effect = RuntimeError("connection reset")

        sent = capture_event("studio", "apikey_signup", {"source": "apikey"}, "acc-1")

        self.assertFalse(sent)

    def test_opt_out_variables_suppress_the_event(self):
        """POLY_NO_TELEMETRY or DO_NOT_TRACK set to anything sends nothing."""
        from poly.handlers.posthog import capture_event

        for name in TELEMETRY_OPT_OUT_ENV_VARS:
            with self.subTest(variable=name), patch.dict(os.environ, {name: "1"}):
                sent = capture_event("studio", "apikey_signup", {"source": "apikey"}, "acc-1")

                self.assertFalse(sent)
                self.client.capture.assert_not_called()

    def test_opt_out_variable_set_to_empty_does_not_opt_out(self):
        """An empty variable is treated as unset, matching the DO_NOT_TRACK convention."""
        from poly.handlers.posthog import capture_event

        with patch.dict(os.environ, {"DO_NOT_TRACK": ""}):
            self.assertTrue(capture_event("studio", "e", {}, "acc-1"))


class UsageDataTest(unittest.TestCase):
    """Tests for the usage-data settings, install id and background send."""

    def setUp(self):
        patch.dict(os.environ, {"CI": ""}).start()
        self.addCleanup(patch.stopall)

    def _settings(self) -> dict:
        with open(usage_data.TELEMETRY_FILE_PATH, encoding="utf-8") as f:
            return json.load(f)

    def test_install_id_is_stored_once_and_reused(self):
        first = usage_data.install_id()
        self.assertTrue(first.startswith("anon:"))
        self.assertEqual(usage_data.install_id(), first)
        self.assertEqual(self._settings()["install_id"], first)

    def test_ci_stores_no_install_id_and_makes_no_person(self):
        with patch.dict(os.environ, {"CI": "true"}):
            usage_data.track("studio", "e")
        (event,) = usage_data._pending
        self.assertIs(event["properties"]["$process_person_profile"], False)
        self.assertNotIn("install_id", self._settings())

    def test_first_run_notice_due_once_and_never_in_ci_or_when_off(self):
        with open(usage_data.TELEMETRY_FILE_PATH, "w", encoding="utf-8") as f:
            json.dump({}, f)
        with patch.dict(os.environ, {"CI": "1"}):
            self.assertFalse(usage_data.first_run_notice_due())
        with patch.dict(os.environ, {"DO_NOT_TRACK": "1"}):
            self.assertFalse(usage_data.first_run_notice_due())
        self.assertTrue(usage_data.first_run_notice_due())
        self.assertFalse(usage_data.first_run_notice_due())

    def test_disabled_setting_also_stops_capture_event(self):
        usage_data.set_telemetry_enabled(False)
        self.assertFalse(capture_event("studio", "e", {}, "acc-1"))

    def test_sender_is_detached_and_never_waited_on(self):
        payload = json.dumps([{"event": "e", "distinct_id": "anon:x", "region": "studio"}])
        usage_data._spawn_sender(payload)

        popen = usage_data._popen
        self.assertEqual(
            popen.call_args.args[0], [sys.executable, "-m", "poly.handlers.telemetry_sender"]
        )
        if sys.platform != "win32":
            self.assertTrue(popen.call_args.kwargs["start_new_session"])
        process = popen.return_value
        process.stdin.write.assert_called_once_with(payload.encode())
        process.wait.assert_not_called()

    def test_a_failing_sender_never_raises(self):
        usage_data.track("studio", "e")
        with patch.object(usage_data, "_spawn_sender", side_effect=OSError("no fork")):
            usage_data.send_in_background()


class TelemetrySenderTest(unittest.TestCase):
    """Tests for the detached sender process."""

    def test_sends_each_event_without_geoip_and_flushes(self):
        client = MagicMock()
        events = [
            {"event": "a", "distinct_id": "anon:1", "region": "studio", "properties": {"x": 1}},
            {"event": "b", "distinct_id": "anon:1", "region": None, "groups": {"cluster": "c"}},
        ]
        with patch("poly.handlers.posthog.get_posthog_client", return_value=client) as get:
            telemetry_sender.send(events)

        self.assertEqual([c.args[0] for c in get.call_args_list], ["studio", ""])
        self.assertEqual(client.capture.call_count, 2)
        self.assertTrue(client.capture.call_args.kwargs["disable_geoip"])
        client.flush.assert_called_once()

    def test_runs_as_a_module_and_ignores_bad_input(self):
        result = subprocess.run(
            [sys.executable, "-m", "poly.handlers.telemetry_sender"],
            input="not json",
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
