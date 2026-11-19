"""Tests for the AgentStudioInterface

Copyright PolyAI Limited
"""

import json
import unittest
from unittest.mock import MagicMock, patch

import requests

from poly.handlers.interface import AgentStudioInterface
from poly.handlers.platform_api import PlatformAPIError
from poly.handlers.protobuf.commands_pb2 import Command
from poly.handlers.sdk import SourcererAPIError
from poly.resources import Entity, Topic, Variable
from poly.tests.testing_utils import make_mock_response


def _http_error_with_code(error_code):
    """Build a requests.HTTPError whose response body carries an error_code."""
    response = make_mock_response(403, json_body={"error_code": error_code})
    return requests.HTTPError("failed", response=response)


class ExtractErrorCode(unittest.TestCase):
    """Tests for AgentStudioInterface._extract_error_code."""

    def test_code_read_from_response_on_exception(self):
        """The error_code is read from the exception's own response body."""
        error = _http_error_with_code("FORBIDDEN")

        self.assertEqual(AgentStudioInterface._extract_error_code(error), "FORBIDDEN")

    def test_code_read_from_cause_response(self):
        """The error_code is read from the response on the chained __cause__."""
        cause = _http_error_with_code("DEPLOYMENT_NOT_FOUND")
        wrapper = SourcererAPIError("wrapped")
        wrapper.__cause__ = cause

        self.assertEqual(AgentStudioInterface._extract_error_code(wrapper), "DEPLOYMENT_NOT_FOUND")

    def test_missing_response_returns_none(self):
        """An exception with no response and no cause yields None."""
        self.assertIsNone(AgentStudioInterface._extract_error_code(ValueError("plain")))

    def test_malformed_json_body_returns_none(self):
        """A response whose body is not valid JSON yields None."""
        response = make_mock_response(500, json_body=None, content=b"<html>")
        error = requests.HTTPError("failed", response=response)

        self.assertIsNone(AgentStudioInterface._extract_error_code(error))


class HandleApiError(unittest.TestCase):
    """Tests for AgentStudioInterface._handle_api_error message mapping."""

    def setUp(self):
        self.interface = AgentStudioInterface()
        self.interface.project_id = "proj-1"
        self.interface.account_id = "acc-1"

    def test_forbidden_gives_permission_message(self):
        """A FORBIDDEN error code maps to a permission-denied message."""
        error = _http_error_with_code("FORBIDDEN")

        with self.assertRaises(PlatformAPIError) as ctx:
            self.interface._handle_api_error(error)

        self.assertIn("Forbidden", str(ctx.exception))
        self.assertIn("proj-1", str(ctx.exception))

    def test_deployment_not_found_gives_not_found_message(self):
        """A DEPLOYMENT_NOT_FOUND error code maps to a project-not-found message."""
        error = _http_error_with_code("DEPLOYMENT_NOT_FOUND")

        with self.assertRaises(PlatformAPIError) as ctx:
            self.interface._handle_api_error(error)

        self.assertIn("not found", str(ctx.exception))
        self.assertIn("proj-1", str(ctx.exception))

    def test_unknown_code_gives_generic_message(self):
        """An unrecognised error code falls back to a generic API error message."""
        error = _http_error_with_code("SOMETHING_ELSE")

        with self.assertRaises(PlatformAPIError) as ctx:
            self.interface._handle_api_error(error)

        self.assertIn("API error", str(ctx.exception))


class WrapperErrorTranslation(unittest.TestCase):
    """Tests that interface wrappers raise API errors as PlatformAPIError."""

    def setUp(self):
        self.interface = AgentStudioInterface()
        self.interface.sync_client = MagicMock()

    def test_pull_resources_translates_http_error(self):
        """pull_resources raises a requests.HTTPError as a PlatformAPIError."""
        self.interface.sync_client.pull_projection.side_effect = requests.HTTPError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.pull_resources()

    def test_pull_resources_translates_sourcerer_error(self):
        """pull_resources raises a SourcererAPIError as a PlatformAPIError."""
        self.interface.sync_client.pull_projection.side_effect = SourcererAPIError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.pull_resources()

    def test_queue_command_translates_sourcerer_error(self):
        """queue_command raises a SourcererAPIError as a PlatformAPIError."""
        self.interface.sync_client.queue_command.side_effect = SourcererAPIError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.queue_command(MagicMock())


