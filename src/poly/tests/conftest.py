"""Shared pytest fixtures for the ADK test suite.

Copyright PolyAI Limited
"""

import os
import shutil
from unittest.mock import MagicMock, patch

import pytest

from poly.handlers import posthog as posthog_module
from poly.utils import credentials as credentials_module

# A saved model library for the test project's region, so its files can use model names.
TEST_LIBRARY_DIR = os.path.join(os.path.dirname(__file__), "test_projects", "library")


@pytest.fixture(autouse=True)
def _isolate_home_and_posthog(tmp_path, monkeypatch):
    """Keep every test off the real ~/.poly and off the network.

    Commands now record who signed in and send usage events, so without this a
    test could write a fake identity into the developer's credential file or
    send an event to the real PostHog project. Tests that check these paths
    patch them again themselves.
    """
    monkeypatch.setattr(
        credentials_module, "CREDENTIALS_FILE_PATH", str(tmp_path / "credentials.json")
    )
    monkeypatch.setattr(posthog_module, "TELEMETRY_FILE_PATH", str(tmp_path / "telemetry.json"))
    monkeypatch.setattr(posthog_module, "get_posthog_client", MagicMock())
    # The developer running the suite may have opted out themselves.
    # The suite may itself run under a coding agent, which sets its own markers.
    for name in (
        *posthog_module.TELEMETRY_OPT_OUT_ENV_VARS,
        *posthog_module.AGENT_ENV_MARKERS,
        posthog_module.SIGNUP_REF_ENV_VAR,
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolated_library_dir(tmp_path, monkeypatch):
    """Point the model library at a temp copy of the test library, never the real ~/.poly.

    A copy, so a test that refreshes the library can't change the one in the repo.
    """
    library_dir = tmp_path / "library"
    shutil.copytree(TEST_LIBRARY_DIR, library_dir)
    monkeypatch.setattr("poly.library.LIBRARY_DIR", str(library_dir))


@pytest.fixture(autouse=True)
def _no_live_model_list_calls():
    """Stop library refreshes during pulls and fetches from calling the real API.

    Tests that need model lists patch these again with their own return values.
    """
    with (
        patch("poly.handlers.interface.AgentStudioInterface.get_asr_models", return_value=[]),
        patch("poly.handlers.interface.AgentStudioInterface.get_llm_models", return_value=[]),
    ):
        yield