class PullResourcesWithProjection(unittest.TestCase):
    """Tests for pull_resources when a projection is supplied directly."""

    @patch("poly.resources.resource.load_resources_from_projection")
    def test_projection_json_skips_api_and_uses_loader(self, mock_loader):
        """Passing projection_json bypasses the sync client and loads locally."""
        interface = AgentStudioInterface()
        interface.sync_client = MagicMock()
        mock_loader.return_value = ({"loaded": "resources"}, ["slim"])
        projection = {"knowledgeBase": {}}

        resources, slim_resources, returned_projection = interface.pull_resources(
            projection_json=projection
        )

        self.assertEqual(resources, {"loaded": "resources"})
        self.assertEqual(slim_resources, ["slim"])
        self.assertIs(returned_projection, projection)
        mock_loader.assert_called_once_with(projection)
        interface.sync_client.pull_projection.assert_not_called()


def _build_interface():
    """Build an AgentStudioInterface with a mocked sync_client."""
    interface = AgentStudioInterface()
    interface.sync_client = MagicMock()
    interface.sync_client.sdk.create_metadata.return_value = Command().metadata
    return interface


class QueueResources(unittest.TestCase):
    """Tests for AgentStudioInterface.queue_resources ordering and command shape."""

    def setUp(self):
        self.interface = _build_interface()

    def test_creates_deletes_and_updates_produce_commands(self):
        """New, updated, and deleted resources each produce a queued command."""
        new = {Entity: {"ENT-1": Entity(resource_id="ENT-1", name="new", entity_type="free_text")}}
        updated = {
            Entity: {"ENT-2": Entity(resource_id="ENT-2", name="upd", entity_type="free_text")}
        }
        deleted = {
            Entity: {"ENT-3": Entity(resource_id="ENT-3", name="old", entity_type="free_text")}
        }

        commands = self.interface.queue_resources(
            deleted_resources=deleted, new_resources=new, updated_resources=updated
        )

        types = [c.type for c in commands]
        self.assertEqual(types, ["entity_delete", "entity_create", "entity_update"])
        self.assertEqual(self.interface.sync_client.sdk.add_command_to_queue.call_count, 3)

    def test_priority_create_types_are_queued_first(self):
        """Variables (a priority-create type) are created before non-priority types."""
        new = {
            Topic: {
                "TOPIC-1": Topic(
                    resource_id="TOPIC-1", name="t", actions="", content="c", example_queries=[]
                )
            },
            Variable: {"VAR-1": Variable(resource_id="VAR-1", name="balance")},
        }

        commands = self.interface.queue_resources(
            deleted_resources={}, new_resources=new, updated_resources={}
        )

        types = [c.type for c in commands]
        self.assertLess(types.index("variable_create"), types.index("create_topic"))

    def test_priority_delete_types_are_queued_first(self):
        """Variables (a priority-delete type) are deleted before non-priority types."""
        deleted = {
            Topic: {
                "TOPIC-1": Topic(
                    resource_id="TOPIC-1", name="t", actions="", content="c", example_queries=[]
                )
            },
            Variable: {"VAR-1": Variable(resource_id="VAR-1", name="balance")},
        }

        commands = self.interface.queue_resources(
            deleted_resources=deleted, new_resources={}, updated_resources={}
        )

        types = [c.type for c in commands]
        self.assertLess(types.index("variable_delete"), types.index("delete_topic"))


class GetBranchHistoryInterface(unittest.TestCase):
    """Tests for AgentStudioInterface.get_branch_history."""

    def setUp(self):
        self.interface = AgentStudioInterface()
        self.interface.sync_client = MagicMock()

    def test_returns_history_from_sync_client(self):
        """The interface delegates to sync_client and returns the result."""
        expected = [{"commit_id": "c1", "message": "first commit"}]
        self.interface.sync_client.get_branch_history.return_value = expected

        result = self.interface.get_branch_history("branch-1")

        self.assertEqual(result, expected)
        self.interface.sync_client.get_branch_history.assert_called_once_with("branch-1")

    def test_translates_http_error(self):
        """An HTTPError from the sync client is raised as a PlatformAPIError."""
        self.interface.sync_client.get_branch_history.side_effect = requests.HTTPError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.get_branch_history("branch-1")

    def test_translates_sourcerer_api_error(self):
        """A SourcererAPIError from the sync client is raised as a PlatformAPIError."""
        self.interface.sync_client.get_branch_history.side_effect = SourcererAPIError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.get_branch_history("branch-1")


class RenameBranchInterface(unittest.TestCase):
    """Tests for AgentStudioInterface.rename_branch."""

    def setUp(self):
        self.interface = AgentStudioInterface()
        self.interface.sync_client = MagicMock()

    def test_returns_result_from_sync_client(self):
        """The interface delegates to sync_client and returns True on success."""
        self.interface.sync_client.rename_branch.return_value = True

        result = self.interface.rename_branch("new-name")

        self.assertTrue(result)
        self.interface.sync_client.rename_branch.assert_called_once_with("new-name")

    def test_translates_http_error(self):
        """An HTTPError from the sync client is raised as a PlatformAPIError."""
        self.interface.sync_client.rename_branch.side_effect = requests.HTTPError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.rename_branch("new-name")

    def test_translates_sourcerer_api_error(self):
        """A SourcererAPIError from the sync client is raised as a PlatformAPIError."""
        self.interface.sync_client.rename_branch.side_effect = SourcererAPIError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.rename_branch("new-name")


class ListArchivedBranchesInterface(unittest.TestCase):
    """Tests for AgentStudioInterface.list_archived_branches."""

    def setUp(self):
        self.interface = AgentStudioInterface()
        self.interface.sync_client = MagicMock()

    def test_returns_result_from_sync_client(self):
        """The interface delegates to sync_client and returns the result."""
        expected = [{"branchId": "b-1", "name": "old", "archivedAt": "2026-07-01"}]
        self.interface.sync_client.list_archived_branches.return_value = expected

        result = self.interface.list_archived_branches()

        self.assertEqual(result, expected)
        self.interface.sync_client.list_archived_branches.assert_called_once()

    def test_translates_http_error(self):
        """An HTTPError from the sync client is raised as a PlatformAPIError."""
        self.interface.sync_client.list_archived_branches.side_effect = requests.HTTPError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.list_archived_branches()

    def test_translates_sourcerer_api_error(self):
        """A SourcererAPIError is raised as a PlatformAPIError."""
        self.interface.sync_client.list_archived_branches.side_effect = SourcererAPIError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.list_archived_branches()


class RestoreBranchInterface(unittest.TestCase):
    """Tests for AgentStudioInterface.restore_branch."""

    def setUp(self):
        self.interface = AgentStudioInterface()
        self.interface.sync_client = MagicMock()

    def test_returns_result_from_sync_client(self):
        """The interface delegates to sync_client and returns True on success."""
        self.interface.sync_client.restore_branch.return_value = True

        result = self.interface.restore_branch("branch-1")

        self.assertTrue(result)
        self.interface.sync_client.restore_branch.assert_called_once_with("branch-1")

    def test_returns_false_from_sync_client(self):
        """The interface returns False when sync_client returns False."""
        self.interface.sync_client.restore_branch.return_value = False

        result = self.interface.restore_branch("branch-1")

        self.assertFalse(result)

    def test_translates_http_error(self):
        """An HTTPError from the sync client is raised as a PlatformAPIError."""
        self.interface.sync_client.restore_branch.side_effect = requests.HTTPError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.restore_branch("branch-1")

    def test_translates_sourcerer_api_error(self):
        """A SourcererAPIError is raised as a PlatformAPIError."""
        self.interface.sync_client.restore_branch.side_effect = SourcererAPIError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.restore_branch("branch-1")


class ImportMetricsFromFileInterfaceTest(unittest.TestCase):
    """Tests for AgentStudioInterface.import_metrics_from_file orchestration."""

    @patch("poly.handlers.interface.PlatformAPIHandler.preview_metrics_import")
    def test_dry_run_returns_preview(self, mock_preview):
        """In dry-run mode, returns preview without importing."""
        mock_preview.return_value = {
            "would_create": ["SCORE"],
            "would_skip": [],
            "remote_only": [],
        }

        result = AgentStudioInterface.import_metrics_from_file(
            "us", "acc1", "proj1", "SCORE:\n  type: int\n", {"SCORE"}, dry_run=True
        )

        self.assertTrue(result["dry_run"])
        self.assertEqual(result["would_create"], ["SCORE"])

    @patch("poly.handlers.interface.PlatformAPIHandler.import_custom_metrics")
    @patch("poly.handlers.interface.PlatformAPIHandler.preview_metrics_import")
    def test_import_returns_result_with_remote_only(self, mock_preview, mock_import):
        """Full import merges remote_only from preview into the result."""
        mock_preview.return_value = {
            "would_create": ["SCORE"],
            "would_skip": [],
            "remote_only": ["OLD_METRIC"],
        }
        mock_import.return_value = {
            "metadata": {"created": ["SCORE"], "ignored": []},
        }

        result = AgentStudioInterface.import_metrics_from_file(
            "us", "acc1", "proj1", "SCORE:\n  type: int\n", {"SCORE"}, dry_run=False
        )

        self.assertEqual(result["remote_only"], ["OLD_METRIC"])
        self.assertEqual(result["metadata"]["created"], ["SCORE"])
        mock_import.assert_called_once()


class CustomMetricErrorTranslation(unittest.TestCase):
    """Tests that create/update_custom_metric turn a 409 or 404 into ValueError."""

    @patch("poly.handlers.interface.PlatformAPIHandler.create_custom_metric")
    def test_create_conflict_gives_already_exists_message(self, mock_create):
        """A 409 on create is translated into a friendly 'already exists' error."""
        response = MagicMock(status_code=409, text="conflict")
        mock_create.side_effect = PlatformAPIError("conflict", response=response)

        with self.assertRaises(ValueError) as ctx:
            AgentStudioInterface.create_custom_metric(
                "us", "acc1", "proj1", {"name": "SCORE", "type": "int"}
            )

        self.assertIn("SCORE", str(ctx.exception))
        self.assertIn("already exists", str(ctx.exception))

    @patch("poly.handlers.interface.PlatformAPIHandler.create_custom_metric")
    def test_create_other_error_is_raised_unchanged(self, mock_create):
        """A non-409 error on create is an API failure, not a problem with the metric."""
        error = PlatformAPIError("boom", response=MagicMock(status_code=500))
        mock_create.side_effect = error

        with self.assertRaises(PlatformAPIError) as ctx:
            AgentStudioInterface.create_custom_metric(
                "us", "acc1", "proj1", {"name": "SCORE", "type": "int"}
            )

        self.assertIs(ctx.exception, error)

    @patch("poly.handlers.interface.PlatformAPIHandler.update_custom_metric")
    def test_update_not_found_gives_not_found_message(self, mock_update):
        """A 404 on update is translated into a friendly 'not found' error."""
        response = MagicMock(status_code=404, text="missing")
        mock_update.side_effect = PlatformAPIError("missing", response=response)

        with self.assertRaises(ValueError) as ctx:
            AgentStudioInterface.update_custom_metric(
                "us", "acc1", "proj1", "GHOST", {"active": False}
            )

        self.assertIn("GHOST", str(ctx.exception))
        self.assertIn("not found", str(ctx.exception))

    @patch("poly.handlers.interface.PlatformAPIHandler.update_custom_metric")
    def test_update_other_error_is_raised_unchanged(self, mock_update):
        """A non-404 error on update is an API failure, not a problem with the metric."""
        error = PlatformAPIError("boom", response=MagicMock(status_code=500))
        mock_update.side_effect = error

        with self.assertRaises(PlatformAPIError) as ctx:
            AgentStudioInterface.update_custom_metric(
                "us", "acc1", "proj1", "SCORE", {"active": False}
            )

        self.assertIs(ctx.exception, error)


class SetDeploymentModeInterface(unittest.TestCase):
    """Tests for AgentStudioInterface.set_deployment_mode."""

    @patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key")
    @patch("requests.request")
    def test_patches_only_the_deployment_mode_in_the_project_config(self, mock_request, _mock_key):
        """The mode is sent nested under config, so no other project fields are touched."""
        mock_request.return_value = make_mock_response(200, json_body={"id": "proj1"})

        AgentStudioInterface.set_deployment_mode("studio", "acc1", "proj1", "releases_branches")

        sent = mock_request.call_args.kwargs
        self.assertEqual(sent["method"], "PATCH")
        self.assertTrue(sent["url"].endswith("/adk/v1/accounts/acc1/projects/proj1"))
        self.assertEqual(
            json.loads(sent["data"]), {"config": {"deployment_mode": "releases_branches"}}
        )


class GetBranchCallInfoInterface(unittest.TestCase):
    """Tests for AgentStudioInterface.get_branch_call_info."""

    def setUp(self):
        self.interface = AgentStudioInterface()
        self.interface.sync_client = MagicMock()

    def test_returns_call_info_from_sync_client(self):
        """The interface delegates to sync_client and returns the result."""
        expected = {
            "artifactVersion": "art-1",
            "lambdaDeploymentVersion": "lambda-1",
            "authToken": "studio-token",
        }
        self.interface.sync_client.get_branch_call_info.return_value = expected

        result = self.interface.get_branch_call_info("branch-1")

        self.assertEqual(result, expected)
        self.interface.sync_client.get_branch_call_info.assert_called_once_with("branch-1")

    def test_translates_http_error(self):
        """An HTTPError from the sync client is raised as a PlatformAPIError."""
        self.interface.sync_client.get_branch_call_info.side_effect = requests.HTTPError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.get_branch_call_info("branch-1")

    def test_translates_sourcerer_api_error(self):
        """A SourcererAPIError from the sync client is raised as a PlatformAPIError."""
        self.interface.sync_client.get_branch_call_info.side_effect = SourcererAPIError("boom")

        with self.assertRaises(PlatformAPIError):
            self.interface.get_branch_call_info("branch-1")


class ExperimentPassThroughTest(unittest.TestCase):
    """Tests for the AgentStudioInterface experiment wrappers."""

    @patch("poly.handlers.interface.PlatformAPIHandler.create_experiment")
    def test_create_experiment_returns_platform_response(self, mock_create):
        """Create forwards its arguments and returns the platform's record."""
        mock_create.return_value = {"id": "exp-1"}

        result = AgentStudioInterface.create_experiment("eu", "acc", "proj", "v2", "br-v2", 30)

        self.assertEqual(result, {"id": "exp-1"})
        mock_create.assert_called_once_with("eu", "acc", "proj", "v2", "br-v2", 30)

    @patch("poly.handlers.interface.PlatformAPIHandler.list_experiments")
    def test_list_experiments_returns_platform_response(self, mock_list):
        """List forwards limit/offset and returns the platform's response."""
        mock_list.return_value = {"experiments": []}

        result = AgentStudioInterface.list_experiments("eu", "acc", "proj", 5, 10, "running")

        self.assertEqual(result, {"experiments": []})
        mock_list.assert_called_once_with("eu", "acc", "proj", 5, 10, "running")

    @patch("poly.handlers.interface.PlatformAPIHandler.get_experiment")
    def test_get_experiment_returns_platform_response(self, mock_get):
        """Get forwards the experiment ID and returns the platform's record."""
        mock_get.return_value = {"id": "exp-1"}

        result = AgentStudioInterface.get_experiment("eu", "acc", "proj", "exp-1")

        self.assertEqual(result, {"id": "exp-1"})
        mock_get.assert_called_once_with("eu", "acc", "proj", "exp-1")

    @patch("poly.handlers.interface.PlatformAPIHandler.end_experiment")
    def test_end_experiment_returns_platform_response(self, mock_end):
        """End forwards the chosen branch and returns the ended record."""
        mock_end.return_value = {"id": "exp-1"}

        result = AgentStudioInterface.end_experiment("eu", "acc", "proj", "exp-1", "br-v2", True)

        self.assertEqual(result, {"id": "exp-1"})
        mock_end.assert_called_once_with("eu", "acc", "proj", "exp-1", "br-v2", True)

    @patch("poly.handlers.interface.PlatformAPIHandler.update_experiment")
    def test_update_experiment_returns_platform_response(self, mock_update):
        """Update forwards name/traffic and returns the updated record."""
        mock_update.return_value = {"id": "exp-1"}

        result = AgentStudioInterface.update_experiment(
            "eu", "acc", "proj", "exp-1", name="renamed", branch_id="br-v2", traffic_percentage=40
        )

        self.assertEqual(result, {"id": "exp-1"})
        mock_update.assert_called_once_with("eu", "acc", "proj", "exp-1", "renamed", "br-v2", 40)


if __name__ == "__main__":
    unittest.main()


class RealtimeProbeInternal(unittest.TestCase):
    """AgentStudioInterface.realtime_probe_internal hands straight to the platform handler."""

    @patch("poly.handlers.interface.PlatformAPIHandler.realtime_probe_internal")
    def test_passes_through(self, mock_probe):
        mock_probe.return_value = {"outcome": "success", "reply": "Hi", "first_token_ms": 1}

        result = AgentStudioInterface.realtime_probe_internal(
            "studio", "jwt", "acc-1", "sk-key", source="apikey"
        )

        self.assertEqual(result, mock_probe.return_value)
        mock_probe.assert_called_once_with("studio", "jwt", "acc-1", "sk-key", source="apikey")
