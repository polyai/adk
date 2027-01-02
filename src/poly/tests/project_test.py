"""Tests for the AgentStudioProject class
Uses test project in tests/test_project


Copyright PolyAI Limited
"""

import base64
import dataclasses
import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Optional
from unittest.mock import MagicMock, patch

from google.protobuf.json_format import MessageToDict

import poly.resources.resource_utils as resource_utils
from poly.handlers.interface import AgentStudioInterface
from poly.handlers.platform_api import PlatformAPIError
from poly.handlers.protobuf.commands_pb2 import Command
from poly.handlers.sdk import SourcererAPIError
from poly.project import (
    BRANCH_NAMES_MAX_AGE_SECONDS,
    STATUS_FILE,
    AgentStudioProject,
    DeploymentMode,
)
from poly.resources import (
    AsrSettings,
    AttributeKind,
    ChatGreeting,
    ChatSafetyFilters,
    ChatStylePrompt,
    ChildTopic,
    Document,
    Entity,
    ExperimentalConfig,
    FlowConfig,
    FlowStep,
    Function,
    FunctionStep,
    Handoff,
    KeyphraseBoosting,
    MCPServer,
    OutboundCampaign,
    OutboundCampaignNode,
    Pronunciation,
    Resource,
    ResourceMapping,
    SettingsPersona,
    SettingsRules,
    SMSTemplate,
    TestCase,
    TestCaseAssertion,
    TestCaseTags,
    Topic,
    TopicTags,
    TranscriptCorrection,
    Translation,
    Variable,
    Variant,
    VariantAttribute,
    VoiceBargeInConfig,
    VoiceDisclaimerMessage,
    VoiceGreeting,
    VoiceStylePrompt,
    VoiceVadConfig,
)
from poly.resources.api_integration import HAND_WRITTEN_SCHEMA_SOURCE
from poly.resources.channel_settings import VoiceLLMSettings
from poly.resources.flows import (
    ASRBiasing,
    Condition,
    DTMFConfig,
    FlowSettings,
    StepType,
)
from poly.resources.function import FunctionParameters, FunctionType
from poly.resources.outbound_campaign import NODE_FIELDS
from poly.resources.resource import MultiResourceYamlResource, _parse_multi_resource_path
from poly.resources.test_suite import TestCaseAgentMemory, TestCaseApiOperationMock
from poly.tests.library_test import ASR_RESPONSE, LLM_RESPONSE, make_library
from poly.tests.testing_utils import (
    campaign_entity,
    campaign_function,
    campaign_projection,
    campaigns_projection,
    mock_read_from_file,
)
from poly.utils import merge_strings
from poly.utils.locked_file import open_locked
from poly.utils.ty_check import function_code_errors

DIR = os.path.dirname(os.path.abspath(__file__))
TEST_PROJECT_DIR = os.path.join(DIR, "test_projects")
TEST_DIR = os.path.join(TEST_PROJECT_DIR, "test_project")
PROJECT_DATA_LOC = os.path.join(TEST_DIR, "test_project.json")
PROJECT_DATA = json.loads(open(PROJECT_DATA_LOC, encoding="utf-8").read())
EMPTY_PROJECT_DIR = os.path.join(TEST_PROJECT_DIR, "test_empty_project")
EMPTY_PROJECT_DATA_LOC = os.path.join(EMPTY_PROJECT_DIR, "empty_project.json")
EMPTY_PROJECT_DATA = json.loads(open(EMPTY_PROJECT_DATA_LOC, encoding="utf-8").read())


class InitTest(unittest.TestCase):
    """Tests for the AgentStudioProject class"""

    def test_init(self):
        """Test the initialization of the AgentStudioProject class"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.assertEqual(project.region, "us-1")
        self.assertEqual(project.account_id, "test_account")
        self.assertEqual(project.project_id, "test_project")


class InitProjectOnSaveTest(unittest.TestCase):
    """Tests for the on_save callback in init_project"""

    def setUp(self):
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_save_config = patch.object(AgentStudioProject, "save_config").start()
        self.mock_save_imports = patch("poly.utils.save_imports").start()
        self.mock_export_decorators = patch("poly.utils.export_decorators").start()
        self.mock_resource_save = patch.object(Resource, "save").start()
        self.mock_write_cache = patch.object(
            MultiResourceYamlResource, "write_cache_to_file"
        ).start()

    def tearDown(self):
        patch.stopall()

    def test_on_save_called_with_correct_progress(self):
        """on_save should be called once per resource with (current, total)"""
        self.mock_api_handler.pull_resources.return_value = (
            AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR).resources,
            [],
            {},
        )
        on_save = MagicMock()

        project, _ = AgentStudioProject.init_project(
            base_path=os.path.join(TEST_DIR, "tmp"),
            region="us-1",
            account_id="test_account",
            project_id="test_project",
            on_save=on_save,
        )

        total = len(project.all_resources)
        self.assertEqual(on_save.call_count, total)
        on_save.assert_any_call(1, total)
        on_save.assert_any_call(total, total)

    def test_no_on_save_does_not_error(self):
        """init_project without on_save should work without errors"""
        self.mock_api_handler.pull_resources.return_value = (
            AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR).resources,
            [],
            {},
        )

        project, _ = AgentStudioProject.init_project(
            base_path=os.path.join(TEST_DIR, "tmp"),
            region="us-1",
            account_id="test_account",
            project_id="test_project",
        )
        self.assertIsNotNone(project)


class DeleteNewResourcesTest(unittest.TestCase):
    """Tests for _delete_new_resources, which a forced pull runs after writing every file."""

    def test_nothing_is_matched_when_every_local_file_is_known(self):
        project = AgentStudioProject.from_dict(PROJECT_DATA, _copy_test_project(self))

        with patch.object(project, "find_new_kept_deleted") as find_new_kept_deleted:
            project._delete_new_resources()

        find_new_kept_deleted.assert_not_called()

    def test_a_local_file_the_remote_lacks_is_deleted(self):
        root = _copy_test_project(self)
        leftover = os.path.join(root, "topics", "local_only.yaml")
        with open(leftover, "w", encoding="utf-8") as f:
            f.write("name: Local only\ncontent: hi\n")
        project = AgentStudioProject.from_dict(PROJECT_DATA, root)

        project._delete_new_resources()

        self.assertFalse(os.path.exists(leftover))
        self.assertTrue(os.path.exists(os.path.join(root, "topics", "topic_1.yaml")))

    def test_variables_are_not_discovered(self):
        """Variables have no files to delete, and finding them reads every function."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, _copy_test_project(self))

        with patch.object(Variable, "discover_resources") as discover_variables:
            project._delete_new_resources()

        discover_variables.assert_not_called()


class SortPathsForReverseDeletionTest(unittest.TestCase):
    """Tests for _sort_paths_for_reverse_deletion (Pronunciation vs lexicographic order)."""

    def test_sort_paths_for_reverse_deletion(self):
        base = os.path.join("voice", "response_control", "pronunciations.yaml", "pronunciations")
        # Pronunciation: must be numeric reverse (11, 10, 9, ...), not lexicographic (9 before 10)
        pron_paths = {
            os.path.join(base, "9"),
            os.path.join(base, "10"),
            os.path.join(base, "11"),
        }
        result = AgentStudioProject._sort_paths_for_reverse_deletion(pron_paths, Pronunciation)
        self.assertEqual(
            result,
            [
                os.path.join(base, "11"),
                os.path.join(base, "10"),
                os.path.join(base, "9"),
            ],
            "Pronunciation paths must sort by integer position descending (11, 10, 9), not lexicographic",
        )
        # Non-Pronunciation: lexicographic reverse order
        entity_base = os.path.join("config", "entities.yaml", "entities")
        entity_paths = {
            os.path.join(entity_base, "a"),
            os.path.join(entity_base, "b"),
            os.path.join(entity_base, "c"),
        }
        result_entity = AgentStudioProject._sort_paths_for_reverse_deletion(entity_paths, Entity)
        self.assertEqual(
            result_entity,
            [
                os.path.join(entity_base, "c"),
                os.path.join(entity_base, "b"),
                os.path.join(entity_base, "a"),
            ],
            "Other resource types use lexicographic reverse order",
        )


class SerializationRoundTripTest(unittest.TestCase):
    """Tests for resource serialization/deserialization round-trip"""

    def test_flow_config_round_trip_excludes_extra_fields(self):
        """Regression test: resource_to_dict only serializes __init__ params.

        FlowConfig has 'functions' and 'steps' as dataclass fields but not
        in __init__. These must not appear in the serialized dict, so that
        deserialization via resource_class(**dict) works without TypeError.
        """
        config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="step-1",
        )
        serialized = resource_utils.resource_to_dict(config)
        self.assertNotIn("functions", serialized)
        self.assertNotIn("steps", serialized)

        # Deserialize back — must not raise TypeError
        restored = FlowConfig(**serialized)
        self.assertEqual(restored.name, "Test Flow")
        self.assertEqual(restored.start_step, "step-1")

    def test_document_round_trip(self):
        """Document serializes and deserializes via status dict correctly."""
        doc = Document(resource_id="test.md", name="test", path="test.md", contents="hello world\n")
        serialized = resource_utils.resource_to_dict(doc)
        restored = Document(**serialized)
        self.assertEqual(restored.resource_id, "test.md")
        self.assertEqual(restored.name, "test")
        self.assertEqual(restored.path, "test.md")
        self.assertEqual(restored.file_path, os.path.join("context", "test.md"))
        self.assertEqual(restored.compute_hash(), doc.compute_hash())

    def test_flow_step_round_trip_excludes_sub_resource_internals(self):
        """FlowSettings sets 'name' and 'resource_id' internally, but these are
        not __init__ params. They must be excluded from serialization so nested
        deserialization works.
        """
        step = FlowStep(
            resource_id="flow_step-1",
            name="Test Step",
            step_id="step-1",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type="advanced_step",
            prompt="Hello",
            settings=FlowSettings(
                step_id="step-1",
                flow_id="flow-123",
                asr_biasing=ASRBiasing(is_enabled=True),
                dtmf=DTMFConfig(),
            ),
        )
        serialized = resource_utils.resource_to_dict(step)
        settings_dict = serialized["settings"]

        # Internal fields must not leak into serialized output
        self.assertNotIn("name", settings_dict)
        self.assertNotIn("resource_id", settings_dict)
        for section in ("asr_biasing", "dtmf"):
            self.assertNotIn("name", settings_dict[section])
            self.assertNotIn("resource_id", settings_dict[section])

        # Deserialize back — must not raise TypeError
        restored = FlowStep(**serialized)
        self.assertEqual(restored.name, "Test Step")
        self.assertEqual(restored.settings.step_id, "step-1")
        self.assertTrue(restored.settings.asr_biasing.is_enabled)


class DiscoverLocalResourcesTest(unittest.TestCase):
    """Tests for the discover_local_resources method"""

    def test_discover_local_resources(self):
        """Test the discovery of local resources"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        local_resources = project.discover_local_resources()
        # Finds all entities (one path per entity in entities.yaml)
        self.assertEqual(len(local_resources[Entity]), 6)
        self.assertCountEqual(
            local_resources[Entity],
            [
                os.path.join(TEST_DIR, "config", "entities.yaml", "entities", "customer_name"),
                os.path.join(TEST_DIR, "config", "entities.yaml", "entities", "phone_number"),
                os.path.join(TEST_DIR, "config", "entities.yaml", "entities", "date"),
                os.path.join(TEST_DIR, "config", "entities.yaml", "entities", "party_size"),
                os.path.join(
                    TEST_DIR, "config", "entities.yaml", "entities", "confirmation_status"
                ),
                os.path.join(TEST_DIR, "config", "entities.yaml", "entities", "email"),
            ],
        )
        # Finds both Flows (order may vary due to filesystem)
        expected_flows = [
            os.path.join(TEST_DIR, "flows", "test_flow", "flow_config.yaml"),
            os.path.join(TEST_DIR, "flows", "test_flow_with_punctuation", "flow_config.yaml"),
        ]
        self.assertCountEqual(local_resources[FlowConfig], expected_flows)
        # Finds Settings (voice greeting/style_prompt/disclaimer in voice/configuration.yaml)
        self.assertEqual(
            local_resources[VoiceDisclaimerMessage],
            [os.path.join(TEST_DIR, "voice", "configuration.yaml", "disclaimer_messages")],
        )
        self.assertEqual(
            local_resources[VoiceGreeting],
            [os.path.join(TEST_DIR, "voice", "configuration.yaml", "greeting")],
        )
        self.assertEqual(
            local_resources[VoiceStylePrompt],
            [os.path.join(TEST_DIR, "voice", "configuration.yaml", "style_prompt")],
        )
        # Chat greeting/style_prompt in chat/configuration.yaml
        self.assertEqual(
            local_resources[ChatGreeting],
            [os.path.join(TEST_DIR, "chat", "configuration.yaml", "greeting")],
        )
        self.assertEqual(
            local_resources[ChatStylePrompt],
            [os.path.join(TEST_DIR, "chat", "configuration.yaml", "style_prompt")],
        )
        self.assertEqual(
            local_resources[SettingsRules],
            [os.path.join(TEST_DIR, "agent_settings", "rules.txt")],
        )
        self.assertEqual(
            local_resources[SettingsPersona],
            [os.path.join(TEST_DIR, "agent_settings", "persona.txt")],
        )

        # Finds all Functions and Flow Steps
        self.assertEqual(len(local_resources[Function]), 13)
        self.assertEqual(len(local_resources[FlowStep]), 9)
        self.assertEqual(len(local_resources[FunctionStep]), 2)

        # Find Experimental Config
        self.assertEqual(
            local_resources[ExperimentalConfig],
            [os.path.join(TEST_DIR, "agent_settings", "experimental_config.json")],
        )

        # Find SMS Templates (one path per template in sms_templates.yaml)
        self.assertEqual(len(local_resources[SMSTemplate]), 2)
        self.assertCountEqual(
            local_resources[SMSTemplate],
            [
                os.path.join(
                    TEST_DIR, "config", "sms_templates.yaml", "sms_templates", "test_template_1"
                ),
                os.path.join(
                    TEST_DIR, "config", "sms_templates.yaml", "sms_templates", "test_template_2"
                ),
            ],
        )

        # Find Variables
        self.assertEqual(len(local_resources[Variable]), 3)
        self.assertCountEqual(
            local_resources[Variable],
            [
                os.path.join(TEST_DIR, "variables", "customer_name"),
                os.path.join(TEST_DIR, "variables", "payment_success"),
                os.path.join(TEST_DIR, "variables", "data_processed"),
            ],
        )

        # Find Keyphrase Boosting entries (canonical path: voice/speech_recognition)
        speech_recognition_path = os.path.join("voice", "speech_recognition")
        self.assertEqual(len(local_resources[KeyphraseBoosting]), 3)
        self.assertCountEqual(
            local_resources[KeyphraseBoosting],
            [
                os.path.join(
                    TEST_DIR,
                    speech_recognition_path,
                    "keyphrase_boosting.yaml",
                    "keyphrases",
                    "PolyAI",
                ),
                os.path.join(
                    TEST_DIR,
                    speech_recognition_path,
                    "keyphrase_boosting.yaml",
                    "keyphrases",
                    "reservation",
                ),
                os.path.join(
                    TEST_DIR,
                    speech_recognition_path,
                    "keyphrase_boosting.yaml",
                    "keyphrases",
                    "check_in",
                ),
            ],
        )

        # Find Transcript Corrections
        self.assertEqual(len(local_resources[TranscriptCorrection]), 2)
        self.assertCountEqual(
            local_resources[TranscriptCorrection],
            [
                os.path.join(
                    TEST_DIR,
                    speech_recognition_path,
                    "transcript_corrections.yaml",
                    "corrections",
                    "Email_domain_fix",
                ),
                os.path.join(
                    TEST_DIR,
                    speech_recognition_path,
                    "transcript_corrections.yaml",
                    "corrections",
                    "Number_normalization",
                ),
            ],
        )

        # Find ASR Settings (singleton)
        self.assertEqual(len(local_resources[AsrSettings]), 1)
        self.assertEqual(
            local_resources[AsrSettings],
            [os.path.join(TEST_DIR, speech_recognition_path, "asr_settings.yaml")],
        )

        # Find test cases
        self.assertEqual(len(local_resources[TestCase]), 2)
        self.assertCountEqual(
            local_resources[TestCase],
            [
                os.path.join(TEST_DIR, "test_suite", "greeting_flow_test.yaml"),
                os.path.join(TEST_DIR, "test_suite", "webchat_smoke_test.yaml"),
            ],
        )

        # Find Translations
        self.assertEqual(len(local_resources[Translation]), 2)
        self.assertCountEqual(
            local_resources[Translation],
            [
                os.path.join(TEST_DIR, "config", "translations.yaml", "translations", "greeting"),
                os.path.join(TEST_DIR, "config", "translations.yaml", "translations", "farewell"),
            ],
        )

        # Find Documents
        self.assertEqual(len(local_resources[Document]), 2)
        self.assertCountEqual(
            local_resources[Document],
            [
                os.path.join(TEST_DIR, "context", "test_document.md"),
                os.path.join(TEST_DIR, "context", "CONTEXT.MD"),
            ],
        )

    def test_discover_local_resources_empty_project(self):
        project = AgentStudioProject.from_dict(EMPTY_PROJECT_DATA, EMPTY_PROJECT_DIR)
        local_resources = project.discover_local_resources()
        for resource_type in local_resources:
            self.assertEqual(local_resources[resource_type], [])


class FindNewKeptDeletedTest(unittest.TestCase):
    """Tests for the find_new_kept_deleted method"""

    def test_read_local_name_gives_the_name_a_full_read_gives(self):
        """Topics, child topics, flow steps and flow configs read their name alone."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        _, kept_mappings, _ = project.find_new_kept_deleted(project.discover_local_resources())
        named_types = (Topic, ChildTopic, FlowStep, FlowConfig)
        checked = set()
        for mapping in kept_mappings:
            if mapping.resource_type not in named_types:
                continue
            with self.subTest(file_path=mapping.file_path):
                resource = project.read_local_resource(mapping, resource_mappings=[])
                name = mapping.resource_type.read_local_name(mapping.file_path)
                self.assertEqual(name, resource.name)
            checked.add(mapping.resource_type)
        self.assertEqual(checked, set(named_types))

    def test_matching_reads_only_the_names_of_known_files(self):
        """A file from the last pull or push is matched by name alone; a new one is read in full."""
        root = _copy_test_project(self)
        new_topic = os.path.join(root, "topics", "brand_new.yaml")
        with open(new_topic, "w", encoding="utf-8") as f:
            f.write("name: Brand new\ncontent: hi\n")
        project = AgentStudioProject.from_dict(PROJECT_DATA, root)

        with patch.object(
            project, "read_local_resource", wraps=project.read_local_resource
        ) as read_local_resource:
            new_mappings, _, _ = project.find_new_kept_deleted(project.discover_local_resources())

        fully_read = {
            call.args[0].file_path
            for call in read_local_resource.call_args_list
            if call.args[0].resource_type in (Topic, ChildTopic, FlowStep, FlowConfig)
        }
        self.assertEqual(fully_read, {new_topic})
        self.assertEqual([m.resource_name for m in new_mappings], ["Brand new"])

    def test_matching_reports_an_error_in_a_new_file(self):
        """A new file is read in full while matching, so an error anywhere in it is reported."""
        root = _copy_test_project(self)
        with open(os.path.join(root, "topics", "brand_new.yaml"), "w", encoding="utf-8") as f:
            f.write("name: Brand new\ncontent: 5\n")
        project = AgentStudioProject.from_dict(PROJECT_DATA, root)

        with self.assertRaisesRegex(ValueError, "brand_new.*'content' should be str"):
            project.find_new_kept_deleted(project.discover_local_resources())

    def test_relative_path_matches_os_relpath(self):
        """Paths relative to the root are exactly what os.path.relpath gives, for any root."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        roots = [
            "proj",
            "proj" + os.sep,
            os.path.join(".", "proj"),
            os.path.join("a", "..", "proj"),
        ]
        roots += [os.path.abspath("proj"), os.path.abspath("proj") + os.sep]
        for root in roots:
            project.root_path = root
            paths = [
                os.path.join(root, "topics", "a.yaml"),
                os.path.join(root, "flows", "f", "steps", "s.yaml"),
                os.path.join(root, ".", "topics", "a.yaml"),
                os.path.join(root, "topics", "..", "functions", "f.py"),
                os.path.join(root, "..", "elsewhere", "x.py"),
                root + os.sep + os.sep + "topics" + os.sep + "a.yaml",
                os.path.join(root, ""),
                os.path.abspath(os.path.join(root, "topics", "a.yaml")),
            ]
            for path in paths:
                with self.subTest(root=root, path=path):
                    self.assertEqual(project._relative_path(path), os.path.relpath(path, root))

    def test_find_new_kept_deleted_nothing_changed(self):
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        local_resources = project.discover_local_resources()
        new_mappings, kept_mappings, deleted_mappings = project.find_new_kept_deleted(
            local_resources
        )
        self.assertEqual(new_mappings, [])
        self.assertEqual(deleted_mappings, [])

        # Kept mappings should be the same as the local resources
        expected_total_mappings = sum(len(v) for v in local_resources.values())
        self.assertEqual(len(kept_mappings), expected_total_mappings)

    def test_find_new_kept_deleted_new_resource(self):
        project_data = deepcopy(PROJECT_DATA)
        # Remove a topic so it seems there's a new one
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")

        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        local_resources = project.discover_local_resources()
        new_mappings, kept_mappings, deleted_mappings = project.find_new_kept_deleted(
            local_resources
        )

        # No deleted mappings
        self.assertEqual(deleted_mappings, [])

        # Kept mappings should be the same as the local resources - 1
        expected_total_mappings = sum(len(v) for v in local_resources.values()) - 1
        self.assertEqual(len(kept_mappings), expected_total_mappings)

        # New mappings should have exactly 1 new entity
        self.assertEqual(len(new_mappings), 1)
        new_mapping = new_mappings[0]

        # Check that resource_id is randomly generated (format: TOPIC-{8 hex chars})
        self.assertRegex(new_mapping.resource_id, r"^TOPICS-[a-f0-9]{8}$")

        # Check all other fields match expected values
        self.assertEqual(new_mapping.resource_type, Topic)
        self.assertEqual(new_mapping.resource_name, "Topic 1")
        self.assertEqual(
            new_mapping.file_path,
            os.path.join(TEST_DIR, "topics", "topic_1.yaml"),
        )
        self.assertEqual(new_mapping.flow_name, None)
        self.assertEqual(new_mapping.resource_prefix, None)

    def test_find_new_kept_deleted_deleted_resource(self):
        project_data = deepcopy(PROJECT_DATA)
        # Add an extra function so it seems there's a deleted one
        project_data["resources"]["functions"]["FUNCTION-extra_function"] = {
            "resource_id": "FUNCTION-extra_function",
            "name": "extra_function",
            "description": "An extra test function for global use.",
            "code": 'from _gen import *  # <AUTO GENERATED>\n\n@func_description(\'A test function for global use.\')\ndef extra_function(conv: Conversation):\n    """A test function for global use."""\n    return "Hello from global function"\n',
            "parameters": [],
            "latency_control": {},
            "flow_id": None,
            "flow_name": None,
            "function_type": "global",
        }

        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        local_resources = project.discover_local_resources()

        new_mappings, kept_mappings, deleted_mappings = project.find_new_kept_deleted(
            local_resources
        )

        # No new mappings
        self.assertEqual(new_mappings, [])

        # Kept mappings should be the same as the local resources
        expected_total_mappings = sum(len(v) for v in local_resources.values())
        self.assertEqual(len(kept_mappings), expected_total_mappings)

        # Deleted mappings should have exactly 1 deleted function
        self.assertEqual(
            deleted_mappings,
            [
                ResourceMapping(
                    resource_id="FUNCTION-extra_function",
                    resource_type=Function,
                    resource_name="extra_function",
                    file_path=os.path.join(TEST_DIR, "functions", "extra_function.py"),
                    flow_name=None,
                    resource_prefix="fn",
                )
            ],
        )

    def test_find_new_kept_deleted_mixed_changes(self):
        project_data = deepcopy(PROJECT_DATA)
        # Remove a function so it seems there's a new one
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        # Add an extra function so it seems there's a deleted one
        project_data["resources"]["functions"]["FUNCTION-extra_function"] = {
            "resource_id": "FUNCTION-extra_function",
            "name": "extra_function",
            "description": "An extra test function for global use.",
            "code": 'from _gen import *  # <AUTO GENERATED>\n\n@func_description(\'A test function for global use.\')\ndef extra_function(conv: Conversation):\n    """A test function for global use."""\n    return "Hello from global function"\n',
            "parameters": [],
            "latency_control": {},
            "flow_id": None,
            "flow_name": None,
            "function_type": "global",
        }

        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        local_resources = project.discover_local_resources()
        new_mappings, kept_mappings, deleted_mappings = project.find_new_kept_deleted(
            local_resources
        )

        # New mappings should have exactly 1 new topic
        self.assertEqual(len(new_mappings), 1)
        new_mapping = new_mappings[0]
        self.assertEqual(new_mapping.resource_type, Topic)

        # Kept mappings should be the same as the local resources - 1
        expected_total_mappings = sum(len(v) for v in local_resources.values()) - 1
        self.assertEqual(len(kept_mappings), expected_total_mappings)

        # Deleted mappings should have exactly 1 deleted function
        self.assertEqual(len(deleted_mappings), 1)
        deleted_mapping = deleted_mappings[0]
        self.assertEqual(deleted_mapping.resource_type, Function)

    def test_find_new_kept_deleted_new_flow_steps_use_flow_id_prefix(self):
        """When flow resources are not loaded, new flow steps should use
        the FlowConfig's generated flow_id as their resource_id prefix,
        not the flow_name."""
        project_data = deepcopy(PROJECT_DATA)
        # Remove all flow resources so they appear as new (not loaded)
        project_data["resources"].pop("flow_config", None)
        project_data["resources"].pop("flow_steps", None)
        project_data["resources"].pop("function_steps", None)

        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        local_resources = project.discover_local_resources()
        new_mappings, kept_mappings, _ = project.find_new_kept_deleted(local_resources)

        new_flow_configs = [m for m in new_mappings if m.resource_type == FlowConfig]
        new_flow_steps = [m for m in new_mappings if m.resource_type == FlowStep]
        new_function_steps = [m for m in new_mappings if m.resource_type == FunctionStep]

        self.assertTrue(len(new_flow_configs) > 0)
        self.assertTrue(len(new_flow_steps) > 0)

        # Build flow_name -> flow_id map from the new FlowConfig mappings
        flow_id_by_name = {m.flow_name: m.resource_id for m in new_flow_configs}

        # Every new flow step's resource_id should start with its flow's flow_id
        for step_mapping in new_flow_steps + new_function_steps:
            expected_flow_id = flow_id_by_name[step_mapping.flow_name]
            self.assertTrue(
                step_mapping.resource_id.startswith(expected_flow_id + "_"),
                f"Step {step_mapping.resource_name} resource_id '{step_mapping.resource_id}' "
                f"should start with flow_id '{expected_flow_id}_'",
            )
            self.assertEqual(step_mapping.flow_id, expected_flow_id)


class ProjectStatusTest(unittest.TestCase):
    """Tests for the project_status method"""

    def test_project_status_no_changes(self):
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        files_with_conflicts, modified_files, new_files, deleted_files = project.project_status()
        self.assertEqual(files_with_conflicts, [])
        self.assertEqual(modified_files, [])
        self.assertEqual(new_files, [])
        self.assertEqual(deleted_files, [])

    def test_project_status_new_resource(self):
        project_data = deepcopy(PROJECT_DATA)
        # Remove a function so it seems there's a new one
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        files_with_conflicts, modified_files, new_files, deleted_files = project.project_status()
        self.assertEqual(files_with_conflicts, [])
        self.assertEqual(new_files, [os.path.join(TEST_DIR, "topics", "topic_1.yaml")])
        self.assertEqual(modified_files, [])
        self.assertEqual(deleted_files, [])

    def test_project_status_deleted_resource(self):
        project_data = deepcopy(PROJECT_DATA)
        # Add an extra function so it seems there's a deleted one
        project_data["resources"]["functions"]["FUNCTION-extra_function"] = {
            "resource_id": "FUNCTION-extra_function",
            "name": "extra_function",
            "description": "An extra test function for global use.",
            "code": 'from _gen import *  # <AUTO GENERATED>\n\n@func_description(\'A test function for global use.\')\ndef extra_function(conv: Conversation):\n    """A test function for global use."""\n    return "Hello from global function"\n',
            "parameters": [],
            "latency_control": {},
            "flow_id": None,
            "flow_name": None,
            "function_type": "global",
        }
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        files_with_conflicts, modified_files, new_files, deleted_files = project.project_status()
        self.assertEqual(files_with_conflicts, [])
        self.assertEqual(modified_files, [])
        self.assertEqual(new_files, [])
        self.assertEqual(deleted_files, [os.path.join(TEST_DIR, "functions", "extra_function.py")])

    def test_project_status_modified_resource(self):
        project_data = deepcopy(PROJECT_DATA)
        # Modify a function so it seems there's a modified one
        project_data["resources"]["functions"]["FUNCTION-test_function"]["code"] = (
            'from _gen import *  # <AUTO GENERATED>\n\n@func_description(\'A test function for global use.\')\ndef extra_function(conv: Conversation):\n    """A test function for global use."""\n    return "Hello from global function"\n'
        )
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        files_with_conflicts, modified_files, new_files, deleted_files = project.project_status()
        self.assertEqual(files_with_conflicts, [])
        self.assertEqual(modified_files, [os.path.join(TEST_DIR, "functions", "test_function.py")])
        self.assertEqual(new_files, [])
        self.assertEqual(deleted_files, [])

    def test_project_status_merge_conflict(self):
        project_data = deepcopy(PROJECT_DATA)

        # Add a merge conflict to a file read from local
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        with mock_read_from_file(
            {
                os.path.join(
                    TEST_DIR, "functions", "test_function.py"
                ): 'from _gen import *  # <AUTO GENERATED>\n\n@func_description(\'A test function for global use.\')\ndef test_function(conv: Conversation):\n    """A test function for global use."""\n<<<<<<<\n    return "Hello from global function"\n=======\n    return "Hello from merge conflict function"\n>>>>>>>\n'
            }
        ):
            files_with_conflicts, modified_files, new_files, deleted_files = (
                project.project_status()
            )
        self.assertEqual(
            files_with_conflicts, [os.path.join(TEST_DIR, "functions", "test_function.py")]
        )
        self.assertEqual(modified_files, [])
        self.assertEqual(new_files, [])
        self.assertEqual(deleted_files, [])

    def test_project_status_merge_conflict_in_multi_resource_yaml(self):
        """A conflicted multi-resource YAML file is listed (not raised) by project_status.

        The conflict is detected during discovery (discover_resources ->
        _get_top_level_data); project_status collects the true file path into
        files_with_conflicts and skips that file's resources instead of raising or
        counting them as deleted.
        """
        project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        entities_path = os.path.join(TEST_DIR, "config", "entities.yaml")
        # The multi-resource file is cached by mtime; clear it so the mock is read.
        Entity._file_cache.clear()

        conflicted_entities = (
            "entities:\n"
            "<<<<<<<\n"
            "  - name: customer_name\n"
            "    entity_type: name_config\n"
            "=======\n"
            "  - name: caller_name\n"
            "    entity_type: name_config\n"
            ">>>>>>>\n"
        )

        with mock_read_from_file({entities_path: conflicted_entities}):
            files_with_conflicts, modified_files, new_files, deleted_files = (
                project.project_status()
            )

        self.assertEqual(files_with_conflicts, [entities_path])
        # The conflicted file's entities must not be reported as deleted.
        self.assertFalse(any(entities_path in path for path in deleted_files))

    def test_project_status_mixed_changes(self):
        project_data = deepcopy(PROJECT_DATA)
        # Remove a function so it seems there's a new one
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        # Add an extra function so it seems there's a deleted one
        project_data["resources"]["functions"]["FUNCTION-extra_function"] = {
            "resource_id": "FUNCTION-extra_function",
            "name": "extra_function",
            "description": "An extra test function for global use.",
            "code": 'from _gen import *  # <AUTO GENERATED>\n\n@func_description(\'A test function for global use.\')\ndef extra_function(conv: Conversation):\n    """A test function for global use."""\n    return "Hello from global function"\n',
            "parameters": [],
            "latency_control": {},
            "flow_id": None,
            "flow_name": None,
            "function_type": "global",
        }
        # Modify a flow step so it seems there's a modified one
        project_data["resources"]["flow_steps"]["FLOW_CONFIG-test_flow_start_step"]["prompt"] = (
            "Modified prompt"
        )

        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        files_with_conflicts, modified_files, new_files, deleted_files = project.project_status()
        self.assertEqual(files_with_conflicts, [])
        self.assertEqual(
            modified_files,
            [os.path.join(TEST_DIR, "flows", "test_flow", "steps", "start_step.yaml")],
        )
        self.assertEqual(new_files, [os.path.join(TEST_DIR, "topics", "topic_1.yaml")])
        self.assertEqual(deleted_files, [os.path.join(TEST_DIR, "functions", "extra_function.py")])


class DiffProjectionsTest(unittest.TestCase):
    """Tests for the diff_projections method"""

    @staticmethod
    def _projection(topics: dict[str, tuple[str, str]]) -> dict:
        return {
            "knowledgeBase": {
                "topics": {
                    "entities": {
                        topic_id: {
                            "name": name,
                            "actions": "",
                            "content": content,
                            "exampleQueries": [],
                            "isActive": True,
                        }
                        for topic_id, (name, content) in topics.items()
                    }
                }
            }
        }

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)

    def test_identical_projections_return_none(self):
        projection = self._projection({"TOPIC-1": ("Opening Hours", "We open at 9am")})
        self.assertIsNone(self.project.diff_projections(projection, deepcopy(projection)))

    def test_modified_resource(self):
        before = self._projection({"TOPIC-1": ("Opening Hours", "We open at 9am")})
        after = self._projection({"TOPIC-1": ("Opening Hours", "We open at 8am")})
        diffs = self.project.diff_projections(before, after)

        topic_path = os.path.join("topics", "opening_hours.yaml")
        self.assertEqual(list(diffs.keys()), [topic_path])
        self.assertIn("-content: We open at 9am", diffs[topic_path])
        self.assertIn("+content: We open at 8am", diffs[topic_path])

    def test_added_and_deleted_resources(self):
        before = self._projection(
            {
                "TOPIC-1": ("Opening Hours", "We open at 9am"),
                "TOPIC-2": ("Parking", "Free parking on site"),
            }
        )
        after = self._projection(
            {
                "TOPIC-1": ("Opening Hours", "We open at 9am"),
                "TOPIC-3": ("Refunds", "Refunds within 30 days"),
            }
        )
        diffs = self.project.diff_projections(before, after)

        parking_path = os.path.join("topics", "parking.yaml")
        refunds_path = os.path.join("topics", "refunds.yaml")
        self.assertEqual(sorted(diffs.keys()), [parking_path, refunds_path])
        self.assertIn("-content: Free parking on site", diffs[parking_path])
        self.assertIn("+content: Refunds within 30 days", diffs[refunds_path])

    def test_empty_projections(self):
        after = self._projection({"TOPIC-1": ("Opening Hours", "We open at 9am")})
        diffs = self.project.diff_projections({}, after)
        self.assertIn(os.path.join("topics", "opening_hours.yaml"), diffs)
        self.assertIsNone(self.project.diff_projections({}, {}))


class GetDiffsTest(unittest.TestCase):
    """Tests for the get_diffs method"""

    def test_get_diffs_no_changes(self):
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        diffs = project.get_diffs()
        self.assertEqual(diffs, {})

    def test_get_diffs_new_resource(self):
        project_data = deepcopy(PROJECT_DATA)
        # Remove a topic so it seems there's a new one
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        diffs = project.get_diffs()

        topic_path = os.path.join("topics", "topic_1.yaml")
        self.assertIn(topic_path, diffs)

        diff = diffs[topic_path]
        self.assertIn("--- original", diff)
        self.assertIn("+++ updated", diff)
        self.assertIn("+content: This topic covers general inquiries", diff)

    def test_get_diffs_deleted_resource(self):
        project_data = deepcopy(PROJECT_DATA)
        # Add an extra function so it seems there's a deleted one
        project_data["resources"]["functions"]["FUNCTION-extra_function"] = {
            "resource_id": "FUNCTION-extra_function",
            "name": "extra_function",
            "description": "An extra test function for global use.",
            "code": 'def extra_function(conv: Conversation):\n    """A test function for global use."""\n    return "Hello from global function"\n',
            "parameters": [],
            "latency_control": {},
            "flow_id": None,
            "flow_name": None,
            "function_type": "global",
        }
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        diffs = project.get_diffs()

        func_path = os.path.join(TEST_DIR, "functions", "extra_function.py")
        self.assertIn(func_path, diffs)

        diff = diffs[func_path]
        self.assertIn("--- original", diff)
        self.assertIn("+++ updated", diff)
        self.assertIn("-def extra_function", diff)

    def test_get_diffs_modified_resource(self):
        project_data = deepcopy(PROJECT_DATA)
        # Modify a function so it seems there's a modified one
        project_data["resources"]["functions"]["FUNCTION-test_function"]["code"] = (
            'from _gen import *  # <AUTO GENERATED>\n\n@func_description(\'A test function for global use.\')\ndef test_function(conv: Conversation):\n    """A modified test function."""\n    return "Modified return value"\n'
        )
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        diffs = project.get_diffs()

        func_path = os.path.join("functions", "test_function.py")
        self.assertIn(func_path, diffs)

        diff = diffs[func_path]
        self.assertIn("--- original", diff)
        self.assertIn("+++ updated", diff)
        self.assertTrue(len(diff) > 0)

    def test_get_diffs_mixed_changes(self):
        project_data = deepcopy(PROJECT_DATA)
        # Remove a topic so it seems there's a new one
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        # Add an extra function so it seems there's a deleted one
        project_data["resources"]["functions"]["FUNCTION-extra_function"] = {
            "resource_id": "FUNCTION-extra_function",
            "name": "extra_function",
            "description": "An extra test function for global use.",
            "code": 'def extra_function(conv: Conversation):\n    """A test function for global use."""\n    return "Hello from global function"\n',
            "parameters": [],
            "latency_control": {},
            "flow_id": None,
            "flow_name": None,
            "function_type": "global",
        }
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        diffs = project.get_diffs()

        topic_path = os.path.join("topics", "topic_1.yaml")
        func_path = os.path.join(TEST_DIR, "functions", "extra_function.py")
        self.assertIn(topic_path, diffs)
        self.assertIn(func_path, diffs)

        topic_diff = diffs[topic_path]
        self.assertIn("--- original", topic_diff)
        self.assertIn("+++ updated", topic_diff)

        func_diff = diffs[func_path]
        self.assertIn("--- original", func_diff)
        self.assertIn("+++ updated", func_diff)

    def test_get_diffs_specific_files(self):
        project_data = deepcopy(PROJECT_DATA)
        # Remove a topic so it seems there's a new one
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        # Add an extra function so it seems there's a deleted one
        project_data["resources"]["functions"]["FUNCTION-extra_function"] = {
            "resource_id": "FUNCTION-extra_function",
            "name": "extra_function",
            "description": "An extra test function for global use.",
            "code": 'def extra_function(conv: Conversation):\n    """A test function for global use."""\n    return "Hello from global function"\n',
            "parameters": [],
            "latency_control": {},
            "flow_id": None,
            "flow_name": None,
            "function_type": "global",
        }
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        requested_file = os.path.join(TEST_DIR, "topics", "topic_1.yaml")
        diffs = project.get_diffs(file_paths=[requested_file])

        # Topic diff
        topic_path = os.path.join("topics", "topic_1.yaml")
        self.assertIn(topic_path, diffs)
        diff = diffs[topic_path]
        self.assertIn("--- original", diff)
        self.assertIn("+++ updated", diff)

        # No diff for function
        func_path = os.path.join(TEST_DIR, "functions", "extra_function.py")
        self.assertNotIn(func_path, diffs)

    def test_get_diffs_no_diff_for_reordered_extracted_entities(self):
        """Reordering extracted_entities should not produce a diff."""
        project_data = deepcopy(PROJECT_DATA)
        # Reverse the extracted_entities order so it differs from local YAML
        step = project_data["resources"]["flow_steps"][
            "FLOW_CONFIG-test_flow_with_punctuation_welcome_step"
        ]
        step["extracted_entities"] = list(reversed(step["extracted_entities"]))
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        diffs = project.get_diffs()

        step_path = os.path.join(
            "flows", "test_flow_with_punctuation!", "steps", "welcome_step.yaml"
        )
        self.assertNotIn(step_path, diffs)

    def test_get_diffs_raises_when_single_file_resource_has_conflict(self):
        """A merge conflict in a function .py file makes get_diffs raise."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        func_path = os.path.join(TEST_DIR, "functions", "test_function.py")

        conflicted_code = (
            "from _gen import *  # <AUTO GENERATED>\n\n"
            "def test_function(conv: Conversation):\n"
            "<<<<<<<\n"
            '    return "ours"\n'
            "=======\n"
            '    return "theirs"\n'
            ">>>>>>>\n"
        )

        with mock_read_from_file({func_path: conflicted_code}):
            with self.assertRaises(resource_utils.MergeConflictError) as ctx:
                project.get_diffs()

        self.assertIn(func_path, str(ctx.exception))

    def test_get_diffs_raises_when_multi_resource_yaml_has_conflict(self):
        """A conflict in a multi-resource YAML file makes get_diffs raise.

        For multi-resource YAML files the guard fires during discovery
        (discover_resources -> _get_top_level_data), before get_diffs reaches its
        own conflict-collecting loops, so the error is raised with the true on-disk
        .yaml path rather than a synthetic sub-resource path.
        """
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        entities_path = os.path.join(TEST_DIR, "config", "entities.yaml")
        # The multi-resource file is cached by mtime; clear it so the mock is read.
        Entity._file_cache.clear()

        conflicted_entities = (
            "entities:\n"
            "<<<<<<<\n"
            "  - name: customer_name\n"
            "    entity_type: name_config\n"
            "=======\n"
            "  - name: caller_name\n"
            "    entity_type: name_config\n"
            ">>>>>>>\n"
        )

        with mock_read_from_file({entities_path: conflicted_entities}):
            with self.assertRaises(resource_utils.MergeConflictError) as ctx:
                project.get_diffs()

        # The reported path is the true .yaml file, not a synthetic sub-resource path.
        self.assertIn(entities_path, str(ctx.exception))

    def test_get_diffs_aggregates_conflicts_from_multiple_files(self):
        """When two single-file resources conflict, the raised error lists both paths."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        func_path = os.path.join(TEST_DIR, "functions", "test_function.py")
        other_func_path = os.path.join(TEST_DIR, "functions", "validate_email.py")

        conflicted_code = (
            "from _gen import *  # <AUTO GENERATED>\n\n"
            "def test_function(conv: Conversation):\n"
            "<<<<<<<\n"
            '    return "ours"\n'
            "=======\n"
            '    return "theirs"\n'
            ">>>>>>>\n"
        )
        other_conflicted_code = (
            "from _gen import *  # <AUTO GENERATED>\n\n"
            "def validate_email(conv: Conversation):\n"
            "<<<<<<<\n"
            "    return True\n"
            "=======\n"
            "    return False\n"
            ">>>>>>>\n"
        )

        with mock_read_from_file(
            {func_path: conflicted_code, other_func_path: other_conflicted_code}
        ):
            with self.assertRaises(resource_utils.MergeConflictError) as ctx:
                project.get_diffs()

        message = str(ctx.exception)
        self.assertIn(func_path, message)
        self.assertIn(other_func_path, message)


class TriggerTestsTest(unittest.TestCase):
    """Tests for AgentStudioProject.trigger_tests."""

    def setUp(self):
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

    def tearDown(self):
        patch.stopall()

    def test_forwards_a_trimmed_name(self):
        """Surrounding whitespace is stripped before the name is sent."""
        self.project.trigger_tests(["tc-1"], name="  Nightly · smoke  ")

        self.assertEqual(
            self.mock_api_handler.trigger_test_run.call_args.kwargs["name"], "Nightly · smoke"
        )

    def test_sends_no_name_when_blank(self):
        """A blank name is no name, so the platform picks its default."""
        self.project.trigger_tests(["tc-1"], name="   ")

        self.assertIsNone(self.mock_api_handler.trigger_test_run.call_args.kwargs["name"])

    def test_rejects_a_name_over_the_platform_limit(self):
        """Names over 120 characters fail locally instead of as a platform 422."""
        with self.assertRaises(ValueError):
            self.project.trigger_tests(["tc-1"], name="x" * 121)

        self.mock_api_handler.trigger_test_run.assert_not_called()


class CleanResourcesBeforePushTest(unittest.TestCase):
    """Tests for the _clean_resources_before_push method"""

    def setUp(self):
        # Mock the api_handler property: accessing it saves the project config as a
        # side effect, which would write _gen/.agent_studio_config into the fixture
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

    def tearDown(self):
        patch.stopall()

    def test_clean_resources_before_push_groups_steps_and_functions(self):
        # Create a flow config with steps and functions
        flow_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="step-1",
        )
        flow_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Start Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            prompt="Hello",
            position={"x": 0.0, "y": 0.0},
        )
        flow_function = Function(
            resource_id="flow-123_func-1",
            name="test_func",
            description="A test function",
            code="def test_func(conv): pass",
            parameters=[],
            latency_control={},
            flow_id="flow-123",
            flow_name="Test Flow",
            function_type=None,
        )

        new_resources = {
            FlowConfig: {"flow-123": flow_config},
            FlowStep: {"flow-123_step-1": flow_step},
            Function: {"flow-123_func-1": flow_function},
        }
        updated_resources = {}
        deleted_resources = {}

        push_changes = self.project._clean_resources_before_push(
            {},
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_new = push_changes.main.new

        # Flow config should have steps and functions attached
        self.assertEqual(len(cleaned_new[FlowConfig]["flow-123"].steps), 1)
        self.assertEqual(len(cleaned_new[FlowConfig]["flow-123"].functions), 1)
        # Steps and functions should be removed from top-level dict
        self.assertNotIn(FlowStep, cleaned_new)
        self.assertNotIn(Function, cleaned_new)

    def test_clean_resources_before_push_removes_steps_on_flow_delete(self):
        # Create a flow config to be deleted
        flow_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="step-1",
        )
        flow_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Start Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            prompt="Hello",
            position={"x": 0.0, "y": 0.0},
        )
        flow_function = Function(
            resource_id="flow-123_func-1",
            name="test_func",
            description="A test function",
            code="def test_func(conv): pass",
            parameters=[],
            latency_control={},
            flow_id="flow-123",
            flow_name="Test Flow",
            function_type=None,
        )

        new_resources = {}
        updated_resources = {}
        deleted_resources = {
            FlowConfig: {"flow-123": flow_config},
            FlowStep: {"flow-123_step-1": flow_step},
            Function: {"flow-123_func-1": flow_function},
        }

        push_changes = self.project._clean_resources_before_push(
            {},
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_deleted = push_changes.main.deleted

        # Steps and functions should be removed from deleted_resources
        # (The dict keys remain but are empty)
        self.assertEqual(len(cleaned_deleted.get(FlowStep, {})), 0)
        self.assertEqual(len(cleaned_deleted.get(Function, {})), 0)
        # Only flow config should remain
        self.assertIn("flow-123", cleaned_deleted[FlowConfig])

    def test_clean_resources_before_push_deletes_and_recreates_changed_flow_steps(self):
        # Create an original flow step with ADVANCED_STEP type
        original_flow_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Start Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            prompt="Hello",
            position={"x": 0.0, "y": 0.0},
        )

        # Add the original step to project resources
        self.project.resources.setdefault(FlowStep, {})["flow-123_step-1"] = original_flow_step

        # Create an updated flow step with DEFAULT_STEP type (changed step_type)
        updated_flow_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Start Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,  # Changed from ADVANCED_STEP
            prompt="Hello",
            position={"x": 0.0, "y": 0.0},
            conditions=[],  # DEFAULT_STEP requires conditions
        )

        new_resources = {}
        updated_resources = {
            FlowStep: {"flow-123_step-1": updated_flow_step},
        }
        deleted_resources = {}

        push_changes = self.project._clean_resources_before_push(
            {},
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_new = push_changes.main.new
        cleaned_updated = push_changes.main.updated
        cleaned_deleted = push_changes.main.deleted

        # The original step should be in deleted_resources
        self.assertIn(FlowStep, cleaned_deleted)
        self.assertIn("flow-123_step-1", cleaned_deleted[FlowStep])
        self.assertEqual(
            cleaned_deleted[FlowStep]["flow-123_step-1"].step_type, StepType.ADVANCED_STEP
        )

        # The updated step should be in new_resources
        self.assertIn(FlowStep, cleaned_new)
        self.assertIn("flow-123_step-1", cleaned_new[FlowStep])
        self.assertEqual(cleaned_new[FlowStep]["flow-123_step-1"].step_type, StepType.DEFAULT_STEP)

        # The step should NOT be in updated_resources anymore
        self.assertNotIn("flow-123_step-1", cleaned_updated.get(FlowStep, {}))

    def test_clean_resources_before_push_start_step_type_change_uses_dummy_workaround(self):
        """When changing start step type, use pre/post push with empty default_step dummy."""
        flow_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="step-1",
        )
        original_flow_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Start Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            prompt="Hello",
            position={"x": 0.0, "y": 0.0},
        )
        updated_flow_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Start Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            prompt="Hello",
            position={"x": 0.0, "y": 0.0},
            conditions=[],
        )

        self.project.resources.setdefault(FlowStep, {})["flow-123_step-1"] = original_flow_step
        self.project.resources.setdefault(FlowConfig, {})["flow-123"] = flow_config

        new_resources = {}
        updated_resources = {FlowStep: {"flow-123_step-1": updated_flow_step}}
        deleted_resources = {}

        push_changes = self.project._clean_resources_before_push(
            {FlowConfig: {"flow-123": flow_config}},
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_new = push_changes.main.new
        cleaned_updated = push_changes.main.updated
        cleaned_deleted = push_changes.main.deleted
        pre_push_new = push_changes.pre.new
        pre_push_updated = push_changes.pre.updated
        post_push_deleted = push_changes.post.deleted

        # Pre-push: dummy step and flow config switch to dummy
        self.assertIn(FlowStep, pre_push_new)
        dummy_id = "flow-123_step-1_temp"
        self.assertIn(dummy_id, pre_push_new[FlowStep])
        dummy = pre_push_new[FlowStep][dummy_id]
        self.assertEqual(dummy.step_id, "step-1_temp")
        self.assertEqual(dummy.step_type, StepType.DEFAULT_STEP)
        self.assertEqual(dummy.conditions, [])
        self.assertEqual(dummy.extracted_entities, [])

        self.assertIn(FlowConfig, pre_push_updated)
        self.assertEqual(pre_push_updated[FlowConfig]["flow-123"].start_step, "step-1_temp")

        # Post-push: delete dummy
        self.assertIn(FlowStep, post_push_deleted)
        self.assertIn(dummy_id, post_push_deleted[FlowStep])

        # Main push: original in deleted, new in new, flow config restore in updated
        self.assertIn(FlowStep, cleaned_deleted)
        self.assertIn("flow-123_step-1", cleaned_deleted[FlowStep])
        self.assertEqual(
            cleaned_deleted[FlowStep]["flow-123_step-1"].step_type,
            StepType.ADVANCED_STEP,
        )
        self.assertIn(FlowStep, cleaned_new)
        self.assertIn("flow-123_step-1", cleaned_new[FlowStep])
        self.assertEqual(
            cleaned_new[FlowStep]["flow-123_step-1"].step_type,
            StepType.DEFAULT_STEP,
        )
        self.assertIn(FlowConfig, cleaned_updated)
        self.assertEqual(cleaned_updated[FlowConfig]["flow-123"].start_step, "step-1")

    def test_clean_resources_before_push_deletes_start_step_after_switching_to_different_step(
        self,
    ):
        """When deleting start step and switching to different step, defer delete to post-push."""
        flow_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="step-1",
        )
        old_start_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Start Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            prompt="Hello",
            position={"x": 0.0, "y": 0.0},
            conditions=[],
            extracted_entities=[],
        )
        new_start_step = FlowStep(
            resource_id="flow-123_step-2",
            step_id="step-2",
            name="Other Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            prompt="Hi",
            position={"x": 0.0, "y": 0.0},
            conditions=[],
            extracted_entities=[],
        )
        updated_flow_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="step-2",
        )

        self.project.resources.setdefault(FlowStep, {})["flow-123_step-1"] = old_start_step
        self.project.resources.setdefault(FlowConfig, {})["flow-123"] = flow_config

        new_resources = {FlowStep: {"flow-123_step-2": new_start_step}}
        updated_resources = {FlowConfig: {"flow-123": updated_flow_config}}
        deleted_resources = {FlowStep: {"flow-123_step-1": old_start_step}}

        push_changes = self.project._clean_resources_before_push(
            {},
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_new = push_changes.main.new
        cleaned_updated = push_changes.main.updated
        cleaned_deleted = push_changes.main.deleted
        post_push_deleted = push_changes.post.deleted

        # Old step should be moved to post-push deleted (not in main push deleted)
        self.assertNotIn("flow-123_step-1", cleaned_deleted.get(FlowStep, {}))
        self.assertIn(FlowStep, post_push_deleted)
        self.assertIn("flow-123_step-1", post_push_deleted[FlowStep])

        # New step in new, flow config in updated
        self.assertIn("flow-123_step-2", cleaned_new[FlowStep])
        self.assertIn(FlowConfig, cleaned_updated)
        self.assertEqual(cleaned_updated[FlowConfig]["flow-123"].start_step, "step-2")

    def test_clean_resources_before_push_same_name_start_step_replacement_uses_dummy(
        self,
    ):
        """When replacing start step with same name (sync_ids), use dummy workaround.

        Sync scenario: old step from branch has different step_id (e.g. UUID), new step
        from main has step_id from file name. Same name triggers dummy workaround.
        """
        # Old flow config points to old step (from branch)
        flow_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="step-abc123",
        )
        # Old step from branch - different step_id (e.g. from UUID before sync)
        old_start_step = FlowStep(
            resource_id="flow-123_step-abc123",
            step_id="step-abc123",
            name="Start Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            prompt="Old prompt",
            position={"x": 0.0, "y": 0.0},
            conditions=[],
            extracted_entities=[],
        )
        # New step from main - same name, step_id from file
        new_start_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Start Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            prompt="New prompt",
            position={"x": 0.0, "y": 0.0},
            conditions=[],
            extracted_entities=[],
        )
        updated_flow_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="step-1",
        )

        self.project.resources.setdefault(FlowStep, {})["flow-123_step-abc123"] = old_start_step
        self.project.resources.setdefault(FlowConfig, {})["flow-123"] = flow_config

        new_resources = {FlowStep: {"flow-123_step-1": new_start_step}}
        updated_resources = {FlowConfig: {"flow-123": updated_flow_config}}
        deleted_resources = {FlowStep: {"flow-123_step-abc123": old_start_step}}

        push_changes = self.project._clean_resources_before_push(
            {},
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_new = push_changes.main.new
        cleaned_updated = push_changes.main.updated
        cleaned_deleted = push_changes.main.deleted
        pre_push_new = push_changes.pre.new
        pre_push_updated = push_changes.pre.updated
        post_push_deleted = push_changes.post.deleted

        # Pre-push: dummy step and flow config switch to dummy
        self.assertIn(FlowStep, pre_push_new)
        dummy_id = "flow-123_step-abc123_temp"
        self.assertIn(dummy_id, pre_push_new[FlowStep])
        dummy = pre_push_new[FlowStep][dummy_id]
        self.assertEqual(dummy.step_id, "step-abc123_temp")

        self.assertIn(FlowConfig, pre_push_updated)
        self.assertEqual(pre_push_updated[FlowConfig]["flow-123"].start_step, "step-abc123_temp")

        # Post-push: delete dummy (not old step - old stays in main push deleted)
        self.assertIn(FlowStep, post_push_deleted)
        self.assertIn(dummy_id, post_push_deleted[FlowStep])

        # Main push: old in deleted, new in new, flow config in updated
        self.assertIn("flow-123_step-abc123", cleaned_deleted[FlowStep])
        self.assertIn("flow-123_step-1", cleaned_new[FlowStep])
        self.assertIn(FlowConfig, cleaned_updated)
        self.assertEqual(cleaned_updated[FlowConfig]["flow-123"].start_step, "step-1")

    def test_clean_resources_before_push_function_step_start_step_defer_delete(
        self,
    ):
        """When deleting FunctionStep start step and switching to different step, defer to post-push."""
        flow_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="func_step",
        )
        old_function_step = FunctionStep(
            resource_id="flow-123_func_step",
            step_id="func_step",
            name="Func Start",
            flow_id="flow-123",
            flow_name="Test Flow",
            code="def handler(conv): pass",
            position={"x": 0.0, "y": 0.0},
            function_id="FUNC-123",
        )
        new_flow_step = FlowStep(
            resource_id="flow-123_step-2",
            step_id="step-2",
            name="New Start",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            prompt="Hi",
            position={"x": 0.0, "y": 0.0},
            conditions=[],
            extracted_entities=[],
        )
        updated_flow_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="step-2",
        )

        self.project.resources.setdefault(FunctionStep, {})["flow-123_func_step"] = (
            old_function_step
        )
        self.project.resources.setdefault(FlowConfig, {})["flow-123"] = flow_config

        new_resources = {FlowStep: {"flow-123_step-2": new_flow_step}}
        updated_resources = {FlowConfig: {"flow-123": updated_flow_config}}
        deleted_resources = {FunctionStep: {"flow-123_func_step": old_function_step}}

        push_changes = self.project._clean_resources_before_push(
            {},
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_deleted = push_changes.main.deleted
        post_push_deleted = push_changes.post.deleted

        # Old FunctionStep should be in post-push deleted
        self.assertNotIn("flow-123_func_step", cleaned_deleted.get(FunctionStep, {}))
        self.assertIn(FunctionStep, post_push_deleted)
        self.assertIn("flow-123_func_step", post_push_deleted[FunctionStep])

    def test_clean_resources_before_push_function_step_same_name_uses_dummy(
        self,
    ):
        """When replacing FunctionStep start step with same name, use dummy workaround.

        Sync scenario: old from branch has different step_id, new from main has
        step_id from file name. Same name triggers dummy workaround.
        """
        # Old flow config points to old step (from branch)
        flow_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="func_step_old",
        )
        old_function_step = FunctionStep(
            resource_id="flow-123_func_step_old",
            step_id="func_step_old",
            name="Func Start",
            flow_id="flow-123",
            flow_name="Test Flow",
            code="def handler(conv): pass",
            position={"x": 0.0, "y": 0.0},
            function_id="FUNC-123",
        )
        new_function_step = FunctionStep(
            resource_id="flow-123_func_step",
            step_id="func_step",
            name="Func Start",
            flow_id="flow-123",
            flow_name="Test Flow",
            code="def handler(conv): return conv",
            position={"x": 0.0, "y": 0.0},
            function_id="FUNC-456",
        )
        updated_flow_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow",
            start_step="func_step",
        )

        self.project.resources.setdefault(FunctionStep, {})["flow-123_func_step_old"] = (
            old_function_step
        )
        self.project.resources.setdefault(FlowConfig, {})["flow-123"] = flow_config

        new_resources = {FunctionStep: {"flow-123_func_step": new_function_step}}
        updated_resources = {FlowConfig: {"flow-123": updated_flow_config}}
        deleted_resources = {FunctionStep: {"flow-123_func_step_old": old_function_step}}

        push_changes = self.project._clean_resources_before_push(
            {},
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_new = push_changes.main.new
        cleaned_deleted = push_changes.main.deleted
        pre_push_new = push_changes.pre.new
        pre_push_updated = push_changes.pre.updated
        post_push_deleted = push_changes.post.deleted

        # Pre-push: dummy step (uses old step_id for dummy)
        self.assertIn(FlowStep, pre_push_new)
        self.assertIn("flow-123_func_step_old_temp", pre_push_new[FlowStep])
        self.assertIn(FlowConfig, pre_push_updated)

        # Post-push: delete dummy
        self.assertIn(FlowStep, post_push_deleted)
        self.assertIn("flow-123_func_step_old_temp", post_push_deleted[FlowStep])

        # Main push: old in deleted, new in new
        self.assertIn("flow-123_func_step_old", cleaned_deleted[FunctionStep])
        self.assertIn("flow-123_func_step", cleaned_new[FunctionStep])

    def test_clean_resources_before_push_new_flow_function_step_as_start_fixes_with_dummy(
        self,
    ):
        """When creating a new flow with a function step as start step, use dummy then fix.

        API requires a non-function step as start when creating a flow. We create a
        temporary default step as start, then update the flow to use the function step
        and delete the dummy in post-push.
        """
        flow_config_id = "flow-new-func-start"
        flow_config = FlowConfig(
            resource_id=flow_config_id,
            name="New Flow",
            description="Flow with function step as start",
            start_step="entry_func",
        )
        function_start_step = FunctionStep(
            resource_id="flow-new-func-start_entry_func",
            step_id="entry_func",
            name="Entry",
            flow_id=flow_config_id,
            flow_name="New Flow",
            code="def entry_func(conv, flow): pass",
            position={"x": 0.0, "y": 0.0},
            function_id="FUNC-entry",
        )

        new_resources = {
            FlowConfig: {flow_config_id: flow_config},
            FunctionStep: {"flow-new-func-start_entry_func": function_start_step},
        }
        push_changes = self.project._clean_resources_before_push(
            {},
            new_resources,
            {},
            {},
        )
        main_new = push_changes.main.new
        main_updated = push_changes.main.updated
        post_deleted = push_changes.post.deleted

        # Flow is created with a dummy default step as start
        self.assertIn(FlowConfig, main_new)
        created_flow = main_new[FlowConfig][flow_config_id]
        self.assertEqual(created_flow.start_step, "entry_func_start_step_temp")
        step_ids = [s.step_id for s in created_flow.steps]
        self.assertIn("entry_func_start_step_temp", step_ids)
        dummy_step = next(
            s for s in created_flow.steps if s.step_id == "entry_func_start_step_temp"
        )
        self.assertEqual(dummy_step.step_type, StepType.DEFAULT_STEP)

        # Flow config update is scheduled to reset start to the function step
        self.assertIn(FlowConfig, main_updated)
        reset_flow = main_updated[FlowConfig][flow_config_id]
        self.assertEqual(reset_flow.start_step, "entry_func")

        # Dummy step is scheduled for post-push deletion
        self.assertIn(FlowStep, post_deleted)
        self.assertIn("flow-new-func-start_entry_func_start_step_temp", post_deleted[FlowStep])

    def _new_flow_dummy_start_step(self, flow_name: str, other_steps: list[FlowStep]) -> FlowStep:
        """Push a new flow starting on a function step and return its temporary step."""
        flow_config = FlowConfig(
            resource_id="flow-new",
            name=flow_name,
            description="Flow with function step as start",
            start_step="entry_func",
        )
        function_start_step = FunctionStep(
            resource_id="flow-new_entry_func",
            step_id="entry_func",
            name="entry",
            flow_id="flow-new",
            flow_name=flow_name,
            code="def entry(conv, flow): pass",
            function_id="FUNC-entry",
        )
        new_resources = {
            FlowConfig: {"flow-new": flow_config},
            FunctionStep: {function_start_step.resource_id: function_start_step},
        }
        if other_steps:
            new_resources[FlowStep] = {step.resource_id: step for step in other_steps}

        push_changes = self.project._clean_resources_before_push({}, new_resources, {}, {})

        created_flow = push_changes.main.new[FlowConfig]["flow-new"]
        dummy_step = next(s for s in created_flow.steps if s.step_id == created_flow.start_step)
        self.assertIn(dummy_step.resource_id, push_changes.post.deleted[FlowStep])
        return dummy_step

    def test_clean_resources_before_push_dummy_start_step_is_named_after_the_function_step(self):
        """The temporary step's name comes from the function step, so it is a valid step name
        whatever characters the flow name holds."""
        dummy_step = self._new_flow_dummy_start_step("Billing (v2): refunds", other_steps=[])

        self.assertEqual(dummy_step.name, "entry-temp")

    def test_clean_resources_before_push_orphaned_variable_delete_and_recreate(self):
        """When all functions referencing a variable are deleted, variable is delete+recreated."""
        var_id = "VAR-orphan"
        variable = Variable(resource_id=var_id, name="orphan_var")
        fn_a = Function(
            resource_id="FUNCTIONS-fn-a",
            name="fn_a",
            description="",
            code="def fn_a(conv): conv.state.orphan_var = 1",
            parameters=[],
            latency_control={},
            flow_id=None,
            flow_name=None,
            function_type=FunctionType.GLOBAL,
            variable_references={var_id: True},
        )

        self.project.resources.setdefault(Variable, {})[var_id] = variable
        self.project.resources.setdefault(Function, {})["FUNCTIONS-fn-a"] = fn_a

        new_resources = {}
        updated_resources = {}
        deleted_resources = {Function: {"FUNCTIONS-fn-a": fn_a}}

        push_changes = self.project._clean_resources_before_push(
            {Variable: {var_id: variable}},
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_new = push_changes.main.new
        cleaned_deleted = push_changes.main.deleted

        self.assertIn(var_id, cleaned_deleted.get(Variable, {}))
        self.assertIn(var_id, cleaned_new.get(Variable, {}))

    def test_clean_resources_before_push_handoff_updates_variable_refs(
        self,
    ):
        """When refs are handed off (A removes, B adds), update variable refs; fn_a stays in main batch."""
        var_id = "VAR-handoff"
        variable = Variable(resource_id=var_id, name="handoff_var")
        fn_a = Function(
            resource_id="FUNCTIONS-fn-a",
            name="fn_a",
            description="",
            code="def fn_a(conv): conv.state.handoff_var = 1",
            parameters=[],
            latency_control={},
            flow_id=None,
            flow_name=None,
            function_type=FunctionType.GLOBAL,
            variable_references={var_id: True},
        )
        fn_b = Function(
            resource_id="FUNCTIONS-fn-b",
            name="fn_b",
            description="",
            code="def fn_b(conv): conv.state.handoff_var = 2",
            parameters=[],
            latency_control={},
            flow_id=None,
            flow_name=None,
            function_type=FunctionType.GLOBAL,
            variable_references={var_id: True},
        )

        self.project.resources.setdefault(Variable, {})[var_id] = variable
        self.project.resources.setdefault(Function, {})["FUNCTIONS-fn-a"] = fn_a

        fn_a_updated = Function(
            resource_id="FUNCTIONS-fn-a",
            name="fn_a",
            description="",
            code="def fn_a(conv): pass",
            parameters=[],
            latency_control={},
            flow_id=None,
            flow_name=None,
            function_type=FunctionType.GLOBAL,
            variable_references={},
        )

        new_resources = {Function: {"FUNCTIONS-fn-b": fn_b}}
        updated_resources = {Function: {"FUNCTIONS-fn-a": fn_a_updated}}
        deleted_resources = {}

        push_changes = self.project._clean_resources_before_push(
            {
                Variable: {var_id: variable},
                Function: {"FUNCTIONS-fn-a": fn_a_updated, "FUNCTIONS-fn-b": fn_b},
            },
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_updated = push_changes.main.updated
        post_push_updated = push_changes.post.updated

        self.assertIn("FUNCTIONS-fn-a", cleaned_updated.get(Function, {}))
        self.assertIn(var_id, cleaned_updated.get(Variable, {}))
        self.assertEqual(
            cleaned_updated[Variable][var_id].references,
            {"functions": {"FUNCTIONS-fn-b": True}},
        )
        # Variable updates run first (PRIORITY_UPDATE_TYPES), so no need to defer fn_a
        self.assertNotIn(Function, post_push_updated)

    def test_clean_resources_before_push_variable_already_deleted_skipped(self):
        """Variable already in deleted_resources is skipped (no delete+recreate)."""
        var_id = "VAR-skip"
        variable = Variable(resource_id=var_id, name="skip_var")
        fn_a = Function(
            resource_id="FUNCTIONS-fn-a",
            name="fn_a",
            description="",
            code="def fn_a(conv): conv.state.skip_var = 1",
            parameters=[],
            latency_control={},
            flow_id=None,
            flow_name=None,
            function_type=FunctionType.GLOBAL,
            variable_references={var_id: True},
        )

        self.project.resources.setdefault(Variable, {})[var_id] = variable
        self.project.resources.setdefault(Function, {})["FUNCTIONS-fn-a"] = fn_a

        new_resources = {}
        updated_resources = {}
        deleted_resources = {
            Function: {"FUNCTIONS-fn-a": fn_a},
            Variable: {var_id: variable},
        }

        push_changes = self.project._clean_resources_before_push(
            {},
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_new = push_changes.main.new
        cleaned_deleted = push_changes.main.deleted

        self.assertIn(var_id, cleaned_deleted.get(Variable, {}))
        self.assertNotIn(var_id, cleaned_new.get(Variable, {}))

    def test_clean_resources_before_push_variable_with_surviving_ref_not_orphaned(self):
        """Variable with at least one non-deleted ref is not delete+recreated."""
        var_id = "VAR-survive"
        variable = Variable(resource_id=var_id, name="survive_var")
        fn_a = Function(
            resource_id="FUNCTIONS-fn-a",
            name="fn_a",
            description="",
            code="def fn_a(conv): conv.state.survive_var = 1",
            parameters=[],
            latency_control={},
            flow_id=None,
            flow_name=None,
            function_type=FunctionType.GLOBAL,
            variable_references={var_id: True},
        )
        fn_b = Function(
            resource_id="FUNCTIONS-fn-b",
            name="fn_b",
            description="",
            code="def fn_b(conv): conv.state.survive_var = 2",
            parameters=[],
            latency_control={},
            flow_id=None,
            flow_name=None,
            function_type=FunctionType.GLOBAL,
            variable_references={var_id: True},
        )

        self.project.resources.setdefault(Variable, {})[var_id] = variable
        self.project.resources.setdefault(Function, {})["FUNCTIONS-fn-a"] = fn_a
        self.project.resources.setdefault(Function, {})["FUNCTIONS-fn-b"] = fn_b

        new_resources = {}
        updated_resources = {}
        deleted_resources = {Function: {"FUNCTIONS-fn-a": fn_a}}

        push_changes = self.project._clean_resources_before_push(
            {
                Variable: {var_id: variable},
                Function: {"FUNCTIONS-fn-b": fn_b},
            },
            new_resources,
            updated_resources,
            deleted_resources,
        )
        cleaned_new = push_changes.main.new
        cleaned_deleted = push_changes.main.deleted

        self.assertNotIn(var_id, cleaned_deleted.get(Variable, {}))
        self.assertNotIn(var_id, cleaned_new.get(Variable, {}))

    def test_clean_resources_before_push_does_not_delete_condition_when_parent_step_deleted(self):
        """When a FlowStep is deleted, its conditions should not be in deleted_resources."""
        condition = Condition(
            resource_id="CONDITION-cond-1",
            name="cond-1",
            condition_type="step_condition",
            step_id="step-1",
            flow_id="flow-123",
            child_step="step-2",
        )
        flow_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Step 1",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            prompt="Hello",
            conditions=[condition],
        )

        deleted_resources = {
            FlowStep: {"flow-123_step-1": flow_step},
            Condition: {"CONDITION-cond-1": condition},
        }

        push_changes = self.project._clean_resources_before_push(
            {},
            {},
            {},
            deleted_resources,
        )
        cleaned_deleted = push_changes.main.deleted

        # The step should still be deleted
        self.assertIn("flow-123_step-1", cleaned_deleted.get(FlowStep, {}))
        # But the condition belonging to that step should NOT be deleted
        self.assertNotIn("CONDITION-cond-1", cleaned_deleted.get(Condition, {}))

    def test_clean_resources_before_push_condition_update_becomes_create_when_original_target_step_deleted(
        self,
    ):
        """When a condition is updated but its original child_step is being deleted,
        move it from updated to new (the platform auto-deletes the condition on step delete,
        so an update would fail)."""
        original_condition = Condition(
            resource_id="CONDITION-cond-1",
            name="cond-1",
            condition_type="step_condition",
            step_id="step-1",
            flow_id="flow-123",
            child_step="step-to-delete",
        )
        original_flow_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Step 1",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            prompt="Hello",
            conditions=[original_condition],
        )
        step_to_delete = FlowStep(
            resource_id="flow-123_step-to-delete",
            step_id="step-to-delete",
            name="Step To Delete",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            prompt="Goodbye",
        )
        updated_condition = Condition(
            resource_id="CONDITION-cond-1",
            name="cond-1",
            condition_type="step_condition",
            step_id="step-1",
            flow_id="flow-123",
            child_step="step-new-target",
        )

        self.project.resources.setdefault(FlowStep, {})["flow-123_step-1"] = original_flow_step

        push_changes = self.project._clean_resources_before_push(
            {},
            {},
            {Condition: {"CONDITION-cond-1": updated_condition}},
            {FlowStep: {"flow-123_step-to-delete": step_to_delete}},
        )
        cleaned_new = push_changes.main.new
        cleaned_updated = push_changes.main.updated

        # Condition should be promoted to a create
        self.assertIn("CONDITION-cond-1", cleaned_new.get(Condition, {}))
        # And removed from updated
        self.assertNotIn("CONDITION-cond-1", cleaned_updated.get(Condition, {}))

    def test_clean_resources_before_push_webchat_enables_channel_and_moves_to_updates(self):
        """New webchat configs should enable the channel and be moved to pre-push updates."""
        greeting = ChatGreeting(
            resource_id="chat-greeting-1",
            name="greeting",
            welcome_message="Hello",
            language_code="en-GB",
        )
        safety = ChatSafetyFilters(
            resource_id="chat-safety-1",
            name="safety_filters",
            enabled=True,
            categories={
                "violence": {"enabled": True, "precision": "MEDIUM"},
                "hate": {"enabled": True, "precision": "MEDIUM"},
                "sexual": {"enabled": True, "precision": "MEDIUM"},
                "self_harm": {"enabled": True, "precision": "MEDIUM"},
            },
        )
        style = ChatStylePrompt(
            resource_id="chat-style-1",
            name="style_prompt",
            prompt="Be helpful",
        )
        new_resources = {
            ChatGreeting: {"chat-greeting-1": greeting},
            ChatSafetyFilters: {"chat-safety-1": safety},
            ChatStylePrompt: {"chat-style-1": style},
        }

        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            push_changes = self.project._clean_resources_before_push({}, new_resources, {}, {})
            mock_api.queue_command.assert_called_once()

        self.assertNotIn(ChatGreeting, push_changes.main.new)
        self.assertNotIn(ChatSafetyFilters, push_changes.main.new)
        self.assertNotIn(ChatStylePrompt, push_changes.main.new)
        self.assertIn(ChatGreeting, push_changes.pre.updated)
        self.assertIn(ChatSafetyFilters, push_changes.pre.updated)
        self.assertIn(ChatStylePrompt, push_changes.pre.updated)

    def test_new_variant_excludes_deleted_attribute_ids(self):
        """New variants should not reference attributes that are being deleted."""
        attr_keep = VariantAttribute(
            resource_id="VARIANT_ATTRIBUTES-keep",
            name="greeting_name",
            mappings={"v1": "Hello"},
        )
        attr_delete = VariantAttribute(
            resource_id="VARIANT_ATTRIBUTES-delete",
            name="old_attribute",
            mappings={"v1": "old_value"},
        )
        self.project.resources[VariantAttribute] = {
            "VARIANT_ATTRIBUTES-keep": attr_keep,
            "VARIANT_ATTRIBUTES-delete": attr_delete,
        }

        new_variant = Variant(
            resource_id="VARIANTS-new",
            name="New Variant",
            is_default=False,
        )

        new_resources = {Variant: {"VARIANTS-new": new_variant}}
        deleted_resources = {VariantAttribute: {"VARIANT_ATTRIBUTES-delete": attr_delete}}

        self.project._clean_resources_before_push(
            {},
            new_resources,
            {},
            deleted_resources,
        )

        self.assertEqual(new_variant.attribute_values, {"VARIANT_ATTRIBUTES-keep": ""})

    def test_new_variant_seeds_typed_attributes_with_null(self):
        """A typed attribute cannot hold "", so a new variant seeds it as null instead."""
        string_attr = VariantAttribute(
            resource_id="VARIANT_ATTRIBUTES-greeting",
            name="greeting_name",
            mappings={"v1": "Hello"},
        )
        number_attr = VariantAttribute(
            resource_id="VARIANT_ATTRIBUTES-retries",
            name="max_retries",
            mappings={"v1": 3},
            kind=AttributeKind.NUMBER,
        )
        self.project.resources[VariantAttribute] = {
            "VARIANT_ATTRIBUTES-greeting": string_attr,
            "VARIANT_ATTRIBUTES-retries": number_attr,
        }

        new_variant = Variant(
            resource_id="VARIANTS-new",
            name="New Variant",
            is_default=False,
        )

        self.project._clean_resources_before_push(
            {},
            {Variant: {"VARIANTS-new": new_variant}},
            {},
            {},
        )

        self.assertEqual(
            new_variant.attribute_values,
            {"VARIANT_ATTRIBUTES-greeting": "", "VARIANT_ATTRIBUTES-retries": None},
        )

        # Both seeds reach the wire: "" in the legacy string map for every attribute,
        # and a native null in typed_values for the typed one.
        proto = new_variant.build_create_proto()
        self.assertEqual(
            dict(proto.attribute_values.values),
            {"VARIANT_ATTRIBUTES-greeting": "", "VARIANT_ATTRIBUTES-retries": ""},
        )
        self.assertEqual(
            dict(proto.attribute_values.typed_values), {"VARIANT_ATTRIBUTES-retries": None}
        )

    def test_non_default_variant_update_is_kept(self):
        """A renamed non-default variant must still be pushed as an update."""
        renamed_variant = Variant(
            resource_id="VARIANTS-production",
            name="HME_Specialists - Inbound Call Campaign",
            is_default=False,
        )
        updated_resources = {Variant: {"VARIANTS-production": renamed_variant}}

        push_changes = self.project._clean_resources_before_push(
            {},
            {},
            updated_resources,
            {},
        )

        self.assertEqual(
            push_changes.main.updated[Variant], {"VARIANTS-production": renamed_variant}
        )


class PushProjectTest(unittest.TestCase):
    """Tests for the push_project method"""

    def setUp(self):
        """Set up common mocks for push_project tests"""
        self.mock_pull = patch.object(AgentStudioProject, "pull_project").start()
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_save_config = patch.object(AgentStudioProject, "save_config").start()
        self.mock_pull.return_value = ([], {})
        self.mock_api_handler.queue_resources = MagicMock(return_value=[])
        self.mock_api_handler.send_queued_commands = MagicMock(return_value=True)
        self.mock_api_handler.clear_command_queue = MagicMock()
        self.mock_load_project = patch.object(AgentStudioProject, "load_project").start()

    def tearDown(self):
        """Clean up patches"""
        patch.stopall()

    def test_push_project_no_changes(self):
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")
        self.mock_api_handler.queue_resources.assert_not_called()

    def test_push_project_reports_every_file_it_cannot_read(self):
        """A push stops on files that fail to read, listing all of them."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        with mock_read_from_file(
            {
                os.path.join(TEST_DIR, "topics", "topic_1.yaml"): (
                    "name: Renamed topic\ncontent: c\nexample_queries:\n- q\n"
                    "enabled: true\nactions: a\n"
                ),
                os.path.join(TEST_DIR, "test_suite", "greeting_flow_test.yaml"): (
                    "name: Renamed one\nscenario: s\nchannel: voice\n"
                ),
                os.path.join(TEST_DIR, "test_suite", "webchat_smoke_test.yaml"): (
                    "name: Renamed two\nscenario: s\nchannel: webchat\n"
                ),
            }
        ):
            with self.assertRaises(resource_utils.ProjectReadError) as cm:
                project.push_project(force=True)
        self.assertEqual(len(cm.exception.errors), 3)
        self.mock_api_handler.queue_resources.assert_not_called()

    def test_push_project_function_with_blank_lines_after_docstring_has_no_changes(self):
        """A function written to disk and read back unchanged is not pushed as an update."""
        root = _copy_test_project(self)
        project_data = deepcopy(PROJECT_DATA)
        function_data = project_data["resources"]["functions"]["FUNCTION-test_function"]
        function_data["code"] = '"""Global helpers."""\n\n\n' + function_data["code"]
        project = AgentStudioProject.from_dict(project_data, root)
        function = project.resources[Function]["FUNCTION-test_function"]
        function.save(
            root,
            resource_name=function.name,
            resource_mappings=project._make_resource_mappings(project.resources),
        )

        success, message, _ = project.push_project(force=True)

        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")
        self.mock_api_handler.queue_resources.assert_not_called()

    def test_push_project_duplicate_entry_names_are_rejected(self):
        """Two entries sharing a name fail validation and queue nothing."""
        root = _copy_test_project(self)
        _append_yaml_entries(
            root, ENTITIES_FILE, "entities", [_entity_entry("city"), _entity_entry("city")]
        )
        project = AgentStudioProject.from_dict(PROJECT_DATA, root)

        success, message, commands = project.push_project(force=True)

        self.assertFalse(success)
        self.assertIn("Duplicate name 'city'.", message)
        self.assertEqual(commands, [])
        self.mock_api_handler.queue_resources.assert_not_called()

    def test_push_project_merge_conflict(self):
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_pull.return_value = (["functions/test_function.py"], {})

        success, message, commands = project.push_project(force=False)

        self.assertFalse(success)
        self.assertIn("Merge conflicts detected", message)
        self.assertIn("test_function.py", message)

    def test_push_project_new_resources(self):
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        new_resources = call_args.kwargs["new_resources"]
        self.assertIn(Topic, new_resources)
        # New resources get random IDs, so check by name
        topic_names = [r.name for r in new_resources[Topic].values()]
        self.assertIn("Topic 1", topic_names)

    def test_push_project_rejected_by_the_platform_returns_its_reason(self):
        """A rejected push returns the platform's reason, not a list of resources."""
        self.mock_api_handler.send_queued_commands.side_effect = PlatformAPIError(
            "API error: Topic name is not unique"
        )
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, _ = project.push_project(force=True)

        self.assertFalse(success)
        self.assertEqual(message, "API error: Topic name is not unique\nNothing was pushed.")

    def test_push_project_new_resource_flow(self):
        project_data = deepcopy(PROJECT_DATA)
        # Remove a flow so it appears as new
        project_data["resources"]["flow_config"].pop("FLOW_CONFIG-test_flow")
        number_steps = 0
        for step_id, step in list(project_data["resources"]["flow_steps"].items()):
            if step.get("flow_id") == "test_flow":
                project_data["resources"]["flow_steps"].pop(step_id)
                number_steps += 1
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True, skip_validation=True)

        self.assertTrue(success, f"Push failed: {message}")
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        new_resources = call_args.kwargs["new_resources"]
        self.assertIn(FlowConfig, new_resources)
        # New resources get random IDs, so check by name
        flow_configs = list(new_resources[FlowConfig].values())
        test_flow = next((f for f in flow_configs if f.name == "test_flow"), None)
        self.assertIsNotNone(test_flow)
        self.assertIsNotNone(test_flow.steps)
        self.assertEqual(len(test_flow.steps), number_steps)

    def test_push_project_deleted_resource(self):
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["functions"]["FUNCTION-extra_function"] = {
            "resource_id": "FUNCTION-extra_function",
            "name": "extra_function",
            "description": "An extra test function for global use.",
            "code": 'def extra_function(conv: Conversation):\n    """A test function for global use."""\n    return "Hello from global function"\n',
            "parameters": [],
            "latency_control": {},
            "flow_id": None,
            "flow_name": None,
            "function_type": "global",
        }
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        deleted_resources = call_args.kwargs["deleted_resources"]
        self.assertIn(Function, deleted_resources)
        self.assertIn("FUNCTION-extra_function", deleted_resources[Function])

    def test_push_project_updated_mcp_server_keeps_discovery_fields(self):
        """An edited MCP server is upserted with the platform's discovery state.

        The upsert replaces the whole server, so sending it without the discovery
        fields would clear them.
        """
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["mcp_servers"]["MCP-SERVER-ticketing"]["timeout"] = 5
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success, message)
        updated = self.mock_api_handler.queue_resources.call_args.kwargs["updated_resources"]
        server = updated[MCPServer]["MCP-SERVER-ticketing"]
        self.assertEqual(server.timeout, 15)
        upsert = server.build_update_proto().server
        self.assertEqual(upsert.last_discovered_at, "2026-08-01T12:00:00Z")
        self.assertEqual(upsert.last_discovered_tool_count, 12)

    def test_push_project_renamed_test_case_is_an_update(self):
        """A test case renamed locally keeps its id: one update, no delete and create."""
        project_data = deepcopy(PROJECT_DATA)
        # Saved under an older name, so its file path differs from the local file's.
        project_data["resources"]["test_cases"]["TEST-greeting_flow"]["name"] = "Old greeting name"
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, _, _ = project.push_project(force=True)

        self.assertTrue(success)
        kwargs = self.mock_api_handler.queue_resources.call_args.kwargs
        self.assertNotIn(TestCase, kwargs["new_resources"])
        self.assertNotIn(TestCase, kwargs["deleted_resources"])
        updated = kwargs["updated_resources"][TestCase]
        self.assertEqual(list(updated), ["TEST-greeting_flow"])
        self.assertEqual(updated["TEST-greeting_flow"].name, "Greeting flow test")
        # Only the name changed, so no sub-resource commands are sent, and the
        # api_mocks and `agent_memory: {}` stay on the same Studio test case.
        self.assertNotIn(TestCaseAssertion, kwargs["updated_resources"])
        self.assertNotIn(TestCaseTags, kwargs["updated_resources"])
        self.assertNotIn(TestCaseApiOperationMock, kwargs["updated_resources"])
        self.assertNotIn(TestCaseAgentMemory, kwargs["updated_resources"])
        self.assertEqual(updated["TEST-greeting_flow"].agent_memory.memory, {})
        self.assertEqual(
            set(project.resources[TestCase]), {"TEST-greeting_flow", "TEST-webchat_smoke"}
        )

    def test_push_project_renamed_test_case_diffs_sub_resources_against_saved_case(self):
        """A rename with changed tags sends the tags update under the kept id."""
        project_data = deepcopy(PROJECT_DATA)
        saved = project_data["resources"]["test_cases"]["TEST-greeting_flow"]
        saved["name"] = "Old greeting name"
        saved["tags"]["tags"] = ["booking"]
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, _, _ = project.push_project(force=True)

        self.assertTrue(success)
        kwargs = self.mock_api_handler.queue_resources.call_args.kwargs
        self.assertEqual(list(kwargs["updated_resources"][TestCaseTags]), ["TEST-greeting_flow"])
        self.assertNotIn(TestCaseAssertion, kwargs["updated_resources"])

    def test_push_project_rewrites_a_legacy_mock_body_once(self):
        """A mock body pulled in the old object form is pushed again as text, though the
        YAML file is unchanged, and the next push finds nothing to do."""
        project_data = deepcopy(PROJECT_DATA)
        saved = project_data["resources"]["test_cases"]["TEST-greeting_flow"]
        saved["api_mocks"]["mocks"]["customer_api"]["get_confirmation_status"][0]["respond"][
            "legacy_body"
        ] = True
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, _, _ = project.push_project(force=True)

        self.assertTrue(success)
        updated = self.mock_api_handler.queue_resources.call_args.kwargs["updated_resources"]
        mock_updates = list(updated[TestCaseApiOperationMock].values())
        self.assertEqual(len(mock_updates), 1)
        self.assertEqual(
            mock_updates[0].rules[0].respond.to_proto().body.string_value, '{"confirmed": true}'
        )

        success, message, _ = project.push_project(force=True)

        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")

    def test_push_project_ambiguous_rename_stays_delete_and_create(self):
        """Two saved cases share the local file's scenario: no pairing is guessed."""
        project_data = deepcopy(PROJECT_DATA)
        cases = project_data["resources"]["test_cases"]
        cases["TEST-greeting_flow"]["name"] = "Old greeting name"
        twin = deepcopy(cases["TEST-greeting_flow"])
        twin["resource_id"] = "TEST-greeting_twin"
        twin["name"] = "Another old greeting name"
        cases["TEST-greeting_twin"] = twin
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, _, _ = project.push_project(force=True)

        self.assertTrue(success)
        kwargs = self.mock_api_handler.queue_resources.call_args.kwargs
        self.assertIn(TestCase, kwargs["new_resources"])
        self.assertEqual(
            set(kwargs["deleted_resources"][TestCase]),
            {"TEST-greeting_flow", "TEST-greeting_twin"},
        )
        # The recreated case starts with agentMemory null, so `{}` and the mocks are re-sent.
        [new_id] = kwargs["new_resources"][TestCase]
        memories = list(kwargs["updated_resources"][TestCaseAgentMemory].values())
        self.assertEqual([m.resource_id for m in memories], [new_id])
        self.assertTrue(memories[0].build_update_proto().HasField("agent_memory"))
        self.assertEqual(
            [
                m.test_case_id
                for m in kwargs["updated_resources"][TestCaseApiOperationMock].values()
            ],
            [new_id],
        )

    def test_push_project_force_does_not_delete_remote_only_resources(self):
        """push --force with load_project: variant_attributes exist remotely but not locally.
        Must NOT push them as deleted (fix for spurious deletions of new resource types).
        """
        # Load project without variant_attributes; remove Topic 1 so we have a new topic to push
        project_data = deepcopy(PROJECT_DATA)
        del project_data["resources"]["variant_attributes"]
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        # Mock load_project: API returns full resources including variant_attributes,
        # but omit Topic 1 so we have a "new" topic to push (otherwise "No changes detected")
        full_project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        full_project.resources[Topic].pop("TOPIC-Topic 1", None)
        full_project.file_structure_info = AgentStudioProject.compute_file_structure_info(
            full_project.resources
        )

        def load_project_side_effect(*args, **kwargs):
            project_self = args[0] if args else project
            project_self.resources = full_project.resources
            project_self.file_structure_info = AgentStudioProject.compute_file_structure_info(
                full_project.resources
            )

        self.mock_load_project.side_effect = load_project_side_effect

        # Mock discover_local_resources: return empty for VariantAttribute (no local file)
        # so variant_attributes would be "deleted" without our fix
        real_discover = AgentStudioProject.discover_local_resources

        def mock_discover(self):
            result = real_discover(self)
            result[VariantAttribute] = []
            return result

        with patch.object(AgentStudioProject, "discover_local_resources", mock_discover):
            success, message, commands = project.push_project(force=True, skip_validation=True)

        self.assertTrue(success, f"Push failed: {message}")
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        deleted_resources = call_args.kwargs["deleted_resources"]
        # Must NOT include VariantAttribute - we never had them locally
        self.assertNotIn(VariantAttribute, deleted_resources)

    def test_push_project_modified_resource(self):
        project_data = deepcopy(PROJECT_DATA)
        # Modify a function so it seems there's a modified one
        project_data["resources"]["functions"]["FUNCTION-test_function"]["code"] = (
            'def test_function(conv: Conversation):\n    """A modified test function."""\n    return "Modified return value"\n'
        )
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        updated_resources = call_args.kwargs["updated_resources"]
        self.assertIn(Function, updated_resources)
        self.assertIn("FUNCTION-test_function", updated_resources[Function])

    def test_push_project_modified_sub_resources_dtmf(self):
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["flow_steps"]["FLOW_CONFIG-test_flow_start_step"]["settings"][
            "dtmf"
        ]["is_enabled"] = True
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        updated_resources = call_args.kwargs["updated_resources"]
        # DTMF is pushed as part of the step's combined settings sub-resource.
        self.assertIn(FlowSettings, updated_resources)

    def test_push_project_new_sub_resources_condition(self):
        project_data = deepcopy(PROJECT_DATA)
        # Delete condition in project_data to mimic new condition locally
        project_data["resources"]["flow_steps"]["FLOW_CONFIG-test_flow_collect_name"][
            "conditions"
        ] = []

        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        new_resources = call_args.kwargs["new_resources"]
        self.assertIn(Condition, new_resources)
        # Deleted 2 conditions, so check that 2 new conditions are pushed
        self.assertEqual(len(new_resources[Condition]), 2)

    def test_push_project_deleted_sub_resource_condition(self):
        project_data = deepcopy(PROJECT_DATA)
        # Mimic deleting a condition locally by adding to project data
        project_data["resources"]["flow_steps"]["FLOW_CONFIG-test_flow_collect_name"][
            "conditions"
        ].append(
            {
                "name": "delete_condition",
                "description": "A condition to be deleted",
                "required_entities": [],
                "condition_type": "step_condition",
                "child_step": "confirm_details",
                "step_id": "collect_name",
                "flow_id": "FLOW_CONFIG-test_flow",
                "resource_id": "CONDITION-to_delete",
                "position": None,
                "exit_flow_position": None,
                "ingress": "top",
            },
        )

        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        deleted_resources = call_args.kwargs["deleted_resources"]
        self.assertIn(Condition, deleted_resources)

    def test_push_project_updated_sub_resource_asr_biasing(self):
        """Test pushing an updated ASRBiasing sub-resource"""
        project_data = deepcopy(PROJECT_DATA)
        # Modify ASR biasing in project_data
        project_data["resources"]["flow_steps"]["FLOW_CONFIG-test_flow_start_step"]["settings"][
            "asr_biasing"
        ]["custom_keywords"] = ["NewKeyword1", "NewKeyword2"]

        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        updated_resources = call_args.kwargs["updated_resources"]
        # ASR biasing is pushed as part of the step's combined settings sub-resource.
        self.assertIn(FlowSettings, updated_resources)

    def test_push_project_mixed_changes(self):
        project_data = deepcopy(PROJECT_DATA)
        # New resource
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        # Deleted resource
        project_data["resources"]["functions"]["FUNCTION-extra_function"] = {
            "resource_id": "FUNCTION-extra_function",
            "name": "extra_function",
            "description": "An extra test function for global use.",
            "code": 'def extra_function(conv: Conversation):\n    """A test function for global use."""\n    return "Hello from global function"\n',
            "parameters": [],
            "latency_control": {},
            "flow_id": None,
            "flow_name": None,
            "function_type": "global",
        }
        # Modified resource in subresource
        project_data["resources"]["flow_steps"]["FLOW_CONFIG-test_flow_start_step"]["settings"][
            "asr_biasing"
        ]["is_enabled"] = False
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        new_resources = call_args.kwargs["new_resources"]
        updated_resources = call_args.kwargs["updated_resources"]
        deleted_resources = call_args.kwargs["deleted_resources"]
        self.assertIn(Topic, new_resources)
        self.assertIn(FlowSettings, updated_resources)
        self.assertIn(FlowStep, updated_resources)
        self.assertIn(Function, deleted_resources)

    def test_push_project_new_keyphrase_boosting(self):
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["keyphrase_boosting"].pop("KEYPHRASE_BOOSTING-polyai")
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        new_resources = call_args.kwargs["new_resources"]
        self.assertIn(KeyphraseBoosting, new_resources)
        kp_names = [r.keyphrase for r in new_resources[KeyphraseBoosting].values()]
        self.assertIn("PolyAI", kp_names)

    def test_push_project_deleted_keyphrase_boosting(self):
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["keyphrase_boosting"]["KEYPHRASE_BOOSTING-extra"] = {
            "resource_id": "KEYPHRASE_BOOSTING-extra",
            "name": "extra-word",
            "keyphrase": "extra-word",
            "level": "boosted",
        }
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        deleted_resources = call_args.kwargs["deleted_resources"]
        self.assertIn(KeyphraseBoosting, deleted_resources)
        self.assertIn("KEYPHRASE_BOOSTING-extra", deleted_resources[KeyphraseBoosting])

    def test_push_project_modified_keyphrase_boosting(self):
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["keyphrase_boosting"]["KEYPHRASE_BOOSTING-polyai"]["level"] = (
            "default"
        )
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        updated_resources = call_args.kwargs["updated_resources"]
        self.assertIn(KeyphraseBoosting, updated_resources)
        self.assertIn("KEYPHRASE_BOOSTING-polyai", updated_resources[KeyphraseBoosting])

    def test_push_project_new_transcript_correction(self):
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["transcript_corrections"].pop(
            "TRANSCRIPT_CORRECTIONS-email_domain"
        )
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        new_resources = call_args.kwargs["new_resources"]
        self.assertIn(TranscriptCorrection, new_resources)
        tc_names = [r.name for r in new_resources[TranscriptCorrection].values()]
        self.assertIn("Email domain fix", tc_names)

    def test_push_project_deleted_transcript_correction(self):
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["transcript_corrections"]["TRANSCRIPT_CORRECTIONS-extra"] = {
            "resource_id": "TRANSCRIPT_CORRECTIONS-extra",
            "name": "Extra correction",
            "description": "Extra",
            "regular_expressions": [
                {"regular_expression": "foo", "replacement": "bar", "replacement_type": "full"},
            ],
        }
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        deleted_resources = call_args.kwargs["deleted_resources"]
        self.assertIn(TranscriptCorrection, deleted_resources)
        self.assertIn("TRANSCRIPT_CORRECTIONS-extra", deleted_resources[TranscriptCorrection])

    def test_push_project_modified_asr_settings(self):
        """Only the changed section is pushed, through its own voice channel command."""
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["asr_settings"]["asr_settings"]["barge_in"]["enabled"] = True
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        self.mock_api_handler.queue_resources.assert_called_once()
        call_args = self.mock_api_handler.queue_resources.call_args
        updated_resources = call_args.kwargs["updated_resources"]
        # The file has no command of its own; each section is pushed separately.
        self.assertNotIn(AsrSettings, updated_resources)
        self.assertNotIn(VoiceVadConfig, updated_resources)
        # The fixture file has barge_in.enabled: false, so barge-in is switched off
        self.assertFalse(updated_resources[VoiceBargeInConfig]["asr_settings"].barge_in.enabled)

    def test_push_project_removed_asr_settings_section_is_reset(self):
        """A section in the last pulled state but not in the file is reset."""
        project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        local_settings = project.resources[AsrSettings]["asr_settings"].to_yaml_dict()
        local_settings.pop("speech_end_delay_ms")

        with patch.object(AsrSettings, "_read_yaml_dict", return_value=local_settings):
            success, message, commands = project.push_project(force=True)

        self.assertTrue(success)
        call_args = self.mock_api_handler.queue_resources.call_args
        deleted_resources = call_args.kwargs["deleted_resources"]
        self.assertIn(VoiceVadConfig, deleted_resources)
        self.assertNotIn(AsrSettings, call_args.kwargs["updated_resources"])

    def test_push_project_removed_barge_in_is_refused(self):
        """Removing barge_in queues a reset that can't be built, so the push fails."""
        project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        local_settings = project.resources[AsrSettings]["asr_settings"].to_yaml_dict()
        local_settings.pop("barge_in")

        with patch.object(AsrSettings, "_read_yaml_dict", return_value=local_settings):
            project.push_project(force=True)

        deleted_resources = self.mock_api_handler.queue_resources.call_args.kwargs[
            "deleted_resources"
        ]
        removed_barge_in = deleted_resources[VoiceBargeInConfig]["asr_settings"]
        with self.assertRaises(NotImplementedError) as cm:
            removed_barge_in.build_delete_proto()
        self.assertIn("barge_in can't be removed", str(cm.exception))

    def test_push_project_validation_error(self):
        project_data = deepcopy(PROJECT_DATA)
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        # Point the local flow at a start step that doesn't exist
        flow_config_path = os.path.join(TEST_DIR, "flows", "test_flow", "flow_config.yaml")
        invalid_content = "name: test_flow\ndescription: desc\nstart_step: missing_step\n"

        with mock_read_from_file({flow_config_path: invalid_content}):
            success, message, commands = project.push_project(force=True, skip_validation=False)

        self.assertFalse(success)
        self.assertIn("Validation errors", message)

    def test_push_project_validation_error_skip(self):
        project_data = deepcopy(PROJECT_DATA)
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        # Point the local flow at a start step that doesn't exist
        flow_config_path = os.path.join(TEST_DIR, "flows", "test_flow", "flow_config.yaml")
        invalid_content = "name: test_flow\ndescription: desc\nstart_step: missing_step\n"

        with mock_read_from_file({flow_config_path: invalid_content}):
            success, message, commands = project.push_project(force=True, skip_validation=True)

        self.assertTrue(success)

    def test_push_project_dry_run(self):
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        success, message, commands = project.push_project(force=True, dry_run=True)

        self.assertTrue(success)
        self.assertIn("Dry run completed", message)
        self.mock_api_handler.queue_resources.assert_called_once()
        self.mock_api_handler.send_queued_commands.assert_not_called()
        self.mock_api_handler.clear_command_queue.assert_called_once()


class StatusFileWritesTest(unittest.TestCase):
    """When reading the api_handler property and pushing write the status file."""

    def setUp(self):
        self.addCleanup(patch.stopall)
        MultiResourceYamlResource._file_cache.clear()
        self.addCleanup(MultiResourceYamlResource._file_cache.clear)
        self.root = _copy_test_project(self)
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), self.root)
        self.api_handler = MagicMock(branch_id=self.project.branch_id)
        self.api_handler.queue_resources.return_value = []
        self.project._api_handler = self.api_handler
        self.status_file = os.path.join(self.root, STATUS_FILE)

    def _status_file_state(self) -> tuple[int, bytes]:
        with open(self.status_file, "rb") as f:
            return os.stat(self.status_file).st_mtime_ns, f.read()

    def test_dry_run_push_leaves_the_status_file_untouched(self):
        self.project.save_config()
        before = self._status_file_state()
        topic_file = os.path.join(self.root, "topics", "topic_1.yaml")
        with open(topic_file, encoding="utf-8") as f:
            contents = f.read()
        with open(topic_file, "w", encoding="utf-8") as f:
            f.write(contents.replace("uses global functions.", "edited locally.", 1))

        success, message, _ = self.project.push_project(dry_run=True, parent_projection_json={})

        self.assertTrue(success, message)
        self.api_handler.queue_resources.assert_called_once()
        self.assertEqual(self._status_file_state(), before)

    def test_api_handler_saves_only_when_the_branch_changes(self):
        save_config = patch.object(AgentStudioProject, "save_config").start()

        self.project.api_handler
        save_config.assert_not_called()

        self.api_handler.branch_id = "BRANCH-new"
        self.project.api_handler
        self.project.api_handler

        self.assertEqual(self.project.branch_id, "BRANCH-new")
        save_config.assert_called_once()


class SavedFileHashesTest(unittest.TestCase):
    """Loading a project reuses the file hashes saved in the status file when they're valid."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()
        self.addCleanup(MultiResourceYamlResource._file_cache.clear)
        self.root = _copy_test_project(self)
        project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), self.root)
        project.save_config(write_project_yaml=True)
        self.expected = AgentStudioProject.compute_file_structure_info(project.resources)
        self.status_file = os.path.join(self.root, STATUS_FILE)

    def _edit_status(self, edit) -> None:
        with open(self.status_file, "rb") as f:
            status = json.loads(base64.b64decode(f.read()))
        edit(status)
        with open(self.status_file, "wb") as f:
            f.write(base64.b64encode(json.dumps(status).encode("utf-8")))

    def test_saved_hashes_are_reused(self):
        with patch.object(AgentStudioProject, "compute_file_structure_info") as compute:
            project = AgentStudioProject.from_file_path(self.root)

        compute.assert_not_called()
        self.assertEqual(project.file_structure_info, self.expected)

    def test_hashes_from_another_adk_version_are_not_reused(self):
        """Another version may format resources differently, so its hashes can't be trusted."""
        self._edit_status(lambda status: status.update(adk_version="0.0.1"))

        project = AgentStudioProject.from_file_path(self.root)

        self.assertEqual(project.file_structure_info, {})

    def test_hashes_are_not_reused_when_a_migration_ran(self):
        self._edit_status(lambda status: status.update(migration_flags=[]))

        project = AgentStudioProject.from_file_path(self.root)

        self.assertEqual(project.file_structure_info, {})

    def test_hashes_missing_a_resource_are_not_reused(self):
        def drop_one(status):
            status["file_structure_info"].pop(next(iter(status["file_structure_info"])))

        self._edit_status(drop_one)

        project = AgentStudioProject.from_file_path(self.root)

        self.assertEqual(project.file_structure_info, {})

    def test_hashes_saved_with_another_path_separator_are_not_reused(self):
        """A status file committed on Windows and loaded on macOS or Linux, or the other way."""
        other_separator = "/" if os.sep == "\\" else "\\"

        def swap_separators(status):
            status["file_structure_info"] = {
                path.replace(os.sep, other_separator): info
                for path, info in status["file_structure_info"].items()
            }

        self._edit_status(swap_separators)

        project = AgentStudioProject.from_file_path(self.root)

        self.assertEqual(project.file_structure_info, {})

    def test_from_dict_computes_hashes_it_cannot_reuse(self):
        data = deepcopy(PROJECT_DATA)
        data["adk_version"] = "0.0.1"

        project = AgentStudioProject.from_dict(data, self.root)

        self.assertEqual(project.file_structure_info, self.expected)


class StageSetDefaultCommandsTest(unittest.TestCase):
    """Tests for the set-default commands _stage_commands emits for handoffs and variants."""

    def setUp(self):
        """Give the project an api_handler whose only mocked part is the network."""
        # The real interface still builds real Command protos out of the staged resources,
        # so the assertions below reflect what the platform would actually be sent.
        self.api_handler = AgentStudioInterface()
        self.api_handler.sync_client = MagicMock()
        self.api_handler.sync_client.get_queued_commands.return_value = []
        self.api_handler.sync_client.sdk.create_metadata.return_value = Command().metadata
        # queue_command is what puts a standalone command in the real send queue
        self.queued_commands = []
        self.api_handler.sync_client.queue_command.side_effect = self.queued_commands.append

        # Reading the api_handler property saves the project config when the branch changes,
        # which would write _gen/.agent_studio_config into the fixture project
        patch.object(AgentStudioProject, "save_config").start()
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.project._api_handler = self.api_handler
        # Start from empty current state so the fixture project's own resources don't add
        # unrelated commands (e.g. prepush's orphaned-variable reference updates)
        self.project.resources = {}

    def tearDown(self):
        patch.stopall()

    def stage(self, new_resources=None, updated_resources=None) -> list:
        """Stage commands for the given new and updated resources."""
        return self.project._stage_commands(
            {},
            new_resources or {},
            updated_resources or {},
            {},
        )

    def test_new_default_variant_is_created_and_then_set_as_default(self):
        """A brand new default variant is created first, then explicitly made default."""
        new_default = Variant(resource_id="VARIANT-new", name="production", is_default=True)

        commands = self.stage(new_resources={Variant: {"VARIANT-new": new_default}})

        types = [command.type for command in commands]
        self.assertEqual(types, ["variant_create_variant", "variant_set_default_variant"])
        self.assertEqual(commands[-1].variant_set_default_variant.id, "VARIANT-new")

    def test_switching_default_variant_sets_only_the_new_default(self):
        """Renaming both variants updates both, but only the new default is set as default."""
        old_default = Variant(resource_id="VARIANT-a", name="variant a", is_default=False)
        new_default = Variant(resource_id="VARIANT-b", name="variant b", is_default=True)

        commands = self.stage(
            updated_resources={Variant: {"VARIANT-a": old_default, "VARIANT-b": new_default}}
        )

        types = [command.type for command in commands]
        self.assertEqual(types.count("variant_update_variant"), 2)
        set_defaults = [c for c in commands if c.type == "variant_set_default_variant"]
        self.assertEqual([c.variant_set_default_variant.id for c in set_defaults], ["VARIANT-b"])

    def test_non_default_variant_update_produces_no_set_default(self):
        """Updating a non-default variant never promotes it to default."""
        renamed = Variant(resource_id="VARIANT-a", name="variant a renamed", is_default=False)

        commands = self.stage(updated_resources={Variant: {"VARIANT-a": renamed}})

        types = [command.type for command in commands]
        self.assertEqual(types, ["variant_update_variant"])
        self.assertEqual(commands[0].variant_update_variant.name, "variant a renamed")

    def test_new_default_handoff_is_created_and_then_set_as_default(self):
        """A brand new default handoff is created first, then explicitly made default."""
        new_default = Handoff(resource_id="HANDOFF-new", name="escalate", is_default=True)

        commands = self.stage(new_resources={Handoff: {"HANDOFF-new": new_default}})

        types = [command.type for command in commands]
        self.assertEqual(types, ["handoff_create", "handoff_set_default"])
        self.assertEqual(commands[-1].handoff_set_default.id, "HANDOFF-new")

    def test_switching_default_handoff_sets_only_the_new_default(self):
        """Updating both handoffs updates both, but only the new default is set as default."""
        old_default = Handoff(resource_id="HANDOFF-a", name="escalate", is_default=False)
        new_default = Handoff(resource_id="HANDOFF-b", name="voicemail", is_default=True)

        commands = self.stage(
            updated_resources={Handoff: {"HANDOFF-a": old_default, "HANDOFF-b": new_default}}
        )

        types = [command.type for command in commands]
        self.assertEqual(types.count("handoff_update"), 2)
        set_defaults = [c for c in commands if c.type == "handoff_set_default"]
        self.assertEqual([c.handoff_set_default.id for c in set_defaults], ["HANDOFF-b"])

    def test_non_default_handoff_update_produces_no_set_default(self):
        """Updating a non-default handoff never promotes it to default."""
        renamed = Handoff(resource_id="HANDOFF-a", name="escalate to agent", is_default=False)

        commands = self.stage(updated_resources={Handoff: {"HANDOFF-a": renamed}})

        types = [command.type for command in commands]
        self.assertEqual(types, ["handoff_update"])
        self.assertEqual(commands[0].handoff_update.name, "escalate to agent")

    def test_set_default_is_staged_after_every_create_and_update_command(self):
        """Set-default comes last: the platform rejects it for a resource that does not exist yet."""
        new_variant = Variant(resource_id="VARIANT-new", name="production", is_default=True)
        new_handoff = Handoff(resource_id="HANDOFF-new", name="escalate", is_default=True)
        updated_entity = Entity(resource_id="ENTITY-a", name="postcode", entity_type="free_text")

        commands = self.stage(
            new_resources={
                Variant: {"VARIANT-new": new_variant},
                Handoff: {"HANDOFF-new": new_handoff},
            },
            updated_resources={Entity: {"ENTITY-a": updated_entity}},
        )

        types = [command.type for command in commands]
        first_set_default = min(
            types.index("handoff_set_default"), types.index("variant_set_default_variant")
        )
        self.assertEqual(len(types) - 2, first_set_default)
        self.assertLess(types.index("handoff_create"), first_set_default)
        self.assertLess(types.index("variant_create_variant"), first_set_default)
        self.assertLess(types.index("entity_update"), first_set_default)

    def test_set_default_command_is_handed_to_the_send_queue(self):
        """The set-default command is queued, not just returned, so it is actually sent."""
        new_default = Variant(resource_id="VARIANT-new", name="production", is_default=True)

        self.stage(new_resources={Variant: {"VARIANT-new": new_default}})

        self.assertEqual([c.type for c in self.queued_commands], ["variant_set_default_variant"])
        self.assertEqual(self.queued_commands[0].variant_set_default_variant.id, "VARIANT-new")


class ValidateProjectTest(unittest.TestCase):
    """Tests for the validate_project method"""

    def test_validate_project_valid(self):
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        errors = project.validate_project()
        self.assertEqual(len(errors), 0, f"Errors: {errors}")

    def test_validate_project_invalid(self):
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        with mock_read_from_file(
            {
                os.path.join(
                    TEST_DIR, "flows", "test_flow", "flow_config.yaml"
                ): "name: test_flow\ndescription: \nstart_step: missing_step\n"
            }
        ):
            errors = project.validate_project()
        self.assertEqual(len(errors), 1)
        self.assertIn("Start step 'missing_step' not found.", errors[0])

    def test_validate_project_invalid_multiple(self):
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        with mock_read_from_file(
            {
                os.path.join(
                    TEST_DIR, "topics", "topic_1.yaml"
                ): 'name: Topic 1\ncontent: Topic 1 content\nexample_queries:\n- Topic 1 example query\nenabled: true\nactions: "{{fn:FUNCTION-missing_function}}"\n',
                os.path.join(
                    TEST_DIR, "flows", "test_flow", "flow_config.yaml"
                ): "name: test_flow\ndescription: \nstart_step: missing_step\n",
            }
        ):
            errors = project.validate_project()
        self.assertEqual(len(errors), 2)
        error_texts = "\n".join(errors)
        self.assertIn(
            "Invalid references: ['global_functions: FUNCTION-missing_function']", error_texts
        )
        self.assertIn("Start step 'missing_step' not found.", error_texts)

    def test_validate_project_reports_every_file_it_cannot_read(self):
        """Files that fail to read are all reported together, not just the first."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        with mock_read_from_file(
            {
                os.path.join(TEST_DIR, "topics", "topic_1.yaml"): (
                    "name: Renamed topic\ncontent: c\nexample_queries:\n- q\n"
                    "enabled: true\nactions: a\n"
                ),
                os.path.join(TEST_DIR, "test_suite", "greeting_flow_test.yaml"): (
                    "name: Renamed one\nscenario: s\nchannel: voice\n"
                ),
                os.path.join(TEST_DIR, "test_suite", "webchat_smoke_test.yaml"): (
                    "name: Renamed two\nscenario: s\nchannel: webchat\n"
                ),
            }
        ):
            with self.assertRaises(resource_utils.ProjectReadError) as cm:
                project.validate_project()
        self.assertEqual(len(cm.exception.errors), 3)
        message = str(cm.exception)
        for file_name in ("topic_1.yaml", "greeting_flow_test.yaml", "webchat_smoke_test.yaml"):
            self.assertIn(file_name, message)

    _CONFLICTED_TOPIC = (
        "<<<<<<< HEAD\nname: Topic 1\n=======\nname: Topic one\n>>>>>>> theirs\n"
        "content: c\nexample_queries:\n- q\nenabled: true\n"
    )

    def test_validate_project_reports_merge_conflicts_in_several_files_as_one(self):
        """Conflicts alone are still reported as a merge conflict, naming every file."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        conflicted = [
            os.path.join(TEST_DIR, "topics", "topic_1.yaml"),
            os.path.join(TEST_DIR, "topics", "topic_2.yaml"),
        ]
        with mock_read_from_file({path: self._CONFLICTED_TOPIC for path in conflicted}):
            with self.assertRaises(resource_utils.MergeConflictError) as cm:
                project.validate_project()
        self.assertEqual(sorted(cm.exception.file_paths), sorted(conflicted))

    def test_validate_project_labels_merge_conflicts_among_other_read_errors(self):
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        with mock_read_from_file(
            {
                os.path.join(TEST_DIR, "topics", "topic_1.yaml"): self._CONFLICTED_TOPIC,
                os.path.join(TEST_DIR, "test_suite", "greeting_flow_test.yaml"): (
                    "name: Renamed one\nscenario: s\nchannel: voice\n"
                ),
            }
        ):
            with self.assertRaises(resource_utils.ProjectReadError) as cm:
                project.validate_project()
        self.assertEqual(len(cm.exception.errors), 2)
        conflict_lines = [e for e in cm.exception.errors if e.startswith("Merge conflict: ")]
        self.assertEqual(len(conflict_lines), 1)
        self.assertIn("topic_1.yaml", conflict_lines[0])

    def test_validate_project_lets_an_error_that_isnt_a_read_error_through(self):
        """A bug in the ADK keeps its own type and traceback instead of becoming a read error."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        read = AgentStudioProject.read_local_resource

        def read_with_a_bug_in_topics(self, resource, *args, **kwargs):
            if resource.resource_type is Topic:
                raise TypeError("a bug")
            return read(self, resource, *args, **kwargs)

        with patch.object(AgentStudioProject, "read_local_resource", read_with_a_bug_in_topics):
            with self.assertRaises(TypeError):
                project.validate_project()

    def _validate_edited_copy(
        self,
        edits: dict[str, str],
        parent_pyproject: Optional[str] = None,
        from_parent: bool = False,
    ) -> list[str]:
        """Validate a copy of the test project with lines added after each file's header.

        Function code is checked with ty, which reads the files on disk, so these edit real files
        rather than mocking reads. `parent_pyproject` is written to the folder above the project.
        `from_parent` validates from that folder, with the project's root as a relative path.
        """
        root = _copy_test_project(self)
        if parent_pyproject is not None:
            with open(os.path.join(os.path.dirname(root), "pyproject.toml"), "w") as f:
                f.write(parent_pyproject)
        for rel_path, lines in edits.items():
            path = os.path.join(root, rel_path)
            with open(path, encoding="utf-8") as f:
                header, rest = f.read().split("\n", 1)
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"{header}\n{lines}\n{rest}")
        if from_parent:
            self.addCleanup(os.chdir, os.getcwd())
            os.chdir(os.path.dirname(root))
            root = os.path.basename(root)
        return AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), root).validate_project()

    def test_validate_project_reports_an_import_of_a_missing_helper(self):
        """A merge that drops a helper another function imports only fails at runtime."""
        errors = self._validate_edited_copy(
            {"functions/test_function.py": "from functions.format_date import dropped_helper"}
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(os.path.join("functions", "test_function.py") + ", line", errors[0])
        self.assertIn("dropped_helper", errors[0])

    def test_validate_project_ignores_ty_settings_above_the_project(self):
        """A repository holding many projects can switch rules off for its own ty runs."""
        errors = self._validate_edited_copy(
            {"functions/test_function.py": "from functions.format_date import dropped_helper"},
            parent_pyproject=(
                '[tool.ty.rules]\nimport-not-found = "ignore"\nmissing-module-member = "ignore"\n'
            ),
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("dropped_helper", errors[0])

    def test_validate_project_reports_an_import_of_a_missing_module(self):
        errors = self._validate_edited_copy(
            {"functions/test_function.py": "from functions.deleted_module import something"}
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("functions.deleted_module", errors[0])

    def test_validate_project_reports_a_missing_helper_in_a_flows_functions(self):
        errors = self._validate_edited_copy(
            {
                "flows/test_flow/functions/process_data.py": (
                    "from flows.test_flow.functions.shared_helper import gone"
                )
            }
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("gone", errors[0])

    def test_validate_project_ignores_modules_the_runtime_provides(self):
        """Packages such as plog exist only on the platform, so they can't resolve locally."""
        errors = self._validate_edited_copy(
            {
                "functions/test_function.py": "import plog\nfrom functions.format_date import format_date"
            }
        )
        self.assertEqual(errors, [])

    def test_validate_project_reports_syntax_errors_in_functions_and_steps(self):
        """Errors that parse but don't compile. A parse error already fails reading the file."""
        errors = self._validate_edited_copy(
            {
                "functions/test_function.py": "return None",
                "flows/test_flow/function_steps/process_payment.py": "nonlocal missing",
            }
        )
        self.assertEqual(len(errors), 2, errors)
        text = "\n".join(errors)
        self.assertIn(os.path.join("functions", "test_function.py"), text)
        self.assertIn(os.path.join("function_steps", "process_payment.py"), text)
        self.assertEqual(text.count("Syntax error in function code"), 2)

    def test_validate_project_leaves_function_step_imports_alone(self):
        errors = self._validate_edited_copy(
            {"flows/test_flow/function_steps/process_payment.py": "from functions.gone import x"}
        )
        self.assertEqual(errors, [])

    def _validate_with_ty_result(self, **result) -> list[str]:
        """Validate a copy with a broken import, with ty's run giving this result."""
        ran = subprocess.CompletedProcess(args=[], **{"stdout": "", "stderr": "", **result})
        with patch("poly.utils.ty_check.subprocess.run", return_value=ran):
            return self._validate_edited_copy(
                {"functions/test_function.py": "from functions.gone import x"}
            )

    def test_validate_project_reports_when_ty_fails_and_still_runs_the_other_checks(self):
        failed = subprocess.CompletedProcess(args=[], returncode=2, stdout="", stderr="panic")
        with patch("poly.utils.ty_check.subprocess.run", return_value=failed):
            errors = self._validate_edited_copy(
                {"functions/test_function.py": "from functions.gone import x\nreturn None"}
            )
        self.assertEqual(len(errors), 2, errors)
        self.assertIn("Syntax error in function code", errors[0])
        self.assertIn("Couldn't check imports between functions with ty", errors[1])
        self.assertIn("panic", errors[1])

    def test_validate_project_reports_when_ty_cant_run(self):
        with patch("poly.utils.ty_check.subprocess.run", side_effect=OSError("no ty")):
            errors = self._validate_edited_copy(
                {"functions/test_function.py": "from functions.gone import x"}
            )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("Couldn't check imports between functions with ty: no ty", errors[0])

    def test_validate_project_reports_when_ty_isnt_installed(self):
        """Running a missing ty module exits 1 with no output."""
        with patch("poly.utils.ty_check.find_spec", return_value=None):
            errors = self._validate_edited_copy(
                {"functions/test_function.py": "from functions.gone import x"}
            )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("ty isn't installed", errors[0])

    def test_validate_project_reports_when_ty_finds_problems_but_lists_none(self):
        """ty exits 1 only when it reports something, so exit 1 with nothing means it failed."""
        errors = self._validate_with_ty_result(returncode=1, stdout="", stderr="No module")
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("Couldn't check imports between functions with ty", errors[0])
        self.assertIn("No module", errors[0])

    def test_validate_project_reports_output_from_ty_it_cant_read(self):
        for stdout in ("not json", '{"a": 1}', '[{"check_name": "import-not-found"}]', "[1]"):
            with self.subTest(stdout=stdout):
                errors = self._validate_with_ty_result(returncode=1, stdout=stdout)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("Couldn't check imports between functions with ty", errors[0])

    def test_validate_project_reports_imports_when_ci_sets_a_project_dir(self):
        """GitLab CI sets CI_PROJECT_DIR, which ty would make its paths relative to."""
        with patch.dict(os.environ, {"CI_PROJECT_DIR": tempfile.gettempdir()}):
            errors = self._validate_edited_copy(
                {"functions/test_function.py": "from functions.format_date import dropped_helper"}
            )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("dropped_helper", errors[0])

    def test_validate_project_ignores_user_ty_settings(self):
        config_home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, config_home, ignore_errors=True)
        os.makedirs(os.path.join(config_home, "ty"))
        with open(os.path.join(config_home, "ty", "ty.toml"), "w") as f:
            f.write('[rules]\nimport-not-found = "ignore"\nmissing-module-member = "ignore"\n')
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": config_home, "APPDATA": config_home}):
            errors = self._validate_edited_copy(
                {"functions/test_function.py": "from functions.format_date import dropped_helper"}
            )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("dropped_helper", errors[0])

    def test_validate_project_checks_imports_with_a_relative_root(self):
        errors = self._validate_edited_copy(
            {"functions/test_function.py": "from functions.format_date import dropped_helper"},
            from_parent=True,
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("dropped_helper", errors[0])

    def test_validate_project_reports_a_missing_name_imported_from_the_functions_package(self):
        errors = self._validate_edited_copy(
            {"functions/test_function.py": "from functions import dropped_helper"}
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("dropped_helper", errors[0])

    def test_validate_project_reports_broken_relative_imports(self):
        errors = self._validate_edited_copy(
            {
                "functions/test_function.py": "from . import dropped_helper",
                "flows/test_flow/functions/process_data.py": "from .deleted_module import x",
            }
        )
        text = "\n".join(errors)
        self.assertEqual(len(errors), 2, errors)
        self.assertIn("dropped_helper", text)
        self.assertIn(".deleted_module", text)

    def test_validate_project_resolves_relative_imports_within_a_flow(self):
        """A flow's functions share one folder on the platform, as they do locally."""
        errors = self._validate_edited_copy(
            {
                "flows/test_flow/functions/process_data.py": (
                    "from .shared_helper import shared_helper"
                )
            }
        )
        self.assertEqual(errors, [])

    def test_validate_project_allows_imports_that_may_fail(self):
        """Code that catches a failed import, or imports only for type checkers, expects it."""
        errors = self._validate_edited_copy(
            {
                "functions/test_function.py": (
                    "from typing import TYPE_CHECKING\n"
                    "try:\n"
                    "    from functions.optional_helper import (\n"
                    "        helper,\n"
                    "    )\n"
                    "except ImportError:\n"
                    "    helper = None\n"
                    "if TYPE_CHECKING:\n"
                    "    from functions.typing_only import Thing\n"
                    "import contextlib\n"
                    "with contextlib.suppress(ImportError):\n"
                    "    from functions.suppressed import other"
                )
            }
        )
        self.assertEqual(errors, [])

    def test_validate_project_accepts_an_import_with_an_ignore_comment(self):
        """A per-line comment accepts one import, whether ty or the ADK checks it."""
        errors = self._validate_edited_copy(
            {
                "functions/test_function.py": (
                    "from functions.gone import x  # ty: ignore[import-not-found]\n"
                    "from functions.format_date import dropped  # ty: ignore[missing-module-member]\n"
                    "from functions.gone_too import y  # type: ignore\n"
                    "from functions.gone_also import z  # ty: ignore[unresolved-import]"
                ),
                "flows/test_flow/functions/process_data.py": (
                    "from ..deleted_module import x  # ty: ignore[import-not-found]\n"
                    "from ..also_deleted import w  # ty: ignore[unresolved-import]\n"
                    "from ..format_date import (\n"
                    "    format_date,\n"
                    "    dropped_helper,  # ty: ignore[missing-module-member]\n"
                    "    other_dropped,  # ty: ignore\n"
                    "    also_dropped,\n"
                    ")"
                ),
            }
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("Module `..format_date` has no member `also_dropped`", errors[0])

    def test_validate_project_reports_imports_in_a_try_that_raises_the_import_error_again(self):
        errors = self._validate_edited_copy(
            {
                "functions/test_function.py": (
                    "try:\n    from functions.gone import x\nexcept ImportError:\n    raise"
                )
            }
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("functions.gone", errors[0])

    def test_validate_project_reports_imports_in_a_try_that_doesnt_catch_import_errors(self):
        errors = self._validate_edited_copy(
            {
                "functions/test_function.py": (
                    "try:\n    from functions.gone import x\nexcept ValueError:\n    x = None"
                )
            }
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("functions.gone", errors[0])

    def test_validate_project_resolves_parent_imports_in_a_flow_to_global_functions(self):
        """On the platform a flow's functions sit in functions/<flow id>/, so `..` is functions/."""
        errors = self._validate_edited_copy(
            {"flows/test_flow/functions/process_data.py": "from ..format_date import format_date"}
        )
        self.assertEqual(errors, [])

    def test_validate_project_reports_broken_parent_imports_in_a_flow(self):
        errors = self._validate_edited_copy(
            {
                "flows/test_flow/functions/process_data.py": (
                    "from ..format_date import dropped_helper\nfrom ..deleted_module import x"
                )
            }
        )
        text = "\n".join(errors)
        self.assertEqual(len(errors), 2, errors)
        self.assertIn(os.path.join("flows", "test_flow", "functions", "process_data.py"), text)
        self.assertIn("Module `..format_date` has no member `dropped_helper`", text)
        self.assertIn("Cannot resolve imported module `..deleted_module`", text)

    def _function_code_errors(self, files: dict[str, str]) -> list:
        """ty's errors for a project holding only these files.

        For code the ADK can't load as a project, such as a file that doesn't parse.
        """
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        for rel_path, code in files.items():
            path = os.path.join(root, rel_path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(code)
        return function_code_errors(root)

    def test_function_code_errors_leaves_syntax_to_function_validation(self):
        errors = self._function_code_errors({"functions/broken.py": "def f(:\n    pass\n"})
        self.assertEqual(errors, [])

    def test_function_code_errors_allows_flow_imports_that_pull_writes(self):
        """A flow folder can start with a digit or be a keyword, so the import isn't Python."""
        errors = self._function_code_errors(
            {
                "flows/2fa_flow/functions/helper.py": "X = 1\n",
                "flows/2fa_flow/functions/caller.py": (
                    "from flows.2fa_flow.functions.helper import X\n"
                ),
                "flows/class/functions/helper.py": "X = 1\n",
                "flows/class/functions/caller.py": "import flows.class.functions.helper\n",
            }
        )
        self.assertEqual(errors, [])

    def test_function_code_errors_checks_the_rest_of_a_file_with_a_flow_import_pull_writes(self):
        """The rewritten import doesn't parse, but the file's other imports are still judged."""
        errors = self._function_code_errors(
            {
                "functions/helper.py": "def helper():\n    pass\n",
                "flows/2fa_flow/functions/other.py": "X = 1\n",
                "flows/2fa_flow/functions/caller.py": (
                    "from flows.2fa_flow.functions.other import X\n"
                    "try:\n"
                    "    from functions.optional import y\n"
                    "except ImportError:\n"
                    "    y = None\n"
                    "from ..helper import helper\n"
                    "from ..helper import dropped\n"
                ),
            }
        )
        self.assertEqual(
            [(e.path, e.line) for e in errors], [("flows/2fa_flow/functions/caller.py", 7)]
        )
        self.assertIn("dropped", errors[0].message)

    def test_validate_project_reports_duplicate_entry_names(self):
        """Entries sharing a name are reported, whether new or already on the platform."""
        for names in (["city", "city"], ["customer_name"]):
            with self.subTest(names=names):
                root = _copy_test_project(self)
                _append_yaml_entries(
                    root, ENTITIES_FILE, "entities", [_entity_entry(name) for name in names]
                )
                project = AgentStudioProject.from_dict(PROJECT_DATA, root)

                errors = project.validate_project()

                self.assertIn(f"Duplicate name {names[0]!r}.", errors[0])

    def test_validate_project_reports_names_with_the_same_clean_name(self):
        """Names that differ only in punctuation or spacing count as the same name."""
        root = _copy_test_project(self)
        _append_yaml_entries(
            root,
            ENTITIES_FILE,
            "entities",
            [_entity_entry("My Entity"), _entity_entry("My_Entity")],
        )
        project = AgentStudioProject.from_dict(PROJECT_DATA, root)

        errors = project.validate_project()

        self.assertIn("Duplicate name 'My Entity'.", errors[0])


ENTITIES_FILE = os.path.join("config", "entities.yaml")
VARIANTS_FILE = os.path.join("config", "variant_attributes.yaml")


def _entity_entry(name: str) -> dict:
    """Return a valid entities.yaml entry with the given name."""
    return {"name": name, "description": "A city", "entity_type": "free_text", "config": {}}


def _append_yaml_entries(
    root: str, relative_path: str, top_level_name: str, entries: list[dict]
) -> None:
    """Append entries to a top-level list of a multi-resource YAML file under root."""
    file_path = os.path.join(root, relative_path)
    with open(file_path, encoding="utf-8") as f:
        data = resource_utils.load_yaml(f.read())
    data[top_level_name] = [*data[top_level_name], *entries]
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(resource_utils.dump_yaml(data))


class PullProjectTest(unittest.TestCase):
    """Tests for the pull_project method"""

    def setUp(self):
        """Set up common mocks for pull_project tests"""
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_save_config = patch.object(AgentStudioProject, "save_config").start()
        self.mock_save_imports = patch("poly.utils.save_imports").start()
        self.mock_export_decorators = patch("poly.utils.export_decorators").start()
        # Mock resource.save() calls - patch at instance level since save is called on instances
        self.patched_save = patch.object(Resource, "save")
        self.mock_resource_save = self.patched_save.start()
        # Mock file write operations to prevent test files from being modified
        self.mock_save_to_file = patch.object(Resource, "save_to_file").start()
        # Mock os.remove() to prevent test files from being deleted
        self.mock_os_remove = patch("os.remove").start()

    def tearDown(self):
        """Clean up patches"""
        patch.stopall()

    def test_pull_project_no_changes(self):
        """Test pulling when incoming resources match local resources"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        # Incoming resources are the same as project.resources
        # Use the actual resources from the project to ensure they match
        original_resources = deepcopy(project.resources)
        self.mock_api_handler.pull_resources.return_value = (original_resources, [], {})

        files_with_conflicts, _ = project.pull_project(force=False)
        self.assertEqual(files_with_conflicts, [])
        self.assertEqual(project.resources, original_resources)

    def test_pull_from_the_api_refreshes_the_library(self):
        """A pull that calls the API also loads the region's model lists."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        project.library = None
        self.mock_api_handler.pull_resources.return_value = (deepcopy(project.resources), [], {})
        self.mock_api_handler.get_asr_models.return_value = ASR_RESPONSE
        self.mock_api_handler.get_llm_models.return_value = LLM_RESPONSE

        project.pull_project(force=False)

        self.assertEqual(project.library.region, "us-1")
        self.assertEqual(project.library.get_asr_model_by_id("ASR-1").name, "Deepgram Nova 3")
        self.mock_api_handler.get_llm_models.assert_called_once_with("us-1")

    def test_pull_succeeds_when_the_library_fetch_fails(self):
        """A failing model-list route doesn't stop the pull itself."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        project.library = None
        original_resources = deepcopy(project.resources)
        self.mock_api_handler.pull_resources.return_value = (original_resources, [], {})
        self.mock_api_handler.get_asr_models.side_effect = RuntimeError("list route down")

        with self.assertLogs("poly.project", level="WARNING"):
            files_with_conflicts, _ = project.pull_project(force=False)

        self.assertEqual(files_with_conflicts, [])
        self.assertEqual(project.resources, original_resources)
        self.assertIsNone(project.library)

    def test_pull_from_a_projection_leaves_the_library_alone(self):
        """A pull from a supplied projection makes no list calls."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        project.library = None
        self.mock_api_handler.pull_resources.return_value = (deepcopy(project.resources), [], {})

        project.pull_project(force=False, projection_json={"supplied": True})

        self.assertIsNone(project.library)
        self.mock_api_handler.get_asr_models.assert_not_called()
        self.mock_api_handler.get_llm_models.assert_not_called()

    def test_pull_project_not_loaded_resources_force_save(self):
        """When a resource type was not in the loaded dict, pull incorporates the incoming
        resources via the file-level merge without reporting conflicts.  Prevents spurious
        deletions when new types like variant_attributes are added remotely but weren't in
        the local project dict when it was loaded.
        """
        # Load project with variant_attributes removed from dict (simulates old project)
        project_data = deepcopy(PROJECT_DATA)
        del project_data["resources"]["variant_attributes"]
        del project_data["resources"]["variants"]

        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        # Check _not_loaded_resources is set correctly (resource type was not in dict)
        self.assertIn(VariantAttribute, project._not_loaded_resources)
        # VariantAttribute is in resources but empty (no instances loaded from dict)
        self.assertEqual(project.resources.get(VariantAttribute, {}), {})

        # Simulate pull: incoming has variant_attributes from remote
        full_project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = full_project.resources
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        with mock_read_from_file(
            {os.path.join(TEST_DIR, "config", "variant_attributes.yaml"): "{}\n"}
        ):
            files_with_conflicts, _ = project.pull_project(force=False)

        self.assertEqual(files_with_conflicts, [])
        # Variant attributes are now present in project resources with the correct keys
        self.assertIn(VariantAttribute, project.resources)
        self.assertEqual(
            set(project.resources[VariantAttribute].keys()),
            set(incoming_resources[VariantAttribute].keys()),
        )
        # The resource type is removed from _not_loaded_resources once it has been processed
        self.assertNotIn(VariantAttribute, project._not_loaded_resources)

    def test_pull_project_addition(self):
        """Test pulling when a new resource is added remotely"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        # Add a new topic to incoming resources
        incoming_resources = deepcopy(project.resources)
        new_topic = Topic(
            resource_id="TOPIC-new_topic",
            name="new_topic",
            actions="Use {{fn:test_function}}",
            content="New topic content",
            example_queries=["New query"],
        )
        incoming_resources.setdefault(Topic, {})["TOPIC-new_topic"] = new_topic
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        files_with_conflicts, _ = project.pull_project(force=False)
        self.assertEqual(files_with_conflicts, [])
        # Verify the new resource was saved via save_to_file or save
        self.assertTrue(self.mock_save_to_file.called or self.mock_resource_save.called)
        # Verify new resource is now in project resources
        self.assertIn("TOPIC-new_topic", project.resources.get(Topic, {}))

    def test_pull_project_deletion(self):
        """Test pulling when a resource is deleted remotely"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        # Remove a topic from incoming resources
        incoming_resources = deepcopy(project.resources)
        if Topic in incoming_resources and "TOPIC-Topic 1" in incoming_resources[Topic]:
            del incoming_resources[Topic]["TOPIC-Topic 1"]
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        files_with_conflicts, _ = project.pull_project(force=False)

        self.assertEqual(files_with_conflicts, [])
        # Verify the resource file was removed via os.remove
        self.mock_os_remove.assert_called()
        # Verify resource is no longer in project resources
        self.assertNotIn("TOPIC-Topic 1", project.resources.get(Topic, {}))

    def test_pull_project_modify_1(self):
        """Test pulling when a resource is modified remotely"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        # Modify a function in incoming resources
        incoming_resources = deepcopy(project.resources)
        func_id = "FUNCTION-test_function"
        modified_func = deepcopy(incoming_resources[Function][func_id])
        modified_func.code = 'def test_function(conv: Conversation):\n    """Modified remotely."""\n    return "Modified"\n'
        incoming_resources[Function][func_id] = modified_func
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        files_with_conflicts, _ = project.pull_project(force=False)
        self.assertEqual(files_with_conflicts, [])
        # Verify resource is updated in project resources
        self.assertIn(func_id, project.resources.get(Function, {}))
        self.assertEqual(project.resources[Function][func_id].code, modified_func.code)

    def test_pull_project_modify_conflict(self):
        """Test pulling when a resource is modified both locally and remotely with conflicts"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        original_resources = deepcopy(project.resources)

        # Also change incoming resource
        incoming_resources = deepcopy(original_resources)
        incoming_resources[Function][
            "FUNCTION-test_function"
        ].code = 'def test_function(conv: Conversation):\n    """Modified remotely."""\n    return "Remote change"\n'
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        with mock_read_from_file(
            {
                os.path.join(
                    TEST_DIR, "functions", "test_function.py"
                ): 'from _gen import *  # <AUTO GENERATED>\n\n@func_description(\'A test function for global use.\')\ndef test_function(conv: Conversation):\n    """Modified locally."""\n    return "Local change"\n'
            }
        ):
            files_with_conflicts, _ = project.pull_project(force=False)
        # Should detect merge conflict
        self.assertEqual(
            files_with_conflicts, [os.path.join(TEST_DIR, "functions", "test_function.py")]
        )
        # Resources are now incoming resources
        self.assertEqual(project.resources, incoming_resources)

        # Find the specific call for test_function.py
        test_func_path = os.path.join(TEST_DIR, "functions", "test_function.py")
        test_func_calls = [
            call
            for call in self.mock_save_to_file.call_args_list
            if len(call[0]) >= 2 and call[0][1] == test_func_path
        ]
        # Check that the saved content contains merge conflict
        saved_content = test_func_calls[0][0][0] if test_func_calls else ""
        merged_content = 'from _gen import *  # <AUTO GENERATED>\n\n\n@func_description(\'A test function for global use.\')\ndef test_function(conv: Conversation):\n<<<<<<<\n    """Modified locally."""\n    return "Local change"\n=======\n    """Modified remotely."""\n    return "Remote change"\n>>>>>>>\n'
        self.assertEqual(saved_content, merged_content)

    def test_pull_project_modify_flow_config_conflict(self):
        """Test pulling when a flow config is modified both locally and remotely with conflicts"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        original_resources = deepcopy(project.resources)

        # Modify incoming flow config
        incoming_resources = deepcopy(original_resources)
        flow_config_id = "FLOW_CONFIG-test_flow"
        modified_flow_config = deepcopy(incoming_resources[FlowConfig][flow_config_id])
        modified_flow_config.description = "Modified remotely - new description"
        incoming_resources[FlowConfig][flow_config_id] = modified_flow_config
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        # Mock local file with different changes
        flow_config_path = os.path.join(TEST_DIR, "flows", "test_flow", "flow_config.yaml")
        with mock_read_from_file(
            {
                flow_config_path: "name: test_flow\ndescription: Modified locally - different description\nstart_step: start_step\n"
            }
        ):
            files_with_conflicts, _ = project.pull_project(force=False)
        # Should detect merge conflict
        self.assertEqual(files_with_conflicts, [flow_config_path])
        # Resources are now incoming resources
        self.assertEqual(project.resources, incoming_resources)

        # Find the specific call for flow_config.yaml
        flow_config_calls = [
            call
            for call in self.mock_save_to_file.call_args_list
            if len(call[0]) >= 2 and call[0][1] == flow_config_path
        ]
        # Check that the saved content contains merge conflict
        self.assertGreater(
            len(flow_config_calls), 0, "save_to_file should be called for flow_config.yaml"
        )
        saved_content = flow_config_calls[0][0][0] if flow_config_calls else ""
        # Verify merge conflict markers are present
        self.assertIn("<<<<<<<", saved_content)
        self.assertIn("=======", saved_content)
        self.assertIn(">>>>>>>", saved_content)
        # Verify both versions are in the conflict
        self.assertIn("Modified locally", saved_content)
        self.assertIn("Modified remotely", saved_content)

    def test_pull_project_local_formatting_difference_no_false_conflict(self):
        """Cosmetic formatting differences in the local file should not cause merge conflicts.

        The local file has the same semantic content as the original but with trailing
        whitespace in the description.  The normalisation step (read_local_resource +
        to_pretty) should produce the same string as the canonical original, so when
        the remote modifies the description the merge should apply cleanly.
        """
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        original_resources = deepcopy(project.resources)

        # Remote modifies the description
        incoming_resources = deepcopy(original_resources)
        flow_config_id = "FLOW_CONFIG-test_flow"
        modified_flow_config = deepcopy(incoming_resources[FlowConfig][flow_config_id])
        modified_flow_config.description = "Modified remotely"
        incoming_resources[FlowConfig][flow_config_id] = modified_flow_config
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        flow_config_path = os.path.join(TEST_DIR, "flows", "test_flow", "flow_config.yaml")
        # Local file: same semantic content as original but with trailing whitespace
        local_with_cosmetic_diff = (
            "name: test_flow\n"
            "description: Test flow with advanced step as start   \n"
            "start_step: start_step\n"
        )

        with mock_read_from_file({flow_config_path: local_with_cosmetic_diff}):
            files_with_conflicts, _ = project.pull_project(force=False)

        self.assertEqual(files_with_conflicts, [])
        flow_config_calls = [
            call
            for call in self.mock_save_to_file.call_args_list
            if len(call[0]) >= 2 and call[0][1] == flow_config_path
        ]
        saved_content = flow_config_calls[-1][0][0] if flow_config_calls else ""
        self.assertNotIn("<<<<<<<", saved_content)
        self.assertIn("Modified remotely", saved_content)

    def test_pull_project_modify_no_conflict(self):
        """Test pulling when a resource is modified both locally and remotely without conflicts"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        original_resources = deepcopy(project.resources)

        # Also change incoming resource
        incoming_resources = deepcopy(original_resources)
        incoming_resources[Function][
            "FUNCTION-test_function"
        ].code = 'def test_function(conv: Conversation):\n    """Modified remotely."""\n    return "Remote change"\n'
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        with mock_read_from_file(
            {
                os.path.join(
                    TEST_DIR, "functions", "test_function.py"
                ): 'from _gen import *  # <AUTO GENERATED>\n\ndef added_extra_function():\n    pass\n\n@func_description(\'A test function for global use.\')\ndef test_function(conv: Conversation):\n    """A test function for global use."""\n    return "Hello from global function"\n'
            }
        ):
            files_with_conflicts, _ = project.pull_project(force=False)
        # Should detect no merge conflict
        self.assertEqual(files_with_conflicts, [])
        # Resources are now incoming resources
        self.assertEqual(project.resources, incoming_resources)

        # Find the specific call for test_function.py
        test_func_path = os.path.join(TEST_DIR, "functions", "test_function.py")
        test_func_calls = [
            call
            for call in self.mock_save_to_file.call_args_list
            if len(call[0]) >= 2 and call[0][1] == test_func_path
        ]
        # Check that the saved content contains merged version
        saved_content = test_func_calls[0][0][0] if test_func_calls else ""
        merged_content = 'from _gen import *  # <AUTO GENERATED>\n\n\ndef added_extra_function():\n    pass\n\n@func_description(\'A test function for global use.\')\ndef test_function(conv: Conversation):\n    """Modified remotely."""\n    return "Remote change"\n'
        self.assertEqual(saved_content, merged_content)

    def test_pull_project_force(self):
        """Test pulling with force=True to overwrite local changes"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        original_resources = deepcopy(project.resources)

        # Also change incoming resource
        incoming_resources = deepcopy(original_resources)
        incoming_resources[Function][
            "FUNCTION-test_function"
        ].code = 'def test_function(conv: Conversation):\n    """Modified remotely."""\n    return "Remote change"\n'
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        with mock_read_from_file(
            {
                os.path.join(
                    TEST_DIR, "functions", "test_function.py"
                ): 'from _gen import *  # <AUTO GENERATED>\n\n@func_description(\'A test function for global use.\')\ndef test_function(conv: Conversation):\n    """Modified locally."""\n    return "Local change"\n'
            }
        ):
            files_with_conflicts, _ = project.pull_project(force=True)

        # Should detect no merge conflict
        self.assertEqual(files_with_conflicts, [])
        # Resources are now incoming resources
        self.assertEqual(project.resources, incoming_resources)

    def test_pull_project_added_locally_and_remote_same(self):
        """Test pulling when a resource was added locally and exists remotely"""
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["functions"].pop("FUNCTION-test_function_with_parameters")
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        full_project_resources = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR).resources
        incoming_resources = deepcopy(full_project_resources)

        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})
        files_with_conflicts, _ = project.pull_project(force=False, format=True)
        self.assertEqual(files_with_conflicts, [])
        # Verify resource is updated in project resources
        self.assertIn("FUNCTION-test_function_with_parameters", project.resources.get(Function, {}))

        # Verify it wasn't saved to the file system
        test_func_path = os.path.join(TEST_DIR, "functions", "test_function_with_parameters.py")
        test_func_calls = [
            call
            for call in self.mock_save_to_file.call_args_list
            if len(call[0]) >= 2 and call[0][1] == test_func_path
        ]
        self.assertEqual(test_func_calls, [])

    def test_pull_project_format_runs_ruff_once_for_all_functions(self):
        """A formatted pull formats all its functions in one ruff run, with the same result."""
        incoming_resources = deepcopy(AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR).resources)
        for resource_id in ("FUNCTION-test_function", "FUNCTION-test_function_with_parameters"):
            function = incoming_resources[Function][resource_id]
            function.code += "\nvalues=[1,2 ,3]\n"

        def pull(preformat: bool) -> tuple[dict[str, str], int]:
            self.mock_save_to_file.reset_mock()
            self.mock_api_handler.pull_resources.return_value = (
                deepcopy(incoming_resources),
                [],
                {},
            )
            project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
            with (
                patch.object(resource_utils, "_preformatted", (None, {})),
                patch.object(resource_utils.subprocess, "run", wraps=subprocess.run) as run,
                patch.object(
                    resource_utils,
                    "preformat_with_ruff",
                    wraps=resource_utils.preformat_with_ruff if preformat else lambda codes: None,
                ),
            ):
                project.pull_project(force=False, format=True)
            saved = {
                call.args[1]: call.args[0]
                for call in self.mock_save_to_file.call_args_list
                if call.args[1].startswith(TEST_DIR)
            }
            return saved, run.call_count

        saved_one_at_a_time, runs_one_at_a_time = pull(preformat=False)
        saved_together, runs_together = pull(preformat=True)

        self.assertEqual(saved_together, saved_one_at_a_time)
        self.assertIn("values = [1, 2, 3]", "\n".join(saved_together.values()))
        self.assertEqual(runs_together, 2)
        self.assertGreater(runs_one_at_a_time, 2)

    def test_pull_project_format_skips_functions_unchanged_upstream(self):
        """A formatted pull doesn't run ruff on, or write, functions that didn't change."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)
        topic = next(iter(incoming_resources[Topic].values()))
        topic.content += " Edited remotely."
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        with (
            patch.object(resource_utils, "_preformatted", (None, {})),
            patch.object(resource_utils.subprocess, "run", wraps=subprocess.run) as run,
        ):
            files_with_conflicts, _ = project.pull_project(force=False, format=True)

        self.assertEqual(files_with_conflicts, [])
        self.assertEqual(run.call_count, 0)
        saved_paths = [call.args[1] for call in self.mock_save_to_file.call_args_list]
        self.assertFalse([path for path in saved_paths if path.endswith(".py")], saved_paths)
        self.assertIn(topic.get_path(TEST_DIR), saved_paths)

    def test_pull_project_reads_only_files_changed_upstream(self):
        """A pull reads the local copy only of resources that changed upstream."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)
        function = incoming_resources[Function]["FUNCTION-test_function"]
        function.code += "\nvalues = [1, 2, 3]\n"
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        with patch.object(
            AgentStudioProject,
            "_read_pulled_resource_locally",
            autospec=True,
            side_effect=AgentStudioProject._read_pulled_resource_locally,
        ) as read_locally:
            files_with_conflicts, _ = project.pull_project(force=False)

        self.assertEqual(files_with_conflicts, [])
        read = [call.args[1].resource_id for call in read_locally.call_args_list]
        self.assertEqual(read, ["FUNCTION-test_function"])

    def _topic_renders_during_pull(self, incoming_resources: dict) -> int:
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})
        with patch.object(
            Topic, "to_pretty", autospec=True, side_effect=Topic.to_pretty
        ) as to_pretty:
            files_with_conflicts, _ = project.pull_project(force=False)
        self.assertEqual(files_with_conflicts, [])
        return to_pretty.call_count

    def test_pull_project_skips_resource_types_unchanged_upstream(self):
        """Only the types that changed upstream are rendered and merged."""
        incoming_resources = deepcopy(AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR).resources)
        incoming_resources[Function]["FUNCTION-test_function"].code += "\nvalues = [1, 2, 3]\n"

        self.assertEqual(self._topic_renders_during_pull(incoming_resources), 0)

    def test_pull_project_renders_every_type_when_a_resource_is_renamed(self):
        """A rename can change how other types render, so every type is merged."""
        incoming_resources = deepcopy(AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR).resources)
        function = incoming_resources[Function]["FUNCTION-test_function"]
        incoming_resources[Function]["FUNCTION-test_function"] = dataclasses.replace(
            function, name="renamed_function"
        )

        self.assertGreater(self._topic_renders_during_pull(incoming_resources), 0)

    def test_pull_project_writes_a_new_resource_whose_file_is_empty(self):
        """A resource new upstream is written even when its file has no content."""
        root = _copy_test_project(self)
        project = AgentStudioProject.from_dict(PROJECT_DATA, root)
        incoming_resources = deepcopy(project.resources)
        rules = next(iter(incoming_resources[SettingsRules].values()))
        incoming_resources[SettingsRules] = {
            rules.resource_id: dataclasses.replace(rules, behaviour="")
        }
        del project.resources[SettingsRules]
        os.unlink(rules.get_path(root))  # setUp mocks os.remove
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        files_with_conflicts, _ = project.pull_project(force=False)

        self.assertEqual(files_with_conflicts, [])
        saved = [call.kwargs["resource_name"] for call in self.mock_resource_save.call_args_list]
        self.assertEqual(saved, [rules.name])

    def test_pull_project_added_locally_and_remote_different(self):
        """Test pulling when a resource was added locally and exists remotely"""
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["functions"].pop("FUNCTION-test_function_with_parameters")
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        full_project_resources = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR).resources
        incoming_resources = deepcopy(full_project_resources)
        incoming_resources[Function][
            "FUNCTION-test_function_with_parameters"
        ].code = 'def test_function_with_parameters(conv: Conversation):\n    """Test function with parameters."""\n    return "Test function with parameters"\n'

        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})
        files_with_conflicts, _ = project.pull_project(force=False)
        self.assertEqual(len(files_with_conflicts), 1)

    def test_pull_project_deleted_locally(self):
        """Test pulling when a resource was deleted locally and exists remotely"""
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["topics"]["TOPIC-new-topic"] = {
            "resource_id": "TOPIC-new-topic",
            "name": "new-topic",
            "actions": "Use {{fn:test_function}}",
            "content": "New topic content",
            "example_queries": ["New query"],
            "enabled": True,
        }
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        incoming_resources = deepcopy(project.resources)

        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})
        files_with_conflicts, _ = project.pull_project(force=False)
        self.assertEqual(files_with_conflicts, [])

        # Verify it wasn't saved to the file system
        test_topic_path = os.path.join(TEST_DIR, "topics", "new-topic.yaml")
        test_topic_calls = [
            call
            for call in self.mock_save_to_file.call_args_list
            if len(call[0]) >= 2 and call[0][1] == test_topic_path
        ]
        self.assertEqual(test_topic_calls, [])

    def test_pull_project_resource_moved(self):
        """Test pulling when a resource's file path has changed (e.g., renamed)"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        original_resources = deepcopy(project.resources)
        topic_id = "TOPIC-Topic 1"
        renamed_topic = original_resources[Topic][topic_id]
        # Store original path before renaming
        original_path = renamed_topic.get_path(TEST_DIR)
        # Clear cached property so it recalculates with new name
        if hasattr(renamed_topic, "__dict__"):
            renamed_topic.__dict__.pop("file_path", None)

        # Rename the topic (this changes the file path)
        renamed_topic.name = "renamed_topic"

        self.mock_api_handler.pull_resources.return_value = (original_resources, [], {})

        files_with_conflicts, _ = project.pull_project(force=False)

        self.assertEqual(files_with_conflicts, [])
        # Verify old file would be removed
        self.mock_os_remove.assert_called()
        # Verify it was called with the original path
        remove_calls = [call[0][0] for call in self.mock_os_remove.call_args_list]
        self.assertIn(original_path, remove_calls, "os.remove should be called with original path")
        # Resource should be updated in project
        self.assertEqual(project.resources[Topic][topic_id].name, "renamed_topic")

    def test_pull_project_empty_flow_folder_deletion(self):
        """Test that empty flow folders are deleted after pull"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        original_resources = deepcopy(project.resources)
        self.mock_api_handler.pull_resources.return_value = (original_resources, [], {})

        # Mock os.listdir and os.rmdir to verify empty folder deletion
        empty_flow_path = os.path.join(TEST_DIR, "flows", "test_flow")
        original_listdir = os.listdir
        original_isdir = os.path.isdir

        # Mock flow is now empty
        def mock_listdir(path):
            if path == empty_flow_path:
                return []  # Empty folder
            return original_listdir(path)

        def mock_isdir(path):
            if path == empty_flow_path:
                return True
            return original_isdir(path)

        with (
            patch("os.listdir", side_effect=mock_listdir),
            patch("os.path.isdir", side_effect=mock_isdir),
            patch("os.rmdir") as mock_rmdir,
        ):
            files_with_conflicts, _ = project.pull_project(force=False)

            # Empty flow folder should be deleted
            # _delete_empty_folders is called after pull_project
            self.assertEqual(files_with_conflicts, [])
            # Verify rmdir was called for the empty folder
            mock_rmdir.assert_called()
            # Check that it was called with the empty flow path
            rmdir_calls = [call[0][0] for call in mock_rmdir.call_args_list]
            self.assertTrue(
                any(empty_flow_path in str(call) for call in rmdir_calls),
                f"Expected rmdir to be called for flow folder containing '{empty_flow_path}'",
            )

    def _make_kp_read_mock(self, original_kp_content, local_kp_content):
        """Return a side_effect for Resource.read_from_file that serves keyphrase_boosting.yaml
        with original_kp_content on the first two calls (pre-loop cache build and main-loop
        cache rebuild) and local_kp_content on the third call (post-loop local-file read).
        All other file paths fall through to the real file on disk.
        """
        kp_path = os.path.join(TEST_DIR, "voice", "speech_recognition", "keyphrase_boosting.yaml")
        kp_call_count = [0]

        def side_effect(path, **kwargs):
            if str(path) == kp_path or kp_path in str(path):
                kp_call_count[0] += 1
                if kp_call_count[0] <= 2:
                    return original_kp_content
                return local_kp_content
            with open(str(path), encoding="utf-8") as f:
                return f.read()

        return side_effect

    def test_pull_project_multi_resource_yaml_remote_change_no_local_change(self):
        """Remote modifies a MultiResourceYamlResource entry; local has no changes.

        The file-level 3-way merge should detect no local delta and write the
        incoming content without reporting any conflict.
        """
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)
        incoming_resources[KeyphraseBoosting]["KEYPHRASE_BOOSTING-polyai"].level = "boosted"
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        kp_path = os.path.join(TEST_DIR, "voice", "speech_recognition", "keyphrase_boosting.yaml")
        # dump_yaml format produced by MultiResourceYamlResource.save(save_to_cache=True)
        original_kp_content = (
            "keyphrases:\n"
            "- keyphrase: PolyAI\n"
            "  level: maximum\n"
            "- keyphrase: reservation\n"
            "  level: boosted\n"
            "- keyphrase: check-in\n"
            "  level: default\n"
        )

        MultiResourceYamlResource._file_cache.clear()
        with patch(
            "poly.resources.resource.Resource.read_from_file",
            side_effect=self._make_kp_read_mock(original_kp_content, original_kp_content),
        ):
            files_with_conflicts, _ = project.pull_project(force=False)
        MultiResourceYamlResource._file_cache.clear()

        self.assertEqual(files_with_conflicts, [])
        # save_to_file should be called for keyphrase_boosting.yaml with incoming content
        kp_calls = [
            call
            for call in self.mock_save_to_file.call_args_list
            if len(call[0]) >= 2 and kp_path in str(call[0][1])
        ]
        self.assertGreater(
            len(kp_calls), 0, "save_to_file should be called for keyphrase_boosting.yaml"
        )
        saved_content = kp_calls[-1][0][0]
        self.assertIn("level: boosted", saved_content)
        self.assertNotIn("<<<<<<<", saved_content)

    def test_pull_project_multi_resource_yaml_merge_no_conflict(self):
        """Remote modifies one entry in a MultiResourceYamlResource file while local
        modifies a different entry.  The file-level 3-way merge should apply both
        changes without conflicts.
        """
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)
        # Remote: PolyAI level maximum → boosted
        incoming_resources[KeyphraseBoosting]["KEYPHRASE_BOOSTING-polyai"].level = "boosted"
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        kp_path = os.path.join(TEST_DIR, "voice", "speech_recognition", "keyphrase_boosting.yaml")
        original_kp_content = (
            "keyphrases:\n"
            "- keyphrase: PolyAI\n"
            "  level: maximum\n"
            "- keyphrase: reservation\n"
            "  level: boosted\n"
            "- keyphrase: check-in\n"
            "  level: default\n"
        )
        # Local: reservation level boosted → default (independent change)
        local_kp_content = (
            "keyphrases:\n"
            "- keyphrase: PolyAI\n"
            "  level: maximum\n"
            "- keyphrase: reservation\n"
            "  level: default\n"
            "- keyphrase: check-in\n"
            "  level: default\n"
        )

        MultiResourceYamlResource._file_cache.clear()
        with patch(
            "poly.resources.resource.Resource.read_from_file",
            side_effect=self._make_kp_read_mock(original_kp_content, local_kp_content),
        ):
            files_with_conflicts, _ = project.pull_project(force=False)
        MultiResourceYamlResource._file_cache.clear()

        self.assertEqual(files_with_conflicts, [])
        kp_calls = [
            call
            for call in self.mock_save_to_file.call_args_list
            if len(call[0]) >= 2 and kp_path in str(call[0][1])
        ]
        self.assertGreater(
            len(kp_calls), 0, "save_to_file should be called for keyphrase_boosting.yaml"
        )
        saved_content = kp_calls[-1][0][0]
        # Both the remote change (PolyAI boosted) and the local change (reservation default)
        # must appear in the merged file
        self.assertIn("level: boosted", saved_content)
        self.assertIn("level: default", saved_content)
        self.assertNotIn("<<<<<<<", saved_content)

    def test_pull_project_multi_resource_yaml_conflict(self):
        """Remote and local both modify the same entry in a MultiResourceYamlResource file.

        The file-level 3-way merge should detect the conflict and surface it in
        files_with_conflicts with conflict markers written to the file.
        """
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)
        # Remote: PolyAI level maximum → boosted
        incoming_resources[KeyphraseBoosting]["KEYPHRASE_BOOSTING-polyai"].level = "boosted"
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        kp_path = os.path.join(TEST_DIR, "voice", "speech_recognition", "keyphrase_boosting.yaml")
        original_kp_content = (
            "keyphrases:\n"
            "- keyphrase: PolyAI\n"
            "  level: maximum\n"
            "- keyphrase: reservation\n"
            "  level: boosted\n"
            "- keyphrase: check-in\n"
            "  level: default\n"
        )
        # Local: PolyAI level maximum → default (conflicts with remote "boosted")
        local_kp_content = (
            "keyphrases:\n"
            "  - keyphrase: PolyAI\n"
            "    level: default\n"
            "  - keyphrase: reservation\n"
            "    level: boosted\n"
            "  - keyphrase: check-in\n"
            "    level: default\n"
        )

        MultiResourceYamlResource._file_cache.clear()
        with patch(
            "poly.resources.resource.Resource.read_from_file",
            side_effect=self._make_kp_read_mock(original_kp_content, local_kp_content),
        ):
            files_with_conflicts, _ = project.pull_project(force=False)
        MultiResourceYamlResource._file_cache.clear()

        self.assertIn(kp_path, files_with_conflicts)
        kp_calls = [
            call
            for call in self.mock_save_to_file.call_args_list
            if len(call[0]) >= 2 and kp_path in str(call[0][1])
        ]
        self.assertGreater(
            len(kp_calls), 0, "save_to_file should be called for keyphrase_boosting.yaml"
        )
        saved_content = kp_calls[-1][0][0]
        self.assertIn("<<<<<<<", saved_content)
        self.assertIn("=======", saved_content)
        self.assertIn(">>>>>>>", saved_content)

    def test_pull_project_multi_resource_yaml_force(self):
        """With force=True, MultiResourceYamlResource files are written directly from
        the incoming cache without any 3-way merge.
        """
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)
        # Remote: PolyAI level maximum → boosted
        incoming_resources[KeyphraseBoosting]["KEYPHRASE_BOOSTING-polyai"].level = "boosted"
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        kp_path = os.path.join(TEST_DIR, "voice", "speech_recognition", "keyphrase_boosting.yaml")

        MultiResourceYamlResource._file_cache.clear()
        files_with_conflicts, _ = project.pull_project(force=True)
        MultiResourceYamlResource._file_cache.clear()

        self.assertEqual(files_with_conflicts, [])
        # write_cache_to_file() calls save_to_file for the keyphrase file directly
        kp_calls = [
            call
            for call in self.mock_save_to_file.call_args_list
            if len(call[0]) >= 2 and kp_path in str(call[0][1])
        ]
        self.assertGreater(
            len(kp_calls), 0, "save_to_file should be called for keyphrase_boosting.yaml"
        )
        saved_content = kp_calls[-1][0][0]
        self.assertIn("level: boosted", saved_content)
        self.assertNotIn("<<<<<<<", saved_content)

    def test_pull_project_on_save_callback(self):
        """on_save should be called during pull with correct final progress"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        on_save = MagicMock()
        files_with_conflicts, _ = project.pull_project(on_save=on_save)

        self.assertEqual(files_with_conflicts, [])
        self.assertGreater(on_save.call_count, 0)
        last_call = on_save.call_args_list[-1]
        current, total = last_call[0]
        self.assertEqual(current, total)

    def test_pull_project_no_on_save_does_not_error(self):
        """pull_project without on_save should work without errors"""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        files_with_conflicts, _ = project.pull_project()
        self.assertEqual(files_with_conflicts, [])

    def test_pull_multi_resource_local_normalization_no_false_conflict(self):
        """Local multi-resource files should be normalised through resource classes
        before the three-way merge, so formatting differences don't cause conflicts.

        KeyphraseBoosting lowercases the level field in __init__. If the local file
        has 'level: Boosted' (mixed case), a raw read would differ from the canonical
        'level: boosted', causing a false merge conflict. Reading through the resource
        class normalises this.
        """
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        incoming_resources = deepcopy(project.resources)
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        # Local file has mixed-case level values (not yet normalised)
        local_keyphrases_yaml = (
            "keyphrases:\n"
            "- keyphrase: PolyAI\n"
            "  level: Maximum\n"
            "- keyphrase: reservation\n"
            "  level: Boosted\n"
            "- keyphrase: check-in\n"
            "  level: Default\n"
        )
        keyphrases_yaml_path = os.path.join(
            TEST_DIR, "voice", "speech_recognition", "keyphrase_boosting.yaml"
        )

        with mock_read_from_file({keyphrases_yaml_path: local_keyphrases_yaml}):
            files_with_conflicts, _ = project.pull_project(force=False)

        self.assertEqual(files_with_conflicts, [])


class PullProjectFromEnvTest(unittest.TestCase):
    """Tests for pull_project_from_env when targeting deployment environments.

    These tests verify that pull_project_from_env behaves correctly end-to-end.
    """

    def setUp(self):
        self.mock_get_remote = patch.object(
            AgentStudioProject,
            "get_remote_resources_by_name",
        ).start()
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_save_config = patch.object(AgentStudioProject, "save_config").start()
        self.mock_save_imports = patch("poly.utils.save_imports").start()
        self.mock_export_decorators = patch("poly.utils.export_decorators").start()
        self.mock_resource_save = patch.object(Resource, "save").start()
        self.mock_save_to_file = patch.object(Resource, "save_to_file").start()
        self.mock_os_remove = patch("os.remove").start()

    def tearDown(self):
        patch.stopall()

    # ------------------------------------------------------------------
    # Error handling
    # ------------------------------------------------------------------

    def test_raises_when_no_active_deployment(self):
        """Empty resource map (e.g. live not yet deployed) raises with a clear message."""
        self.mock_get_remote.return_value = ({}, [])
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        with self.assertRaises(ValueError) as ctx:
            project.pull_project_from_env(env="live", format=False)

        self.assertIn("No resources returned from environment 'live'", str(ctx.exception))
        self.mock_get_remote.assert_called_once_with("live")
        self.mock_save_config.assert_not_called()

    def test_raises_for_pre_release_when_not_deployed(self):
        """Same guard applies for pre-release, not just live."""
        self.mock_get_remote.return_value = ({}, [])
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        with self.assertRaises(ValueError) as ctx:
            project.pull_project_from_env(env="pre-release")

        self.assertIn("No resources returned from environment 'pre-release'", str(ctx.exception))

    # ------------------------------------------------------------------
    # Correct env string forwarded
    # ------------------------------------------------------------------

    def test_calls_get_remote_with_correct_env(self):
        """get_remote_resources_by_name is invoked with the exact env string passed in."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_get_remote.return_value = (deepcopy(project.resources), [])

        project.pull_project_from_env(env="pre-release")

        self.mock_get_remote.assert_called_once_with("pre-release")

    # ------------------------------------------------------------------
    # Resource state after a successful pull
    # ------------------------------------------------------------------

    def test_no_changes_produces_no_conflicts(self):
        """Pulling when the deployment matches local resources produces no conflicts."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        original_resources = deepcopy(project.resources)
        incoming_resources = deepcopy(project.resources)
        self.mock_get_remote.return_value = (incoming_resources, [])

        files_with_conflicts = project.pull_project_from_env(env="live")

        self.assertEqual(files_with_conflicts, [])
        # Resources in memory are NOT updated — env pull only writes files
        self.assertEqual(project.resources, original_resources)
        self.mock_save_config.assert_not_called()

    def test_remote_modification_applied_to_disk(self):
        """A resource modified in the deployment snapshot is written to disk."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        original_resources = deepcopy(project.resources)
        incoming_resources = deepcopy(project.resources)
        func_id = "FUNCTION-test_function"
        modified_func = deepcopy(incoming_resources[Function][func_id])
        modified_func.code = 'def test_function(conv: Conversation):\n    """Modified in live."""\n    return "Live"\n'
        incoming_resources[Function][func_id] = modified_func
        self.mock_get_remote.return_value = (incoming_resources, [])

        files_with_conflicts = project.pull_project_from_env(env="live")

        self.assertEqual(files_with_conflicts, [])
        # In-memory resources unchanged; file was written to disk
        self.assertEqual(project.resources, original_resources)
        self.assertTrue(self.mock_save_to_file.called or self.mock_resource_save.called)

    def test_new_remote_resource_written_locally(self):
        """A resource present in the deployment but not locally is written to disk."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)
        new_topic = Topic(
            resource_id="TOPIC-live_only_topic",
            name="live_only_topic",
            actions="Use {{fn:test_function}}",
            content="Topic that only exists in live.",
            example_queries=["live query"],
        )
        incoming_resources.setdefault(Topic, {})["TOPIC-live_only_topic"] = new_topic
        self.mock_get_remote.return_value = (incoming_resources, [])

        files_with_conflicts = project.pull_project_from_env(env="live")

        self.assertEqual(files_with_conflicts, [])
        # In-memory resources unchanged; new resource was written to disk only
        self.assertNotIn("TOPIC-live_only_topic", project.resources.get(Topic, {}))
        self.assertTrue(self.mock_resource_save.called)

    # ------------------------------------------------------------------
    # Force-overwrite semantics (always on for pull_project_from_env)
    # ------------------------------------------------------------------

    def test_local_changes_overwritten_without_conflicts(self):
        """Local modifications are silently overwritten — force is always True."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        original_resources = deepcopy(project.resources)
        incoming_resources = deepcopy(project.resources)
        func_id = "FUNCTION-test_function"
        incoming_resources[Function][
            func_id
        ].code = 'def test_function(conv: Conversation):\n    return "From live"\n'
        self.mock_get_remote.return_value = (incoming_resources, [])

        files_with_conflicts = project.pull_project_from_env(env="pre-release")

        self.assertEqual(files_with_conflicts, [])
        # In-memory resources unchanged; file overwritten on disk
        self.assertEqual(project.resources, original_resources)
        self.assertTrue(self.mock_resource_save.called)

    def test_locally_added_resource_deleted_when_absent_from_deployment(self):
        """A locally-added resource absent from the deployment is deleted."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)
        if Topic in incoming_resources and "TOPIC-Topic 1" in incoming_resources[Topic]:
            del incoming_resources[Topic]["TOPIC-Topic 1"]
        self.mock_get_remote.return_value = (incoming_resources, [])

        files_with_conflicts = project.pull_project_from_env(env="live")

        self.assertEqual(files_with_conflicts, [])
        self.mock_os_remove.assert_called()
        # In-memory resources unchanged; deletion only affects disk
        self.assertIn("TOPIC-Topic 1", project.resources.get(Topic, {}))

    # ------------------------------------------------------------------
    # Side-effects: config + imports saved
    # ------------------------------------------------------------------

    def test_save_config_not_called_and_imports_saved_on_success(self):
        """save_config must NOT be called (env changes are local); save_imports is called."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_get_remote.return_value = (deepcopy(project.resources), [])

        project.pull_project_from_env(env="live")

        self.mock_save_config.assert_not_called()
        self.mock_save_imports.assert_called_once()

    def test_save_config_not_called_when_no_deployment(self):
        """save_config must not be called if the deployment lookup fails."""
        self.mock_get_remote.return_value = ({}, [])
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        with self.assertRaises(ValueError):
            project.pull_project_from_env(env="live")

        self.mock_save_config.assert_not_called()


class GetDeploymentsTest(unittest.TestCase):
    """Tests for AgentStudioProject.get_deployments."""

    def setUp(self):
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_api_handler.get_active_deployments.return_value = {
            "sandbox": {"version": "abc123456xyz", "deployment_id": "dep-1"},
            "live": {"version": "def789012xyz", "deployment_id": "dep-2"},
        }
        self.mock_api_handler.get_deployments.return_value = [
            {"id": "dep-1", "version_hash": "abc123456xyz"},
            {"id": "dep-2", "version_hash": "def789012xyz"},
        ]

    def tearDown(self):
        patch.stopall()

    def test_raises_on_invalid_client_env(self):
        """get_deployments raises ValueError for an unrecognised client_env."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        with self.assertRaises(ValueError) as ctx:
            project.get_deployments(client_env="production")

        self.assertIn("Invalid client environment", str(ctx.exception))

    def test_returns_deployments_and_active_hashes(self):
        """get_deployments returns the deployment list and active env hashes."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        deployments, active_hashes = project.get_deployments(client_env="sandbox")

        self.assertEqual(len(deployments), 2)
        self.assertEqual(active_hashes["sandbox"], "abc123456xyz")
        self.assertEqual(active_hashes["live"], "def789012xyz")

    def test_passes_client_env_to_api(self):
        """get_deployments forwards client_env to the API handler."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        project.get_deployments(client_env="live")

        self.mock_api_handler.get_deployments.assert_called_once()
        call_kwargs = self.mock_api_handler.get_deployments.call_args[1]
        self.assertEqual(call_kwargs["client_env"], "live")

    def test_accepts_all_valid_environments(self):
        """get_deployments accepts sandbox, pre-release, and live without raising."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        for env in ("sandbox", "pre-release", "live"):
            with self.subTest(env=env):
                project.get_deployments(client_env=env)  # should not raise


class RevertChangesTest(unittest.TestCase):
    """Tests for AgentStudioProject.revert_changes."""

    def setUp(self):
        patch.object(Resource, "save_to_file").start()

    def tearDown(self):
        patch.stopall()

    def test_revert_all_returns_all_resource_paths(self):
        """revert_changes with no files reverts all resources and returns their paths."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        expected_count = len(project.all_resources)

        reverted = project.revert_changes()

        self.assertEqual(len(reverted), expected_count)
        for path in reverted:
            self.assertIsInstance(path, str)

    def test_revert_specific_file_only_reverts_that_file(self):
        """revert_changes with a specific file only reverts that file."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        target = project.all_resources[0].get_path(project.root_path)

        reverted = project.revert_changes(file_paths=[target])

        self.assertEqual(reverted, [target])

    def test_revert_unknown_file_reverts_nothing(self):
        """revert_changes with a path that matches no resource returns an empty list."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        reverted = project.revert_changes(file_paths=["/nonexistent/path/file.yaml"])

        self.assertEqual(reverted, [])


def _copy_test_project(test_case: unittest.TestCase) -> str:
    """Copy the test project into a temp dir removed after the test, and return its root."""
    tmp_dir = tempfile.mkdtemp()
    test_case.addCleanup(shutil.rmtree, tmp_dir)
    root = os.path.join(tmp_dir, "test_project")
    shutil.copytree(TEST_DIR, root)
    return root


def _read_tree(root: str) -> dict[str, bytes]:
    """Return {relative path: bytes} for every file under root."""
    contents = {}
    for dir_path, _, file_names in os.walk(root):
        for file_name in file_names:
            path = os.path.join(dir_path, file_name)
            with open(path, "rb") as f:
                contents[os.path.relpath(path, root)] = f.read()
    return contents


class RevertChangesOnDiskTest(unittest.TestCase):
    """revert_changes against a real copy of the test project."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()
        self.addCleanup(MultiResourceYamlResource._file_cache.clear)
        self.root = _copy_test_project(self)
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), self.root)
        self.sms_file = os.path.join(self.root, "config", "sms_templates.yaml")
        self.entities_file = os.path.join(self.root, "config", "entities.yaml")
        # Revert once so every file is in the form revert writes
        self.project.revert_changes()
        self.clean_tree = _read_tree(self.root)

    def _replace_in_file(self, path: str, old: str, new: str) -> None:
        with open(path, encoding="utf-8") as f:
            contents = f.read()
        self.assertIn(old, contents)
        with open(path, "w", encoding="utf-8") as f:
            f.write(contents.replace(old, new, 1))

    def test_revert_all_restores_modified_multi_resource_file(self):
        """Every file is back to its reverted bytes, including the locally edited one."""
        self._replace_in_file(self.sms_file, "This is a test template", "Edited locally")

        self.project.revert_changes()

        self.assertEqual(_read_tree(self.root), self.clean_tree)

    def test_revert_one_file_leaves_other_edits_alone(self):
        """Reverting the SMS templates leaves a local edit in another multi-resource file."""
        self._replace_in_file(self.sms_file, "This is a test template", "Edited locally")
        self._replace_in_file(self.entities_file, "customer_name", "customer_full_name")
        entities_edited = _read_tree(self.root)[os.path.relpath(self.entities_file, self.root)]
        sms_paths = [
            resource.get_path(self.root)
            for resource in self.project.resources[SMSTemplate].values()
        ]

        self.project.revert_changes(file_paths=sms_paths)

        tree = _read_tree(self.root)
        sms_rel = os.path.relpath(self.sms_file, self.root)
        entities_rel = os.path.relpath(self.entities_file, self.root)
        self.assertEqual(tree[sms_rel], self.clean_tree[sms_rel])
        self.assertEqual(tree[entities_rel], entities_edited)

    def test_revert_writes_each_multi_resource_file_once(self):
        """Entries sharing a file are batched into a single write of that file."""
        multi_resource_files = {
            _parse_multi_resource_path(resource.get_path(self.root))[0]
            for resource in self.project.all_resources
            if isinstance(resource, MultiResourceYamlResource)
        }
        self.assertIn(self.sms_file, multi_resource_files)

        with patch.object(Resource, "save_to_file", wraps=Resource.save_to_file) as save_spy:
            self.project.revert_changes()

        written = [call.args[1] for call in save_spy.call_args_list]
        for path in multi_resource_files:
            self.assertEqual(written.count(path), 1, path)


class FormatFilesOnDiskTest(unittest.TestCase):
    """format_files against a real copy of the test project."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()
        self.addCleanup(MultiResourceYamlResource._file_cache.clear)
        self.root = _copy_test_project(self)
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), self.root)
        self.function_files = [
            os.path.join(self.root, "functions", f"{name}.py")
            for name in ("end_function", "format_date", "validate_email")
        ]
        for path in self.function_files:
            with open(path, "a", encoding="utf-8") as f:
                f.write("\nvalues=[1,2 ,3]\n")

    def _read(self, path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_format_rewrites_every_function_file(self):
        affected, errors = self.project.format_files(self.function_files)

        self.assertEqual(errors, [])
        self.assertCountEqual(affected, self.function_files)
        for path in self.function_files:
            self.assertIn("values = [1, 2, 3]", self._read(path), path)

    def test_format_runs_ruff_twice_for_all_function_files(self):
        with (
            patch.object(resource_utils, "_preformatted", (None, {})),
            patch.object(resource_utils.subprocess, "run", wraps=subprocess.run) as run,
        ):
            self.project.format_files(self.function_files)

        self.assertEqual(run.call_count, 2)

    def test_format_check_reports_without_writing(self):
        before = {path: self._read(path) for path in self.function_files}

        affected, errors = self.project.format_files(self.function_files, check_only=True)

        self.assertEqual(errors, [])
        self.assertCountEqual(affected, self.function_files)
        self.assertEqual({path: self._read(path) for path in self.function_files}, before)


class GetRemoteResourcesByNameLocalTest(unittest.TestCase):
    """Tests for the 'local' resolution mode of get_remote_resources_by_name."""

    def setUp(self):
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_api_handler.get_deployments.return_value = [
            {"id": "dep-1", "version_hash": "abc123456xyz"},
        ]
        self.mock_api_handler.get_active_deployments.return_value = {}

    def tearDown(self):
        patch.stopall()

    def test_diff_against_a_name_that_matches_nothing_raises(self):
        """A name that resolves to no resources is an error, not an empty diff."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        with patch.object(
            AgentStudioProject,
            "get_remote_resources_by_name",
            side_effect=[({}, []), (project.resources, [])],
        ):
            with self.assertRaises(ValueError) as ctx:
                project.diff_remote_named_versions(before_name="typo", after_name="local")

        self.assertIn("named 'typo' was found", str(ctx.exception))

    def test_local_returns_local_resources(self):
        """'local' should resolve to the current local filesystem state."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        result, slim_resources = project.get_remote_resources_by_name("local")

        self.assertIsInstance(result, dict)
        self.assertGreater(len(result), 0)
        self.assertEqual(slim_resources, project.slim_resources)

    def test_local_resources_match_project_resources(self):
        """Resources returned for 'local' should have the same resource types as project.resources."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        result, _ = project.get_remote_resources_by_name("local")

        self.assertEqual(set(result.keys()), set(project.resources.keys()))

    def test_every_resolution_mode_returns_a_resources_and_slim_pair(self):
        """The return shape has to be the same whichever name resolves.

        Callers unpack two values, so a branch of this method that returns a bare
        resource map raises far from the cause - and the branch path is the one that
        no other test exercises.
        """
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api_handler.get_branches.return_value = {"dev": {"branchId": "BRANCH-1"}}
        self.mock_api_handler.pull_deployment_resources.return_value = ({}, [])
        self.mock_api_handler.get_active_deployments.return_value = {
            "sandbox": {"deployment_id": "dep-1"}
        }

        with patch("poly.project.AgentStudioInterface") as mock_interface:
            mock_interface.return_value.pull_resources.return_value = ({}, [], {})
            for name in ("sandbox", "dev", "abc123456", "local", "nothing-matches-this"):
                with self.subTest(name=name):
                    resources, slim_resources = project.get_remote_resources_by_name(name)
                    self.assertIsInstance(resources, dict)
                    self.assertIsInstance(slim_resources, list)

    def test_hash_lookup_tolerates_none_version_hash(self):
        """A deployment record with version_hash=None should not raise TypeError during hash lookup."""
        self.mock_api_handler.get_deployments.return_value = [
            {"id": "dep-1", "version_hash": None},
            {"id": "dep-2", "version_hash": "abc123456xyz"},
        ]
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        # Should not raise — the None entry is skipped, abc123456 is found and used
        project.get_remote_resources_by_name("abc123456")


class DocsTest(unittest.TestCase):
    """Tests for the docs module"""

    def test_load_docs(self):
        """Test loading a docs file"""
        AgentStudioProject.load_docs("docs")


class GetUpdatedSubresourcesTest(unittest.TestCase):
    """A new resource's update-only sub-resources (e.g. TestCase assertions/tags)
    must be forwarded on create, not just `new` ones."""

    @staticmethod
    def _new_test_case() -> TestCase:
        rid = "TEST-greeting_flow"
        return TestCase(
            resource_id=rid,
            name="Greeting flow test",
            scenario="Ask for help with booking.",
            channel="chat.polyai",
            language="en-GB",
            assertions=TestCaseAssertion(
                resource_id=rid,
                name="assertions",
                prompts=["The agent offers to help with booking"],
                function_calls=[],
            ),
            tags=TestCaseTags(resource_id=rid, name="tags", tags=["booking"]),
        )

    def test_new_test_case_emits_assertions_and_tags(self):
        test_case = self._new_test_case()

        change_set = AgentStudioProject._get_updated_subresources(
            new_resources={TestCase: {test_case.resource_id: test_case}},
            updated_resources={},
            original_resources={},
        )

        # The assertions/tags of a brand-new case must be emitted as updates
        # (set_test_case_assertions / set_test_case_tags), not silently dropped.
        self.assertIn(TestCaseAssertion, change_set.updated)
        self.assertIn(test_case.resource_id, change_set.updated[TestCaseAssertion])
        self.assertEqual(
            change_set.updated[TestCaseAssertion][test_case.resource_id].prompts,
            ["The agent offers to help with booking"],
        )
        self.assertIn(TestCaseTags, change_set.updated)
        self.assertEqual(
            change_set.updated[TestCaseTags][test_case.resource_id].tags,
            ["booking"],
        )


class ResolveTestsTest(unittest.TestCase):
    """Tests for AgentStudioProject.resolve_tests."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

    def test_default_returns_all_tests(self):
        """No filters returns all test cases."""
        result = self.project.resolve_tests()
        self.assertEqual(len(result), 2)
        names = {t.name for t in result}
        self.assertEqual(names, {"Greeting flow test", "Webchat smoke test"})

    def test_filter_by_single_tag(self):
        """Filtering by a tag only present on one test returns that test."""
        result = self.project.resolve_tests(tags=["booking"])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].name, "Greeting flow test")

    def test_filter_by_shared_tag(self):
        """Filtering by a tag shared across tests returns all matching tests."""
        result = self.project.resolve_tests(tags=["smoke"])
        self.assertEqual(len(result), 2)

    def test_filter_by_multiple_tags_is_or(self):
        """Passing multiple tags matches tests that have any of them."""
        result = self.project.resolve_tests(tags=["booking", "smoke"])
        self.assertEqual(len(result), 2)

    def test_filter_by_file_path(self):
        """Filtering by file_path matches the test with that path."""
        target = self.project.resolve_tests()[0]
        result = self.project.resolve_tests(files=[target.file_path])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].resource_id, target.resource_id)

    def test_filter_by_bare_file_name(self):
        """A file name without the test_suite/ prefix, with or without .yaml, matches."""
        for name in ["greeting_flow_test.yaml", "greeting_flow_test"]:
            with self.subTest(name=name):
                result = self.project.resolve_tests(files=[name])
                self.assertEqual([t.name for t in result], ["Greeting flow test"])

    def test_filter_by_relative_and_absolute_path(self):
        """A ./-prefixed path and an absolute path inside the project both match."""
        absolute = os.path.join(TEST_DIR, "test_suite", "greeting_flow_test.yaml")
        for path in ["./test_suite/greeting_flow_test.yaml", absolute]:
            with self.subTest(path=path):
                result = self.project.resolve_tests(files=[path])
                self.assertEqual([t.name for t in result], ["Greeting flow test"])

    def test_filter_by_glob(self):
        """A glob matches every test whose file name fits it."""
        result = self.project.resolve_tests(files=["*_test.yaml"])
        self.assertEqual(len(result), 2)

    def test_file_in_another_directory_does_not_match(self):
        """A path with the right file name under the wrong directory matches nothing."""
        with self.assertRaises(ValueError):
            self.project.resolve_tests(files=["other/greeting_flow_test.yaml"])

    def test_partly_unmatched_files_raise(self):
        """If any requested file matches no test, the error names it."""
        with self.assertRaisesRegex(ValueError, "no_such_test.yaml"):
            self.project.resolve_tests(files=["greeting_flow_test.yaml", "no_such_test.yaml"])

    def test_partly_unmatched_tags_raise(self):
        """If any requested tag matches no test, the error names it."""
        with self.assertRaisesRegex(ValueError, "nonexistent"):
            self.project.resolve_tests(tags=["booking", "nonexistent"])

    def test_unmatched_tag_raises(self):
        """A tag that matches nothing raises ValueError."""
        with self.assertRaises(ValueError, msg="No tests found"):
            self.project.resolve_tests(tags=["nonexistent"])

    def test_unmatched_file_raises(self):
        """A file path that matches nothing raises ValueError."""
        with self.assertRaises(ValueError, msg="No tests found"):
            self.project.resolve_tests(files=["no_such_test.yaml"])


class RefreshLibraryTest(unittest.TestCase):
    """Tests for AgentStudioProject.refresh_library: when the project refetches its library."""

    def setUp(self):
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_api_handler.get_asr_models.return_value = ASR_RESPONSE
        self.mock_api_handler.get_llm_models.return_value = LLM_RESPONSE
        self.mock_asr = self.mock_api_handler.get_asr_models
        self.mock_llm = self.mock_api_handler.get_llm_models
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.project.library = None

    def tearDown(self):
        patch.stopall()

    def _set_library_age(self, age: timedelta) -> None:
        library = make_library(self.project.region)
        library.last_refreshed = datetime.now(UTC) - age
        self.project.library = library

    def test_missing_library_is_fetched_for_the_project_region(self):
        """With no library loaded, the project fetches its region's lists through its handler."""
        library = self.project.refresh_library()

        self.assertIs(self.project.library, library)
        self.mock_asr.assert_called_once_with(self.project.region)
        self.assertEqual(len(library.asr_models), len(ASR_RESPONSE))

    def test_recent_library_is_not_refetched(self):
        """A library refreshed less than a day ago is reused without calling the API."""
        self._set_library_age(timedelta(hours=23))
        current = self.project.library

        self.assertIs(self.project.refresh_library(), current)
        self.mock_asr.assert_not_called()
        self.mock_llm.assert_not_called()

    def test_day_old_library_is_refetched(self):
        """A library older than a day is replaced with fresh lists."""
        self._set_library_age(timedelta(days=1, minutes=1))

        library = self.project.refresh_library()

        self.mock_asr.assert_called_once_with(self.project.region)
        self.assertFalse(library.is_stale)

    def test_force_refresh_refetches_a_recent_library(self):
        """force_refresh fetches the lists even when the library is fresh."""
        self._set_library_age(timedelta(minutes=5))

        self.project.refresh_library(force_refresh=True)

        self.mock_asr.assert_called_once()
        self.mock_llm.assert_called_once()

    def test_failed_refresh_keeps_the_old_library_and_warns(self):
        """When a due refresh fails, the stale library is kept and a warning is logged."""
        self._set_library_age(timedelta(days=2))
        stale = self.project.library
        self.mock_asr.side_effect = RuntimeError("list route down")

        with self.assertLogs("poly.project", level="WARNING") as logs:
            library = self.project.refresh_library()

        self.assertIs(library, stale)
        self.assertIs(self.project.library, stale)
        self.assertIn("list route down", logs.output[0])

    def test_failed_first_fetch_leaves_no_library(self):
        """With nothing saved, a failed fetch leaves the project without a library."""
        self.mock_llm.side_effect = RuntimeError("list route down")

        with self.assertLogs("poly.project", level="WARNING"):
            self.assertIsNone(self.project.refresh_library())

    def test_failed_forced_refresh_raises(self):
        """A forced refresh reports the failure instead of keeping the old library."""
        self._set_library_age(timedelta(minutes=5))
        self.mock_asr.side_effect = RuntimeError("list route down")

        with self.assertRaisesRegex(RuntimeError, "list route down"):
            self.project.refresh_library(force_refresh=True)

    def test_test_project_loads_the_test_library(self):
        """The fixture project picks up the test library, so its files can use model names."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        self.assertIsNotNone(project.library)
        self.assertFalse(project.library.is_stale)
        self.assertEqual(
            project.library.get_llm_model_by_name("PolyAI Raven 3.5").provider_model_id,
            "polywhirl-3-5",
        )

    def test_saved_library_is_loaded_with_the_project(self):
        """A project loaded after a refresh picks up the saved library for its region."""
        self.project.refresh_library()

        reloaded = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

        self.assertEqual(reloaded.library, self.project.library)


class ValidateEndToEndVoiceModelTest(unittest.TestCase):
    """validate_resources gives asr_settings.yaml the voice language model to check against."""

    def _project(self) -> AgentStudioProject:
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        return AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), root)

    def _resources(self, voice_model_id: str) -> dict:
        asr = AsrSettings(resource_id="asr_settings", name="asr_settings", speech_end_delay_ms=800)
        voice_llm = VoiceLLMSettings(
            resource_id="voice_llm_settings", name="voice_llm_settings", model_id=voice_model_id
        )
        return {
            AsrSettings: {"asr_settings": asr},
            VoiceLLMSettings: {"voice_llm_settings": voice_llm},
        }

    def test_end_to_end_voice_model_refuses_asr_settings(self):
        """A speech end delay alongside an end-to-end voice model is reported."""
        errors = self._project().validate_resources(
            self._resources("MODEL-2"), resource_mappings=[], library=make_library()
        )

        self.assertEqual(len(errors), 1)
        self.assertIn("speech_end_delay_ms doesn't apply", errors[0])
        self.assertIn("asr_settings.yaml", errors[0])

    def test_traditional_voice_model_allows_asr_settings(self):
        """With a voice model that isn't end to end, the same settings are valid."""
        errors = self._project().validate_resources(
            self._resources("MODEL-1"), resource_mappings=[], library=make_library()
        )

        self.assertEqual(errors, [])


class FetchProjectTest(unittest.TestCase):
    """Tests for the fetch_project method."""

    def setUp(self):
        """Set up common mocks — only api_handler and save_config, no file I/O mocks."""
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_save_config = patch.object(AgentStudioProject, "save_config").start()

    def tearDown(self):
        patch.stopall()

    def test_fetch_without_branch_updates_resources_and_returns_them(self):
        """fetch_project() without a branch fetches remote state and returns projection."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        expected_resources = deepcopy(project.resources)
        expected_projection = {"some": "projection"}
        self.mock_api_handler.pull_resources.return_value = (
            expected_resources,
            [],
            expected_projection,
        )
        self.mock_api_handler.branch_id = "remote-branch-id"

        projection = project.fetch_project()

        self.assertEqual(projection, expected_projection)
        self.assertEqual(project.resources, expected_resources)
        self.assertEqual(project._not_loaded_resources, [])
        self.mock_api_handler.pull_resources.assert_called_once_with(projection_json=None)

    def test_fetch_without_branch_updates_branch_id_from_api(self):
        """When no projection_json, branch_id should be updated from api_handler."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api_handler.pull_resources.return_value = (
            deepcopy(project.resources),
            [],
            {},
        )
        self.mock_api_handler.branch_id = "api-branch-42"

        project.fetch_project()

        self.assertEqual(project.branch_id, "api-branch-42")

    def test_fetch_with_valid_branch_switches_branch_then_fetches(self):
        """fetch_project(branch_name=...) switches to that branch before pulling."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api_handler.get_branches.return_value = {
            "main": {"branchId": "branch-1"},
            "dev": {"branchId": "branch-2"},
        }
        self.mock_api_handler.pull_resources.return_value = (
            deepcopy(project.resources),
            [],
            {},
        )
        self.mock_api_handler.branch_id = "branch-2"

        project.fetch_project(branch_name="dev")

        self.mock_api_handler.get_branches.assert_called_once()
        self.mock_api_handler.switch_branch.assert_called_once_with("branch-2")
        self.assertEqual(project.branch_id, "branch-2")

    def test_fetch_with_nonexistent_branch_raises_value_error(self):
        """fetch_project raises ValueError when the branch does not exist."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api_handler.get_branches.return_value = {"main": {"branchId": "branch-1"}}

        with self.assertRaises(ValueError, msg="Branch 'no-such-branch' does not exist."):
            project.fetch_project(branch_name="no-such-branch")

        self.mock_api_handler.pull_resources.assert_not_called()

    def test_fetch_with_projection_json_does_not_update_branch_id_from_api(self):
        """When projection_json is provided, branch_id should NOT be overwritten from API."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        original_branch_id = project.branch_id
        self.mock_api_handler.pull_resources.return_value = (
            deepcopy(project.resources),
            [],
            {"cached": True},
        )
        self.mock_api_handler.branch_id = "should-not-be-used"

        project.fetch_project(projection_json={"cached": "projection"})

        self.assertEqual(project.branch_id, original_branch_id)
        self.mock_api_handler.pull_resources.assert_called_once_with(
            projection_json={"cached": "projection"}
        )

    def test_fetch_calls_save_config(self):
        """fetch_project always calls save_config to persist the status file."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api_handler.pull_resources.return_value = (
            deepcopy(project.resources),
            [],
            {},
        )
        self.mock_api_handler.branch_id = "b"

        project.fetch_project()

        self.mock_save_config.assert_called_once()

    def test_fetch_does_not_write_resource_files(self):
        """fetch_project must not call Resource.save() — it only updates in-memory state."""
        mock_resource_save = patch.object(Resource, "save").start()
        mock_save_to_file = patch.object(Resource, "save_to_file").start()

        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api_handler.pull_resources.return_value = (
            deepcopy(project.resources),
            [],
            {},
        )
        self.mock_api_handler.branch_id = "b"

        project.fetch_project()

        mock_resource_save.assert_not_called()
        mock_save_to_file.assert_not_called()

    def test_fetch_updates_file_structure_info(self):
        """fetch_project should recompute file_structure_info from the new resources."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        new_resources = deepcopy(project.resources)
        self.mock_api_handler.pull_resources.return_value = (new_resources, [], {})
        self.mock_api_handler.branch_id = "b"

        project.fetch_project()

        expected_info = project.compute_file_structure_info(new_resources)
        self.assertEqual(project.file_structure_info, expected_info)

    def test_fetch_with_branch_sets_branch_id_before_api_override(self):
        """When both branch_name and no projection_json, branch_id ends up as api value."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api_handler.get_branches.return_value = {"staging": {"branchId": "staging-id"}}
        self.mock_api_handler.pull_resources.return_value = (
            deepcopy(project.resources),
            [],
            {},
        )
        # After pull, the api_handler.branch_id may differ from the branch dict value
        self.mock_api_handler.branch_id = "staging-id"

        project.fetch_project(branch_name="staging")

        # Since projection_json is None, branch_id is set from api_handler.branch_id
        self.assertEqual(project.branch_id, "staging-id")


class SwitchBranchTest(unittest.TestCase):
    """Tests for switch_branch, including keeping local files and creating missing branches."""

    BRANCHES = {
        "main": {"branchId": "main", "parentBranchId": None},
        "feature-a": {"branchId": "id-a", "parentBranchId": "main"},
    }

    def setUp(self):
        self.mock_api = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        patch.object(AgentStudioProject, "save_config").start()
        self.mock_get_diffs = patch.object(
            AgentStudioProject, "get_diffs", return_value={"topics/a.yaml": "changed"}
        ).start()
        self.mock_pull = patch.object(
            AgentStudioProject, "pull_project", return_value=([], {"pulled": True})
        ).start()

        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.project.branch_id = "main"
        self.project._deployment_mode = DeploymentMode.RELEASES_BRANCHES
        self.mock_api.get_branches.return_value = deepcopy(self.BRANCHES)
        self.mock_api.switch_branch.return_value = True
        self.mock_api.create_branch.return_value = "id-new"
        self.mock_api.pull_resources.return_value = (
            deepcopy(self.project.resources),
            [],
            {"fetched": True},
        )

    def tearDown(self):
        patch.stopall()

    def test_switch_with_local_changes_is_refused(self):
        with self.assertRaisesRegex(ValueError, "uncommitted changes"):
            self.project.switch_branch("feature-a")

        self.mock_api.switch_branch.assert_not_called()

    def test_keep_files_switches_with_local_changes_and_does_not_pull(self):
        self.mock_api.branch_id = "id-a"

        ok, projection = self.project.switch_branch("feature-a", keep_files=True)

        self.assertTrue(ok)
        self.assertEqual(projection, {"fetched": True})
        self.assertEqual(self.project.branch_id, "id-a")
        self.mock_api.switch_branch.assert_called_once_with("id-a")
        self.mock_pull.assert_not_called()

    def test_missing_branch_without_create_raises(self):
        with self.assertRaisesRegex(ValueError, "does not exist"):
            self.project.switch_branch("feature-b", keep_files=True)

        self.mock_api.create_branch.assert_not_called()

    def test_create_makes_missing_branch_from_current_branch(self):
        self.mock_api.branch_id = "id-new"

        ok, _ = self.project.switch_branch("feature-b", create=True, keep_files=True)

        self.assertTrue(ok)
        self.mock_api.create_branch.assert_called_once_with("feature-b", "main")
        self.mock_api.switch_branch.assert_not_called()
        self.assertEqual(self.project.branch_id, "id-new")
        self.mock_pull.assert_not_called()

    def test_create_from_source_branch(self):
        self.mock_api.branch_id = "id-new"

        self.project.switch_branch(
            "feature-b", create=True, keep_files=True, source_branch_name="feature-a"
        )

        self.mock_api.create_branch.assert_called_once_with("feature-b", "id-a")
        self.mock_pull.assert_not_called()

    def test_create_switches_to_existing_branch_without_creating(self):
        self.mock_get_diffs.return_value = {}

        ok, projection = self.project.switch_branch("feature-a", create=True)

        self.assertTrue(ok)
        self.assertEqual(projection, {"pulled": True})
        self.mock_api.create_branch.assert_not_called()
        self.mock_api.switch_branch.assert_called_once_with("id-a")

    def test_keep_files_cannot_be_combined_with_force(self):
        with self.assertRaisesRegex(ValueError, "--keep-files cannot be combined"):
            self.project.switch_branch("feature-a", keep_files=True, force=True)

    def test_from_requires_create(self):
        with self.assertRaisesRegex(ValueError, "--from requires --create"):
            self.project.switch_branch("feature-a", source_branch_name="main")


class UpdatePulledResourcesDeleteAbsentTypesTest(unittest.TestCase):
    """Tests that _update_pulled_resources and _update_multi_resource_yaml_resources
    delete local resources when their entire resource type is absent from incoming."""

    def setUp(self):
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_save_config = patch.object(AgentStudioProject, "save_config").start()
        self.mock_save_imports = patch("poly.utils.save_imports").start()
        self.mock_export_decorators = patch("poly.utils.export_decorators").start()
        self.mock_resource_save = patch.object(Resource, "save").start()
        self.mock_save_to_file = patch.object(Resource, "save_to_file").start()
        self.mock_os_remove = patch("os.remove").start()

    def tearDown(self):
        patch.stopall()

    def test_absent_non_multi_resource_type_deleted_on_pull(self):
        """When incoming_resources omits an entire non-multi resource type (e.g. Topic),
        all local files for that type should be deleted."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)

        # Record the topic paths that exist locally before removal
        topic_paths = [res.get_path(TEST_DIR) for res in incoming_resources[Topic].values()]
        self.assertGreater(len(topic_paths), 0)

        # Remove Topics entirely from incoming — simulates remote having deleted all topics
        del incoming_resources[Topic]
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        files_with_conflicts, _ = project.pull_project(force=False)

        self.assertEqual(files_with_conflicts, [])
        # Verify delete_resource was called (via os.remove) for each topic file
        removed_paths = [call[0][0] for call in self.mock_os_remove.call_args_list]
        for path in topic_paths:
            self.assertIn(
                path,
                removed_paths,
                f"Expected {path} to be deleted when Topic type is absent from incoming",
            )

    def test_absent_multi_resource_type_deleted_on_pull(self):
        """When incoming_resources omits an entire MultiResourceYamlResource type
        (e.g. Entity), delete_resource should be called for each local resource
        of that type."""
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)

        # Record entity paths before removal
        entity_paths = {res.get_path(TEST_DIR) for res in incoming_resources[Entity].values()}
        self.assertGreater(len(entity_paths), 0)

        # Remove Entities entirely from incoming — simulates remote having deleted all entities
        del incoming_resources[Entity]
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        MultiResourceYamlResource._file_cache.clear()
        with patch.object(Entity, "delete_resource") as mock_delete:
            files_with_conflicts, _ = project.pull_project(force=False)
        MultiResourceYamlResource._file_cache.clear()

        self.assertEqual(files_with_conflicts, [])
        # Verify delete_resource was called for each entity
        deleted_paths = {call[0][0] for call in mock_delete.call_args_list}
        self.assertEqual(
            deleted_paths,
            entity_paths,
            "delete_resource should be called for every entity when Entity type is absent",
        )

    def test_absent_multi_resource_type_deletion_reaches_disk(self):
        """The deletions are batched into the file cache, so they have to be flushed.

        Asserting only that delete_resource was called says nothing about whether the
        pruned file was ever written - the cache is discarded when the pull returns and
        the entities stay on disk, needing a second pull to clear.
        """
        project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        incoming_resources = deepcopy(project.resources)
        entity_names = {res.name for res in incoming_resources[Entity].values()}
        self.assertGreater(len(entity_names), 0)

        del incoming_resources[Entity]
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        MultiResourceYamlResource._file_cache.clear()
        project.pull_project(force=False)
        cache_after_pull = dict(MultiResourceYamlResource._file_cache)
        MultiResourceYamlResource._file_cache.clear()

        entities_file = os.path.join(TEST_DIR, "config", "entities.yaml")
        written = [
            call[0][0]
            for call in self.mock_save_to_file.call_args_list
            if call[0][1] == entities_file
        ]
        self.assertTrue(written, "the pruned entities file should have been written to disk")
        for name in entity_names:
            self.assertNotIn(name, written[-1])

        # A cached entry carries the pre-write mtime, so anything left behind makes later
        # reads in this process see a file state that is not on disk.
        self.assertEqual(cache_after_pull, {})

    def test_not_loaded_resource_type_not_deleted_on_pull(self):
        """When a resource type is in _not_loaded_resources, it should NOT be deleted
        even if absent from incoming_resources. This prevents spurious deletions of
        types that were never loaded from the local status file."""
        # Load project without variant_attributes — simulates an older project format
        project_data = deepcopy(PROJECT_DATA)
        del project_data["resources"]["variant_attributes"]
        del project_data["resources"]["variants"]
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)

        # Verify VariantAttribute is in _not_loaded_resources
        self.assertIn(VariantAttribute, project._not_loaded_resources)

        # Incoming also doesn't have VariantAttribute — but since it's "not loaded",
        # we should NOT delete local files for it
        incoming_resources = deepcopy(project.resources)
        self.mock_api_handler.pull_resources.return_value = (incoming_resources, [], {})

        files_with_conflicts, _ = project.pull_project(force=False)

        self.assertEqual(files_with_conflicts, [])
        # os.remove should NOT have been called for any variant attribute paths
        removed_paths = [call[0][0] for call in self.mock_os_remove.call_args_list]
        variant_attr_paths = [path for path in removed_paths if "variant_attribute" in path]
        self.assertEqual(
            variant_attr_paths,
            [],
            "Should not delete files for resource types in _not_loaded_resources",
        )


class MultiResourcePullMergeTest(unittest.TestCase):
    """Pulling a multi-resource file into a real copy of the test project.

    Uses config/sms_templates.yaml, which holds test_template_1 and test_template_2.
    """

    TEMPLATE_1_TEXT = "This is a test template"
    TEMPLATE_2_TEXT = "This is a second test template"

    def setUp(self):
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        patch.object(AgentStudioProject, "save_config").start()
        patch("poly.utils.save_imports").start()
        patch("poly.utils.export_decorators").start()
        self.merge_spy = patch("poly.utils.merge_strings", wraps=merge_strings).start()
        self.save_spy = patch.object(Resource, "save_to_file", wraps=Resource.save_to_file).start()
        self.addCleanup(patch.stopall)
        MultiResourceYamlResource._file_cache.clear()
        self.addCleanup(MultiResourceYamlResource._file_cache.clear)

        self.root = _copy_test_project(self)
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), self.root)
        self.sms_file = os.path.join(self.root, "config", "sms_templates.yaml")

    def _incoming(self, **text_by_name: str) -> dict:
        """Return the project's resources with the given SMS template texts changed."""
        incoming = deepcopy(self.project.resources)
        for template in incoming[SMSTemplate].values():
            template.text = text_by_name.get(template.name, template.text)
        return incoming

    def _pull(self, incoming: dict, force: bool = False) -> list[str]:
        self.mock_api_handler.pull_resources.return_value = (incoming, [], {})
        files_with_conflicts, _ = self.project.pull_project(force=force)
        return files_with_conflicts

    def _edit_local(self, old: str, new: str) -> None:
        contents = self._read_sms_file()
        self.assertIn(old, contents)
        with open(self.sms_file, "w", encoding="utf-8") as f:
            f.write(contents.replace(old, new, 1))

    def _read_sms_file(self) -> str:
        with open(self.sms_file, encoding="utf-8") as f:
            return f.read()

    def _expected_sms_file(self, text_1: str, text_2: str) -> str:
        phone_numbers = {"sandbox": "", "pre_release": "", "live": "+447700102347"}
        return resource_utils.dump_yaml(
            {
                "sms_templates": [
                    {"name": "test_template_1", "text": text_1, "env_phone_numbers": phone_numbers},
                    {"name": "test_template_2", "text": text_2, "env_phone_numbers": phone_numbers},
                ]
            }
        )

    def _sms_merge_calls(self) -> list:
        return [
            call
            for call in self.merge_spy.call_args_list
            if call.args[2].startswith("sms_templates:")
        ]

    def _sms_writes(self) -> list:
        return [call for call in self.save_spy.call_args_list if call.args[1] == self.sms_file]

    def test_remote_only_edit_writes_incoming_without_merging(self):
        conflicts = self._pull(self._incoming(test_template_1="Edited remotely"))

        self.assertEqual(conflicts, [])
        self.assertEqual(
            self._read_sms_file(), self._expected_sms_file("Edited remotely", self.TEMPLATE_2_TEXT)
        )
        self.assertEqual(self._sms_merge_calls(), [])

    def test_local_only_edit_is_left_untouched(self):
        self._edit_local(self.TEMPLATE_1_TEXT, "Edited locally")
        local_contents = self._read_sms_file()

        conflicts = self._pull(self._incoming())

        self.assertEqual(conflicts, [])
        self.assertEqual(self._read_sms_file(), local_contents)
        self.assertEqual(self._sms_writes(), [])
        self.assertEqual(self._sms_merge_calls(), [])

    def test_same_edit_on_both_sides_is_not_rewritten(self):
        self._edit_local(self.TEMPLATE_1_TEXT, "Edited on both sides")
        local_contents = self._read_sms_file()

        conflicts = self._pull(self._incoming(test_template_1="Edited on both sides"))

        self.assertEqual(conflicts, [])
        self.assertEqual(self._read_sms_file(), local_contents)
        self.assertEqual(self._sms_writes(), [])

    def test_edits_to_different_entries_are_merged(self):
        self._edit_local(self.TEMPLATE_1_TEXT, "Edited locally")

        conflicts = self._pull(self._incoming(test_template_2="Edited remotely"))

        self.assertEqual(conflicts, [])
        self.assertEqual(len(self._sms_merge_calls()), 1)
        self.assertEqual(
            self._read_sms_file(), self._expected_sms_file("Edited locally", "Edited remotely")
        )

    def test_conflicting_edits_to_same_entry_are_reported(self):
        self._edit_local(self.TEMPLATE_1_TEXT, "Edited locally")

        conflicts = self._pull(self._incoming(test_template_1="Edited remotely"))

        self.assertEqual(conflicts, [self.sms_file])
        contents = self._read_sms_file()
        self.assertTrue(resource_utils.contains_merge_conflict(contents))
        self.assertIn("Edited locally", contents)
        self.assertIn("Edited remotely", contents)

    def test_force_pull_overwrites_local_edit(self):
        self._edit_local(self.TEMPLATE_1_TEXT, "Edited locally")

        conflicts = self._pull(self._incoming(test_template_1="Edited remotely"), force=True)

        self.assertEqual(conflicts, [])
        self.assertEqual(
            self._read_sms_file(), self._expected_sms_file("Edited remotely", self.TEMPLATE_2_TEXT)
        )
        self.assertEqual(self._sms_merge_calls(), [])

    def test_locally_deleted_file_stays_deleted_when_remote_is_unchanged(self):
        os.remove(self.sms_file)

        conflicts = self._pull(self._incoming())

        self.assertEqual(conflicts, [])
        self.assertFalse(os.path.exists(self.sms_file))
        self.assertEqual(self._sms_merge_calls(), [])

    def test_unchanged_projection_leaves_local_edits_untouched(self):
        self._edit_local(self.TEMPLATE_1_TEXT, "Edited locally")
        tree = _read_tree(self.root)

        conflicts = self._pull(self._incoming())

        self.assertEqual(conflicts, [])
        self.assertEqual(_read_tree(self.root), tree)
        self.merge_spy.assert_not_called()

    def test_unchanged_projection_without_empty_types_is_not_merged(self):
        """A projection leaves out types with no resources; the status file loads them empty."""
        project_data = deepcopy(PROJECT_DATA)
        del project_data["resources"]["variant_attributes"]
        self.project = AgentStudioProject.from_dict(project_data, self.root)
        self.assertIn(VariantAttribute, self.project._not_loaded_resources)
        incoming = {
            resource_type: resources
            for resource_type, resources in self._incoming().items()
            if resources
        }
        tree = _read_tree(self.root)

        conflicts = self._pull(incoming)

        self.assertEqual(conflicts, [])
        self.assertEqual(_read_tree(self.root), tree)
        self.merge_spy.assert_not_called()


class PushReconcileTest(unittest.TestCase):
    """A plain push merges the latest projection into a real copy of the test project first."""

    def setUp(self):
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_api_handler.queue_resources = MagicMock(return_value=[])
        self.mock_api_handler.send_queued_commands = MagicMock(return_value=True)
        patch.object(AgentStudioProject, "save_config").start()
        patch.object(AgentStudioProject, "_fetch_parent_resources", return_value={}).start()
        patch("poly.utils.save_imports").start()
        patch("poly.utils.export_decorators").start()
        self.addCleanup(patch.stopall)
        MultiResourceYamlResource._file_cache.clear()
        self.addCleanup(MultiResourceYamlResource._file_cache.clear)

        self.root = _copy_test_project(self)
        self._edit_local("topics/topic_1.yaml", "uses global functions.", "edited locally.")
        self._edit_local("config/sms_templates.yaml", "a test template", "edited locally")

    def _edit_local(self, rel_path: str, old: str, new: str) -> None:
        path = os.path.join(self.root, rel_path)
        with open(path, encoding="utf-8") as f:
            contents = f.read()
        self.assertIn(old, contents)
        with open(path, "w", encoding="utf-8") as f:
            f.write(contents.replace(old, new, 1))

    def _push(self, incoming: dict, force: bool = False) -> dict:
        """Push with Dialog Studio serving incoming, and return what was queued."""
        self.mock_api_handler.pull_resources.return_value = (incoming, [], {})
        self.mock_api_handler.queue_resources.reset_mock()
        project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), self.root)
        success, message, _ = project.push_project(force=force)
        self.assertTrue(success, message)
        return self.mock_api_handler.queue_resources.call_args.kwargs

    def test_unchanged_projection_queues_the_same_batch_as_no_merge(self):
        incoming = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), self.root).resources
        tree = _read_tree(self.root)

        merged = self._push(deepcopy(incoming))

        self.assertEqual(_read_tree(self.root), tree)
        self.assertEqual(merged, self._push(deepcopy(incoming), force=True))
        self.assertEqual(set(merged["updated_resources"][Topic]), {"TOPIC-Topic 1"})
        self.assertEqual(set(merged["updated_resources"][SMSTemplate]), {"SMS_TEMPLATE-123"})

    def test_single_remote_change_is_merged_before_pushing(self):
        incoming = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), self.root).resources
        incoming[Topic]["TOPIC-Topic 2"].content = "Edited remotely"

        queued = self._push(incoming)

        with open(os.path.join(self.root, "topics", "topic_2.yaml"), encoding="utf-8") as f:
            self.assertIn("content: Edited remotely", f.read())
        self.assertEqual(set(queued["updated_resources"][Topic]), {"TOPIC-Topic 1"})
        self.assertEqual(set(queued["updated_resources"][SMSTemplate]), {"SMS_TEMPLATE-123"})


class PronunciationAlignmentTest(unittest.TestCase):
    """Pushing pronunciation rules matches them to pulled rules by content, not by index."""

    PATH = os.path.join("voice", "response_control", "pronunciations.yaml")
    DR = {"regex": "\\bDr\\.", "replacement": "Doctor", "case_sensitive": True}
    MR = {"regex": "\\bMr\\.", "replacement": "Mister", "case_sensitive": True}
    MS = {"regex": "\\bMs\\.", "replacement": "Miz", "case_sensitive": True}

    def setUp(self):
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_api_handler.queue_resources = MagicMock(return_value=[])
        self.mock_api_handler.send_queued_commands = MagicMock(return_value=True)
        patch.object(AgentStudioProject, "save_config").start()
        self.fetch_parent = patch.object(
            AgentStudioProject, "_fetch_parent_resources", return_value={}
        ).start()
        patch("poly.utils.save_imports").start()
        patch("poly.utils.export_decorators").start()
        self.addCleanup(patch.stopall)
        MultiResourceYamlResource._file_cache.clear()
        self.addCleanup(MultiResourceYamlResource._file_cache.clear)
        self.root = _copy_test_project(self)

    def _write_rules(self, *rules: dict) -> None:
        with open(os.path.join(self.root, self.PATH), "w", encoding="utf-8") as f:
            f.write(resource_utils.dump_yaml({"pronunciations": list(rules)}))

    def _rule_path(self, index: int) -> str:
        return os.path.join(self.PATH, "pronunciations", str(index))

    def _project(self) -> AgentStudioProject:
        return AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), self.root)

    def _push(self) -> dict[str, dict[str, Pronunciation]]:
        """Push and return the queued pronunciation changes by kind."""
        project = self._project()
        self.mock_api_handler.pull_resources.return_value = (deepcopy(project.resources), [], {})
        success, message, _ = project.push_project(force=True)
        self.assertTrue(success, message)
        queued = self.mock_api_handler.queue_resources.call_args.kwargs
        return {
            kind: queued[f"{kind}_resources"].get(Pronunciation, {})
            for kind in ("new", "updated", "deleted")
        }

    def _status_paths(self) -> tuple[list[str], list[str], list[str]]:
        _, *changes = self._project().project_status()
        modified, new, deleted = (
            sorted(os.path.relpath(path, self.root) for path in paths) for paths in changes
        )
        return modified, new, deleted

    def test_insert_creates_one_rule_and_moves_the_next(self):
        self._write_rules(self.DR, self.MS, self.MR)

        queued = self._push()

        (new_rule,) = queued["new"].values()
        self.assertEqual((new_rule.regex, new_rule.position), ("\\bMs\\.", 1))
        self.assertEqual(list(queued["updated"]), ["PRONUNCIATION-mr_abbreviation"])
        moved = queued["updated"]["PRONUNCIATION-mr_abbreviation"]
        self.assertEqual((moved.replacement, moved.position), ("Mister", 2))
        self.assertEqual(queued["deleted"], {})

    def test_deleting_the_first_rule_deletes_it_by_id(self):
        self._write_rules(self.MR)

        queued = self._push()

        self.assertEqual(queued["new"], {})
        self.assertEqual(list(queued["deleted"]), ["PRONUNCIATION-dr_abbreviation"])
        moved = queued["updated"]["PRONUNCIATION-mr_abbreviation"]
        self.assertEqual((moved.replacement, moved.position), ("Mister", 0))

    def test_swapping_rules_only_moves_them(self):
        self._write_rules(self.MR, self.DR)

        queued = self._push()

        self.assertEqual(queued["new"], {})
        self.assertEqual(queued["deleted"], {})
        positions = {rule_id: rule.position for rule_id, rule in queued["updated"].items()}
        self.assertEqual(
            positions,
            {"PRONUNCIATION-mr_abbreviation": 0, "PRONUNCIATION-dr_abbreviation": 1},
        )

    def test_status_reports_the_insert_and_the_moved_rule(self):
        self._write_rules(self.DR, self.MS, self.MR)

        self.assertEqual(self._status_paths(), ([self._rule_path(2)], [self._rule_path(1)], []))

    def test_unchanged_rules_push_nothing(self):
        self._write_rules(self.DR, self.MR)

        self.assertEqual(self._status_paths(), ([], [], []))

    def test_rule_the_parent_added_is_created_with_the_parents_id(self):
        """Merging the branch then sees the same rule on both sides instead of two copies."""
        parent_rules = deepcopy(self._project().resources[Pronunciation])
        parent_rules["PRONUNCIATION-ms_on_main"] = Pronunciation(
            resource_id="PRONUNCIATION-ms_on_main", **self.MS, position=1
        )
        parent_rules["PRONUNCIATION-mr_abbreviation"].position = 2
        self.fetch_parent.return_value = {Pronunciation: parent_rules}
        self._write_rules(self.DR, self.MS, self.MR)

        queued = self._push()

        self.assertEqual(list(queued["new"]), ["PRONUNCIATION-ms_on_main"])
        self.assertEqual(queued["new"]["PRONUNCIATION-ms_on_main"].position, 1)

    def test_rule_already_on_the_branch_is_not_reused_from_the_parent(self):
        """A copy of a rule the branch already has gets a fresh id, not the existing one."""
        self.fetch_parent.return_value = {
            Pronunciation: deepcopy(self._project().resources[Pronunciation])
        }
        self._write_rules(self.DR, self.MR, self.DR)

        queued = self._push()

        (new_id,) = queued["new"]
        self.assertNotIn(new_id, self._project().resources[Pronunciation])


class TopicTagsSyncTest(unittest.TestCase):
    """Pushing and pulling topic tags against a real copy of the test project.

    A force push compares local files straight against Dialog Studio. A plain push pulls and
    merges first.
    """

    TOPIC_ID = "TOPIC-Topic 1"

    def setUp(self):
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.mock_api_handler.queue_resources = MagicMock(return_value=[])
        self.mock_api_handler.send_queued_commands = MagicMock(return_value=True)
        patch.object(AgentStudioProject, "save_config").start()
        patch.object(AgentStudioProject, "load_project").start()
        patch.object(AgentStudioProject, "_fetch_parent_resources", return_value={}).start()
        patch("poly.utils.save_imports").start()
        patch("poly.utils.export_decorators").start()
        self.addCleanup(patch.stopall)
        MultiResourceYamlResource._file_cache.clear()
        self.addCleanup(MultiResourceYamlResource._file_cache.clear)

        self.root = _copy_test_project(self)
        self.topic_file = os.path.join(self.root, "topics", "topic_1.yaml")

    def _project(self, saved_tags: Optional[list[str]] = None) -> AgentStudioProject:
        """Load the project with Topic 1 saved in Dialog Studio with the given tags."""
        project_data = deepcopy(PROJECT_DATA)
        if saved_tags is not None:
            project_data["resources"]["topics"][self.TOPIC_ID]["tags"] = saved_tags
        return AgentStudioProject.from_dict(project_data, self.root)

    def _read_topic_file(self) -> str:
        with open(self.topic_file, encoding="utf-8") as f:
            return f.read()

    def _set_local_tags(self, tags_yaml: str) -> None:
        """Add a tags block to the local Topic 1 file, after its enabled line."""
        contents = self._read_topic_file()
        self.assertIn("enabled: true\n", contents)
        with open(self.topic_file, "w", encoding="utf-8") as f:
            f.write(contents.replace("enabled: true\n", f"enabled: true\n{tags_yaml}", 1))

    def _pushed(self) -> dict:
        return self.mock_api_handler.queue_resources.call_args.kwargs

    def _incoming_with_tags(self, project: AgentStudioProject, tags: list[str]) -> None:
        """Serve Dialog Studio as the project's resources with Topic 1 tagged."""
        incoming = deepcopy(project.resources)
        incoming[Topic][self.TOPIC_ID].tags = tags
        self.mock_api_handler.pull_resources.return_value = (incoming, [], {})

    def test_tagged_topic_in_the_test_project_has_no_changes(self):
        """Topic 2 is tagged in both its file and the saved state, so nothing is pushed."""
        project = self._project()

        success, message, _ = project.push_project(force=True)

        self.assertEqual(project.resources[Topic]["TOPIC-Topic 2"].tags, ["email", "validation"])
        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")

    def test_force_push_clears_tags_when_file_has_no_tags_key(self):
        """A force push has no pulled baseline, so a file without tags clears them."""
        project = self._project(saved_tags=["billing"])

        success, message, _ = project.push_project(force=True)

        self.assertTrue(success, message)
        self.assertEqual(self._pushed()["updated_resources"][TopicTags][self.TOPIC_ID].tags, [])

    def test_push_pulls_studio_tags_into_a_file_from_before_tags(self):
        """A plain push merges first, so a file pulled before tags were supported keeps them."""
        project = self._project()
        self._incoming_with_tags(project, ["billing"])

        success, message, _ = project.push_project()

        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")
        self.assertIn("enabled: true\ntags:\n- billing\nactions:", self._read_topic_file())

    def test_push_clears_tags_after_the_tags_key_is_deleted(self):
        """Deleting the tags key from a pulled file clears the tags on a plain push."""
        project = self._project(saved_tags=["billing"])
        self._incoming_with_tags(project, ["billing"])

        success, message, _ = project.push_project()

        self.assertTrue(success, message)
        self.assertEqual(self._pushed()["updated_resources"][TopicTags][self.TOPIC_ID].tags, [])
        self.assertNotIn("tags:", self._read_topic_file())

    def test_push_sets_changed_tags(self):
        self._set_local_tags("tags:\n- billing\n- refunds\n")
        project = self._project(saved_tags=["billing"])

        success, message, _ = project.push_project(force=True)

        self.assertTrue(success, message)
        tags = self._pushed()["updated_resources"][TopicTags][self.TOPIC_ID]
        self.assertEqual(tags.tags, ["billing", "refunds"])

    def test_push_clears_tags_set_to_an_empty_list(self):
        self._set_local_tags("tags: []\n")
        project = self._project(saved_tags=["billing"])

        success, message, _ = project.push_project(force=True)

        self.assertTrue(success, message)
        self.assertEqual(self._pushed()["updated_resources"][TopicTags][self.TOPIC_ID].tags, [])

    def test_push_sends_a_new_topics_tags_on_create(self):
        self._set_local_tags("tags:\n- billing\n")
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["topics"].pop(self.TOPIC_ID)
        project = AgentStudioProject.from_dict(project_data, self.root)

        success, message, _ = project.push_project(force=True)

        self.assertTrue(success, message)
        pushed = self._pushed()
        (new_topic,) = [t for t in pushed["new_resources"][Topic].values() if t.name == "Topic 1"]
        self.assertEqual(list(new_topic.build_create_proto().tags), ["billing"])
        self.assertNotIn(TopicTags, pushed["updated_resources"])

    def test_push_rejects_duplicate_tags(self):
        self._set_local_tags("tags:\n- billing\n- billing\n")
        project = self._project()

        success, message, _ = project.push_project(force=True)

        self.assertFalse(success)
        self.assertIn("Duplicate tags: ['billing']", message)
        self.mock_api_handler.queue_resources.assert_not_called()

    def test_pull_writes_studio_tags_into_a_file_without_tags_key(self):
        """The first pull after upgrading writes the tags into the topic file."""
        project = self._project()
        incoming = deepcopy(project.resources)
        incoming[Topic][self.TOPIC_ID].tags = ["billing", "refunds"]
        self.mock_api_handler.pull_resources.return_value = (incoming, [], {})

        files_with_conflicts, _ = project.pull_project()

        self.assertEqual(files_with_conflicts, [])
        self.assertIn(
            "enabled: true\ntags:\n- billing\n- refunds\nactions:", self._read_topic_file()
        )

    def test_status_file_round_trips_tags(self):
        """Tags survive the status file, and a status file from before tags loads with none."""
        project = self._project(saved_tags=["billing"])

        reloaded = AgentStudioProject.from_dict(project.to_dict(), self.root)

        self.assertEqual(reloaded.resources[Topic][self.TOPIC_ID].tags, ["billing"])
        self.assertEqual(self._project().resources[Topic][self.TOPIC_ID].tags, [])


class MigrateFlowStepResourceIdsTest(unittest.TestCase):
    """Tests for migrate_flow_step_resource_ids status dict migration."""

    def test_rekeys_flow_steps_from_flow_name_to_flow_id(self):
        """Old-format keys are re-keyed using flow_id."""
        from poly.migration_utils import migrate_flow_step_resource_ids

        status_dict = {
            "resources": {
                "flow_steps": {
                    "SMS Flow_step-1": {
                        "resource_id": "SMS Flow_step-1",
                        "flow_name": "SMS Flow",
                        "flow_id": "FLOW-abc",
                    },
                },
                "function_steps": {
                    "SMS Flow_func-1": {
                        "resource_id": "SMS Flow_func-1",
                        "flow_name": "SMS Flow",
                        "flow_id": "FLOW-abc",
                    },
                },
            },
            "file_structure_info": {
                "flows/sms_flow/steps/step_1.yaml": {
                    "resource_id": "SMS Flow_step-1",
                },
                "flows/sms_flow/function_steps/func_1.py": {
                    "resource_id": "SMS Flow_func-1",
                },
            },
        }

        migrate_flow_step_resource_ids(status_dict)

        flow_steps = status_dict["resources"]["flow_steps"]
        self.assertNotIn("SMS Flow_step-1", flow_steps)
        self.assertIn("FLOW-abc_step-1", flow_steps)
        self.assertEqual(flow_steps["FLOW-abc_step-1"]["resource_id"], "FLOW-abc_step-1")

        func_steps = status_dict["resources"]["function_steps"]
        self.assertNotIn("SMS Flow_func-1", func_steps)
        self.assertIn("FLOW-abc_func-1", func_steps)
        self.assertEqual(func_steps["FLOW-abc_func-1"]["resource_id"], "FLOW-abc_func-1")

        fsi = status_dict["file_structure_info"]
        self.assertEqual(fsi["flows/sms_flow/steps/step_1.yaml"]["resource_id"], "FLOW-abc_step-1")
        self.assertEqual(
            fsi["flows/sms_flow/function_steps/func_1.py"]["resource_id"], "FLOW-abc_func-1"
        )

    def test_already_migrated_entries_are_unchanged(self):
        """Entries whose key doesn't start with flow_name_ are left as-is."""
        from poly.migration_utils import migrate_flow_step_resource_ids

        status_dict = {
            "resources": {
                "flow_steps": {
                    "FLOW-abc_step-1": {
                        "resource_id": "FLOW-abc_step-1",
                        "flow_name": "SMS Flow",
                        "flow_id": "FLOW-abc",
                    },
                },
            },
            "file_structure_info": {},
        }

        migrate_flow_step_resource_ids(status_dict)

        flow_steps = status_dict["resources"]["flow_steps"]
        self.assertIn("FLOW-abc_step-1", flow_steps)
        self.assertEqual(flow_steps["FLOW-abc_step-1"]["resource_id"], "FLOW-abc_step-1")

    def test_null_file_structure_info_still_rekeys(self):
        """Status files written by older versions can store file_structure_info as null."""
        from poly.migration_utils import migrate_flow_step_resource_ids

        status_dict = {
            "resources": {
                "flow_steps": {
                    "SMS Flow_step-1": {
                        "resource_id": "SMS Flow_step-1",
                        "flow_name": "SMS Flow",
                        "flow_id": "FLOW-abc",
                    },
                },
            },
            "file_structure_info": None,
        }

        migrate_flow_step_resource_ids(status_dict)

        flow_steps = status_dict["resources"]["flow_steps"]
        self.assertEqual(list(flow_steps), ["FLOW-abc_step-1"])
        self.assertEqual(flow_steps["FLOW-abc_step-1"]["resource_id"], "FLOW-abc_step-1")


class MigrateFlowStepSettingsTest(unittest.TestCase):
    """Tests for migrate_flow_step_settings status dict migration."""

    @staticmethod
    def _legacy_status_dict() -> dict:
        return {
            "resources": {
                "flow_steps": {
                    "FLOW-abc_step-1": {
                        "resource_id": "FLOW-abc_step-1",
                        "step_id": "step-1",
                        "flow_id": "FLOW-abc",
                        "asr_biasing": {
                            "is_enabled": True,
                            "custom_keywords": ["hello"],
                            # Internals set by the config class, not __init__ args
                            "step_id": "step-1",
                            "flow_id": "FLOW-abc",
                            "resource_id": "FLOW-abc.step-1",
                            "name": "asr",
                        },
                        "dtmf_config": {
                            "is_enabled": True,
                            "max_digits": 4,
                            "step_id": "step-1",
                            "flow_id": "FLOW-abc",
                            "resource_id": "FLOW-abc.step-1",
                            "name": "dtmf",
                        },
                    },
                },
            },
        }

    def test_folds_legacy_keys_into_settings(self):
        """Legacy top-level asr_biasing/dtmf_config move under settings."""
        from poly.migration_utils import migrate_flow_step_settings

        status_dict = self._legacy_status_dict()
        migrate_flow_step_settings(status_dict)

        settings = status_dict["resources"]["flow_steps"]["FLOW-abc_step-1"]["settings"]
        # dtmf_config is renamed to dtmf to match FlowSettings
        self.assertEqual(
            settings,
            {
                "asr_biasing": {"is_enabled": True, "custom_keywords": ["hello"]},
                "dtmf": {"is_enabled": True, "max_digits": 4},
            },
        )

    def test_migrated_dict_loads_into_flow_settings(self):
        """The migrated shape is accepted by FlowStep, which is the point of the migration."""
        from poly.migration_utils import migrate_flow_step_settings

        status_dict = self._legacy_status_dict()
        migrate_flow_step_settings(status_dict)
        resource_dict = status_dict["resources"]["flow_steps"]["FLOW-abc_step-1"]

        step = FlowStep(
            resource_id=resource_dict["resource_id"],
            name="Step 1",
            step_id=resource_dict["step_id"],
            flow_id=resource_dict["flow_id"],
            flow_name="Test Flow",
            step_type="advanced_step",
            prompt="Hello",
            settings=resource_dict["settings"],
        )
        self.assertTrue(step.settings.asr_biasing.is_enabled)
        self.assertEqual(step.settings.asr_biasing.custom_keywords, ["hello"])
        self.assertEqual(step.settings.dtmf.max_digits, 4)

    def test_existing_settings_take_precedence(self):
        """A newer status dict already carrying settings is not overwritten."""
        from poly.migration_utils import migrate_flow_step_settings

        status_dict = self._legacy_status_dict()
        status_dict["resources"]["flow_steps"]["FLOW-abc_step-1"]["settings"] = {
            "asr_biasing": {"is_enabled": False},
        }

        migrate_flow_step_settings(status_dict)

        settings = status_dict["resources"]["flow_steps"]["FLOW-abc_step-1"]["settings"]
        self.assertFalse(settings["asr_biasing"]["is_enabled"])
        # The section missing from the newer format is still back-filled
        self.assertEqual(settings["dtmf"], {"is_enabled": True, "max_digits": 4})

    def test_steps_without_legacy_keys_are_untouched(self):
        """Steps with no legacy config gain no settings key."""
        from poly.migration_utils import migrate_flow_step_settings

        status_dict = {
            "resources": {"flow_steps": {"FLOW-abc_step-1": {"resource_id": "FLOW-abc_step-1"}}}
        }

        migrate_flow_step_settings(status_dict)

        self.assertNotIn("settings", status_dict["resources"]["flow_steps"]["FLOW-abc_step-1"])


class SyncBranchProject(unittest.TestCase):
    """Tests for AgentStudioProject.sync_branch."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

    def _make_branches(self, *branch_ids):
        """Build a branches dict with the given branch IDs."""
        return {bid: {"branchId": bid, "name": f"name-{bid}"} for bid in branch_ids}

    def test_branch_not_found_raises(self):
        """A branch_id not present in any branch metadata raises ValueError."""
        self.project.branch_id = "nonexistent-branch"
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branches.return_value = self._make_branches("main", "branch-1")

            with self.assertRaises(ValueError) as ctx:
                self.project.sync_branch()

        self.assertIn("nonexistent-branch", str(ctx.exception))
        self.assertIn("does not exist", str(ctx.exception))

    def test_main_branch_raises(self):
        """Syncing the main branch raises ValueError."""
        self.project.branch_id = "main"
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branches.return_value = self._make_branches("main")

            with self.assertRaises(ValueError) as ctx:
                self.project.sync_branch()

        self.assertIn("main", str(ctx.exception))
        self.assertIn("not supported", str(ctx.exception))

    def test_uncommitted_changes_raises(self):
        """Uncommitted changes (non-empty get_diffs) raises ValueError listing the diffs."""
        self.project.branch_id = "branch-1"
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branches.return_value = self._make_branches("main", "branch-1")
            with patch.object(self.project, "get_diffs", return_value={"topic/foo": "modified"}):
                with self.assertRaises(ValueError) as ctx:
                    self.project.sync_branch()

        self.assertIn("uncommitted changes", str(ctx.exception))
        self.assertIn("topic/foo", str(ctx.exception))

    def test_invalid_resolution_missing_path(self):
        """A resolution dict missing 'path' raises ValueError."""
        self.project.branch_id = "branch-1"
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branches.return_value = self._make_branches("main", "branch-1")
            with patch.object(self.project, "get_diffs", return_value=None):
                with self.assertRaises(ValueError) as ctx:
                    self.project.sync_branch(conflict_resolutions=[{"strategy": "ours"}])

        self.assertIn("path", str(ctx.exception))
        self.assertIn("strategy", str(ctx.exception))

    def test_invalid_resolution_missing_strategy(self):
        """A resolution dict missing 'strategy' raises ValueError."""
        self.project.branch_id = "branch-1"
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branches.return_value = self._make_branches("main", "branch-1")
            with patch.object(self.project, "get_diffs", return_value=None):
                with self.assertRaises(ValueError) as ctx:
                    self.project.sync_branch(conflict_resolutions=[{"path": ["users", "name"]}])

        self.assertIn("path", str(ctx.exception))
        self.assertIn("strategy", str(ctx.exception))

    def test_invalid_resolution_bad_strategy(self):
        """A strategy not in {ours, theirs, base} raises ValueError."""
        self.project.branch_id = "branch-1"
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branches.return_value = self._make_branches("main", "branch-1")
            with patch.object(self.project, "get_diffs", return_value=None):
                with self.assertRaises(ValueError) as ctx:
                    self.project.sync_branch(
                        conflict_resolutions=[{"path": ["users", "name"], "strategy": "invalid"}]
                    )

        self.assertIn("Invalid conflict resolution strategy", str(ctx.exception))
        self.assertIn("invalid", str(ctx.exception))

    def test_successful_sync_pulls_and_returns_true(self):
        """On success, pull_project(force=True) is called and (True, [], []) is returned."""
        self.project.branch_id = "branch-1"
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branches.return_value = self._make_branches("main", "branch-1")
            mock_api.sync_branch.return_value = (True, [], [])
            with patch.object(self.project, "get_diffs", return_value=None):
                with patch.object(self.project, "pull_project") as mock_pull:
                    result = self.project.sync_branch()

        self.assertEqual(result, (True, [], []))
        mock_pull.assert_called_once_with(force=True)
        mock_api.sync_branch.assert_called_once_with(conflict_resolutions=None)

    def test_sync_with_conflicts_returns_false(self):
        """When the API reports conflicts, returns (False, conflicts, errors) without pulling."""
        self.project.branch_id = "branch-1"
        conflicts = [{"path": "topic/foo", "type": "content"}]
        errors = [{"message": "merge error"}]
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branches.return_value = self._make_branches("main", "branch-1")
            mock_api.sync_branch.return_value = (False, conflicts, errors)
            with patch.object(self.project, "get_diffs", return_value=None):
                with patch.object(self.project, "pull_project") as mock_pull:
                    result = self.project.sync_branch()

        self.assertEqual(result, (False, conflicts, errors))
        mock_pull.assert_not_called()

    def test_none_resolutions_accepted(self):
        """Passing None for conflict_resolutions skips validation and works."""
        self.project.branch_id = "branch-1"
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branches.return_value = self._make_branches("main", "branch-1")
            mock_api.sync_branch.return_value = (True, [], [])
            with patch.object(self.project, "get_diffs", return_value=None):
                with patch.object(self.project, "pull_project"):
                    result = self.project.sync_branch(conflict_resolutions=None)

        self.assertEqual(result, (True, [], []))
        mock_api.sync_branch.assert_called_once_with(conflict_resolutions=None)


class GetBranchHistoryProject(unittest.TestCase):
    """Tests for AgentStudioProject.get_branch_history."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

    def test_delegates_to_api_handler(self):
        """get_branch_history passes through to the api_handler and returns its result."""
        expected = [{"commit_id": "c1"}, {"commit_id": "c2"}]
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branch_history.return_value = expected

            result = self.project.get_branch_history("branch-1")

        self.assertEqual(result, expected)
        mock_api.get_branch_history.assert_called_once_with("branch-1")


class BranchNamesTest(unittest.TestCase):
    """Tests for the branch names saved in the status file, so status needs no API call."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), self.root)
        self.project.branch_id = "branch-abc"
        self.project.save_config()
        self.mock_api = MagicMock(branch_id="branch-abc")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main"},
            "my-feature": {"branchId": "branch-abc"},
        }
        self.project._api_handler = self.mock_api

    def _saved_status(self) -> dict:
        with open(os.path.join(self.root, STATUS_FILE), "rb") as f:
            return json.loads(base64.b64decode(f.read()))

    def test_saved_name_is_used_without_an_api_call(self):
        self.project.branch_names = {"branch-abc": "my-feature"}

        self.assertEqual(self.project.get_current_branch(), "my-feature")
        self.mock_api.get_branches.assert_not_called()

    def test_unknown_branch_is_fetched_and_saved(self):
        self.assertEqual(self.project.get_current_branch(), "my-feature")

        self.assertEqual(
            self._saved_status()["branch_names"], {"main": "main", "branch-abc": "my-feature"}
        )

    def test_saving_names_leaves_the_rest_of_the_status_file_alone(self):
        """A branch lookup mid-operation must not save unsaved resources or the pull time."""
        before = self._saved_status()
        self.project.resources = {}
        self.project.last_updated = datetime(2000, 1, 1)

        self.project.get_branches()

        after = self._saved_status()
        self.assertEqual(after.pop("branch_names"), {"main": "main", "branch-abc": "my-feature"})
        for status in (before, after):
            status.pop("branch_names", None)
            status.pop("branch_names_listed_at", None)
        self.assertEqual(after, before)

    def test_saving_names_waits_for_another_save_and_keeps_it(self):
        """A pull saving while names are saved must not be overwritten by the older copy."""
        self.project.branch_names = {"branch-abc": "my-feature"}
        pulled = {**self._saved_status(), "project_name": "saved by a pull"}
        with open_locked(os.path.join(self.root, STATUS_FILE)) as f:
            saver = threading.Thread(target=self.project._save_branch_names)
            saver.start()
            saver.join(0.2)
            self.assertTrue(saver.is_alive())
            f.write(base64.b64encode(json.dumps(pulled).encode("utf-8")))
            f.truncate()
        saver.join(15)

        saved = self._saved_status()
        self.assertEqual(saved["project_name"], "saved by a pull")
        self.assertEqual(saved["branch_names"], {"branch-abc": "my-feature"})

    def test_listing_branches_with_a_read_only_status_file_leaves_it_alone(self):
        status_path = os.path.join(self.root, STATUS_FILE)
        before = self._saved_status()
        os.chmod(status_path, stat.S_IREAD)
        self.addCleanup(os.chmod, status_path, stat.S_IREAD | stat.S_IWRITE)

        current_branch, branches = self.project.get_branches()

        self.assertEqual(current_branch, "my-feature")
        self.assertIn("main", branches)
        self.assertEqual(self.project.get_current_branch(), "my-feature")
        self.assertEqual(self._saved_status(), before)

    def test_names_survive_reloading_the_project(self):
        self.project.get_branches()

        reloaded = AgentStudioProject.from_dict(self._saved_status(), self.root)

        self.assertEqual(reloaded.branch_names["branch-abc"], "my-feature")

    def test_name_follows_the_current_branch_id(self):
        """Lookups are by branch ID, so a branch change can't show the old name."""
        self.project.branch_names = {"branch-abc": "my-feature", "main": "main"}
        self.project.branch_id = "main"

        self.assertEqual(self.project.get_current_branch(), "main")

    def test_completion_uses_saved_names_without_an_api_call(self):
        self.project.branch_names = {"main": "main", "branch-abc": "my-feature"}
        self.project.branch_names_listed_at = time.time()

        self.assertEqual(self.project.branch_names_starting_with("my"), ["my-feature"])
        self.mock_api.get_branches.assert_not_called()

    def test_completion_fetches_when_the_saved_names_are_old(self):
        """A branch created elsewhere completes even when a saved name also matches."""
        self.project.branch_names = {"main": "main", "branch-abc": "my-feature"}
        self.project.branch_names_listed_at = time.time() - BRANCH_NAMES_MAX_AGE_SECONDS - 1
        self.mock_api.get_branches.return_value["my-other"] = {"branchId": "branch-other"}

        names = self.project.branch_names_starting_with("my")

        self.assertEqual(sorted(names), ["my-feature", "my-other"])
        self.assertGreater(self._saved_status()["branch_names_listed_at"], time.time() - 60)

    def test_an_unchanged_listing_saves_only_once_the_saved_time_is_old(self):
        """Listing branches mustn't rewrite the status file every time."""
        self.project.get_branches()
        listed_at = self._saved_status()["branch_names_listed_at"]

        with patch.object(AgentStudioProject, "_save_branch_names") as save:
            self.project.get_branches()
        save.assert_not_called()

        old_listed_at = listed_at - BRANCH_NAMES_MAX_AGE_SECONDS - 1
        self.project.branch_names_listed_at = old_listed_at
        self.project._save_branch_names()
        self.project.get_branches()
        self.assertGreater(self._saved_status()["branch_names_listed_at"], old_listed_at)

    def test_a_listing_time_in_the_future_counts_as_stale(self):
        """After a clock correction, the saved names must still expire."""
        self.project.branch_names = {"main": "main", "branch-abc": "my-feature"}
        self.project.branch_names_listed_at = time.time() + 3600
        self.mock_api.get_branches.return_value["my-other"] = {"branchId": "branch-other"}

        names = self.project.branch_names_starting_with("my")

        self.assertEqual(sorted(names), ["my-feature", "my-other"])
        self.assertLessEqual(self._saved_status()["branch_names_listed_at"], time.time())

    def test_completion_fetches_when_no_saved_name_matches(self):
        """A branch created elsewhere still completes, and the saved names catch up."""
        self.project.branch_names = {"main": "main", "branch-abc": "my-feature"}
        self.mock_api.get_branches.return_value["new-elsewhere"] = {"branchId": "branch-new"}

        self.assertEqual(self.project.branch_names_starting_with("new"), ["new-elsewhere"])
        self.assertEqual(self._saved_status()["branch_names"]["branch-new"], "new-elsewhere")

    def test_completion_leaves_out_excluded_names(self):
        """An excluded saved match is still a match, so it doesn't make completion fetch."""
        self.project.branch_names = {"main": "main", "branch-abc": "my-feature"}
        self.project.branch_names_listed_at = time.time()

        self.assertEqual(
            self.project.branch_names_starting_with("", exclude=("main",)), ["my-feature"]
        )
        self.assertEqual(self.project.branch_names_starting_with("ma", exclude=("main",)), [])
        self.mock_api.get_branches.assert_not_called()

    def test_create_branch_saves_the_new_name(self):
        self.project.branch_id = "main"
        self.mock_api.create_branch.return_value = "branch-new"
        with patch.object(AgentStudioProject, "deployment_mode", new=DeploymentMode.RELEASES):
            self.project.create_branch("new-feature")

        self.assertEqual(self._saved_status()["branch_names"]["branch-new"], "new-feature")

    def test_rename_branch_saves_the_new_name(self):
        self.mock_api.rename_branch.return_value = True

        self.project.rename_branch("renamed")

        self.assertEqual(self.project.get_current_branch(), "renamed")
        self.assertEqual(self._saved_status()["branch_names"]["branch-abc"], "renamed")

    def test_delete_branch_drops_its_name(self):
        self.mock_api.get_branches.return_value["other"] = {"branchId": "branch-other"}
        self.mock_api.delete_branch.return_value = True

        self.project.delete_branch("other")

        self.assertNotIn("branch-other", self.project.branch_names)
        self.assertNotIn("branch-other", self._saved_status()["branch_names"])


class RenameBranchProject(unittest.TestCase):
    """Tests for AgentStudioProject.rename_branch."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

    def test_empty_name_raises_value_error(self):
        """An empty branch name raises ValueError."""
        with self.assertRaises(ValueError) as ctx:
            self.project.rename_branch("")

        self.assertIn("New branch name must be provided", str(ctx.exception))

    def test_none_name_raises_value_error(self):
        """A None branch name raises ValueError."""
        with self.assertRaises(ValueError) as ctx:
            self.project.rename_branch(None)

        self.assertIn("New branch name must be provided", str(ctx.exception))

    def test_main_branch_raises_value_error(self):
        """Renaming the main branch raises ValueError."""
        self.project.branch_id = "main"

        with self.assertRaises(ValueError) as ctx:
            self.project.rename_branch("new-name")

        self.assertIn("main", str(ctx.exception))

    def test_duplicate_name_raises_value_error(self):
        """A name that already exists raises ValueError."""
        self.project.branch_id = "branch-1"
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branches.return_value = {"new-name": "branch-id-123"}

            with self.assertRaises(ValueError) as ctx:
                self.project.rename_branch("new-name")

        self.assertIn("already exists", str(ctx.exception))

    def test_successful_rename_returns_true(self):
        """A valid rename delegates to api_handler and returns its result."""
        self.project.branch_id = "branch-1"
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.get_branches.return_value = {"other-branch": "id-456"}
            mock_api.rename_branch.return_value = True

            result = self.project.rename_branch("new-name")

        self.assertTrue(result)
        mock_api.rename_branch.assert_called_once_with(new_branch_name="new-name")


class ListArchivedBranchesProject(unittest.TestCase):
    """Tests for AgentStudioProject.list_archived_branches."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

    def test_delegates_to_api_handler(self):
        """list_archived_branches passes through to the api_handler."""
        expected = [{"branchId": "b-1", "name": "old", "archivedAt": "2026-07-01"}]
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.list_archived_branches.return_value = expected

            result = self.project.list_archived_branches()

        self.assertEqual(result, expected)
        mock_api.list_archived_branches.assert_called_once()


class RestoreBranchProject(unittest.TestCase):
    """Tests for AgentStudioProject.restore_branch."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

    def test_empty_branch_id_raises_value_error(self):
        """An empty branch id raises ValueError before any API call."""
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            with self.assertRaises(ValueError) as ctx:
                self.project.restore_branch("")

        self.assertIn("Branch id must be provided", str(ctx.exception))
        mock_api.restore_branch.assert_not_called()

    def test_restore_delegates_the_branch_id_to_the_api(self):
        """A branch id present in the archive is restored."""
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.list_archived_branches.return_value = [
                {"branchId": "BRANCH-1", "name": "old-branch"},
            ]
            mock_api.restore_branch.return_value = True

            result = self.project.restore_branch("BRANCH-1")

        self.assertTrue(result)
        mock_api.restore_branch.assert_called_once_with("BRANCH-1")

    def test_branch_id_not_in_archive_raises_value_error(self):
        """An id that is not archived is refused before any restore is attempted."""
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.list_archived_branches.return_value = [
                {"branchId": "BRANCH-1", "name": "old-branch"},
            ]

            with self.assertRaises(ValueError) as ctx:
                self.project.restore_branch("BRANCH-NOPE")

        self.assertIn("not found in archive", str(ctx.exception))
        mock_api.restore_branch.assert_not_called()

    def test_matching_is_by_id_not_name(self):
        """A branch name is not accepted, even when it is unique in the archive."""
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.list_archived_branches.return_value = [
                {"branchId": "BRANCH-1", "name": "old-branch"},
            ]

            with self.assertRaises(ValueError):
                self.project.restore_branch("old-branch")

        mock_api.restore_branch.assert_not_called()

    def test_api_failure_is_returned_to_the_caller(self):
        """A False from the API layer is passed through rather than raised."""
        with patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock) as mock_api:
            mock_api.list_archived_branches.return_value = [
                {"branchId": "BRANCH-1", "name": "old-branch"},
            ]
            mock_api.restore_branch.return_value = False

            self.assertFalse(self.project.restore_branch("BRANCH-1"))


class DiffBranchTest(unittest.TestCase):
    """Tests for the diff_branch method."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.mock_api = MagicMock()
        self.mock_api.branch_id = "main"
        self.project._api_handler = self.mock_api
        self.save_config_patcher = patch.object(AgentStudioProject, "save_config")
        self.save_config_patcher.start()

    def tearDown(self):
        self.save_config_patcher.stop()

    def _make_branches(self, entries):
        """Build a branches dict from a list of (name, branchId, extras) tuples."""
        branches = {}
        for name, branch_id, extras in entries:
            meta = {"branchId": branch_id}
            meta.update(extras)
            branches[name] = meta
        return branches

    def _make_topic(self, resource_id, name, content):
        """Create a Topic with all required fields."""
        return Topic(
            resource_id=resource_id,
            name=name,
            actions="",
            content=content,
            example_queries=[],
        )

    def test_on_main_with_no_branch_name_raises_value_error(self):
        """Calling diff_branch() while on main without specifying a branch raises ValueError."""
        self.project.branch_id = "main"
        self.mock_api.get_branches.return_value = self._make_branches([("main", "main", {})])

        with self.assertRaises(ValueError) as ctx:
            self.project.diff_branch()
        self.assertIn("Cannot diff main branch", str(ctx.exception))

    def test_named_branch_not_found_raises_value_error(self):
        """Specifying a branch name that doesn't exist raises ValueError."""
        self.mock_api.get_branches.return_value = self._make_branches(
            [("main", "main", {}), ("feature-a", "branch-a-id", {})]
        )

        with self.assertRaises(ValueError) as ctx:
            self.project.diff_branch(branch_name="nonexistent")
        self.assertIn("does not exist", str(ctx.exception))

    def test_happy_path_returns_diffs(self):
        """diff_branch returns diffs between fork-point parent and current branch state."""
        self.mock_api.get_branches.return_value = self._make_branches(
            [
                ("main", "main", {}),
                (
                    "feature-x",
                    "branch-x-id",
                    {"parentBranchId": "main", "parentSequence": "42"},
                ),
            ]
        )

        parent_topic = self._make_topic("TOPIC-1", "Greetings", "Hello original")
        branch_topic = self._make_topic("TOPIC-1", "Greetings", "Hello updated")
        parent_resources = {Topic: {"TOPIC-1": parent_topic}}
        branch_resources = {Topic: {"TOPIC-1": branch_topic}}

        self.mock_api.pull_branch_resources.side_effect = [
            (parent_resources, []),
            (branch_resources, []),
        ]

        diffs = self.project.diff_branch(branch_name="feature-x")

        self.assertIsNotNone(diffs)
        self.assertEqual(len(diffs), 1)
        topic_path = os.path.join("topics", "greetings.yaml")
        self.assertIn(topic_path, diffs)
        self.assertIn("-content: Hello original", diffs[topic_path])
        self.assertIn("+content: Hello updated", diffs[topic_path])

        # Verify pull_branch_resources called with correct args
        calls = self.mock_api.pull_branch_resources.call_args_list
        self.assertEqual(calls[0].args, ("main", 42))
        self.assertEqual(calls[1].args, ("branch-x-id",))

    def test_no_changes_returns_none(self):
        """When parent and branch have identical resources, diff_branch returns None."""
        self.mock_api.get_branches.return_value = self._make_branches(
            [
                ("main", "main", {}),
                (
                    "feature-y",
                    "branch-y-id",
                    {"parentBranchId": "main", "parentSequence": "10"},
                ),
            ]
        )

        topic = self._make_topic("TOPIC-1", "Hours", "9am-5pm")
        identical_resources = {Topic: {"TOPIC-1": topic}}

        self.mock_api.pull_branch_resources.side_effect = [
            (identical_resources, []),
            (deepcopy(identical_resources), []),
        ]

        result = self.project.diff_branch(branch_name="feature-y")
        self.assertIsNone(result)

    def test_null_parent_sequence_falls_back_to_latest(self):
        """When parentSequence is null, pull_branch_resources is called with at_sequence=None."""
        self.mock_api.get_branches.return_value = self._make_branches(
            [
                ("main", "main", {}),
                (
                    "feature-z",
                    "branch-z-id",
                    {"parentBranchId": "main", "parentSequence": None},
                ),
            ]
        )

        topic = self._make_topic("TOPIC-1", "Hours", "9am-5pm")
        self.mock_api.pull_branch_resources.side_effect = [
            ({Topic: {"TOPIC-1": topic}}, []),
            ({Topic: {"TOPIC-1": deepcopy(topic)}}, []),
        ]

        self.project.diff_branch(branch_name="feature-z")

        # Parent projection should be fetched with at_sequence=None (latest)
        parent_call = self.mock_api.pull_branch_resources.call_args_list[0]
        self.assertEqual(parent_call.args[0], "main")
        self.assertIsNone(parent_call.args[1])

    def test_file_path_filtering(self):
        """Only diffs matching the provided file_paths are returned."""
        self.mock_api.get_branches.return_value = self._make_branches(
            [
                ("main", "main", {}),
                (
                    "feature-f",
                    "branch-f-id",
                    {"parentBranchId": "main", "parentSequence": "5"},
                ),
            ]
        )

        topic_a = self._make_topic("TOPIC-A", "Topic A", "old A")
        topic_b = self._make_topic("TOPIC-B", "Topic B", "old B")
        parent_resources = {
            Topic: {"TOPIC-A": topic_a, "TOPIC-B": topic_b},
        }

        topic_a_new = self._make_topic("TOPIC-A", "Topic A", "new A")
        topic_b_new = self._make_topic("TOPIC-B", "Topic B", "new B")
        branch_resources = {
            Topic: {"TOPIC-A": topic_a_new, "TOPIC-B": topic_b_new},
        }

        self.mock_api.pull_branch_resources.side_effect = [
            (parent_resources, []),
            (branch_resources, []),
        ]

        topic_a_path = os.path.join("topics", "topic_a.yaml")
        diffs = self.project.diff_branch(branch_name="feature-f", file_paths=[topic_a_path])

        self.assertIsNotNone(diffs)
        self.assertIn(topic_a_path, diffs)
        topic_b_path = os.path.join("topics", "topic_b.yaml")
        self.assertNotIn(topic_b_path, diffs)

    def test_file_path_filtering_no_matches_returns_none(self):
        """When file_paths filter excludes all diffs, returns None."""
        self.mock_api.get_branches.return_value = self._make_branches(
            [
                ("main", "main", {}),
                (
                    "feature-g",
                    "branch-g-id",
                    {"parentBranchId": "main", "parentSequence": "5"},
                ),
            ]
        )

        topic = self._make_topic("TOPIC-1", "Hours", "old")
        topic_new = self._make_topic("TOPIC-1", "Hours", "new")

        self.mock_api.pull_branch_resources.side_effect = [
            ({Topic: {"TOPIC-1": topic}}, []),
            ({Topic: {"TOPIC-1": topic_new}}, []),
        ]

        result = self.project.diff_branch(
            branch_name="feature-g",
            file_paths=["nonexistent/file.yaml"],
        )
        self.assertIsNone(result)

    def test_current_branch_used_when_no_name_specified(self):
        """When no branch_name given, uses the current branch."""
        self.project.branch_id = "branch-cur-id"
        self.mock_api.branch_id = "branch-cur-id"
        self.mock_api.get_branches.return_value = self._make_branches(
            [
                ("main", "main", {}),
                (
                    "current-branch",
                    "branch-cur-id",
                    {"parentBranchId": "main", "parentSequence": "7"},
                ),
            ]
        )

        topic = self._make_topic("TOPIC-1", "FAQ", "same")
        self.mock_api.pull_branch_resources.side_effect = [
            ({Topic: {"TOPIC-1": topic}}, []),
            ({Topic: {"TOPIC-1": deepcopy(topic)}}, []),
        ]

        result = self.project.diff_branch()
        self.assertIsNone(result)

        # Should have used the current branch's metadata
        branch_call = self.mock_api.pull_branch_resources.call_args_list[1]
        self.assertEqual(branch_call.args, ("branch-cur-id",))


class GetBranchesReturnTypeTest(unittest.TestCase):
    """Tests for the updated get_branches return type (dict of metadata dicts)."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.mock_api = MagicMock()
        self.project._api_handler = self.mock_api
        self.save_config_patcher = patch.object(AgentStudioProject, "save_config")
        self.save_config_patcher.start()

    def tearDown(self):
        self.save_config_patcher.stop()

    def test_returns_current_branch_name_and_metadata_dict(self):
        """get_branches returns (current_name, {name: metadata_dict})."""
        self.project.branch_id = "branch-abc"
        self.mock_api.branch_id = "branch-abc"
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main"},
            "my-feature": {"branchId": "branch-abc", "parentBranchId": "main"},
        }

        current_name, branches = self.project.get_branches()

        self.assertEqual(current_name, "my-feature")
        self.assertIn("main", branches)
        self.assertIn("my-feature", branches)
        self.assertEqual(branches["my-feature"]["branchId"], "branch-abc")
        self.assertEqual(branches["my-feature"]["parentBranchId"], "main")

    def test_returns_none_when_local_branch_not_found(self):
        """When the local branch_id doesn't match any remote branch, current_name is None."""
        self.project.branch_id = "deleted-branch-id"
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main"},
        }

        current_name, branches = self.project.get_branches()

        self.assertIsNone(current_name)
        self.assertEqual(len(branches), 1)


class BranchTaggingTest(unittest.TestCase):
    """Tests for AgentStudioProject.tag_branch and untag_branch."""

    BRANCHES = {
        "main": {"branchId": "main"},
        "feature-a": {"branchId": "branch-a", "parentBranchId": "main"},
    }

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.mock_api = MagicMock()
        self.mock_api.get_branches.return_value = deepcopy(self.BRANCHES)
        self.mock_api.tag_branch.return_value = True
        self.mock_api.untag_branch.return_value = True
        self.project._api_handler = self.mock_api
        self.save_config_patcher = patch.object(AgentStudioProject, "save_config")
        self.save_config_patcher.start()
        self._set_current_branch("branch-a")

    def tearDown(self):
        self.save_config_patcher.stop()

    def _set_current_branch(self, branch_id: str) -> None:
        """Put the project and its API handler on the given branch.

        The ``api_handler`` property re-reads ``branch_id`` from the handler on
        every access, so both sides have to agree.
        """
        self.project.branch_id = branch_id
        self.mock_api.branch_id = branch_id

    def test_tags_current_branch_by_default(self):
        """With no branch name the current branch's id is tagged."""
        self.assertTrue(self.project.tag_branch())

        self.mock_api.tag_branch.assert_called_once_with("branch-a")

    def test_untags_current_branch_by_default(self):
        """With no branch name the current branch's id is untagged."""
        self.assertTrue(self.project.untag_branch())

        self.mock_api.untag_branch.assert_called_once_with("branch-a")

    def test_named_branch_is_resolved_to_its_id(self):
        """An explicit branch name is resolved to the branch id before the API call."""
        self._set_current_branch("main")

        self.project.tag_branch("feature-a")

        self.mock_api.tag_branch.assert_called_once_with("branch-a")

    def test_rejects_unknown_branch_name(self):
        """A name that is not in the branch list is refused before any API call."""
        for method in (self.project.tag_branch, self.project.untag_branch):
            with self.subTest(method=method.__name__):
                with self.assertRaises(ValueError) as ctx:
                    method("no-such-branch")

                self.assertIn("no-such-branch", str(ctx.exception))

        self.mock_api.tag_branch.assert_not_called()
        self.mock_api.untag_branch.assert_not_called()

    def test_rejects_current_branch_missing_from_branch_list(self):
        """A local branch id with no remote counterpart is reported rather than tagged."""
        self._set_current_branch("branch-gone")

        for method in (self.project.tag_branch, self.project.untag_branch):
            with self.subTest(method=method.__name__):
                with self.assertRaises(ValueError) as ctx:
                    method()

                self.assertIn("branch-gone", str(ctx.exception))

    def test_rejects_main_branch(self):
        """Main carries the live deployment, so it can be neither tagged nor untagged."""
        self._set_current_branch("main")

        with self.assertRaises(ValueError) as ctx:
            self.project.tag_branch()
        self.assertIn("Tagging 'main' branch is not supported", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx:
            self.project.untag_branch()
        self.assertIn("Untagging 'main' branch is not supported", str(ctx.exception))

        self.mock_api.tag_branch.assert_not_called()
        self.mock_api.untag_branch.assert_not_called()

    def test_rejects_main_when_named_explicitly(self):
        """Naming main explicitly is refused the same way as being on it."""
        self._set_current_branch("branch-a")

        with self.assertRaises(ValueError):
            self.project.tag_branch("main")

        self.mock_api.tag_branch.assert_not_called()

    def test_api_failure_is_returned_to_the_caller(self):
        """A False from the API layer is passed through, not raised."""
        self.mock_api.tag_branch.return_value = False
        self.mock_api.untag_branch.return_value = False

        self.assertFalse(self.project.tag_branch())
        self.assertFalse(self.project.untag_branch())


class UsingSimplifiedDeploymentsTest(unittest.TestCase):
    """Tests for the AgentStudioProject.using_simplified_deployments property."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.mock_api = MagicMock()
        self.mock_api.branch_id = "main"
        self.mock_api.feature_flag_enabled.return_value = True
        self.project._api_handler = self.mock_api
        self.save_config_patcher = patch.object(AgentStudioProject, "save_config")
        self.save_config_patcher.start()

    def tearDown(self):
        self.save_config_patcher.stop()

    def _build_project(self, flag_value: bool) -> AgentStudioProject:
        """Build a fresh project whose flag resolves to the given value.

        A fresh instance is required per value because the property is cached.
        """
        project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        api = MagicMock()
        api.branch_id = "main"
        api.feature_flag_enabled.return_value = flag_value
        project._api_handler = api
        return project

    def test_reads_the_deployment_simplification_flag_for_this_project(self):
        """The flag is looked up by key and scoped to the project's region and id."""
        self.assertTrue(self.project.using_simplified_deployments)

        self.mock_api.feature_flag_enabled.assert_called_once_with(
            key="deployment-simplification",
            region=self.project.region,
            project_id=self.project.project_id,
            account_id=self.project.account_id,
            default=False,
        )

    def test_defaults_to_disabled_when_the_flag_cannot_be_read(self):
        """`default=False` is passed so an unreachable PostHog gates the new commands off."""
        self.project.using_simplified_deployments

        self.assertFalse(self.mock_api.feature_flag_enabled.call_args.kwargs["default"])

    def test_returns_the_flag_value(self):
        """Whatever the flag resolves to is what the property reports."""
        for value in (True, False):
            with self.subTest(value=value):
                project = self._build_project(value)

                self.assertEqual(project.using_simplified_deployments, value)

    def test_flag_is_evaluated_once_and_cached(self):
        """Repeated reads reuse the cached value instead of re-evaluating the flag."""
        first = self.project.using_simplified_deployments
        second = self.project.using_simplified_deployments

        self.assertEqual(first, second)
        self.mock_api.feature_flag_enabled.assert_called_once()

    def test_does_not_query_deployments_when_flag_is_disabled(self):
        """Deployments are only fetched once the feature flag is confirmed enabled."""
        project = self._build_project(flag_value=False)

        self.assertFalse(project.using_simplified_deployments)
        project.api_handler.get_deployments.assert_not_called()

    def _deployment(
        self,
        created_at: str,
        version_hash: str = "v1",
        deleted: bool = False,
        tag: Optional[str] = None,
    ) -> dict:
        """Build a minimal deployment dict for convergence checks."""
        deployment = {
            "created_at": created_at,
            "version_hash": version_hash,
            "deleted": deleted,
        }
        if tag is not None:
            deployment["deployment_metadata"] = {"tag": tag}
        return deployment

    def _set_deployments(self, api: MagicMock, live: list, sandbox: list) -> None:
        """Stub get_deployments to return a different list per client_env."""
        api.get_deployments.side_effect = (
            lambda *args, **kwargs: live if kwargs["client_env"] == "live" else sandbox
        )

    def _assert_converged(self, live: list, sandbox: list, expected: bool) -> None:
        self._set_deployments(self.mock_api, live=live, sandbox=sandbox)
        self.project.__dict__.pop("using_simplified_deployments", None)

        self.assertEqual(self.project.using_simplified_deployments, expected)

    def test_a_sandbox_mirror_of_live_is_converged(self):
        """A publish to live is mirrored into sandbox moments later.

        The mirror is newer but holds the same version, so the project is
        converged. Comparing timestamps instead of versions would report this
        routine case as diverged and drop the project out of the model.
        """
        self._assert_converged(
            live=[self._deployment("Mon, 01 Jan 2026 12:00:00 GMT", version_hash="abc")],
            sandbox=[self._deployment("Mon, 01 Jan 2026 12:00:09 GMT", version_hash="abc")],
            expected=True,
        )

    def test_a_sandbox_deployment_of_its_own_is_not_converged(self):
        """A sandbox deployment holding a different version means main has moved."""
        self._assert_converged(
            live=[self._deployment("Mon, 01 Jan 2026 12:00:00 GMT", version_hash="abc")],
            sandbox=[self._deployment("Mon, 01 Jan 2026 13:00:00 GMT", version_hash="def")],
            expected=False,
        )

    def test_an_older_sandbox_deployment_does_not_affect_convergence(self):
        """Only the newest deployment main owns is compared against live."""
        self._assert_converged(
            live=[self._deployment("Mon, 01 Jan 2026 12:00:00 GMT", version_hash="abc")],
            sandbox=[self._deployment("Mon, 01 Jan 2026 10:00:00 GMT", version_hash="old")],
            expected=True,
        )

    def test_converges_when_no_deployments_exist_in_either_environment(self):
        """With no deployments anywhere there is no version to disagree on."""
        self._assert_converged(live=[], sandbox=[], expected=True)

    def test_a_tagged_sandbox_deployment_proves_simplified_deployments(self):
        """Tagging a branch deploys it to sandbox, which only simplified allows.

        Its version is the branch's, not main's, so the comparison below would
        otherwise read it as diverged.
        """
        self._assert_converged(
            live=[self._deployment("Mon, 01 Jan 2026 12:00:00 GMT", version_hash="abc")],
            sandbox=[
                self._deployment(
                    "Tue, 02 Jan 2026 12:00:00 GMT", version_hash="branch", tag="internal"
                )
            ],
            expected=True,
        )

    def test_a_tagged_deployment_does_not_override_the_flag(self):
        """The rollout flag is still the first condition."""
        project = self._build_project(flag_value=False)
        self._set_deployments(
            project.api_handler,
            live=[],
            sandbox=[self._deployment("Tue, 02 Jan 2026 12:00:00 GMT", tag="internal")],
        )

        self.assertFalse(project.using_simplified_deployments)

    def test_a_deleted_tagged_deployment_does_not_prove_anything(self):
        """Removing the tag soft-deletes its deployment.

        The untagged sandbox deployment alongside it holds main's version, and
        live has not caught up — so the tag must not short-circuit to converged.
        """
        self._assert_converged(
            live=[self._deployment("Mon, 01 Jan 2026 12:00:00 GMT", version_hash="abc")],
            sandbox=[
                self._deployment(
                    "Wed, 03 Jan 2026 12:00:00 GMT",
                    version_hash="branch",
                    tag="internal",
                    deleted=True,
                ),
                self._deployment("Tue, 02 Jan 2026 12:00:00 GMT", version_hash="def"),
            ],
            expected=False,
        )

    def test_is_not_converged_when_a_version_hash_is_missing(self):
        """Two unknown versions are not a match.

        Draft deploys record an empty hash. Reporting converged here would claim
        live holds main's version without being able to know it.
        """
        for live_hash, main_hash in (("", "abc"), ("abc", ""), ("", ""), (None, None)):
            with self.subTest(live=live_hash, main=main_hash):
                self._assert_converged(
                    live=[
                        self._deployment("Mon, 01 Jan 2026 12:00:00 GMT", version_hash=live_hash)
                    ],
                    sandbox=[
                        self._deployment("Tue, 02 Jan 2026 12:00:00 GMT", version_hash=main_hash)
                    ],
                    expected=False,
                )

    def test_is_not_converged_when_version_hash_is_absent_entirely(self):
        """A row with no version_hash key at all is treated the same as an empty one."""
        self._set_deployments(
            self.mock_api,
            live=[{"created_at": "Mon, 01 Jan 2026 12:00:00 GMT", "deleted": False}],
            sandbox=[{"created_at": "Tue, 02 Jan 2026 12:00:00 GMT", "deleted": False}],
        )
        self.project.__dict__.pop("using_simplified_deployments", None)

        self.assertFalse(self.project.using_simplified_deployments)

    def test_is_not_converged_without_a_live_deployment(self):
        """Nothing has reached live, so live cannot hold main's version."""
        self._assert_converged(
            live=[],
            sandbox=[self._deployment("Mon, 01 Jan 2026 12:00:00 GMT")],
            expected=False,
        )

    def test_skips_deleted_deployments_to_find_the_head(self):
        """A deleted deployment is not treated as the head of its environment."""
        self._assert_converged(
            live=[
                self._deployment(
                    "Mon, 01 Jan 2026 14:00:00 GMT", version_hash="deleted", deleted=True
                ),
                self._deployment("Mon, 01 Jan 2026 10:00:00 GMT", version_hash="abc"),
            ],
            sandbox=[self._deployment("Mon, 01 Jan 2026 12:00:00 GMT", version_hash="abc")],
            expected=True,
        )

    def test_head_does_not_depend_on_response_ordering(self):
        """The newest deployment is found by date, not by list position."""
        self._assert_converged(
            live=[
                self._deployment("Mon, 01 Jan 2026 10:00:00 GMT", version_hash="old"),
                self._deployment("Mon, 01 Jan 2026 14:00:00 GMT", version_hash="abc"),
            ],
            sandbox=[self._deployment("Mon, 01 Jan 2026 12:00:00 GMT", version_hash="mid")],
            expected=True,
        )


class ExperimentsTest(unittest.TestCase):
    """Tests for the AgentStudioProject experiment methods."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.mock_api = MagicMock()
        self.mock_api.branch_id = "main"
        self.project._api_handler = self.mock_api

    def _set_eligibility(self, simplified: bool, mode: DeploymentMode) -> None:
        """Seed the cached simplified-deployments flag and the deployment mode."""
        self.project.__dict__["using_simplified_deployments"] = simplified
        self.project._deployment_mode = mode

    def test_experiments_enabled_with_simplified_deployments_and_branches(self):
        """Simplified deployments plus a branch-capable mode enables experiments."""
        for mode in (DeploymentMode.RELEASES, DeploymentMode.RELEASES_BRANCHES):
            with self.subTest(mode=mode):
                self._set_eligibility(simplified=True, mode=mode)

                self.assertTrue(self.project.experiments_enabled)

    def test_experiments_disabled_in_simple_mode(self):
        """A 'simple' mode project has no branch to test, so experiments are off."""
        self._set_eligibility(simplified=True, mode=DeploymentMode.SIMPLE)

        self.assertFalse(self.project.experiments_enabled)

    def test_experiments_disabled_without_simplified_deployments(self):
        """The classic deployment model does not support experiments."""
        self._set_eligibility(simplified=False, mode=DeploymentMode.RELEASES)

        self.assertFalse(self.project.experiments_enabled)

    def test_list_experiments_unwraps_the_experiments_list(self):
        """The API response's 'experiments' list is returned directly."""
        self.mock_api.list_experiments.return_value = {"experiments": [{"id": "exp-1"}]}

        result = self.project.list_experiments(limit=5, offset=10)

        self.assertEqual(result, [{"id": "exp-1"}])
        self.assertEqual(self.mock_api.list_experiments.call_args.kwargs["offset"], 10)

    def test_list_experiments_missing_key_returns_empty_list(self):
        """A response with no 'experiments' key is treated as no experiments."""
        self.mock_api.list_experiments.return_value = {}

        self.assertEqual(self.project.list_experiments(), [])

    def test_get_running_experiments_asks_the_platform_for_running_only(self):
        """Several experiments can run at once, so all the running ones are returned."""
        self.mock_api.list_experiments.return_value = {
            "experiments": [{"id": "exp-2"}, {"id": "exp-1"}]
        }

        result = self.project.get_running_experiments()

        self.assertEqual([e["id"] for e in result], ["exp-2", "exp-1"])
        self.assertEqual(self.mock_api.list_experiments.call_args.kwargs["status"], "running")

    def test_get_running_experiments_returns_empty_list_when_none(self):
        """A project with nothing running has no running experiments."""
        self.mock_api.list_experiments.return_value = {"experiments": []}

        self.assertEqual(self.project.get_running_experiments(), [])

    def test_create_experiment_rejects_when_the_running_limit_is_reached(self):
        """The platform runs at most 8 experiments at once, so a ninth is refused locally."""
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main"},
            "v2": {"branchId": "br-v2", "parentBranchId": "main"},
        }
        self.mock_api.list_experiments.return_value = {
            "experiments": [{"id": f"exp-{i}", "name": f"Test {i}"} for i in range(8)]
        }

        with self.assertRaisesRegex(ValueError, "already has 8 running experiments"):
            self.project.create_experiment("ninth", "br-v2", 30)

        self.mock_api.create_experiment.assert_not_called()

    def test_create_experiment_rejects_a_branch_already_under_test(self):
        """A branch can be the variant of only one running experiment."""
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main"},
            "v2": {"branchId": "br-v2", "parentBranchId": "main"},
        }
        self.mock_api.list_experiments.return_value = {
            "experiments": [
                {
                    "id": "exp-1",
                    "name": "Greeting test",
                    "versions": [
                        {"kind": "control", "branch_id": "main"},
                        {"kind": "release", "branch_id": "br-v2"},
                    ],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "already under test in experiment 'Greeting test'"):
            self.project.create_experiment("again", "br-v2", 30)

        self.mock_api.create_experiment.assert_not_called()

    def test_get_experiment_returns_api_response(self):
        """get_experiment returns the platform response for the given ID directly."""
        self.mock_api.get_experiment.return_value = {"id": "exp-1", "name": "v2 test"}

        result = self.project.get_experiment("exp-1")

        self.assertEqual(result, {"id": "exp-1", "name": "v2 test"})

    def test_create_end_and_update_forward_project_scope(self):
        """Mutating calls are scoped to this project's region, account and id."""
        scope = {
            "region": self.project.region,
            "account_id": self.project.account_id,
            "project_id": self.project.project_id,
        }

        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main"},
            "v2": {"branchId": "br-v2", "parentBranchId": "main"},
        }
        self.mock_api.list_experiments.return_value = {"experiments": []}

        self.project.create_experiment("v2", "br-v2", 30)
        self.project.get_experiment("exp-1")
        self.project.end_experiment("exp-1", "br-v2")
        self.project.update_experiment("exp-1", name="renamed")

        self.mock_api.create_experiment.assert_called_once_with(
            **scope, name="v2", branch_id="br-v2", traffic_percentage=30
        )
        self.mock_api.get_experiment.assert_called_once_with(**scope, experiment_id="exp-1")
        self.mock_api.end_experiment.assert_called_once_with(
            **scope,
            experiment_id="exp-1",
            chosen_branch_id="br-v2",
            acknowledge_active_experiment=False,
        )
        self.mock_api.update_experiment.assert_called_once_with(
            **scope, experiment_id="exp-1", name="renamed", branch_id=None, traffic_percentage=None
        )

    def test_create_experiment_rejects_invalid_input(self):
        """Validation lives on the project so programmatic callers get it too."""
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main"},
            "child": {"branchId": "br-child", "parentBranchId": "br-v2"},
            "stale": {"branchId": "br-stale", "parentBranchId": "main", "isDiverged": True},
        }
        cases = {
            "empty name": (" ", "br-stale", 50, "name is required"),
            "traffic out of range": ("v2", "br-stale", 100, "between 1 and 99"),
            "unknown branch": ("v2", "br-nope", 50, "No branch found"),
            "main": ("v2", "main", 50, "Cannot test 'main'"),
            "child branch": ("v2", "br-child", 50, "not a top-level branch"),
            "diverged branch": ("v2", "br-stale", 50, "diverged"),
        }
        for label, (name, branch_id, traffic, message) in cases.items():
            with self.subTest(label), self.assertRaisesRegex(ValueError, message):
                self.project.create_experiment(name, branch_id, traffic)

        self.mock_api.create_experiment.assert_not_called()


class DeploymentModePropertyTest(unittest.TestCase):
    """Tests for the AgentStudioProject.deployment_mode property."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.mock_api = MagicMock()
        self.mock_api.branch_id = "main"
        self.project._api_handler = self.mock_api
        self.save_config_patcher = patch.object(AgentStudioProject, "save_config")
        self.save_config_patcher.start()

    def tearDown(self):
        self.save_config_patcher.stop()

    def _resolve(self, project_info: dict, simplified: bool) -> DeploymentMode:
        """Resolve the mode for the given remote project and simplified state."""
        self.project._deployment_mode = None
        self.project.__dict__["using_simplified_deployments"] = simplified
        self.mock_api.get_project.return_value = project_info
        return self.project.deployment_mode

    def test_template_child_is_simple(self):
        """A project with a parent template ref is simple, whether or not simplified is on."""
        for simplified in (True, False):
            with self.subTest(simplified=simplified):
                mode = self._resolve({"parent_template_ref_id": "tmpl-1"}, simplified)

                self.assertEqual(mode, DeploymentMode.SIMPLE)

    def test_simplified_project_gets_sub_branches(self):
        """A non-template project gets releases_branches once simplified is on."""
        for payload in (
            {"projectId": "test_project"},
            {"parent_template_ref_id": None, "config": None},
        ):
            with self.subTest(payload=payload):
                mode = self._resolve(payload, simplified=True)

                self.assertEqual(mode, DeploymentMode.RELEASES_BRANCHES)

    def test_non_simplified_project_is_releases(self):
        """A non-template project stays on releases while simplified is off."""
        mode = self._resolve({"parent_template_ref_id": None}, simplified=False)

        self.assertEqual(mode, DeploymentMode.RELEASES)

    def test_stored_config_mode_is_ignored(self):
        """The stored config.deployment_mode no longer affects the resolved mode."""
        for stored in ("simple", "releases", "releases_branches"):
            for simplified, expected in (
                (True, DeploymentMode.RELEASES_BRANCHES),
                (False, DeploymentMode.RELEASES),
            ):
                with self.subTest(stored=stored, simplified=simplified):
                    mode = self._resolve({"config": {"deployment_mode": stored}}, simplified)

                    self.assertEqual(mode, expected)

    def test_mode_is_fetched_once_and_cached(self):
        """Repeated reads reuse the cached mode instead of re-querying the API."""
        self.mock_api.get_project.return_value = {"parent_template_ref_id": "tmpl-1"}

        first = self.project.deployment_mode
        second = self.project.deployment_mode

        self.assertEqual(first, second)
        self.mock_api.get_project.assert_called_once()


class CreateBranchDeploymentModeTest(unittest.TestCase):
    """Tests for the deployment-mode guards in AgentStudioProject.create_branch."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.mock_api = MagicMock()
        self.mock_api.create_branch.return_value = "new-branch-id"
        self.project._api_handler = self.mock_api
        self.save_config_patcher = patch.object(AgentStudioProject, "save_config")
        self.mock_save_config = self.save_config_patcher.start()
        self.pull_patcher = patch.object(
            AgentStudioProject, "pull_project", return_value=([], {})
        )
        self.mock_pull = self.pull_patcher.start()
        self.diffs_patcher = patch.object(AgentStudioProject, "get_diffs", return_value={})
        self.mock_get_diffs = self.diffs_patcher.start()
        self._set_current_branch("main")

    def tearDown(self):
        self.save_config_patcher.stop()
        self.pull_patcher.stop()
        self.diffs_patcher.stop()

    def _set_deployment_mode(self, mode: str) -> None:
        """Put the project in the given deployment mode."""
        self.project._deployment_mode = DeploymentMode(mode)

    def _set_current_branch(self, branch_id: str) -> None:
        """Put the project and its API handler on the given branch."""
        self.project.branch_id = branch_id
        self.mock_api.branch_id = branch_id

    # -- simple mode: at most one branch may exist at a time --

    def test_simple_mode_creates_branch_when_only_main_exists(self):
        """In simple mode a branch can be created while main is the only branch."""
        self._set_deployment_mode("simple")
        self._set_current_branch("main")
        self.mock_api.get_branches.return_value = {"main": {"branchId": "main"}}

        new_branch_id = self.project.create_branch("my-feature")

        self.assertEqual(new_branch_id, "new-branch-id")
        self.mock_api.create_branch.assert_called_once_with("my-feature", "main")
        self.assertEqual(self.project.branch_id, "new-branch-id")
        self.mock_save_config.assert_called()

    def test_simple_mode_rejects_second_branch(self):
        """In simple mode a second branch is refused while another branch exists."""
        self._set_deployment_mode("simple")
        self._set_current_branch("main")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main"},
            "existing": {"branchId": "branch-existing", "parentBranchId": "main"},
        }

        with self.assertRaises(ValueError) as ctx:
            self.project.create_branch("my-feature")

        self.assertIn("simple deployment mode", str(ctx.exception))
        self.mock_api.create_branch.assert_not_called()
        self.assertEqual(self.project.branch_id, "main")

    # -- releases mode: branches may only be created from main --

    def test_releases_mode_creates_branch_from_main(self):
        """In releases mode main is a valid source branch."""
        self._set_deployment_mode("releases")
        self._set_current_branch("main")

        new_branch_id = self.project.create_branch("my-feature")

        self.assertEqual(new_branch_id, "new-branch-id")
        self.mock_api.create_branch.assert_called_once_with("my-feature", "main")
        self.assertEqual(self.project.branch_id, "new-branch-id")

    def test_releases_mode_rejects_non_main_source_branch(self):
        """In releases mode creating a branch from another branch is refused."""
        self._set_deployment_mode("releases")
        self._set_current_branch("branch-feature-a")

        with self.assertRaises(ValueError) as ctx:
            self.project.create_branch("my-feature")

        self.assertIn("releases deployment mode", str(ctx.exception))
        self.mock_api.create_branch.assert_not_called()
        self.assertEqual(self.project.branch_id, "branch-feature-a")

    # -- releases_branches mode: source branch must be a direct child of main --

    def test_releases_branches_mode_creates_branch_from_direct_child_of_main(self):
        """A branch whose parent is main may be used as the source branch."""
        self._set_deployment_mode("releases_branches")
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main"},
            "feature-a": {"branchId": "branch-feature-a", "parentBranchId": "main"},
        }

        new_branch_id = self.project.create_branch("my-feature")

        self.assertEqual(new_branch_id, "new-branch-id")
        self.mock_api.create_branch.assert_called_once_with("my-feature", "branch-feature-a")
        self.assertEqual(self.project.branch_id, "new-branch-id")
        self.mock_save_config.assert_called()

    def test_releases_branches_mode_rejects_grandchild_of_main(self):
        """A branch whose parent is not main is too deep to branch from again."""
        self._set_deployment_mode("releases_branches")
        self._set_current_branch("branch-feature-a-child")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main"},
            "feature-a": {"branchId": "branch-feature-a", "parentBranchId": "main"},
            "feature-a-child": {
                "branchId": "branch-feature-a-child",
                "parentBranchId": "branch-feature-a",
            },
        }

        with self.assertRaises(ValueError) as ctx:
            self.project.create_branch("my-feature")

        self.assertIn("depth", str(ctx.exception))
        self.mock_api.create_branch.assert_not_called()

    def test_releases_branches_mode_rejects_branch_missing_from_remote(self):
        """A local branch that no longer exists remotely cannot be branched from."""
        self._set_deployment_mode("releases_branches")
        self._set_current_branch("branch-deleted")
        self.mock_api.get_branches.return_value = {"main": {"branchId": "main"}}

        with self.assertRaises(ValueError):
            self.project.create_branch("my-feature")

        self.mock_api.create_branch.assert_not_called()

    def test_releases_branches_mode_creates_branch_from_main(self):
        """Main itself may be used as the source branch, even though it has no parent."""
        self._set_deployment_mode("releases_branches")
        self._set_current_branch("main")
        self.mock_api.get_branches.return_value = {"main": {"branchId": "main", "name": "main"}}

        new_branch_id = self.project.create_branch("my-feature")

        self.assertEqual(new_branch_id, "new-branch-id")
        self.mock_api.create_branch.assert_called_once_with("my-feature", "main")
        self.assertEqual(self.project.branch_id, "new-branch-id")
        self.mock_save_config.assert_called()

    # -- source_branch_name: create from a branch other than the current one --

    def test_named_source_branch_overrides_the_current_branch(self):
        """Passing source_branch_name resolves that branch's id and validates against it,
        not against whatever branch the user currently has checked out."""
        self._set_deployment_mode("releases_branches")
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main", "name": "main"},
            "feature-a": {"branchId": "branch-feature-a", "parentBranchId": "main"},
            "feature-b": {"branchId": "branch-feature-b", "parentBranchId": "main"},
        }

        new_branch_id = self.project.create_branch("my-feature", source_branch_name="feature-b")

        self.assertEqual(new_branch_id, "new-branch-id")
        self.mock_api.create_branch.assert_called_once_with("my-feature", "branch-feature-b")
        self.assertEqual(self.project.branch_id, "new-branch-id")

    def _on_feature_a(self) -> None:
        self._set_deployment_mode("releases_branches")
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main", "name": "main"},
            "feature-a": {"branchId": "branch-feature-a", "parentBranchId": "main"},
        }

    def test_creating_from_another_branch_pulls_its_files(self):
        """The new branch holds the source branch's content, so its files are pulled, as a
        switch does."""
        self._on_feature_a()

        self.project.create_branch("my-feature", source_branch_name="main")

        self.mock_pull.assert_called_once_with(force=True)

    def test_creating_from_another_branch_with_changes_is_refused(self):
        """Uncommitted changes would be replaced, so nothing is created without force."""
        self._on_feature_a()
        self.mock_get_diffs.return_value = {"topics/a.yaml": "changed"}

        with self.assertRaisesRegex(ValueError, "uncommitted changes"):
            self.project.create_branch("my-feature", source_branch_name="main")

        self.mock_api.create_branch.assert_not_called()
        self.mock_pull.assert_not_called()
        self.assertEqual(self.project.branch_id, "branch-feature-a")

    def test_force_creates_from_another_branch_and_discards_changes(self):
        self._on_feature_a()
        self.mock_get_diffs.return_value = {"topics/a.yaml": "changed"}

        self.project.create_branch("my-feature", source_branch_name="main", force=True)

        self.mock_api.create_branch.assert_called_once_with("my-feature", "main")
        self.mock_pull.assert_called_once_with(force=True)

    def test_creating_from_the_current_branch_leaves_the_files(self):
        """A branch made from the current branch holds what the files already track."""
        self._set_deployment_mode("releases_branches")
        self._set_current_branch("main")
        self.mock_api.get_branches.return_value = {"main": {"branchId": "main"}}

        self.project.create_branch("my-feature", source_branch_name="main")
        self.project.create_branch("other-feature")

        self.mock_pull.assert_not_called()

    def test_unknown_source_branch_is_rejected_without_creating(self):
        """Naming a branch that does not exist remotely fails before anything is created."""
        self._set_deployment_mode("releases_branches")
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {"main": {"branchId": "main"}}

        with self.assertRaises(ValueError) as ctx:
            self.project.create_branch("my-feature", source_branch_name="no-such-branch")

        self.assertEqual(str(ctx.exception), "Branch 'no-such-branch' does not exist.")
        self.mock_api.create_branch.assert_not_called()
        self.assertEqual(self.project.branch_id, "branch-feature-a")

    def test_deployment_mode_guards_validate_the_named_source_not_the_current_branch(self):
        """The same per-mode guards apply, but keyed off source_branch_name when given."""
        branches = {
            "main": {"branchId": "main", "name": "main"},
            "feature-a": {"branchId": "branch-feature-a", "parentBranchId": "main"},
            "feature-b": {"branchId": "branch-feature-b", "parentBranchId": "main"},
            "feature-b-child": {
                "branchId": "branch-feature-b-child",
                "parentBranchId": "branch-feature-b",
            },
        }
        cases = {
            "releases allows main by name from elsewhere": ("releases", "main", None),
            "releases rejects a named non-main source": (
                "releases",
                "feature-b",
                "releases deployment mode",
            ),
            "releases_branches rejects a named grandchild of main": (
                "releases_branches",
                "feature-b-child",
                "depth",
            ),
        }
        for description, (mode, source_branch_name, expected_error) in cases.items():
            with self.subTest(description):
                self.project._deployment_mode = None  # deployment_mode caches on first access
                self._set_deployment_mode(mode)
                self._set_current_branch("branch-feature-a")
                self.mock_api.get_branches.return_value = branches
                self.mock_api.create_branch.reset_mock()

                if expected_error:
                    with self.assertRaises(ValueError) as ctx:
                        self.project.create_branch(
                            "my-feature", source_branch_name=source_branch_name
                        )
                    self.assertIn(expected_error, str(ctx.exception))
                    self.mock_api.create_branch.assert_not_called()
                else:
                    self.project.create_branch("my-feature", source_branch_name=source_branch_name)
                    self.mock_api.create_branch.assert_called_once_with("my-feature", "main")


class MergeBranchTest(unittest.TestCase):
    """Tests for AgentStudioProject.merge_branch."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.mock_api = MagicMock()
        self.mock_api.merge_branch.return_value = (True, [], [])
        self.project._api_handler = self.mock_api
        self.save_config_patcher = patch.object(AgentStudioProject, "save_config")
        self.mock_save_config = self.save_config_patcher.start()
        # merge_branch refuses to run with uncommitted changes; default to a clean tree.
        self.get_diffs_patcher = patch.object(AgentStudioProject, "get_diffs", return_value={})
        self.mock_get_diffs = self.get_diffs_patcher.start()
        # A successful merge switches to the parent branch; assert on the call, don't sync.
        self.switch_branch_patcher = patch.object(
            AgentStudioProject, "switch_branch", return_value=(True, {})
        )
        self.mock_switch_branch = self.switch_branch_patcher.start()

    def tearDown(self):
        patch.stopall()

    def _set_current_branch(self, branch_id: str) -> None:
        """Put the project and its API handler on the given branch."""
        self.project.branch_id = branch_id
        self.mock_api.branch_id = branch_id

    def test_merging_direct_child_of_main_switches_to_main(self):
        """A branch whose parent is main lands the user back on main after merging."""
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main", "name": "main"},
            "feature-a": {
                "branchId": "branch-feature-a",
                "name": "feature-a",
                "parentBranchId": "main",
            },
        }

        result = self.project.merge_branch("ship it")

        self.assertEqual(result, (True, [], []))
        self.mock_api.merge_branch.assert_called_once_with(
            message="ship it", conflict_resolutions=None, acknowledge_active_experiment=False
        )
        self.mock_switch_branch.assert_called_once_with("main", force=True)

    def test_merging_with_unresolvable_parent_falls_back_to_main(self):
        """If parentBranchId is missing/unresolvable, the merge still succeeds and lands on main."""
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main", "name": "main"},
            "feature-a": {
                "branchId": "branch-feature-a",
                "name": "feature-a",
                # No parentBranchId — simulates a branch created before lineage tracking existed.
            },
        }

        result = self.project.merge_branch("ship it")

        self.assertEqual(result, (True, [], []))
        self.mock_switch_branch.assert_called_once_with("main", force=True)

    def test_merging_grandchild_switches_to_its_parent_branch(self):
        """A branch nested under a release branch lands on that release branch, not main."""
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main", "name": "main"},
            "Release 1": {
                "branchId": "branch-release-1",
                "name": "Release 1",
                "parentBranchId": "main",
            },
            "feature-a": {
                "branchId": "branch-feature-a",
                "name": "feature-a",
                "parentBranchId": "branch-release-1",
            },
        }

        result = self.project.merge_branch("ship it")

        self.assertEqual(result, (True, [], []))
        self.mock_switch_branch.assert_called_once_with("Release 1", force=True)

    def test_failed_merge_returns_conflicts_and_stays_on_branch(self):
        """When the platform reports a failure, conflicts pass through and no switch happens."""
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main", "name": "main"},
            "feature-a": {
                "branchId": "branch-feature-a",
                "name": "feature-a",
                "parentBranchId": "main",
            },
        }
        conflicts = [{"path": ["flows", "f1", "name"], "oursValue": "a", "theirsValue": "b"}]
        errors = [{"path": ["flows", "f1"], "message": "boom"}]
        self.mock_api.merge_branch.return_value = (False, conflicts, errors)

        success, returned_conflicts, returned_errors = self.project.merge_branch("ship it")

        self.assertFalse(success)
        self.assertEqual(returned_conflicts, conflicts)
        self.assertEqual(returned_errors, errors)
        self.mock_switch_branch.assert_not_called()

    def _merge_blocked_by_experiment(self, acknowledge: bool) -> list[dict]:
        """Merge feature-a into main while the platform reports a running experiment."""
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main", "name": "main"},
            "feature-a": {
                "branchId": "branch-feature-a",
                "name": "feature-a",
                "parentBranchId": "main",
            },
        }
        blocked = {
            "path": [],
            "message": "API Error 409: {'error_code': 'AB_TEST_ACTIVE', 'error': 'End it'}",
        }
        self.mock_api.merge_branch.return_value = (False, [], [blocked])

        success, _, errors = self.project.merge_branch(
            "ship it", acknowledge_active_experiment=acknowledge
        )

        self.assertFalse(success)
        self.assertIs(
            self.mock_api.merge_branch.call_args.kwargs["acknowledge_active_experiment"],
            acknowledge,
        )
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["path"], [])
        return errors

    def test_experiment_block_explains_how_to_acknowledge(self):
        """Without the acknowledgement, the error says how to give it."""
        errors = self._merge_blocked_by_experiment(acknowledge=False)

        self.assertIn("--acknowledge-experiment", errors[0]["message"])
        self.assertIn("acknowledge_active_experiment=True", errors[0]["message"])

    def test_experiment_block_after_acknowledging_says_to_end_it(self):
        """When the project doesn't allow it even acknowledged, the error says to end it."""
        errors = self._merge_blocked_by_experiment(acknowledge=True)

        self.assertIn("End the experiment", errors[0]["message"])
        self.assertNotIn("--acknowledge-experiment", errors[0]["message"])

    def test_merging_from_main_is_rejected(self):
        """Main has nothing to merge into, so merging from it is refused."""
        self._set_current_branch("main")
        self.mock_api.get_branches.return_value = {"main": {"branchId": "main", "name": "main"}}

        with self.assertRaises(ValueError) as ctx:
            self.project.merge_branch("ship it")

        self.assertIn("main", str(ctx.exception))
        self.mock_api.merge_branch.assert_not_called()

    def test_merging_branch_missing_from_remote_is_rejected(self):
        """A local branch that no longer exists remotely cannot be merged."""
        self._set_current_branch("branch-deleted")
        self.mock_api.get_branches.return_value = {"main": {"branchId": "main", "name": "main"}}

        with self.assertRaises(ValueError) as ctx:
            self.project.merge_branch("ship it")

        self.assertIn("branch-deleted", str(ctx.exception))
        self.mock_api.merge_branch.assert_not_called()

    def test_merging_with_uncommitted_changes_is_rejected(self):
        """Local edits must be pushed before merging."""
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main", "name": "main"},
            "feature-a": {
                "branchId": "branch-feature-a",
                "name": "feature-a",
                "parentBranchId": "main",
            },
        }
        self.mock_get_diffs.return_value = {"flows/my_flow.yaml": "some diff"}

        with self.assertRaises(ValueError) as ctx:
            self.project.merge_branch("ship it")

        self.assertIn("uncommitted", str(ctx.exception))
        self.mock_api.merge_branch.assert_not_called()

    def test_conflict_resolution_without_strategy_is_rejected(self):
        """Every conflict resolution must say how the conflict should be resolved."""
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main", "name": "main"},
            "feature-a": {
                "branchId": "branch-feature-a",
                "name": "feature-a",
                "parentBranchId": "main",
            },
        }

        with self.assertRaises(ValueError) as ctx:
            self.project.merge_branch("ship it", conflict_resolutions=[{"path": ["flows", "f1"]}])

        self.assertIn("strategy", str(ctx.exception))
        self.mock_api.merge_branch.assert_not_called()

    def test_conflict_resolution_with_unknown_strategy_is_rejected(self):
        """Only 'ours', 'theirs', and 'base' are valid resolution strategies."""
        self._set_current_branch("branch-feature-a")
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": "main", "name": "main"},
            "feature-a": {
                "branchId": "branch-feature-a",
                "name": "feature-a",
                "parentBranchId": "main",
            },
        }

        with self.assertRaises(ValueError) as ctx:
            self.project.merge_branch(
                "ship it",
                conflict_resolutions=[{"path": ["flows", "f1"], "strategy": "mine"}],
            )

        self.assertIn("mine", str(ctx.exception))
        self.mock_api.merge_branch.assert_not_called()


class RtcPullEnvTest(unittest.TestCase):
    """Tests for AgentStudioProject.rtc_pull_env writing RTC files to disk."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project = AgentStudioProject.from_dict(deepcopy(EMPTY_PROJECT_DATA), self.temp_dir)
        self.env_dir = os.path.join(self.temp_dir, "real_time_configuration", "draft_and_sandbox")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _read_json(self, file_name: str) -> object:
        with open(os.path.join(self.env_dir, file_name), "r", encoding="utf-8") as f:
            return json.load(f)

    def test_pull_env_writes_schema_and_data_returned_by_api(self):
        """Schema and variables from the API are written to schema.json and data.json."""
        config = {
            "schema": {"type": "object", "properties": {"flag": {"type": "boolean"}}},
            "variables": {"flag": True},
            "lastUpdated": "2026-01-01T00:00:00Z",
        }

        with patch.object(AgentStudioProject, "rtc_fetch_config", return_value=config):
            result = self.project.rtc_pull_env("sandbox")

        self.assertEqual(result["environment"], "sandbox")
        self.assertEqual(self._read_json("schema.json"), config["schema"])
        self.assertEqual(self._read_json("data.json"), config["variables"])

    def test_pull_env_writes_empty_dicts_when_api_returns_null(self):
        """A project with no RTC configured writes {} to disk, never literal null.

        The API returns explicit JSON null (not a missing key) for schema/variables when
        RTC has never been configured, and null is not valid content for these files.
        """
        config = {"schema": None, "variables": None, "lastUpdated": "2026-01-01T00:00:00Z"}

        with patch.object(AgentStudioProject, "rtc_fetch_config", return_value=config):
            self.project.rtc_pull_env("sandbox")

        self.assertEqual(self._read_json("schema.json"), {})
        self.assertEqual(self._read_json("data.json"), {})

    def test_pull_env_metadata_records_empty_dicts_when_api_returns_null(self):
        """The stored baseline metadata is {} rather than being left unset on null."""
        config = {"schema": None, "variables": None, "lastUpdated": "2026-01-01T00:00:00Z"}

        with patch.object(AgentStudioProject, "rtc_fetch_config", return_value=config):
            self.project.rtc_pull_env("sandbox")

        self.assertEqual(self.project.rtc_metadata["sandbox"]["base_schema"], {})
        self.assertEqual(self.project.rtc_metadata["sandbox"]["base_data"], {})
        self.assertEqual(
            self.project.rtc_metadata["sandbox"]["last_updated"], "2026-01-01T00:00:00Z"
        )

    def test_pull_env_null_config_round_trips_through_rtc_load_local(self):
        """Files written from a null API response can be read back as empty dicts."""
        config = {"schema": None, "variables": None, "lastUpdated": "2026-01-01T00:00:00Z"}

        with patch.object(AgentStudioProject, "rtc_fetch_config", return_value=config):
            self.project.rtc_pull_env("sandbox")

        loaded = self.project.rtc_load_local("sandbox")

        self.assertEqual(loaded, {"schema": {}, "variables": {}})

    def test_pull_env_schema_only_does_not_write_data_file(self):
        """schema_only writes schema.json and leaves data.json absent."""
        config = {"schema": {"type": "object"}, "variables": {"flag": True}, "lastUpdated": "T1"}

        with patch.object(AgentStudioProject, "rtc_fetch_config", return_value=config):
            result = self.project.rtc_pull_env("sandbox", schema_only=True)

        self.assertNotIn("data_file", result)
        self.assertTrue(os.path.exists(os.path.join(self.env_dir, "schema.json")))
        self.assertFalse(os.path.exists(os.path.join(self.env_dir, "data.json")))


class SyncIdsWithSandboxTest(unittest.TestCase):
    """Tests for sync_ids_with_sandbox adopting sandbox resource ids."""

    LOCAL_FLOW_ID = "FLOW_CONFIG-test_flow"
    SANDBOX_FLOW_ID = "FLOW-sandbox-assigned-id"

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.project.branch_id = "branch-1"
        self.mock_api = MagicMock()
        self.mock_api.branch_id = "branch-1"
        self.mock_api.send_queued_commands.return_value = True
        self.project._api_handler = self.mock_api
        patch.object(AgentStudioProject, "save_config").start()
        self.addCleanup(patch.stopall)

    def _sandbox_resources_with_reassigned_flow_id(self, without_start_step: bool = False):
        """Sandbox resources identical to local, except test_flow has a different flow id.

        Mirrors a flow that was created on main after the branch was cut: the files are the
        same, but the platform assigned the flow a new id, so the sandbox steps carry a
        `{sandbox_flow_id}_{step_id}` composite resource id.

        Args:
            without_start_step: omit the start step from the sandbox, so it looks like a
                step added on this branch with no sandbox counterpart.
        """
        sandbox = deepcopy(self.project.resources)
        for resource_type, resources_by_id in sandbox.items():
            rekeyed = {}
            for resource in resources_by_id.values():
                if isinstance(resource, FlowConfig) and resource.resource_id == self.LOCAL_FLOW_ID:
                    resource.resource_id = self.SANDBOX_FLOW_ID
                elif getattr(resource, "flow_id", None) == self.LOCAL_FLOW_ID:
                    if without_start_step and resource.resource_id.endswith("_start_step"):
                        continue
                    resource.flow_id = self.SANDBOX_FLOW_ID
                    resource.resource_id = resource.resource_id.replace(
                        self.LOCAL_FLOW_ID, self.SANDBOX_FLOW_ID, 1
                    )
                rekeyed[resource.resource_id] = resource
            sandbox[resource_type] = rekeyed
        return sandbox

    def test_start_step_is_bare_step_id_when_sandbox_reassigned_the_flow_id(self):
        """The synced flow config's start_step keeps only the step id, with no flow id prefix.

        start_step is stored as a name locally and resolved back to an id by stripping the
        flow id prefix off the step's composite resource id. If the mapping's flow_id is the
        stale local one while the step id has already moved to the sandbox flow id, nothing
        is stripped and the platform rejects the flow with "Start step ID does not exist".
        """
        sandbox_resources = self._sandbox_resources_with_reassigned_flow_id()

        with patch.object(
            AgentStudioProject, "get_remote_resources_by_name", return_value=(sandbox_resources, [])
        ):
            self.assertTrue(self.project.sync_ids_with_sandbox())

        synced_flow = self.project.resources[FlowConfig][self.SANDBOX_FLOW_ID]
        self.assertEqual(synced_flow.start_step, "start_step")

    def test_start_step_is_bare_step_id_when_the_start_step_is_new_on_the_branch(self):
        """A start step with no sandbox counterpart is still re-pointed at the synced flow id.

        A step added on the branch keeps its `{local_flow_id}_{step_id}` id, so if only
        flow_id is translated the prefix and flow_id disagree and the flow id stays welded
        onto start_step exactly as it did in the unfixed case.
        """
        sandbox_resources = self._sandbox_resources_with_reassigned_flow_id(without_start_step=True)

        with patch.object(
            AgentStudioProject, "get_remote_resources_by_name", return_value=(sandbox_resources, [])
        ):
            self.assertTrue(self.project.sync_ids_with_sandbox())

        synced_flow = self.project.resources[FlowConfig][self.SANDBOX_FLOW_ID]
        self.assertEqual(synced_flow.start_step, "start_step")

    def test_branch_only_step_is_rekeyed_onto_the_sandbox_flow_id(self):
        """A step added on the branch adopts the sandbox flow id in its composite id."""
        sandbox_resources = self._sandbox_resources_with_reassigned_flow_id(without_start_step=True)

        with patch.object(
            AgentStudioProject, "get_remote_resources_by_name", return_value=(sandbox_resources, [])
        ):
            self.project.sync_ids_with_sandbox()

        steps = self.project.resources[FlowStep]
        self.assertIn(f"{self.SANDBOX_FLOW_ID}_start_step", steps)
        self.assertNotIn(f"{self.LOCAL_FLOW_ID}_start_step", steps)
        # No step is left straddling the two flow ids.
        self.assertEqual(
            [
                step.resource_id
                for step in steps.values()
                if step.flow_id == self.SANDBOX_FLOW_ID
                and not step.resource_id.startswith(f"{self.SANDBOX_FLOW_ID}_")
            ],
            [],
        )

    def test_two_flows_reassigned_at_once_do_not_contaminate_each_other(self):
        """Each flow's steps are re-keyed onto their own flow's synced id.

        `FLOW_CONFIG-test_flow` is a string prefix of `FLOW_CONFIG-test_flow_with_punctuation`,
        so a rewrite that matched flow ids by substring rather than per-resource could strip
        the wrong prefix and move one flow's steps under the other.
        """
        other_local_id = "FLOW_CONFIG-test_flow_with_punctuation"
        other_sandbox_id = "FLOW-sandbox-other-id"
        renames = {self.LOCAL_FLOW_ID: self.SANDBOX_FLOW_ID, other_local_id: other_sandbox_id}

        sandbox = deepcopy(self.project.resources)
        for resource_type, resources_by_id in sandbox.items():
            rekeyed = {}
            for resource in resources_by_id.values():
                if isinstance(resource, FlowConfig) and resource.resource_id in renames:
                    resource.resource_id = renames[resource.resource_id]
                elif getattr(resource, "flow_id", None) in renames:
                    old_flow_id = resource.flow_id
                    resource.flow_id = renames[old_flow_id]
                    if resource.resource_id.startswith(f"{old_flow_id}_"):
                        resource.resource_id = (
                            f"{resource.flow_id}_"
                            f"{resource.resource_id.removeprefix(f'{old_flow_id}_')}"
                        )
                rekeyed[resource.resource_id] = resource
            sandbox[resource_type] = rekeyed

        with patch.object(
            AgentStudioProject, "get_remote_resources_by_name", return_value=(sandbox, [])
        ):
            self.assertTrue(self.project.sync_ids_with_sandbox())

        self.assertEqual(
            self.project.resources[FlowConfig][self.SANDBOX_FLOW_ID].start_step, "start_step"
        )
        self.assertEqual(
            self.project.resources[FlowConfig][other_sandbox_id].start_step, "welcome_step"
        )
        # Every step sits under its own flow's synced id, with a matching composite prefix.
        for step in self.project.resources[FlowStep].values():
            if step.flow_id in renames.values():
                self.assertTrue(
                    step.resource_id.startswith(f"{step.flow_id}_"),
                    f"{step.resource_id} does not sit under its flow {step.flow_id}",
                )

    def test_flow_scoped_function_ids_are_not_rewritten(self):
        """Flow-scoped functions keep their ids: only composite step ids embed the flow id.

        A Function belonging to a flow carries a flow_id but its resource_id
        (`FUNCTION-process_data`) does not embed it. Prepending the synced flow id to such
        an id would corrupt it, so the rewrite must apply only to composite ids.
        """
        sandbox_resources = self._sandbox_resources_with_reassigned_flow_id()
        flow_scoped_function_ids = {
            function.resource_id
            for function in self.project.resources[Function].values()
            if getattr(function, "flow_id", None) == self.LOCAL_FLOW_ID
        }
        self.assertTrue(flow_scoped_function_ids, "fixture must have flow-scoped functions")

        with patch.object(
            AgentStudioProject, "get_remote_resources_by_name", return_value=(sandbox_resources, [])
        ):
            self.project.sync_ids_with_sandbox()

        synced_function_ids = set(self.project.resources[Function])
        self.assertTrue(flow_scoped_function_ids <= synced_function_ids)
        self.assertEqual(
            [rid for rid in synced_function_ids if rid.startswith(f"{self.SANDBOX_FLOW_ID}_")],
            [],
        )

    def test_flow_and_steps_adopt_sandbox_ids(self):
        """Both the flow config and its steps are re-keyed onto the sandbox flow id."""
        sandbox_resources = self._sandbox_resources_with_reassigned_flow_id()

        with patch.object(
            AgentStudioProject, "get_remote_resources_by_name", return_value=(sandbox_resources, [])
        ):
            self.project.sync_ids_with_sandbox()

        self.assertIn(self.SANDBOX_FLOW_ID, self.project.resources[FlowConfig])
        self.assertNotIn(self.LOCAL_FLOW_ID, self.project.resources[FlowConfig])

        start_step = self.project.resources[FlowStep][f"{self.SANDBOX_FLOW_ID}_start_step"]
        self.assertEqual(start_step.flow_id, self.SANDBOX_FLOW_ID)

    def test_ids_unchanged_when_sandbox_ids_already_match(self):
        """A sandbox whose ids already match the branch leaves local resource ids alone."""
        with patch.object(
            AgentStudioProject,
            "get_remote_resources_by_name",
            return_value=(deepcopy(self.project.resources), []),
        ):
            self.assertTrue(self.project.sync_ids_with_sandbox())

        self.assertIn(self.LOCAL_FLOW_ID, self.project.resources[FlowConfig])
        self.assertEqual(
            self.project.resources[FlowConfig][self.LOCAL_FLOW_ID].start_step, "start_step"
        )

    def test_no_op_sync_sends_no_commands(self):
        """A sandbox identical to the branch stages nothing and sends no commands.

        Every command in a sync batch is another chance for the platform to reject the
        batch, so a sync with nothing to change must be a genuine no-op.
        """
        with patch.object(
            AgentStudioProject,
            "get_remote_resources_by_name",
            return_value=(deepcopy(self.project.resources), []),
        ):
            self.assertTrue(self.project.sync_ids_with_sandbox())

        self.assertFalse(self.mock_api.send_queued_commands.called)

    def test_content_change_is_still_detected(self):
        """A resource whose stored content differs from disk is still staged.

        Guards the no-op assertion above against passing for the wrong reason: sync must
        stage real differences rather than having been made blind to them.
        """
        staged = {}
        self.project.resources[FlowStep][
            f"{self.LOCAL_FLOW_ID}_start_step"
        ].prompt = "a prompt that does not match the file on disk"

        with (
            patch.object(
                AgentStudioProject,
                "get_remote_resources_by_name",
                return_value=(deepcopy(self.project.resources), []),
            ),
            patch.object(
                AgentStudioProject,
                "_stage_commands",
                side_effect=lambda _s, _n, updated, _d: staged.update(updated=updated),
            ),
        ):
            self.project.sync_ids_with_sandbox()

        updated_ids = {rid for by_id in staged.get("updated", {}).values() for rid in by_id}
        self.assertIn(f"{self.LOCAL_FLOW_ID}_start_step", updated_ids)

    def test_raises_on_main_branch(self):
        """Syncing ids while on main is not allowed."""
        self.project.branch_id = "main"

        with self.assertRaises(ValueError) as ctx:
            self.project.sync_ids_with_sandbox()
        self.assertIn("Cannot sync ids while on main branch", str(ctx.exception))

    def test_raises_when_there_are_uncommitted_changes(self):
        """Uncommitted local changes must be committed before ids can be synced."""
        with patch.object(
            AgentStudioProject, "get_diffs", return_value={"topics/topic_1.yaml": "a diff"}
        ):
            with self.assertRaises(ValueError) as ctx:
                self.project.sync_ids_with_sandbox()
        self.assertIn("uncommitted changes", str(ctx.exception))


class FetchParentResourcesTest(unittest.TestCase):
    """Tests for _fetch_parent_resources pulling the branch this one was cut from.

    Both push and sync-ids lean on this to learn the ids the parent already assigned, so
    a branch with no resolvable parent must answer "no parent" rather than fall through
    to whichever branch happens to be current.
    """

    PARENT_BRANCH_ID = "main-branch-id"

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.mock_api = MagicMock()
        self.mock_api.get_branches.return_value = {
            "main": {"branchId": self.PARENT_BRANCH_ID},
            "feature-a": {"branchId": "branch-1", "parentBranchId": self.PARENT_BRANCH_ID},
            "orphan": {"branchId": "branch-2"},
        }
        self.project._api_handler = self.mock_api
        self._on_branch("branch-1")
        patch.object(AgentStudioProject, "save_config").start()
        self.addCleanup(patch.stopall)

    def _on_branch(self, branch_id: str) -> None:
        """Put the project on a branch, as the api handler also reports the current one."""
        self.project.branch_id = branch_id
        self.mock_api.branch_id = branch_id

    @patch("poly.project.AgentStudioInterface")
    def test_resources_are_pulled_from_the_parent_branch(self, mock_interface):
        """The pull goes to the parent's branch id, not the branch we are standing on."""
        parent_resources = {Topic: {"TOPIC-parent": "the parent's topic"}}
        mock_interface.return_value.pull_resources.return_value = (parent_resources, [], [])

        self.assertEqual(self.project._fetch_parent_resources(), parent_resources)
        self.assertIn(self.PARENT_BRANCH_ID, mock_interface.call_args[0])

    @patch("poly.project.AgentStudioInterface")
    def test_main_branch_has_no_parent(self, mock_interface):
        """Main is the root, so there is nothing to pull."""
        self._on_branch(self.PARENT_BRANCH_ID)

        self.assertEqual(self.project._fetch_parent_resources(), {})
        mock_interface.assert_not_called()

    @patch("poly.project.AgentStudioInterface")
    def test_branch_without_a_recorded_parent_has_no_parent(self, mock_interface):
        """A branch the platform records no parent for is treated as having none."""
        self._on_branch("branch-2")

        self.assertEqual(self.project._fetch_parent_resources(), {})
        mock_interface.assert_not_called()

    @patch("poly.project.AgentStudioInterface")
    def test_branch_that_no_longer_exists_remotely_has_no_parent(self, mock_interface):
        """A locally known branch that is gone from the remote resolves to no parent."""
        self._on_branch("deleted-branch-id")

        self.assertEqual(self.project._fetch_parent_resources(), {})
        mock_interface.assert_not_called()


class SyncIdsWithParentTest(unittest.TestCase):
    """Tests for sync_ids_with_parent resolving the branch's own parent branch.

    Syncing ids without naming a branch means "sync with whatever branch this one was
    cut from", which is fetched from the platform. Falling back to main is only for
    when that parent cannot be resolved: a branch cut from another branch would
    otherwise silently adopt main's ids.
    """

    LOCAL_FLOW_ID = "FLOW_CONFIG-test_flow"
    PARENT_FLOW_ID = "FLOW-parent-assigned-id"

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.project.branch_id = "branch-1"
        self.mock_api = MagicMock()
        self.mock_api.branch_id = "branch-1"
        self.mock_api.send_queued_commands.return_value = True
        self.project._api_handler = self.mock_api
        patch.object(AgentStudioProject, "save_config").start()
        self.mock_get_remote = patch.object(
            AgentStudioProject, "get_remote_resources_by_name"
        ).start()
        self.mock_get_remote.return_value = (self._resources_with_reassigned_flow_id(), [])
        self.addCleanup(patch.stopall)

    def _resources_with_reassigned_flow_id(self):
        """The fixture's resources, with test_flow carrying the parent's flow id.

        Mirrors a flow created on the parent after this branch was cut: the same files,
        under the id the parent's platform assigned, so steps carry a
        `{parent_flow_id}_{step_id}` composite id.
        """
        parent = deepcopy(self.project.resources)
        for resource_type, resources_by_id in parent.items():
            rekeyed = {}
            for resource in resources_by_id.values():
                if isinstance(resource, FlowConfig) and resource.resource_id == self.LOCAL_FLOW_ID:
                    resource.resource_id = self.PARENT_FLOW_ID
                elif getattr(resource, "flow_id", None) == self.LOCAL_FLOW_ID:
                    resource.flow_id = self.PARENT_FLOW_ID
                    resource.resource_id = resource.resource_id.replace(
                        self.LOCAL_FLOW_ID, self.PARENT_FLOW_ID, 1
                    )
                rekeyed[resource.resource_id] = resource
            parent[resource_type] = rekeyed
        return parent

    def test_unnamed_parent_syncs_against_the_fetched_parent_branch(self):
        """With no branch named, ids come from the branch's own parent, not from main."""
        parent_resources = self._resources_with_reassigned_flow_id()

        with patch.object(
            AgentStudioProject, "_fetch_parent_resources", return_value=parent_resources
        ):
            self.assertTrue(self.project.sync_ids_with_parent())

        self.assertIn(self.PARENT_FLOW_ID, self.project.resources[FlowConfig])
        self.mock_get_remote.assert_not_called()

    def test_unresolvable_parent_falls_back_to_main_with_a_warning(self):
        """A branch whose parent cannot be fetched syncs with main, and says so.

        An empty parent fetch means the parent is unknown, not that it is empty, so
        silently syncing against nothing would leave the branch's ids untouched.
        """
        with patch.object(AgentStudioProject, "_fetch_parent_resources", return_value={}):
            with self.assertLogs("poly.project", level="WARNING") as logs:
                self.assertTrue(self.project.sync_ids_with_parent())

        self.mock_get_remote.assert_called_once_with("main")
        self.assertIn("defaulting to 'main'", "\n".join(logs.output))
        self.assertIn(self.PARENT_FLOW_ID, self.project.resources[FlowConfig])

    def test_named_parent_is_looked_up_by_name_without_fetching_the_parent(self):
        """An explicitly named branch is taken at its word, with no parent lookup."""
        with patch.object(AgentStudioProject, "_fetch_parent_resources") as mock_fetch:
            self.assertTrue(self.project.sync_ids_with_parent(parent_name="release"))

        self.mock_get_remote.assert_called_once_with("release")
        mock_fetch.assert_not_called()

    def test_syncing_on_main_raises_before_any_parent_is_fetched(self):
        """Main has no parent, so the refusal must come before any network call."""
        self.project.branch_id = "main"

        with patch.object(AgentStudioProject, "_fetch_parent_resources") as mock_fetch:
            with self.assertRaises(ValueError) as ctx:
                self.project.sync_ids_with_parent()

        self.assertIn("Cannot sync ids while on main branch", str(ctx.exception))
        mock_fetch.assert_not_called()
        self.mock_get_remote.assert_not_called()


class ResourcesByAbsolutePathTest(unittest.TestCase):
    """Tests for _resources_by_absolute_path flattening a ResourceMap onto file paths."""

    def test_resources_of_every_type_are_keyed_by_their_absolute_path(self):
        """Types are flattened away: the key is the project root joined with file_path."""
        project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        topic = Topic(
            resource_id="TOPIC-1", name="Topic 1", actions="", content="hello", example_queries=[]
        )
        function = Function(
            resource_id="FUNCTION-1",
            name="lookup_order",
            description="Looks an order up.",
            code="def lookup_order(conv):\n    return None\n",
            parameters=[],
        )

        by_path = project._resources_by_absolute_path(
            {Topic: {topic.resource_id: topic}, Function: {function.resource_id: function}}
        )

        self.assertEqual(
            by_path,
            {
                os.path.join(TEST_DIR, "topics", "topic_1.yaml"): topic,
                os.path.join(TEST_DIR, "functions", "lookup_order.py"): function,
            },
        )

    def test_no_resources_gives_an_empty_lookup(self):
        """A branch with no parent produces an empty lookup rather than failing."""
        project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)

        self.assertEqual(project._resources_by_absolute_path({}), {})


class OfflineOnlyApiHandler:
    """An api_handler that answers offline command staging and refuses everything else.

    Staging commands is local bookkeeping, so those calls are served. Every other call -
    listing branches, pulling a parent branch, sending commands - would reach the
    platform, so it raises: that is what makes "the parent projection was used entirely
    offline" something a test can assert rather than assume.
    """

    def __init__(self):
        self.branch_id = "branch-1"
        self.staged_new_resources: dict[type, dict[str, Resource]] = {}

    def get_queued_commands(self) -> list:
        """The queue each push starts with: empty."""
        return []

    def queue_resources(self, *, new_resources, updated_resources, deleted_resources) -> list:
        """Record the resources push wants to create; building commands needs no network."""
        for resource_type, resources_by_id in new_resources.items():
            self.staged_new_resources.setdefault(resource_type, {}).update(resources_by_id)
        return []

    def clear_command_queue(self) -> None:
        """Dry runs throw the staged queue away."""

    def __getattr__(self, name: str):
        """Anything not served offline is a platform call, and must not happen."""
        raise AssertionError(f"push reached the platform via api_handler.{name}")


class PushProjectParentProjectionTest(unittest.TestCase):
    """Tests for push_project adopting parent ids from a supplied parent projection.

    A caller that already holds the parent branch's projection (the Studio backend does)
    can hand it to push instead of having push fetch it. The ids are then adopted with no
    platform call at all, which is what lets a dry run report the ids a real push would
    mint.
    """

    PARENT_TOPIC_ID = "TOPIC-parent-assigned-id"
    # The smallest projection Topic.from_projection accepts: one topic whose name maps
    # to the fixture's topics/topic_1.yaml.
    PARENT_PROJECTION = {
        "knowledgeBase": {
            "topics": {
                "ids": [PARENT_TOPIC_ID],
                "entities": {
                    PARENT_TOPIC_ID: {
                        "id": PARENT_TOPIC_ID,
                        "name": "Topic 1",
                        "actions": "",
                        "content": "The parent branch's copy of this topic.",
                    }
                },
            },
            "uninstantiatedTopics": {"ids": [], "entities": {}},
        }
    }

    def setUp(self):
        patch.object(AgentStudioProject, "save_config").start()
        self.addCleanup(patch.stopall)

    def _project_where_topic_1_is_new(self) -> AgentStudioProject:
        """A project that has forgotten Topic 1, so its file looks newly added."""
        project_data = deepcopy(PROJECT_DATA)
        project_data["resources"]["topics"].pop("TOPIC-Topic 1")
        project = AgentStudioProject.from_dict(project_data, TEST_DIR)
        project._api_handler = OfflineOnlyApiHandler()
        return project

    def _staged_topic_ids(self, project: AgentStudioProject) -> dict[str, str]:
        """The name -> id of every topic the push staged as new."""
        return {
            topic.name: topic.resource_id
            for topic in project._api_handler.staged_new_resources.get(Topic, {}).values()
        }

    def test_new_resource_adopts_the_id_from_the_supplied_parent_projection(self):
        """A new file matching the projection is pushed under the parent's id, offline."""
        project = self._project_where_topic_1_is_new()

        success, message, _ = project.push_project(
            dry_run=True,
            skip_validation=True,
            parent_projection_json=self.PARENT_PROJECTION,
        )

        self.assertTrue(success, message)
        self.assertEqual(self._staged_topic_ids(project), {"Topic 1": self.PARENT_TOPIC_ID})

    def test_empty_parent_projection_means_no_parent_and_mints_a_fresh_id(self):
        """An empty projection is "this branch has no parent", not "go and look".

        The branch really may have no parent, so an empty dict must be honoured as an
        answer: ids are minted as they always were, still without a platform call.
        """
        project = self._project_where_topic_1_is_new()

        success, message, _ = project.push_project(
            dry_run=True, skip_validation=True, parent_projection_json={}
        )

        self.assertTrue(success, message)
        self.assertRegex(self._staged_topic_ids(project)["Topic 1"], r"^TOPICS-[a-f0-9]{8}$")

    def test_dry_run_without_a_parent_projection_does_not_fetch_the_parent(self):
        """No projection and no push means no reason to go to the platform for one."""
        project = self._project_where_topic_1_is_new()

        with patch.object(AgentStudioProject, "_fetch_parent_resources") as mock_fetch:
            success, message, _ = project.push_project(dry_run=True, skip_validation=True)

        self.assertTrue(success, message)
        mock_fetch.assert_not_called()
        self.assertRegex(self._staged_topic_ids(project)["Topic 1"], r"^TOPICS-[a-f0-9]{8}$")

    def test_dry_run_fetches_the_parent_when_the_test_env_var_is_set(self):
        """The env var is the escape hatch for inspecting the ids a real push would use."""
        project = self._project_where_topic_1_is_new()

        with patch.object(
            AgentStudioProject, "_fetch_parent_resources", return_value={}
        ) as mock_fetch:
            with patch.dict(os.environ, {"POLY_ADK_SYNC_PARENT_IDS_TEST": "1"}):
                success, message, _ = project.push_project(dry_run=True, skip_validation=True)

        self.assertTrue(success, message)
        mock_fetch.assert_called_once_with()

    def test_a_failed_parent_fetch_is_reported_as_an_api_error(self):
        """Whatever the platform call raised, push must say what actually went wrong.

        The raw error (a transport or auth failure) surfaced to the user as an unhandled
        crash with no hint that fetching the parent branch was the step that failed.
        """
        project = self._project_where_topic_1_is_new()
        fetch_failure = RuntimeError("boom")

        with patch.object(AgentStudioProject, "_fetch_parent_resources", side_effect=fetch_failure):
            with patch.dict(os.environ, {"POLY_ADK_SYNC_PARENT_IDS_TEST": "1"}):
                with self.assertRaises(SourcererAPIError) as raised:
                    project.push_project(dry_run=True, skip_validation=True)

        self.assertIn("Failed to fetch parent resources", str(raised.exception))
        self.assertIs(raised.exception.__cause__, fetch_failure)

    def test_a_supplied_parent_projection_never_reaches_the_failing_fetch(self):
        """The projection is the answer, so a broken platform call cannot fail the push."""
        project = self._project_where_topic_1_is_new()

        with patch.object(
            AgentStudioProject, "_fetch_parent_resources", side_effect=RuntimeError("boom")
        ):
            success, message, _ = project.push_project(
                dry_run=True,
                skip_validation=True,
                parent_projection_json=self.PARENT_PROJECTION,
            )

        self.assertTrue(success, message)
        self.assertEqual(self._staged_topic_ids(project), {"Topic 1": self.PARENT_TOPIC_ID})


class FindNewKeptDeletedParentLookupTest(unittest.TestCase):
    """Tests for find_new_kept_deleted minting new resource ids from the parent branch.

    A resource added locally is minted a fresh id, while the same file on the parent
    branch already carries a platform assigned id. Pushing the fresh id would leave one
    file with two ids, which a later merge cannot reconcile, so a new resource whose file
    path-matches a parent resource adopts the parent's id at mint time.
    """

    PARENT_FLOW_ID = "FLOW-parent-assigned-id"
    # The flow id the fixture project already stores, kept when the flow is not new.
    BRANCH_FLOW_ID = "FLOW_CONFIG-test_flow"

    # Built with os.path.join because they are matched against Resource.file_path,
    # which carries native separators (backslashes on Windows).
    FLOW_PATH = os.path.join("flows", "test_flow", "flow_config.yaml")
    STEP_PATH = os.path.join("flows", "test_flow", "steps", "start_step.yaml")
    FUNCTION_STEP_PATH = os.path.join("flows", "test_flow", "function_steps", "process_payment.py")
    FLOW_FUNCTION_PATH = os.path.join("flows", "test_flow", "functions", "process_data.py")
    TOPIC_PATH = os.path.join("topics", "topic_1.yaml")

    def setUp(self):
        # The untouched fixture project stands in for the parent branch: the same files,
        # with ids that tests overwrite with the ones the parent's platform assigned.
        parent_project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.parent_fixtures: dict[str, Resource] = {
            resource.file_path: resource
            for resources_by_id in parent_project.resources.values()
            for resource in resources_by_id.values()
        }

    def _project_where_files_are_new(self, **stored_ids_to_drop: str) -> AgentStudioProject:
        """A project that has forgotten the given resources, so their files look new.

        Args:
            **stored_ids_to_drop: section of test_project.json -> resource id to drop from
                it, e.g. ``topics="TOPIC-Topic 1"``.
        """
        project_data = deepcopy(PROJECT_DATA)
        for section, resource_id in stored_ids_to_drop.items():
            project_data["resources"][section].pop(resource_id)
        return AgentStudioProject.from_dict(project_data, TEST_DIR)

    def _parent(self, relative_path: str, resource_id: str, flow_id: str = None) -> Resource:
        """The parent branch's copy of a fixture file, under the parent's assigned ids."""
        resource = deepcopy(self.parent_fixtures[relative_path])
        resource.resource_id = resource_id
        if flow_id is not None:
            resource.flow_id = flow_id
        return resource

    def _parent_lookup(self, *resources: Resource) -> dict[str, Resource]:
        """Parent resources keyed by absolute file path, exactly as push keys them."""
        return {os.path.join(TEST_DIR, resource.file_path): resource for resource in resources}

    def _mapping_for(self, mappings: list[ResourceMapping], relative_path: str) -> ResourceMapping:
        """The single mapping covering a fixture file."""
        file_path = os.path.join(TEST_DIR, relative_path)
        matches = [mapping for mapping in mappings if mapping.file_path == file_path]
        self.assertEqual(len(matches), 1, f"expected exactly one mapping for {relative_path}")
        return matches[0]

    def test_new_flow_adopts_the_parent_flow_id(self):
        """A new flow config that path-matches the parent takes the parent's id."""
        project = self._project_where_files_are_new(flow_config="FLOW_CONFIG-test_flow")
        parent_lookup = self._parent_lookup(self._parent(self.FLOW_PATH, self.PARENT_FLOW_ID))

        new_mappings, _, _ = project.find_new_kept_deleted(
            project.discover_local_resources(), parent_lookup=parent_lookup
        )

        flow_mapping = self._mapping_for(new_mappings, self.FLOW_PATH)
        self.assertEqual(flow_mapping.resource_id, self.PARENT_FLOW_ID)
        # A flow's flow_id is its own id, so the whole flow moves together.
        self.assertEqual(flow_mapping.flow_id, self.PARENT_FLOW_ID)

    def test_new_flow_without_a_parent_match_is_minted_a_fresh_id(self):
        """A flow with no counterpart on the parent still gets a randomly minted id."""
        project = self._project_where_files_are_new(flow_config="FLOW_CONFIG-test_flow")

        new_mappings, _, _ = project.find_new_kept_deleted(
            project.discover_local_resources(), parent_lookup={}
        )

        flow_mapping = self._mapping_for(new_mappings, self.FLOW_PATH)
        self.assertRegex(flow_mapping.resource_id, r"^FLOW_CONFIG-[a-f0-9]{8}$")
        self.assertEqual(flow_mapping.flow_id, flow_mapping.resource_id)

    def test_new_step_in_a_new_flow_adopts_the_parent_composite_id(self):
        """A new step matching a parent step takes that step's id, prefix and all.

        The parent named the step `greeting` while the local file would mint its own id,
        so the whole composite `{parent_flow_id}_{parent_step_id}` must be adopted.
        """
        project = self._project_where_files_are_new(
            flow_config="FLOW_CONFIG-test_flow",
            flow_steps="FLOW_CONFIG-test_flow_start_step",
        )
        parent_lookup = self._parent_lookup(
            self._parent(self.FLOW_PATH, self.PARENT_FLOW_ID),
            self._parent(
                self.STEP_PATH, f"{self.PARENT_FLOW_ID}_greeting", flow_id=self.PARENT_FLOW_ID
            ),
        )

        new_mappings, _, _ = project.find_new_kept_deleted(
            project.discover_local_resources(), parent_lookup=parent_lookup
        )

        step_mapping = self._mapping_for(new_mappings, self.STEP_PATH)
        self.assertEqual(step_mapping.resource_id, f"{self.PARENT_FLOW_ID}_greeting")
        self.assertEqual(step_mapping.flow_id, self.PARENT_FLOW_ID)

    def test_new_step_without_a_parent_match_is_minted_under_its_flow_id(self):
        """A step the parent does not have is minted a fresh id under the flow it belongs to.

        Step ids embed the flow id as a prefix, and start_step / child_step references are
        resolved by stripping that prefix, so the prefix must agree with the flow_id even
        when only the flow was adopted from the parent.
        """
        project = self._project_where_files_are_new(
            flow_config="FLOW_CONFIG-test_flow",
            flow_steps="FLOW_CONFIG-test_flow_start_step",
        )
        parent_lookup = self._parent_lookup(self._parent(self.FLOW_PATH, self.PARENT_FLOW_ID))

        new_mappings, _, _ = project.find_new_kept_deleted(
            project.discover_local_resources(), parent_lookup=parent_lookup
        )

        step_mapping = self._mapping_for(new_mappings, self.STEP_PATH)
        self.assertRegex(
            step_mapping.resource_id, rf"^{self.PARENT_FLOW_ID}_FLOW_STEPS-[a-f0-9]{{8}}$"
        )
        self.assertEqual(step_mapping.flow_id, self.PARENT_FLOW_ID)

    def test_new_step_in_a_kept_flow_adopts_only_the_parent_bare_step_id(self):
        """A new step in an existing flow keeps this branch's flow id in its prefix.

        The flow is not new, so it keeps this branch's id. Adopting the parent's composite
        id verbatim would file the step under the parent's flow id instead.
        """
        project = self._project_where_files_are_new(flow_steps="FLOW_CONFIG-test_flow_start_step")
        parent_lookup = self._parent_lookup(
            self._parent(
                self.STEP_PATH, f"{self.PARENT_FLOW_ID}_greeting", flow_id=self.PARENT_FLOW_ID
            )
        )

        new_mappings, _, _ = project.find_new_kept_deleted(
            project.discover_local_resources(), parent_lookup=parent_lookup
        )

        step_mapping = self._mapping_for(new_mappings, self.STEP_PATH)
        self.assertEqual(step_mapping.resource_id, f"{self.BRANCH_FLOW_ID}_greeting")
        self.assertEqual(step_mapping.flow_id, self.BRANCH_FLOW_ID)

    def test_new_function_step_adopts_the_parent_composite_id(self):
        """Function steps carry composite ids too, so they adopt them the same way."""
        project = self._project_where_files_are_new(
            flow_config="FLOW_CONFIG-test_flow",
            function_steps="FLOW_CONFIG-test_flow_process_payment",
        )
        parent_lookup = self._parent_lookup(
            self._parent(self.FLOW_PATH, self.PARENT_FLOW_ID),
            self._parent(
                self.FUNCTION_STEP_PATH,
                f"{self.PARENT_FLOW_ID}_take_payment",
                flow_id=self.PARENT_FLOW_ID,
            ),
        )

        new_mappings, _, _ = project.find_new_kept_deleted(
            project.discover_local_resources(), parent_lookup=parent_lookup
        )

        function_step_mapping = self._mapping_for(new_mappings, self.FUNCTION_STEP_PATH)
        self.assertEqual(function_step_mapping.resource_id, f"{self.PARENT_FLOW_ID}_take_payment")
        self.assertEqual(function_step_mapping.flow_id, self.PARENT_FLOW_ID)

    def test_new_flow_scoped_function_adopts_the_parent_id_without_a_flow_prefix(self):
        """A function inside a flow has a flow_id but a standalone id.

        Only step ids embed the flow id, so prefixing a function's id with the flow id
        would corrupt it: the parent's id is adopted exactly as it stands.
        """
        project = self._project_where_files_are_new(functions="FUNCTION-process_data")
        parent_lookup = self._parent_lookup(
            self._parent(
                self.FLOW_FUNCTION_PATH,
                "FUNCTION-parent-process-data",
                flow_id=self.PARENT_FLOW_ID,
            )
        )

        new_mappings, _, _ = project.find_new_kept_deleted(
            project.discover_local_resources(), parent_lookup=parent_lookup
        )

        function_mapping = self._mapping_for(new_mappings, self.FLOW_FUNCTION_PATH)
        self.assertEqual(function_mapping.resource_id, "FUNCTION-parent-process-data")
        self.assertEqual(function_mapping.flow_id, self.BRANCH_FLOW_ID)

    def test_new_topic_adopts_the_parent_id(self):
        """A new topic whose file exists on the parent takes the parent's id."""
        project = self._project_where_files_are_new(topics="TOPIC-Topic 1")
        parent_lookup = self._parent_lookup(
            self._parent(self.TOPIC_PATH, "TOPIC-parent-assigned-id")
        )

        new_mappings, _, _ = project.find_new_kept_deleted(
            project.discover_local_resources(), parent_lookup=parent_lookup
        )

        topic_mapping = self._mapping_for(new_mappings, self.TOPIC_PATH)
        self.assertEqual(topic_mapping.resource_id, "TOPIC-parent-assigned-id")

    def test_new_topic_without_a_parent_match_is_minted_a_fresh_id(self):
        """A topic the parent does not have is minted a random id as before."""
        project = self._project_where_files_are_new(topics="TOPIC-Topic 1")

        new_mappings, _, _ = project.find_new_kept_deleted(
            project.discover_local_resources(), parent_lookup={}
        )

        topic_mapping = self._mapping_for(new_mappings, self.TOPIC_PATH)
        self.assertRegex(topic_mapping.resource_id, r"^TOPICS-[a-f0-9]{8}$")

    def test_parent_ids_are_ignored_when_no_parent_lookup_is_passed(self):
        """Without a parent lookup, minting stays random even for a path the parent has.

        Adopting parent ids is opt-in: every caller that does not ask for it must see the
        behaviour it saw before the feature existed.
        """
        project = self._project_where_files_are_new(topics="TOPIC-Topic 1")
        # Built but deliberately not passed.
        self._parent_lookup(self._parent(self.TOPIC_PATH, "TOPIC-parent-assigned-id"))

        new_mappings, _, _ = project.find_new_kept_deleted(project.discover_local_resources())

        topic_mapping = self._mapping_for(new_mappings, self.TOPIC_PATH)
        self.assertRegex(topic_mapping.resource_id, r"^TOPICS-[a-f0-9]{8}$")

    def test_kept_resources_keep_their_branch_ids_when_the_parent_matches(self):
        """A file the branch already knows keeps its own id, however the parent named it.

        Only newly minted ids may follow the parent: rewriting a kept resource's id would
        orphan every reference the branch has already pushed under the old id.
        """
        project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        parent_lookup = self._parent_lookup(
            self._parent(self.TOPIC_PATH, "TOPIC-parent-assigned-id"),
            self._parent(
                self.STEP_PATH, f"{self.PARENT_FLOW_ID}_greeting", flow_id=self.PARENT_FLOW_ID
            ),
        )

        new_mappings, kept_mappings, _ = project.find_new_kept_deleted(
            project.discover_local_resources(), parent_lookup=parent_lookup
        )

        self.assertEqual(new_mappings, [])
        self.assertEqual(
            self._mapping_for(kept_mappings, self.TOPIC_PATH).resource_id, "TOPIC-Topic 1"
        )
        self.assertEqual(
            self._mapping_for(kept_mappings, self.STEP_PATH).resource_id,
            f"{self.BRANCH_FLOW_ID}_start_step",
        )


class AugmentOriginalWithParentSubresourcesTest(unittest.TestCase):
    """Tests for _augment_original_with_parent_subresources merging parent subresources.

    Subresources (function parameters, flow step conditions) are matched by name when a
    local file is read, so a parameter added on both the parent branch and this branch
    would mint a fresh id here and diverge from the id the parent already gave it. For a
    kept resource that path-matches the parent, the parent's subresources are folded into
    a copy of the branch resource so those names can find an existing id.
    """

    FLOW_ID = "FLOW-test_flow"
    STEP_ID = "start_step"

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)

    def _parameter(self, name: str, parameter_id: str) -> FunctionParameters:
        """A function parameter carrying the id its branch assigned it."""
        return FunctionParameters(
            name=name, type="string", description=f"the {name}", id=parameter_id
        )

    def _function(self, *parameters: FunctionParameters) -> Function:
        """A function whose only interesting content is its parameter list."""
        return Function(
            resource_id="FUNCTION-book_table",
            name="book_table",
            description="Book a table",
            code="def book_table():\n    pass\n",
            parameters=list(parameters),
        )

    def _condition(self, name: str, condition_id: str) -> Condition:
        """A step condition carrying the id its branch assigned it."""
        return Condition(
            resource_id=condition_id,
            name=name,
            condition_type="step_condition",
            step_id=self.STEP_ID,
            flow_id=self.FLOW_ID,
        )

    def _flow_step(self, *conditions: Condition) -> FlowStep:
        """A flow step whose only interesting content is its condition list."""
        return FlowStep(
            resource_id=f"{self.FLOW_ID}_{self.STEP_ID}",
            name="Start step",
            step_id=self.STEP_ID,
            flow_id=self.FLOW_ID,
            flow_name="test_flow",
            step_type=StepType.DEFAULT_STEP,
            prompt="Greet the caller",
            conditions=list(conditions),
        )

    def test_function_inherits_a_parameter_only_the_parent_has(self):
        """A parameter name the branch does not know is appended with the parent's id."""
        branch_function = self._function(self._parameter("party_size", "PARAM-branch-party-size"))
        parent_function = self._function(
            self._parameter("party_size", "PARAM-parent-party-size"),
            self._parameter("seating_area", "PARAM-parent-seating-area"),
        )

        augmented = self.project._augment_original_with_parent_subresources(
            branch_function, parent_function
        )

        self.assertEqual(
            [(param.name, param.id) for param in augmented.parameters],
            [
                ("party_size", "PARAM-branch-party-size"),
                ("seating_area", "PARAM-parent-seating-area"),
            ],
        )

    def test_augmenting_a_function_leaves_the_branch_resource_untouched(self):
        """The branch function keeps its own parameters after augmentation.

        The branch resource is the one held in self.resources and diffed against later,
        so mutating it in place would make the parent's parameters look like local edits.
        """
        branch_function = self._function(self._parameter("party_size", "PARAM-branch-party-size"))
        parent_function = self._function(
            self._parameter("seating_area", "PARAM-parent-seating-area")
        )

        self.project._augment_original_with_parent_subresources(branch_function, parent_function)

        self.assertEqual(
            [(param.name, param.id) for param in branch_function.parameters],
            [("party_size", "PARAM-branch-party-size")],
        )

    def test_function_parameter_present_on_both_keeps_the_branch_version(self):
        """A shared parameter name is not duplicated with the parent's copy."""
        branch_function = self._function(self._parameter("party_size", "PARAM-branch-party-size"))
        parent_function = self._function(self._parameter("party_size", "PARAM-parent-party-size"))

        augmented = self.project._augment_original_with_parent_subresources(
            branch_function, parent_function
        )

        self.assertEqual(
            [(param.name, param.id) for param in augmented.parameters],
            [("party_size", "PARAM-branch-party-size")],
        )

    def test_function_with_nothing_to_inherit_is_returned_as_is(self):
        """With no parent-only parameters the branch function itself comes back."""
        branch_function = self._function(self._parameter("party_size", "PARAM-branch-party-size"))
        parent_function = self._function(self._parameter("party_size", "PARAM-parent-party-size"))

        augmented = self.project._augment_original_with_parent_subresources(
            branch_function, parent_function
        )

        self.assertIs(augmented, branch_function)

    def test_flow_step_inherits_a_condition_only_the_parent_has(self):
        """A condition name the branch does not know is appended with the parent's id."""
        branch_step = self._flow_step(self._condition("wants_table", "COND-branch-wants-table"))
        parent_step = self._flow_step(
            self._condition("wants_table", "COND-parent-wants-table"),
            self._condition("wants_takeaway", "COND-parent-wants-takeaway"),
        )

        augmented = self.project._augment_original_with_parent_subresources(
            branch_step, parent_step
        )

        self.assertEqual(
            [(cond.name, cond.resource_id) for cond in augmented.conditions],
            [
                ("wants_table", "COND-branch-wants-table"),
                ("wants_takeaway", "COND-parent-wants-takeaway"),
            ],
        )

    def test_augmenting_a_flow_step_leaves_the_branch_resource_untouched(self):
        """The branch step keeps its own conditions after augmentation."""
        branch_step = self._flow_step(self._condition("wants_table", "COND-branch-wants-table"))
        parent_step = self._flow_step(
            self._condition("wants_takeaway", "COND-parent-wants-takeaway")
        )

        self.project._augment_original_with_parent_subresources(branch_step, parent_step)

        self.assertEqual(
            [(cond.name, cond.resource_id) for cond in branch_step.conditions],
            [("wants_table", "COND-branch-wants-table")],
        )

    def test_flow_step_condition_present_on_both_keeps_the_branch_version(self):
        """A shared condition name is not duplicated with the parent's copy."""
        branch_step = self._flow_step(self._condition("wants_table", "COND-branch-wants-table"))
        parent_step = self._flow_step(self._condition("wants_table", "COND-parent-wants-table"))

        augmented = self.project._augment_original_with_parent_subresources(
            branch_step, parent_step
        )

        self.assertEqual(
            [(cond.name, cond.resource_id) for cond in augmented.conditions],
            [("wants_table", "COND-branch-wants-table")],
        )

    def test_flow_step_with_nothing_to_inherit_is_returned_as_is(self):
        """With no parent-only conditions the branch step itself comes back."""
        branch_step = self._flow_step(self._condition("wants_table", "COND-branch-wants-table"))
        parent_step = self._flow_step(self._condition("wants_table", "COND-parent-wants-table"))

        augmented = self.project._augment_original_with_parent_subresources(
            branch_step, parent_step
        )

        self.assertIs(augmented, branch_step)

    def test_function_step_is_returned_unchanged_despite_parent_only_parameters(self):
        """A function step is not augmented even though it is a Function subclass.

        Reading a function step off disk takes no known_parameters, so handing it merged
        parameters here would offer ids that the read can never claim.
        """

        def function_step(*parameters: FunctionParameters) -> FunctionStep:
            return FunctionStep(
                resource_id=f"{self.FLOW_ID}_take_payment",
                name="take_payment",
                step_id="take_payment",
                flow_id=self.FLOW_ID,
                flow_name="test_flow",
                code="def take_payment():\n    pass\n",
                parameters=list(parameters),
            )

        branch_step = function_step(self._parameter("amount", "PARAM-branch-amount"))
        parent_step = function_step(
            self._parameter("amount", "PARAM-parent-amount"),
            self._parameter("currency", "PARAM-parent-currency"),
        )

        augmented = self.project._augment_original_with_parent_subresources(
            branch_step, parent_step
        )

        self.assertIs(augmented, branch_step)
        self.assertEqual([param.name for param in augmented.parameters], ["amount"])

    def test_resource_without_named_subresources_is_returned_unchanged(self):
        """A type with no name-matched subresources, such as a topic, is passed through."""
        branch_topic = Topic(
            resource_id="TOPIC-branch-id",
            name="Opening hours",
            actions="Answer the question",
            content="We open at 9am",
            example_queries=["when do you open?"],
        )
        parent_topic = Topic(
            resource_id="TOPIC-parent-id",
            name="Opening hours",
            actions="Answer the question",
            content="We open at 8am",
            example_queries=["when do you open?", "are you open now?"],
        )

        augmented = self.project._augment_original_with_parent_subresources(
            branch_topic, parent_topic
        )

        self.assertIs(augmented, branch_topic)


class TestProjectFixtureIntegrityTest(unittest.TestCase):
    """The test_project fixture must look like a status file a real project would write.

    A real status file is written by save_config from live resources, so every stored
    resource matches what reading the same file off disk produces. When the fixture drifts
    from that, tests exercise states that cannot occur in practice — and, worse, hide the
    ones that can: sync_ids_with_sandbox decides what changed by comparing whole resources,
    so stored values that disagree with disk make a no-op sync look like a real change.
    """

    def setUp(self):
        self.project = AgentStudioProject.from_dict(deepcopy(PROJECT_DATA), TEST_DIR)
        self.mappings = self.project._make_resource_mappings(self.project.resources)
        self.by_relative_path = {
            os.path.relpath(mapping.file_path, self.project.root_path): mapping
            for mapping in self.mappings
        }

    def test_stored_ids_match_their_resource_ids(self):
        """Each resource is stored under a key equal to its own resource_id."""
        mismatched = [
            (resource_type.__name__, stored_id, resource.resource_id)
            for resource_type, by_id in self.project.resources.items()
            for stored_id, resource in by_id.items()
            if resource.resource_id != stored_id
        ]
        self.assertEqual(mismatched, [])

    def test_stored_resources_match_a_disk_read(self):
        """Every stored resource equals the resource read back off disk."""
        compared = 0
        differing = []
        for resource_type, by_id in self.project.resources.items():
            for stored_id, stored in by_id.items():
                mapping = self.by_relative_path.get(stored.file_path)
                if mapping is None:
                    continue
                fresh = self.project.read_local_resource(
                    resource=mapping, resource_mappings=self.mappings
                )
                if not dataclasses.is_dataclass(fresh):
                    continue
                compared += 1
                for field in dataclasses.fields(fresh):
                    if not field.compare:
                        continue
                    stored_value = getattr(stored, field.name, None)
                    disk_value = getattr(fresh, field.name, None)
                    if stored_value != disk_value:
                        differing.append(
                            f"{resource_type.__name__} {stored_id}.{field.name}: "
                            f"stored={stored_value!r} disk={disk_value!r}"
                        )

        # Without this the test passes vacuously if the path keying ever breaks.
        self.assertEqual(compared, len(self.mappings))
        self.assertEqual(differing, [])


class ProjectQueryMetricTest(unittest.TestCase):
    """Tests for AgentStudioProject.query_metric: validation and request building."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api = patch("poly.project.AgentStudioInterface.query_metric").start()
        self.mock_api.return_value = {"columns": [], "rows": []}
        self.addCleanup(patch.stopall)

    def _body(self) -> dict:
        return self.mock_api.call_args.kwargs["body"]

    def test_scopes_the_request_to_the_project(self):
        """The project id and region come from the loaded project."""
        self.project.query_metric("poly_score")

        self.assertEqual(self.mock_api.call_args.args[0], "us-1")
        self.assertEqual(
            self._body(),
            {
                "project_id": "test_project",
                "metric": "poly_score",
                "aggs": ["avg", "conversation_count"],
                "limit": 20,
                "offset": 0,
            },
        )

    def test_date_bounds_are_normalised(self):
        """A bare --to date rolls to the next midnight; Z becomes an offset."""
        self.project.query_metric("poly_score", from_dt="2026-09-01T09:30:00Z", to_dt="2026-09-30")

        self.assertEqual(self._body()["from_datetime"], "2026-09-01T09:30:00+00:00")
        self.assertEqual(self._body()["to_datetime"], "2026-10-01T00:00:00")

    def test_having_values_become_numbers_and_sort_order_is_lowercased(self):
        """Thresholds are sent as floats and the sort order normalised."""
        self.project.query_metric(
            "CSAT",
            ["avg"],
            having=[{"field": "avg", "op": "GTE", "value": "4"}],
            sort={"field": "avg", "order": "DESC"},
        )

        self.assertEqual(self._body()["having"], [{"field": "avg", "op": "gte", "value": 4.0}])
        self.assertEqual(self._body()["sort"], {"field": "avg", "order": "desc"})

    def test_rejects_what_the_data_api_would_reject(self):
        """Every enum and bound is checked locally with a clear message."""
        cases = [
            ({"metric": ""}, "metric name"),
            ({"metric": "x", "aggs": ["median"]}, "Aggregation"),
            ({"metric": "x", "interval": "yearly"}, "Interval"),
            ({"metric": "x", "group_by": ["caller"]}, "Group-by"),
            ({"metric": "x", "channel": ["FAX"]}, "Channel"),
            ({"metric": "x", "client_env": ["prod"]}, "Environment"),
            ({"metric": "x", "limit": 0}, "Limit"),
            ({"metric": "x", "limit": 101}, "Limit"),
            ({"metric": "x", "offset": 1001}, "Offset"),
            ({"metric": "x", "from_dt": "yesterday"}, "YYYY-MM-DD"),
            ({"metric": "x", "filters": [{"metric": "a", "op": "like", "value": "b"}]}, "like"),
            ({"metric": "x", "filters": [{"metric": "a", "op": "in", "value": "b"}]}, "list"),
            ({"metric": "x", "having": [{"field": "median", "op": "gte", "value": 1}]}, "Having"),
            ({"metric": "x", "having": [{"field": "avg", "op": "in", "value": 1}]}, "Having"),
            ({"metric": "x", "having": [{"field": "avg", "op": "gte", "value": "high"}]}, "number"),
            ({"metric": "x", "sort": {"field": "avg", "order": "sideways"}}, "Sort"),
        ]
        for kwargs, fragment in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError) as ctx:
                    self.project.query_metric(**kwargs)
                self.assertIn(fragment, str(ctx.exception))
        self.mock_api.assert_not_called()


class ProjectGetPolyScoreTest(unittest.TestCase):
    """Tests for AgentStudioProject.get_poly_score."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api = patch("poly.project.AgentStudioInterface.query_metric").start()
        self.addCleanup(patch.stopall)

    def test_summary_is_fetched_separately_from_the_table(self):
        """The overall figure comes from an unbucketed query over the same window."""
        self.mock_api.side_effect = [
            {"columns": ["avg", "conversation_count"], "rows": [[4.456, 40]]},
            {"columns": ["bucket", "avg", "conversation_count"], "rows": [["b", 4.0, 10]]},
        ]

        result = self.project.get_poly_score(from_dt="2026-09-01", to_dt="2026-09-30", limit=5)

        overall, table = (c.kwargs["body"] for c in self.mock_api.call_args_list)
        self.assertNotIn("interval", overall)
        self.assertEqual(overall["limit"], 1)
        self.assertEqual(table["interval"], "daily")
        self.assertEqual(table["limit"], 5)
        self.assertEqual(overall["from_datetime"], table["from_datetime"])
        self.assertEqual(
            result["summary"],
            {
                "version": "v2",
                "scale": "1-5",
                "average": 4.46,
                "conversations": 40,
                "from_datetime": "2026-09-01T00:00:00",
                "to_datetime": "2026-10-01T00:00:00",
            },
        )
        self.assertEqual(result["rows"], [["b", 4.0, 10]])
        self.assertEqual({overall["metric"], table["metric"]}, {"poly_score_v2"})

    def test_v1_reads_the_earlier_score(self):
        """``version="v1"`` queries the 0-10 score and says so in the summary."""
        self.mock_api.return_value = {"columns": [], "rows": []}

        result = self.project.get_poly_score(version="v1")

        self.assertEqual(
            {c.kwargs["body"]["metric"] for c in self.mock_api.call_args_list}, {"poly_score"}
        )
        self.assertEqual(result["summary"]["version"], "v1")
        self.assertEqual(result["summary"]["scale"], "0-10")

    def test_unknown_version_is_refused(self):
        """Only v1 and v2 exist."""
        with self.assertRaisesRegex(ValueError, "v2, v1"):
            self.project.get_poly_score(version="v3")

        self.mock_api.assert_not_called()

    def test_bare_dates_are_read_in_the_timezone_by_both_queries(self):
        """The summary query has no interval, so the offset has to travel with the dates."""
        self.mock_api.return_value = {"columns": [], "rows": []}

        self.project.get_poly_score(
            from_dt="2026-11-01", to_dt="2026-11-03", timezone="America/New_York"
        )

        overall, table = (c.kwargs["body"] for c in self.mock_api.call_args_list)
        self.assertEqual(overall["from_datetime"], "2026-11-01T00:00:00-04:00")
        self.assertEqual(overall["to_datetime"], "2026-11-04T00:00:00-05:00")
        self.assertEqual(
            (table["from_datetime"], table["to_datetime"]),
            (overall["from_datetime"], overall["to_datetime"]),
        )

    def test_defaults_to_the_last_seven_days(self):
        """With no bounds the window is the last seven days, applied to both queries."""
        self.mock_api.return_value = {"columns": [], "rows": []}

        result = self.project.get_poly_score()

        overall = self.mock_api.call_args_list[0].kwargs["body"]
        start = datetime.fromisoformat(overall["from_datetime"])
        end = datetime.fromisoformat(overall["to_datetime"])
        self.assertEqual((end - start).days, 7)
        self.assertEqual(result["summary"]["average"], None)
        self.assertEqual(result["summary"]["conversations"], 0)


class ProjectSearchConversationsTest(unittest.TestCase):
    """Tests for AgentStudioProject.search_conversations validation and request building."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api = patch("poly.project.AgentStudioInterface.search_conversations").start()
        self.mock_api.return_value = {"conversations": [], "total": 0}
        self.addCleanup(patch.stopall)

    def test_scopes_to_the_project_and_normalises_the_window(self):
        """The project id is always sent and a bare --to date includes the whole day."""
        self.project.search_conversations(
            from_dt="2026-09-01",
            to_dt="2026-09-30",
            filters=[{"metric": "call_summary", "op": "CONTAINS", "value": "refund"}],
            sort={"field": "duration", "order": "DESC"},
        )

        self.assertEqual(self.mock_api.call_args.args[0], "us-1")
        self.assertEqual(
            self.mock_api.call_args.kwargs["body"],
            {
                "project_id": "test_project",
                "limit": 20,
                "offset": 0,
                "from": "2026-09-01T00:00:00",
                "to": "2026-10-01T00:00:00",
                "filters": [{"metric": "call_summary", "op": "contains", "value": "refund"}],
                "sort": {"field": "duration", "order": "desc"},
            },
        )

    def test_rejects_what_the_data_api_would_reject(self):
        """Operators, sort fields, cohorts and paging are checked locally."""
        cases = [
            ({"filters": [{"metric": "a", "op": "like", "value": "b"}]}, "like"),
            ({"filters": [{"metric": "a", "op": "in", "value": "b"}]}, "list"),
            ({"sort": {"field": "poly_score", "order": "asc"}}, "started_at"),
            ({"sort": {"field": "duration", "order": "sideways"}}, "Sort order"),
            ({"channel": ["FAX"]}, "Channel"),
            ({"client_env": ["prod"]}, "Environment"),
            ({"limit": 101}, "Limit"),
            ({"offset": -1}, "Offset"),
            ({"from_dt": "last week"}, "YYYY-MM-DD"),
        ]
        for kwargs, fragment in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError) as ctx:
                    self.project.search_conversations(**kwargs)
                self.assertIn(fragment, str(ctx.exception))
        self.mock_api.assert_not_called()


class ProjectSearchTranscriptsTest(unittest.TestCase):
    """Tests for AgentStudioProject.search_transcripts and get_transcript."""

    def setUp(self):
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_search = patch("poly.project.AgentStudioInterface.search_transcripts").start()
        self.mock_get = patch("poly.project.AgentStudioInterface.get_transcript").start()
        self.addCleanup(patch.stopall)

    def test_search_params_always_carry_the_project(self):
        """The phrase is trimmed and the project id sent, as PATs require it."""
        self.project.search_transcripts("  cancel my booking ", to_dt="2026-09-30", context_turns=2)

        self.assertEqual(
            self.mock_search.call_args.kwargs["params"],
            {
                "q": "cancel my booking",
                "project_id": "test_project",
                "context_turns": 2,
                "limit": 20,
                "offset": 0,
                "to": "2026-10-01T00:00:00",
            },
        )

    def test_search_rejects_bad_phrase_context_and_paging(self):
        """Length, context and paging bounds are checked before any request."""
        cases = [
            ({"query": "hi"}, "3 to 300"),
            ({"query": "x" * 301}, "3 to 300"),
            ({"query": "refund", "context_turns": 4}, "Context"),
            ({"query": "refund", "limit": 0}, "Limit"),
        ]
        for kwargs, fragment in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError) as ctx:
                    self.project.search_transcripts(**kwargs)
                self.assertIn(fragment, str(ctx.exception))
        self.mock_search.assert_not_called()

    def test_get_transcript_passes_ids(self):
        """Transcript fetches carry the conversation and project ids."""
        self.project.get_transcript(" conv-1 ")

        self.mock_get.assert_called_once_with(
            "us-1", conversation_id="conv-1", project_id="test_project"
        )
        with self.assertRaises(ValueError):
            self.project.get_transcript("  ")


class ProjectMetricBucketWindowTest(unittest.TestCase):
    """Weekly and monthly windows are widened to whole buckets.

    The Data API keeps a weekly or monthly bucket only when the bucket starts
    inside the window, so a window from Thursday 1 October would lose the week
    of Monday 28 September while an unbucketed total still counted it.
    """

    def setUp(self):
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.mock_api = patch("poly.project.AgentStudioInterface.query_metric").start()
        self.mock_api.return_value = {"columns": [], "rows": []}
        self.addCleanup(patch.stopall)

    def _body(self, call: int = -1) -> dict:
        return self.mock_api.call_args_list[call].kwargs["body"]

    def test_weekly_start_moves_back_to_monday(self):
        """A mid-week start is sent as that week's Monday and reported in ``window``."""
        result = self.project.query_metric("poly_score", from_dt="2026-10-01", interval="weekly")

        self.assertEqual(self._body()["from_datetime"], "2026-09-28T00:00:00")
        self.assertNotIn("to_datetime", self._body())
        self.assertEqual(
            result["window"], {"from_datetime": "2026-09-28T00:00:00", "to_datetime": None}
        )

    def test_past_end_moves_forward_to_the_next_bucket(self):
        """An end inside a past bucket is sent as the start of the next bucket."""
        self.project.query_metric(
            "poly_score", from_dt="2026-09-28", to_dt="2026-10-06", interval="weekly"
        )
        self.assertEqual(self._body()["to_datetime"], "2026-10-12T00:00:00")

        result = self.project.query_metric(
            "poly_score", from_dt="2026-09-15", to_dt="2026-10-06", interval="monthly"
        )
        self.assertEqual(
            result["window"],
            {"from_datetime": "2026-09-01T00:00:00", "to_datetime": "2026-11-01T00:00:00"},
        )

    def test_end_in_the_future_is_left_alone(self):
        """Nothing lies beyond an end that has not happened, so it is sent as given."""
        result = self.project.query_metric(
            "poly_score", from_dt="2026-09-28", to_dt="2999-01-02T10:00:00", interval="weekly"
        )

        self.assertEqual(self._body()["to_datetime"], "2999-01-02T10:00:00")
        self.assertNotIn("window", result)

    def test_weekly_and_monthly_bounds_stay_utc_with_a_timezone(self):
        """Weekly and monthly buckets are UTC, so a timezone must not move their bounds.

        Read in the zone, 19 Oct 00:00 New York is 04:00 UTC, past the Monday
        boundary, and 5 Oct 00:00 Tokyo is Sunday 4 Oct in UTC: either adds a
        whole extra week.
        """
        for timezone in (None, "America/New_York", "Asia/Tokyo"):
            with self.subTest(timezone=timezone):
                result = self.project.query_metric(
                    "poly_score",
                    from_dt="2026-10-05",
                    to_dt="2026-10-18",
                    interval="weekly",
                    timezone=timezone,
                )
                self.assertEqual(self._body()["from_datetime"], "2026-10-05T00:00:00")
                self.assertEqual(self._body()["to_datetime"], "2026-10-19T00:00:00")
                self.assertNotIn("window", result)

        result = self.project.query_metric(
            "poly_score",
            from_dt="2026-09-01",
            to_dt="2026-09-30",
            interval="monthly",
            timezone="Asia/Tokyo",
        )
        self.assertEqual(self._body()["from_datetime"], "2026-09-01T00:00:00")
        self.assertEqual(self._body()["to_datetime"], "2026-10-01T00:00:00")
        self.assertNotIn("window", result)

    def test_weekly_score_with_a_timezone_keeps_both_queries_in_utc(self):
        """The unbucketed headline query uses the same UTC window as the weekly table."""
        self.project.get_poly_score(
            from_dt="2026-10-05", to_dt="2026-10-18", interval="weekly", timezone="Asia/Tokyo"
        )

        overall, table = (c.kwargs["body"] for c in self.mock_api.call_args_list[-2:])
        for body in (overall, table):
            self.assertEqual(body["from_datetime"], "2026-10-05T00:00:00")
            self.assertEqual(body["to_datetime"], "2026-10-19T00:00:00")

    def test_aligned_and_finer_windows_are_untouched(self):
        """Windows on bucket boundaries, and hourly, daily or unbucketed ones, stay as given."""
        for interval, start, end in (
            ("weekly", "2026-09-28", "2026-10-04"),
            ("monthly", "2026-09-01", "2026-09-30"),
            ("daily", "2026-10-01", "2026-10-06"),
            ("hourly", "2026-10-01T09:30:00", None),
            (None, "2026-10-01", None),
        ):
            with self.subTest(interval=interval):
                result = self.project.query_metric(
                    "poly_score", from_dt=start, to_dt=end, interval=interval
                )
                self.assertTrue(self._body()["from_datetime"].startswith(start))
                self.assertNotIn("window", result)

    def test_score_summary_and_table_share_the_widened_window(self):
        """The unbucketed summary query uses the same widened window as the weekly table."""
        self.mock_api.side_effect = [
            {"columns": ["avg", "conversation_count"], "rows": [[2.12, 57]]},
            {
                "columns": ["bucket", "avg", "conversation_count"],
                "rows": [["2026-09-28T00:00:00+00:00", 1.4, 45], ["2026-10-05", 4.83, 12]],
            },
        ]

        result = self.project.get_poly_score(from_dt="2026-10-01", interval="weekly")

        overall, table = self._body(0), self._body(1)
        self.assertNotIn("interval", overall)
        self.assertEqual(overall["from_datetime"], "2026-09-28T00:00:00")
        self.assertEqual(table["from_datetime"], "2026-09-28T00:00:00")
        self.assertEqual(result["summary"]["from_datetime"], "2026-09-28T00:00:00")
        self.assertEqual(result["summary"]["conversations"], 57)
        self.assertEqual(
            result["window"], {"from_datetime": "2026-09-28T00:00:00", "to_datetime": None}
        )

    def test_default_score_window_keeps_ending_now(self):
        """With no bounds a weekly score starts on a Monday and still ends now."""
        self.project.get_poly_score(interval="weekly")

        overall, table = self._body(0), self._body(1)
        start = datetime.fromisoformat(overall["from_datetime"])
        self.assertEqual((start.weekday(), start.hour, start.minute), (0, 0, 0))
        self.assertEqual(overall["from_datetime"], table["from_datetime"])
        self.assertEqual(overall["to_datetime"], table["to_datetime"])
        end = datetime.fromisoformat(overall["to_datetime"])
        self.assertLess(abs((datetime.now(end.tzinfo) - end).total_seconds()), 60)


class ProjectCreateCustomMetricTest(unittest.TestCase):
    """Tests for AgentStudioProject.create_custom_metric validation and orchestration."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project = AgentStudioProject.from_dict(deepcopy(EMPTY_PROJECT_DATA), self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    @patch("poly.project.AgentStudioInterface.set_custom_metric_api_flag")
    @patch("poly.project.AgentStudioInterface.create_custom_metric")
    def test_api_flag_triggers_follow_up_update(self, mock_create, mock_set_api):
        """When api=True, a follow-up call sets the api flag after create."""
        mock_create.return_value = {"name": "SCORE", "type": "int"}
        mock_set_api.return_value = {"name": "SCORE", "type": "int", "api": True}

        result = self.project.create_custom_metric({"name": "SCORE", "type": "int", "api": True})

        mock_create.assert_called_once()
        mock_set_api.assert_called_once_with(
            self.project.region, self.project.account_id, self.project.project_id, "SCORE", True
        )
        self.assertTrue(result["api"])

    @patch("poly.project.AgentStudioInterface.set_custom_metric_api_flag")
    @patch("poly.project.AgentStudioInterface.create_custom_metric")
    def test_no_api_flag_skips_follow_up(self, mock_create, mock_set_api):
        """When api is not set, no follow-up call is issued."""
        mock_create.return_value = {"name": "SCORE", "type": "int"}

        self.project.create_custom_metric({"name": "SCORE", "type": "int"})

        mock_create.assert_called_once()
        mock_set_api.assert_not_called()

    def test_expected_values_rejected_for_non_string(self):
        """Raises ValueError when expected_values is set on a non-string metric."""
        with self.assertRaises(ValueError) as ctx:
            self.project.create_custom_metric(
                {"name": "SCORE", "type": "int", "expected_values": ["a", "b"]},
            )

        self.assertIn("only valid for string", str(ctx.exception))

    @patch("poly.project.AgentStudioInterface.create_custom_metric")
    def test_expected_values_allowed_for_string(self, mock_create):
        """Does not raise when expected_values is set on a string metric."""
        mock_create.return_value = {"name": "STATUS", "type": "string"}

        self.project.create_custom_metric(
            {"name": "STATUS", "type": "string", "expected_values": ["open", "closed"]},
        )

        mock_create.assert_called_once()


class ProjectUpdateCustomMetricTest(unittest.TestCase):
    """Tests for AgentStudioProject.update_custom_metric validation and orchestration."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project = AgentStudioProject.from_dict(deepcopy(EMPTY_PROJECT_DATA), self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    @patch("poly.project.AgentStudioInterface.update_custom_metric")
    @patch("poly.project.AgentStudioInterface.get_custom_metrics")
    def test_expected_values_rejected_for_non_string(self, mock_get, mock_update):
        """Raises ValueError when expected_values targets a non-string metric."""
        mock_get.return_value = [{"name": "SCORE", "type": "int"}]

        with self.assertRaises(ValueError) as ctx:
            self.project.update_custom_metric("SCORE", {"expected_values": ["a", "b"]})

        self.assertIn("only valid for string", str(ctx.exception))
        mock_update.assert_not_called()

    @patch("poly.project.AgentStudioInterface.update_custom_metric")
    @patch("poly.project.AgentStudioInterface.get_custom_metrics")
    def test_expected_values_allowed_for_string(self, mock_get, mock_update):
        """Does not raise when expected_values targets a string metric."""
        mock_get.return_value = [{"name": "STATUS", "type": "string"}]
        mock_update.return_value = {"name": "STATUS"}

        self.project.update_custom_metric("STATUS", {"expected_values": ["open"]})

        mock_update.assert_called_once()

    @patch("poly.project.AgentStudioInterface.update_custom_metric")
    def test_no_expected_values_skips_type_check(self, mock_update):
        """When expected_values is not in data, no type lookup is made."""
        mock_update.return_value = {"name": "SCORE"}

        self.project.update_custom_metric("SCORE", {"description": "new desc"})

        mock_update.assert_called_once()


class ProjectImportMetricsFromFileTest(unittest.TestCase):
    """Tests for AgentStudioProject.import_metrics_from_file file reading and delegation."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project = AgentStudioProject.from_dict(deepcopy(EMPTY_PROJECT_DATA), self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_file_not_found_raises(self):
        """Raises FileNotFoundError for a missing file."""
        with self.assertRaises(FileNotFoundError):
            self.project.import_metrics_from_file("/nonexistent/metrics.yaml")

    def test_invalid_yaml_raises(self):
        """Raises ValueError for unparseable YAML."""
        bad_file = os.path.join(self.temp_dir, "bad.yaml")
        with open(bad_file, "w") as f:
            f.write("{{invalid")

        with self.assertRaises(ValueError) as ctx:
            self.project.import_metrics_from_file(bad_file)

        self.assertIn("Invalid YAML", str(ctx.exception))

    @patch("poly.project.AgentStudioInterface.import_metrics_from_file")
    def test_delegates_parsed_content_to_interface(self, mock_import):
        """Reads and parses the file, then delegates to the interface layer."""
        metrics_file = os.path.join(self.temp_dir, "metrics.yaml")
        with open(metrics_file, "w") as f:
            f.write("SCORE:\n  type: int\n")
        mock_import.return_value = {"metadata": {"created": ["SCORE"], "ignored": []}}

        result = self.project.import_metrics_from_file(metrics_file, dry_run=True)

        mock_import.assert_called_once_with(
            self.project.region,
            self.project.account_id,
            self.project.project_id,
            "SCORE:\n  type: int\n",
            {"SCORE"},
            True,
        )
        self.assertEqual(result["metadata"]["created"], ["SCORE"])


class CreateCallSessionTest(unittest.TestCase):
    """Tests for the create_call_session method."""

    def setUp(self):
        """Mock the api_handler and build a project from fixture data."""
        self.mock_api_handler = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        ).start()
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)

    def tearDown(self):
        """Clean up patches."""
        patch.stopall()

    @staticmethod
    def _valid_call_info() -> dict:
        """A complete branch call-info response."""
        return {
            "artifactVersion": "artifact-v1",
            "lambdaDeploymentVersion": "lambda-v1",
            "authToken": "studio-token",
        }

    def test_draft_returns_call_session(self):
        """A draft call maps the deploy response onto a CallSession."""
        self.mock_api_handler.get_branch_call_info.return_value = self._valid_call_info()

        session = self.project.create_call_session("draft", variant="VARIANT-x")

        self.mock_api_handler.get_branch_call_info.assert_called_once_with(self.project.branch_id)
        self.assertEqual(session.variant_id, "VARIANT-x")
        self.assertEqual(session.auth_token, "studio-token")
        self.assertEqual(session.region, self.project.region)

    def test_draft_defaults_empty_variant(self):
        """A missing variant is normalised to an empty string."""
        self.mock_api_handler.get_branch_call_info.return_value = self._valid_call_info()

        session = self.project.create_call_session("draft")

        self.assertEqual(session.variant_id, "")

    def test_non_draft_raises_not_implemented(self):
        """Deployed environments are not yet supported and must not call the API."""
        with self.assertRaises(NotImplementedError):
            self.project.create_call_session("sandbox")

        self.mock_api_handler.get_branch_call_info.assert_not_called()

    def test_response_without_a_token_raises_value_error(self):
        """A response with no studio token is rejected, naming the field."""
        for token in ("", None):
            info = self._valid_call_info()
            info["authToken"] = token
            self.mock_api_handler.get_branch_call_info.return_value = info
            with self.assertRaises(ValueError) as ctx:
                self.project.create_call_session("draft")
            self.assertIn("authToken", str(ctx.exception))


class PullRemoteRenameTest(unittest.TestCase):
    """Pulling a single-file resource that was renamed in Dialog Studio."""

    @staticmethod
    def _topic_projection(name: str, content: str = "Opening hours") -> dict:
        return {
            "knowledgeBase": {
                "topics": {
                    "ids": ["TOPIC-1"],
                    "entities": {
                        "TOPIC-1": {
                            "id": "TOPIC-1",
                            "name": name,
                            "actions": "",
                            "content": content,
                        }
                    },
                },
                "uninstantiatedTopics": {"ids": [], "entities": {}},
            }
        }

    def setUp(self):
        patch.object(AgentStudioProject, "save_config").start()
        self.addCleanup(patch.stopall)
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.project = AgentStudioProject(
            region="us-1",
            account_id="account",
            project_id="project",
            root_path=self.root,
            resources={},
            last_updated=datetime.now(),
            branch_id="main",
            file_structure_info={},
        )
        self.project.pull_project(projection_json=self._topic_projection("Hours"))

    def test_remote_rename_moves_the_file(self):
        """The file moves to the new name and nothing is left to push."""
        conflicts, _ = self.project.pull_project(
            projection_json=self._topic_projection("Opening hours")
        )

        self.assertEqual(conflicts, [])
        self.assertEqual(os.listdir(os.path.join(self.root, "topics")), ["opening_hours.yaml"])
        self.assertEqual(self.project.project_status(), ([], [], [], []))

    def test_remote_rename_keeps_a_local_edit(self):
        """A local edit moves with the file instead of being lost, which would delete it on push."""
        path = os.path.join(self.root, "topics", "hours.yaml")
        with open(path, encoding="utf-8") as file:
            contents = file.read()
        with open(path, "w", encoding="utf-8") as file:
            file.write(contents.replace("Opening hours", "Open 9 to 5"))

        self.project.pull_project(projection_json=self._topic_projection("Opening hours"))

        with open(
            os.path.join(self.root, "topics", "opening_hours.yaml"), encoding="utf-8"
        ) as file:
            self.assertIn("Open 9 to 5", file.read())
        self.assertFalse(os.path.exists(path))


class OutboundCampaignSyncTest(unittest.TestCase):
    """Pull, push and diff of a campaign in a real temp project."""

    TRIGGER_CODE = "def map_contacts(contacts, outbound_campaign):\n    return {}\n"

    def setUp(self):
        patch.object(AgentStudioProject, "save_config").start()
        self.addCleanup(patch.stopall)
        self._pull_into_new_project(campaign_projection())

    def _pull_into_new_project(self, projection: dict) -> None:
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.project = AgentStudioProject(
            region="us-1",
            account_id="account",
            project_id="project",
            root_path=self.root,
            resources={},
            last_updated=datetime.now(),
            branch_id="main",
            file_structure_info={},
        )
        conflicts, _ = self.project.pull_project(projection_json=projection)
        self.assertEqual(conflicts, [])
        self.folder = os.path.join(self.root, "outbound_campaigns", "reminders")

    def _yaml(self, folder: Optional[str] = None) -> dict:
        path = os.path.join(folder or self.folder, "campaign.yaml")
        with open(path, encoding="utf-8") as file:
            return resource_utils.load_yaml(file.read())

    def _node(self, data: dict, name: str) -> dict:
        return next(node for node in data["nodes"] if node["name"] == name)

    def _write_yaml(self, data: dict, folder: Optional[str] = None) -> None:
        path = os.path.join(folder or self.folder, "campaign.yaml")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            file.write(resource_utils.dump_yaml(data))

    def _write_function(self, stem: str, code: str, folder: Optional[str] = None) -> None:
        path = os.path.join(folder or self.folder, "functions", f"{stem}.py")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            file.write(code)

    def _push(self) -> list[tuple[str, dict]]:
        """A dry-run push, replayed against Dialog Studio's checks on the saved nodes."""
        saved_nodes = {
            (node.campaign_id, node.node_id): (
                node.platform_name,
                node.data.get("type"),
            )
            for node in self.project.resources.get(OutboundCampaignNode, {}).values()
        }
        success, message, commands = self.project.push_project(dry_run=True)
        self.assertTrue(success, message)
        commands = [
            (command.type, MessageToDict(getattr(command, command.type))) for command in commands
        ]
        self._assert_platform_accepts(commands, saved_nodes)
        return commands

    def _assert_platform_accepts(
        self,
        commands: list[tuple[str, dict]],
        nodes: dict[tuple[str, str], tuple[str, str]],
    ) -> None:
        """Replay the node commands against five of Dialog Studio's node checks.

        Only these are modelled: a label is non-blank and unique once trimmed, a campaign's
        last trigger isn't deleted, no second trigger is created, and no update changes a
        node's type.
        """
        nodes = dict(nodes)

        def node_type(data: dict) -> str:
            return next(key for key in NODE_FIELDS if key in data)

        def triggers(campaign_id: str) -> int:
            return sum(
                1
                for (campaign, _), (_, kind) in nodes.items()
                if campaign == campaign_id and kind == "trigger"
            )

        def check_label(campaign_id: str, node_id: str, label: str) -> str:
            label = label.strip()
            self.assertTrue(label, f"{node_id}: blank label")
            held = [
                other
                for (campaign, other), (value, _) in nodes.items()
                if campaign == campaign_id and other != node_id and value == label
            ]
            self.assertEqual(held, [], f"{node_id}: '{label}' is still held by {held}")
            return label

        for command_type, payload in commands:
            if command_type == "outbound_campaign_delete":
                nodes = {key: value for key, value in nodes.items() if key[0] != payload["id"]}
                continue
            if not command_type.endswith("_node"):
                continue
            campaign_id = payload["outboundCampaignId"]
            if command_type == "outbound_campaign_delete_node":
                key = (campaign_id, payload["nodeId"])
                if nodes[key][1] == "trigger":
                    self.assertGreater(triggers(campaign_id), 1, f"{key}: last trigger deleted")
                nodes.pop(key)
            elif command_type == "outbound_campaign_create_node":
                node = payload["node"]
                kind = node_type(node)
                if kind == "trigger":
                    self.assertEqual(triggers(campaign_id), 0, "second trigger created")
                label = check_label(campaign_id, node["id"], node["label"])
                nodes[(campaign_id, node["id"])] = (label, kind)
            elif command_type == "outbound_campaign_update_node":
                key = (campaign_id, payload["nodeId"])
                kind = node_type(payload["data"])
                self.assertEqual(kind, nodes[key][1], f"{key}: type changed")
                nodes[key] = (check_label(campaign_id, key[1], payload["label"]), kind)

    @staticmethod
    def _summary(commands: list[tuple[str, dict]]) -> list[tuple[str, str]]:
        return [
            (
                command_type,
                payload.get("nodeId") or payload.get("node", {}).get("id") or payload["id"],
            )
            for command_type, payload in commands
        ]

    def _push_for_real(self) -> tuple[bool, str]:
        """Push without a dry run, with Dialog Studio accepting every command."""
        self._handler_patch = patch.object(
            AgentStudioProject, "api_handler", new_callable=MagicMock
        )
        handler = self._handler_patch.start()
        handler.queue_resources = MagicMock(return_value=[])
        handler.send_queued_commands = MagicMock(return_value=True)
        handler.pull_resources.return_value = (deepcopy(self.project.resources), [], {})
        success, message, _ = self.project.push_project(force=True)
        return success, message

    def _move_folder(self, name: str) -> None:
        renamed = os.path.join(self.root, "outbound_campaigns", name)
        shutil.move(self.folder, renamed)
        self.folder = renamed

    def _rename_campaign(self, name: str, folder: str) -> dict:
        self._move_folder(folder)
        data = self._yaml()
        data["name"] = name
        self._write_yaml(data)
        return data

    def test_pull_writes_named_nodes_and_their_function_files(self):
        files = sorted(
            os.path.relpath(os.path.join(directory, name), self.root)
            for directory, _, names in os.walk(os.path.join(self.root, "outbound_campaigns"))
            for name in names
        )
        data = self._yaml()

        self.assertEqual(
            files,
            [
                os.path.join("outbound_campaigns", "reminders", "campaign.yaml"),
                os.path.join("outbound_campaigns", "reminders", "functions", "trigger.py"),
            ],
        )
        self.assertEqual(list(data), ["name", "settings", "nodes"])
        self.assertEqual([node["name"] for node in data["nodes"]], ["Trigger", "First call", "End"])
        self.assertEqual(self._node(data, "Trigger")["routes"], [{"next": "First call"}])
        self.assertEqual(self._node(data, "First call")["default_route"], "End")
        for node in data["nodes"]:
            self.assertFalse({"id", "position", "label", "data"} & set(node))
        self.assertNotIn("routes", self._node(data, "First call"))

    def test_pull_then_push_round_trips_with_no_changes(self):
        self.assertEqual(self.project.project_status(), ([], [], [], []))
        self.assertEqual(self.project.get_diffs(), {})

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")
        self.assertEqual(commands, [])

    def test_pull_of_a_studio_project_leaves_only_renamed_nodes_changed(self):
        unset_limits = {"maxConcurrent": None, "perHour": None, "perDay": None}
        unset = {
            "startDate": None,
            "endDate": None,
            "fromNumber": None,
            "smsFromNumber": None,
            "sipTrunkId": None,
            "defaultVariantId": None,
            "country": None,
            "useCase": None,
            "dailyContactLimit": 3,
            "voiceDispatchLimits": unset_limits,
            "smsDispatchLimits": unset_limits,
            "defaultTimezone": None,
            "contactWindow": None,
        }
        wait = {"type": "wait", "amount": 1, "unit": "days"}
        nodes = [
            {
                "id": "trigger-1",
                "position": {"x": 0, "y": 0},
                "label": "Trigger",
                "data": {
                    "type": "trigger",
                    "function": campaign_function("map_contacts", self.TRIGGER_CODE),
                    "routes": [{"targetNodeId": "wait-1"}],
                    "sourceType": "csv",
                    "ingestInterval": "daily",
                },
            },
            {
                "id": "wait-1",
                "position": {"x": 0, "y": 200},
                "label": "Wait",
                "data": {**wait, "targetNodeId": "wait-2"},
            },
            {
                "id": "wait-2",
                "position": {"x": 0, "y": 400},
                "label": "Wait",
                "data": {**wait, "targetNodeId": "end-1"},
            },
            {
                "id": "end-1",
                "position": {"x": 0, "y": 600},
                "label": None,
                "data": {"type": "end", "exitReason": "done", "writebackEnabled": False},
            },
        ]
        self._pull_into_new_project(
            campaigns_projection(
                campaign_entity("CMPGN-EMPTY", "Appointment Management", nodes=[], settings=unset),
                campaign_entity(
                    "CMPGN-DISPATCH",
                    "Test Dispatch",
                    nodes=nodes,
                    settings={**unset, "country": "GB", "useCase": "transactional"},
                ),
            )
        )

        empty = self._yaml(os.path.join(self.root, "outbound_campaigns", "appointment_management"))
        self.assertEqual(
            empty,
            {"name": "Appointment Management", "settings": {"daily_contact_limit": 3}},
        )
        dispatch_folder = os.path.join(self.root, "outbound_campaigns", "test_dispatch")
        dispatch = self._yaml(dispatch_folder)
        self.assertEqual(
            dispatch["settings"],
            {"country": "GB", "use_case": "transactional", "daily_contact_limit": 3},
        )
        self.assertEqual(
            [node["name"] for node in dispatch["nodes"]], ["Trigger", "Wait", "Wait 2", "End"]
        )

        conflicts, modified, new, deleted = self.project.project_status()

        self.assertEqual((conflicts, new, deleted), ([], [], []))
        campaign_file = os.path.join(dispatch_folder, "campaign.yaml")
        self.assertEqual(
            sorted(modified),
            sorted(
                [
                    os.path.join(campaign_file, "nodes", "End"),
                    os.path.join(campaign_file, "nodes", "Wait_2"),
                ]
            ),
        )

    def test_reordering_nodes_is_not_a_change(self):
        data = self._yaml()
        data["nodes"].reverse()
        self._write_yaml(data)

        success, message, _ = self.project.push_project(dry_run=True)

        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")

    def test_pull_keeps_the_local_order_and_edits_and_takes_remote_code(self):
        data = self._yaml()
        data["nodes"].reverse()
        self._node(data, "First call")["greeting"] = "Hello there"
        self._write_yaml(data)

        conflicts, _ = self.project.pull_project(
            projection_json=campaign_projection(trigger_code="def map_contacts():\n    pass\n")
        )

        pulled = self._yaml()
        self.assertEqual(conflicts, [])
        self.assertEqual(
            [node["name"] for node in pulled["nodes"]], ["End", "First call", "Trigger"]
        )
        self.assertEqual(self._node(pulled, "First call")["greeting"], "Hello there")
        with open(os.path.join(self.folder, "functions", "trigger.py"), encoding="utf-8") as file:
            self.assertEqual(file.read(), "def map_contacts():\n    pass\n")

    def test_data_change_updates_only_that_node(self):
        data = self._yaml()
        self._node(data, "Trigger")["source_type"] = "api"
        self._write_yaml(data)
        self._write_function(
            "trigger", "def map_contacts(outbound_campaign, sync):\n    return {}\n"
        )

        [(command_type, payload)] = self._push()

        self.assertEqual(command_type, "outbound_campaign_update_node")
        self.assertEqual(payload["nodeId"], "trigger-1")
        self.assertEqual(payload["label"], "Trigger")
        self.assertEqual(payload["position"], {})
        trigger = payload["data"]["trigger"]
        self.assertEqual(trigger["sourceType"], "api")
        self.assertEqual(trigger["routes"], [{"targetNodeId": "call-1"}])

    def test_function_file_change_updates_its_node(self):
        self._write_function("trigger", "def map_contacts(contacts, outbound_campaign):\n    1\n")

        [(command_type, payload)] = self._push()

        self.assertEqual(command_type, "outbound_campaign_update_node")
        self.assertEqual(payload["nodeId"], "trigger-1")
        self.assertEqual(
            payload["data"]["trigger"]["campaignFunction"]["code"],
            "def map_contacts(contacts, outbound_campaign):\n    1\n",
        )

    def test_new_function_file_adds_code_to_its_node(self):
        code = "def call_args(outbound_contact, outbound_campaign):\n    return {}\n"
        self._write_function("first_call", code)

        [(command_type, payload)] = self._push()

        self.assertEqual(command_type, "outbound_campaign_update_node")
        self.assertEqual(payload["nodeId"], "call-1")
        self.assertEqual(payload["data"]["call"]["campaignFunction"]["code"], code)

    def test_removed_or_emptied_function_file_clears_the_code(self):
        for change in ("remove", "empty"):
            with self.subTest(change=change):
                path = os.path.join(self.folder, "functions", "trigger.py")
                if change == "remove":
                    os.remove(path)
                else:
                    self._write_function("trigger", "")

                [(command_type, payload)] = self._push()

                self.assertEqual(command_type, "outbound_campaign_update_node")
                self.assertNotIn("code", payload["data"]["trigger"]["campaignFunction"])
                self._write_function("trigger", self.TRIGGER_CODE)

    def test_nodes_are_deleted_then_created_then_updated(self):
        """A replacement can reuse a name or type, so the old node goes first."""
        data = self._yaml()
        self._node(data, "First call")["default_route"] = "Wait"
        data["nodes"] = [node for node in data["nodes"] if node["name"] != "End"]
        data["nodes"].append(
            {"name": "Wait", "type": "wait", "amount": 1, "unit": "days", "next": "First call"}
        )
        self._write_yaml(data)

        commands = self._push()

        summary = self._summary(commands)
        self.assertEqual(
            [command_type for command_type, _ in summary],
            [
                "outbound_campaign_delete_node",
                "outbound_campaign_create_node",
                "outbound_campaign_update_node",
            ],
        )
        self.assertEqual(summary[0][1], "end-1")
        new_id = summary[1][1]
        self.assertRegex(new_id, r"^wait-[0-9a-f-]{36}$")
        self.assertEqual(commands[1][1]["node"]["wait"]["targetNodeId"], "call-1")
        self.assertEqual(commands[2][1]["data"]["call"]["defaultRoute"], new_id)

    def _rename_trigger(self, name: str) -> None:
        data = self._yaml()
        self._node(data, "Trigger")["name"] = name
        self._write_yaml(data)
        shutil.move(
            os.path.join(self.folder, "functions", "trigger.py"),
            os.path.join(self.folder, "functions", f"{resource_utils.clean_name(name)}.py"),
        )

    def test_renaming_the_trigger_updates_it_under_its_old_id(self):
        """Dialog Studio refuses to delete a campaign's only trigger."""
        self._rename_trigger("Start")

        [(command_type, payload)] = self._push()

        self.assertEqual(command_type, "outbound_campaign_update_node")
        self.assertEqual(payload["nodeId"], "trigger-1")
        self.assertEqual(payload["label"], "Start")
        self.assertEqual(payload["position"], {})
        self.assertEqual(payload["data"]["trigger"]["routes"], [{"targetNodeId": "call-1"}])
        self.assertEqual(payload["data"]["trigger"]["campaignFunction"]["code"], self.TRIGGER_CODE)

    def test_deleting_the_trigger_of_a_saved_campaign_fails_validation(self):
        data = self._yaml()
        data["nodes"] = [node for node in data["nodes"] if node["type"] != "trigger"]
        self._write_yaml(data)
        os.remove(os.path.join(self.folder, "functions", "trigger.py"))

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertEqual(commands, [])
        self.assertIn("rename or replace the trigger rather than delete it", message)

    def test_empty_campaign_passes_validation_before_and_after_its_push(self):
        """Only a campaign that had a trigger when last synced must keep one."""
        self._write_yaml(
            {"name": "Follow up", "settings": {}, "nodes": []},
            os.path.join(self.root, "outbound_campaigns", "follow_up"),
        )
        self.assertEqual(self.project.validate_project(), [])

        success, message = self._push_for_real()

        self.assertTrue(success, message)
        self.assertEqual(self.project.validate_project(), [])

    def test_empty_campaign_pulled_from_agent_studio_passes_validation(self):
        projection = campaign_projection()
        campaign = projection["outboundCampaigns"]["outboundCampaigns"]["entities"]["CMPGN-ONE"]
        campaign["nodes"] = {"ids": [], "entities": {}}
        self._pull_into_new_project(projection)

        self.assertEqual(self.project.validate_project(), [])

    def _projection_with(self, *extra_nodes: dict, end_label: str = "End") -> dict:
        projection = campaign_projection(end_label=end_label)
        campaign = projection["outboundCampaigns"]["outboundCampaigns"]["entities"]["CMPGN-ONE"]
        for node in extra_nodes:
            campaign["nodes"]["ids"].append(node["id"])
            campaign["nodes"]["entities"][node["id"]] = node
        return projection

    def _pull_with_extra_end(self, *labels: str, end_label: str = "End") -> None:
        ends = [
            {
                "id": f"end-{number}",
                "position": {"x": 0, "y": 200 * (number + 1)},
                "label": label,
                "data": {"type": "end", "exitReason": "other", "writebackEnabled": False},
            }
            for number, label in enumerate(labels, 2)
        ]
        self._pull_into_new_project(self._projection_with(*ends, end_label=end_label))

    def test_label_freed_by_a_pull_rename_is_free_before_a_create_takes_it(self):
        self._pull_with_extra_end("end")
        data = self._yaml()
        self.assertEqual([node["name"] for node in data["nodes"]][-1], "end 2")
        data["nodes"] = [node for node in data["nodes"] if node["name"] != "End"]
        data["nodes"].append(
            {"name": "end", "type": "end", "exit_reason": "done", "writeback_enabled": False}
        )
        self._node(data, "First call")["default_route"] = "end"
        self._write_yaml(data)

        commands = self._push()

        self.assertEqual(
            self._summary(commands)[:3],
            [
                ("outbound_campaign_delete_node", "end-1"),
                ("outbound_campaign_update_node", "end-2"),
                ("outbound_campaign_create_node", self._summary(commands)[2][1]),
            ],
        )
        self.assertEqual(commands[1][1]["label"], "end 2")

    def _respell_follow_up(self, keep_the_other: bool) -> list[tuple[str, dict]]:
        self._pull_with_extra_end("Follow-up", end_label="Follow up")
        data = self._yaml()
        self.assertEqual(
            [node["name"] for node in data["nodes"]][-2:], ["Follow up", "Follow-up 2"]
        )
        if not keep_the_other:
            data["nodes"] = [node for node in data["nodes"] if node["name"] != "Follow-up 2"]
        self._node(data, "Follow up")["name"] = "Follow-up"
        self._node(data, "First call")["default_route"] = "Follow-up"
        self._write_yaml(data)
        commands = self._push()
        return commands

    def test_relabel_taking_a_deleted_node_label_goes_after_the_delete(self):
        commands = self._respell_follow_up(keep_the_other=False)

        self.assertEqual(
            self._summary(commands),
            [
                ("outbound_campaign_delete_node", "end-2"),
                ("outbound_campaign_update_node", "end-1"),
            ],
        )

    def test_node_giving_up_a_label_is_relabelled_before_the_node_taking_it(self):
        commands = self._respell_follow_up(keep_the_other=True)

        self.assertEqual(
            [
                (kind, node_id, payload["label"])
                for (kind, node_id), (_, payload) in zip(self._summary(commands), commands)
            ],
            [
                ("outbound_campaign_update_node", "end-2", "Follow-up 2"),
                ("outbound_campaign_update_node", "end-1", "Follow-up"),
            ],
        )

    def test_nodes_giving_up_the_same_label_are_both_relabelled_first(self):
        self._pull_with_extra_end("Follow-up", "Follow-up", end_label="Follow up")
        data = self._yaml()
        self.assertEqual(
            [node["name"] for node in data["nodes"]][-3:],
            ["Follow up", "Follow-up 2", "Follow-up 3"],
        )
        self._node(data, "Follow up")["name"] = "Follow-up"
        self._node(data, "First call")["default_route"] = "Follow-up"
        self._write_yaml(data)

        summary = self._summary(self._push())

        self.assertEqual(summary[-1], ("outbound_campaign_update_node", "end-1"))
        self.assertCountEqual(
            summary,
            [("outbound_campaign_update_node", node_id) for node_id in ("end-1", "end-2", "end-3")],
        )

    def test_retyping_one_of_two_nodes_sharing_a_label_frees_it_first(self):
        self._pull_with_extra_end("End")
        data = self._yaml()
        index = data["nodes"].index(self._node(data, "End"))
        data["nodes"][index] = {
            "name": "End",
            "type": "wait",
            "amount": 1,
            "unit": "days",
            "next": "End 2",
        }
        self._write_yaml(data)

        commands = self._push()

        self.assertEqual(
            self._summary(commands)[:2],
            [
                ("outbound_campaign_delete_node", "end-1"),
                ("outbound_campaign_update_node", "end-2"),
            ],
        )
        self.assertEqual(commands[1][1]["label"], "End 2")

    def test_changing_a_node_type_replaces_it_under_a_new_id(self):
        """Dialog Studio refuses to change a node's type, so the node is replaced."""
        data = self._yaml()
        index = data["nodes"].index(self._node(data, "First call"))
        data["nodes"][index] = {
            "name": "First call",
            "type": "sms",
            "function": {"name": "sms_args", "description": ""},
            "message_template": "Hi",
            "default_route": "End",
        }
        self._write_yaml(data)

        commands = self._push()

        summary = self._summary(commands)
        self.assertEqual(
            [command_type for command_type, _ in summary],
            [
                "outbound_campaign_delete_node",
                "outbound_campaign_create_node",
                "outbound_campaign_update_node",
            ],
        )
        self.assertEqual(summary[0][1], "call-1")
        new_id = summary[1][1]
        self.assertRegex(new_id, r"^sms-[0-9a-f-]{36}$")
        created = commands[1][1]["node"]
        self.assertEqual(created["label"], "First call")
        self.assertEqual(created["position"], {"y": 200.0})
        self.assertEqual(created["sms"]["defaultRoute"], "end-1")
        self.assertEqual(summary[2][1], "trigger-1")
        self.assertEqual(commands[2][1]["data"]["trigger"]["routes"], [{"targetNodeId": new_id}])

    def test_trigger_type_change_fails_validation(self):
        data = self._yaml()
        data["nodes"] = [
            {"name": "Trigger", "type": "end", "exit_reason": "done", "writeback_enabled": False}
            if node["name"] == "Trigger"
            else node
            for node in data["nodes"]
        ]
        self._write_yaml(data)
        os.remove(os.path.join(self.folder, "functions", "trigger.py"))

        success, error, commands = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertEqual(commands, [])
        self.assertIn("The trigger can't change type", error)

    def test_folder_and_trigger_renamed_together_keep_every_id(self):
        data = self._rename_campaign("Monthly reminders", "monthly_reminders")
        self._node(data, "Trigger")["name"] = "Start"
        self._write_yaml(data)
        shutil.move(
            os.path.join(self.folder, "functions", "trigger.py"),
            os.path.join(self.folder, "functions", "start.py"),
        )

        commands = self._push()

        self.assertEqual(
            self._summary(commands),
            [
                ("outbound_campaign_update", "CMPGN-ONE"),
                ("outbound_campaign_update_node", "trigger-1"),
            ],
        )
        self.assertEqual(commands[1][1]["label"], "Start")

    def test_pulled_branches_have_no_ids_in_the_file_and_status_stays_clean(self):
        condition = {
            "id": "condition-1",
            "label": "Check reply",
            "position": {"x": 0, "y": 600},
            "data": {
                "type": "conditional",
                "branches": [{"id": "b-1", "variable": "confirmed", "targetNodeId": "end-1"}],
                "defaultTargetNodeId": "end-1",
            },
        }
        self._pull_into_new_project(self._projection_with(condition))

        node = self._node(self._yaml(), "Check reply")

        self.assertEqual(node["branches"], [{"variable": "confirmed", "next": "End"}])
        self.assertEqual(node["default_next"], "End")
        self.assertEqual(self.project.project_status(), ([], [], [], []))

        data = self._yaml()
        self._node(data, "Check reply")["branches"].append({"variable": "declined", "next": "End"})
        self._write_yaml(data)

        self.assertEqual(
            self.project.project_status()[1],
            [os.path.join(self.folder, "campaign.yaml", "nodes", "Check_reply")],
        )

    def test_pushed_branches_keep_their_ids_and_a_new_branch_gets_one(self):
        condition = {
            "id": "condition-1",
            "label": "Check reply",
            "position": {"x": 0, "y": 600},
            "data": {
                "type": "conditional",
                "function": {"name": "check_reply", "description": "", "code": ""},
                "branches": [{"id": "b-1", "variable": "confirmed", "targetNodeId": "end-1"}],
                "defaultTargetNodeId": "end-1",
            },
        }
        self._pull_into_new_project(self._projection_with(condition))
        data = self._yaml()
        self._node(data, "Check reply")["branches"].insert(
            0, {"variable": "declined", "next": "End"}
        )
        self._write_yaml(data)

        commands = self._push()

        self.assertEqual(
            self._summary(commands), [("outbound_campaign_update_node", "condition-1")]
        )
        declined, confirmed = commands[0][1]["data"]["conditional"]["branches"]
        self.assertEqual(confirmed["id"], "b-1")
        self.assertRegex(declined["id"], r"^b-[0-9a-f-]{36}$")

        success, message = self._push_for_real()

        self.assertTrue(success, message)
        saved = self.project.resources[OutboundCampaignNode]["CMPGN-ONE:condition-1"]
        pushed_ids = [branch["id"] for branch in saved.data["branches"]]
        self.assertEqual(pushed_ids[1], "b-1")
        self.assertEqual(self.project.project_status(), ([], [], [], []))
        reread = OutboundCampaignNode.read_local_resource(
            os.path.join(self.folder, "campaign.yaml", "nodes", "Check_reply"),
            resource_id=saved.resource_id,
            resource_name=saved.name,
            known_data=saved.data,
        )
        self.assertEqual([branch["id"] for branch in reread.data["branches"]], pushed_ids)

    def test_diff_shows_the_label_a_pull_replaced(self):
        self._pull_into_new_project(campaign_projection(end_label=None))

        diff = "\n".join(self.project.get_diffs().values())

        self.assertIn("-name: ''", diff)
        self.assertIn("+name: End", diff)

    def test_unlabelled_node_from_pull_is_named_by_the_next_push(self):
        """Dialog Studio reports a node without a label until the name pull gave it is pushed."""
        self._pull_into_new_project(campaign_projection(end_label=None))
        self.assertEqual(self._node(self._yaml(), "End")["type"], "end")
        self.project = AgentStudioProject.from_dict(self.project.to_dict(), self.root)

        [(command_type, payload)] = self._push()

        self.assertEqual(command_type, "outbound_campaign_update_node")
        self.assertEqual(payload["nodeId"], "end-1")
        self.assertEqual(payload["label"], "End")

        success, message = self._push_for_real()

        self.assertTrue(success, message)
        success, message, commands = self.project.push_project(dry_run=True)
        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")
        self.assertEqual(commands, [])

    def test_campaign_removed_remotely_with_a_local_node_fails_validation(self):
        """A local node keeps the campaign's file, which then has nodes but no campaign."""
        data = self._yaml()
        self._node(data, "First call")["default_route"] = "Wait"
        data["nodes"].append(
            {"name": "Wait", "type": "wait", "amount": 1, "unit": "days", "next": "End"}
        )
        self._write_yaml(data)

        conflicts, _ = self.project.pull_project(
            projection_json={
                "outboundCampaigns": {"outboundCampaigns": {"ids": [], "entities": {}}}
            }
        )

        self.assertEqual(conflicts, [])
        self.assertEqual([node["name"] for node in self._yaml()["nodes"]], ["Wait"])
        errors = "\n".join(self.project.validate_project())
        self.assertIn(os.path.join("outbound_campaigns", "reminders", "campaign.yaml"), errors)
        self.assertIn("If the campaign was deleted or archived in Dialog Studio", errors)
        success, message, commands = self.project.push_project(dry_run=True)
        self.assertFalse(success)
        self.assertEqual(commands, [])
        self.assertIn("Name is required.", message)

    def test_new_node_is_placed_next_to_the_node_routing_to_it(self):
        data = self._yaml()
        self._node(data, "First call")["default_route"] = "Wait"
        data["nodes"].append(
            {"name": "Wait", "type": "wait", "amount": 1, "unit": "days", "next": "End"}
        )
        self._write_yaml(data)

        create = next(payload for kind, payload in self._push() if kind.endswith("create_node"))

        self.assertEqual(create["node"]["position"], {"x": 400.0, "y": 200.0})
        self.assertEqual(create["node"]["label"], "Wait")

    def test_settings_change_sends_only_the_settings(self):
        data = self._yaml()
        data["settings"]["daily_contact_limit"] = 5
        self._write_yaml(data)

        [(command_type, payload)] = self._push()

        self.assertEqual(command_type, "outbound_campaign_update_settings")
        self.assertEqual(payload["settings"]["dailyContactLimit"], 5)

    def test_description_change_updates_the_campaign_only(self):
        data = self._yaml()
        data["description"] = "Monthly reminders"
        self._write_yaml(data)

        self.assertEqual(
            self._push(),
            [
                (
                    "outbound_campaign_update",
                    {"id": "CMPGN-ONE", "name": "Reminders", "description": "Monthly reminders"},
                )
            ],
        )

    def test_new_campaign_is_created_then_given_settings_then_nodes(self):
        folder = os.path.join(self.root, "outbound_campaigns", "follow_up")
        self._write_yaml(
            {
                "name": "Follow up",
                "settings": {"country": "GB"},
                "nodes": [
                    {
                        "name": "Start",
                        "type": "trigger",
                        "function": {"name": "f", "description": ""},
                        "routes": [{"next": "Stop"}],
                    },
                    {
                        "name": "Stop",
                        "type": "end",
                        "exit_reason": "done",
                        "writeback_enabled": False,
                    },
                ],
            },
            folder=folder,
        )
        self._write_function("start", "def f(contacts, outbound_campaign):\n    pass\n", folder)

        commands = self._push()

        self.assertEqual(
            [command_type for command_type, _ in commands],
            [
                "outbound_campaign_create",
                "outbound_campaign_update_settings",
                "outbound_campaign_create_node",
                "outbound_campaign_create_node",
            ],
        )
        campaign_id = commands[0][1]["id"]
        self.assertRegex(campaign_id, r"^CMPGN-[0-9A-F]{8}$")
        self.assertEqual(commands[1][1]["settings"], {"country": "GB", "dailyContactLimit": 3})
        start, stop = commands[2][1]["node"], commands[3][1]["node"]
        self.assertEqual(start["trigger"]["routes"], [{"targetNodeId": stop["id"]}])
        self.assertEqual(
            start["trigger"]["campaignFunction"]["code"],
            "def f(contacts, outbound_campaign):\n    pass\n",
        )
        self.assertTrue(
            all(
                payload.get("outboundCampaignId", campaign_id) == campaign_id
                for _, payload in commands
            )
        )

    def test_renamed_campaign_keeps_its_id_and_its_nodes_ids(self):
        self._rename_campaign("Monthly reminders", "monthly_reminders")

        self.assertEqual(
            self._push(),
            [
                (
                    "outbound_campaign_update",
                    {"id": "CMPGN-ONE", "name": "Monthly reminders", "clearDescription": True},
                )
            ],
        )

    def test_rename_with_a_node_edit_updates_the_same_node(self):
        data = self._rename_campaign("Monthly reminders", "monthly_reminders")
        self._node(data, "First call")["greeting"] = "Hello"
        self._write_yaml(data)

        self.assertEqual(
            self._summary(self._push()),
            [
                ("outbound_campaign_update", "CMPGN-ONE"),
                ("outbound_campaign_update_node", "call-1"),
            ],
        )

    def _assert_push_refused(self, message: str) -> None:
        success, error, commands = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertEqual(commands, [])
        self.assertIn(message, error)
        self.assertIn(message, "\n".join(self.project.validate_project()))

    def test_rename_with_different_nodes_passes_validation(self):
        """A folder rename that doesn't pair is a plain delete and create, as for flows."""
        data = self._rename_campaign("Monthly reminders", "monthly_reminders")
        self._node(data, "End")["name"] = "Finish"
        self._node(data, "First call")["default_route"] = "Finish"
        self._write_yaml(data)

        self.assertEqual(self.project.validate_project(), [])
        commands = self._push()
        self.assertIn(("outbound_campaign_delete", {"id": "CMPGN-ONE"}), commands)
        self.assertIn("outbound_campaign_create", [name for name, _ in commands])

    def test_two_copies_of_a_removed_campaign_pass_validation(self):
        original = self._yaml()
        for name in ("copy_a", "copy_b"):
            self._write_yaml(
                {**original, "name": name}, os.path.join(self.root, "outbound_campaigns", name)
            )
        shutil.rmtree(self.folder)

        self.assertEqual(self.project.validate_project(), [])

    def test_new_campaign_beside_a_kept_one_is_created(self):
        self._write_yaml(
            {**self._yaml(), "name": "Other"},
            os.path.join(self.root, "outbound_campaigns", "other"),
        )

        command_types = [command_type for command_type, _ in self._push()]

        self.assertEqual(command_types.count("outbound_campaign_create"), 1)
        self.assertNotIn("outbound_campaign_delete", command_types)

    def test_settings_the_adk_does_not_know_are_kept_and_pass_validation(self):
        projection = campaign_projection()
        self._entity(projection)["settings"]["quietHours"] = {"start": "21:00"}
        self._pull_into_new_project(projection)
        data = self._yaml()
        data["description"] = "Edited"
        self._write_yaml(data)

        self.assertEqual(self._yaml()["settings"]["quiet_hours"], {"start": "21:00"})
        self.assertEqual(self.project.validate_project(), [])
        self.assertEqual(
            [command_type for command_type, _ in self._push()], ["outbound_campaign_update"]
        )

    def _pull_with_unknown_setting(self) -> dict:
        projection = campaign_projection()
        self._entity(projection)["settings"]["quietHours"] = {"start": "21:00"}
        self._pull_into_new_project(projection)
        return self._yaml()

    def test_settings_change_with_settings_the_adk_does_not_know_is_refused(self):
        for key, value in (("quietHours", {"start": "22:00"}), ("country", "GB")):
            with self.subTest(key=key):
                data = self._pull_with_unknown_setting()
                data["settings"][key] = value
                self._write_yaml(data)

                self._assert_push_refused(
                    "Settings quiet_hours can't be sent from the ADK, and a settings change "
                    "replaces them all."
                )

    def test_settings_change_on_a_campaign_pulled_with_a_sip_trunk_passes(self):
        projection = campaign_projection()
        self._entity(projection)["settings"]["sipTrunkId"] = None
        self._pull_into_new_project(projection)
        data = self._yaml()
        data["settings"]["country"] = "GB"
        self._write_yaml(data)

        self.assertEqual(self.project.validate_project(), [])

    def test_new_campaign_with_settings_the_adk_does_not_know_is_refused(self):
        data = self._pull_with_unknown_setting()
        self._write_yaml(
            {**data, "name": "Renewals"}, os.path.join(self.root, "outbound_campaigns", "renewals")
        )

        self._assert_push_refused("Settings quiet_hours can't be sent from the ADK")

    def test_renamed_folder_with_settings_the_adk_does_not_know_pushes(self):
        self._pull_with_unknown_setting()
        self._rename_campaign("Monthly", "monthly")

        self.assertEqual(self.project.validate_project(), [])
        self.assertEqual(
            [command_type for command_type, _ in self._push()], ["outbound_campaign_update"]
        )

    def _pull_published(self) -> None:
        projection = campaign_projection()
        self._entity(projection)["status"] = "active"
        self._pull_into_new_project(projection)

    def test_published_campaign_folder_removed_is_refused(self):
        self._pull_published()
        shutil.rmtree(self.folder)

        self._assert_push_refused(
            "'Reminders' has been published, so it can't be deleted. To retire it, run "
            "`poly campaign pause` then `poly campaign archive`"
        )

    def test_published_campaign_folder_removed_after_a_push_is_refused(self):
        self._pull_published()
        data = self._yaml()
        data["description"] = "Edited"
        self._write_yaml(data)
        success, message = self._push_for_real()
        self.assertTrue(success, message)
        self._handler_patch.stop()
        shutil.rmtree(self.folder)

        self._assert_push_refused("'Reminders' has been published, so it can't be deleted.")

    def test_published_campaign_keeps_its_status_across_a_pushed_folder_rename(self):
        self._pull_published()
        self._rename_campaign("Monthly", "monthly")
        success, message = self._push_for_real()
        self.assertTrue(success, message)
        self._handler_patch.stop()

        self.assertEqual(self.project.resources[OutboundCampaign]["CMPGN-ONE"].status, "active")
        data = self._yaml()
        self._node(data, "Trigger")["source_type"] = "api"
        self._write_yaml(data)
        self._assert_push_refused(
            "The contact source stays 'csv' once the campaign has been published."
        )
        shutil.rmtree(self.folder)
        self._assert_push_refused("'Monthly' has been published, so it can't be deleted.")

    def test_published_campaign_keeps_its_status_out_of_the_file(self):
        self._pull_published()

        self.assertNotIn("status", self._yaml())
        self.assertEqual(self.project.project_status(), ([], [], [], []))

    def test_published_trigger_source_type_change_is_refused(self):
        self._pull_published()
        data = self._yaml()
        self._node(data, "Trigger")["source_type"] = "api"
        self._write_yaml(data)

        self._assert_push_refused(
            "The contact source stays 'csv' once the campaign has been published."
        )

    def test_published_trigger_source_type_change_with_a_folder_rename_is_refused(self):
        self._pull_published()
        data = self._rename_campaign("Monthly", "monthly")
        self._node(data, "Trigger")["source_type"] = "api"
        self._write_yaml(data)
        self._write_function(
            "trigger", "def map_contacts(outbound_campaign, sync):\n    return {}\n"
        )

        self._assert_push_refused(
            "The contact source stays 'csv' once the campaign has been published."
        )

    def test_removed_campaign_folder_deletes_just_the_campaign(self):
        """Deleting a campaign deletes its nodes, so no node deletes are sent."""
        shutil.rmtree(self.folder)

        self.assertEqual(self._push(), [("outbound_campaign_delete", {"id": "CMPGN-ONE"})])

    def _retype_first_call_to_sms(self) -> None:
        data = self._yaml()
        index = data["nodes"].index(self._node(data, "First call"))
        data["nodes"][index] = {
            "name": "First call",
            "type": "sms",
            "function": {"name": "sms_args", "description": ""},
            "message_template": "Hi",
            "default_route": "End",
        }
        self._write_yaml(data)
        self._write_function(
            "first_call", "def sms_args(outbound_contact, outbound_campaign):\n    return {}\n"
        )

    def _retype_end_to_wait(self) -> None:
        data = self._yaml()
        index = data["nodes"].index(self._node(data, "End"))
        data["nodes"][index] = {
            "name": "End",
            "type": "wait",
            "amount": 1,
            "unit": "days",
            "next": "First call",
        }
        self._write_yaml(data)

    def _add_campaign_and_node(self) -> None:
        data = self._yaml()
        self._node(data, "First call")["default_route"] = "Wait"
        data["nodes"].append(
            {"name": "Wait", "type": "wait", "amount": 1, "unit": "days", "next": "End"}
        )
        self._write_yaml(data)
        self._write_yaml(
            {**data, "name": "Renewals"}, os.path.join(self.root, "outbound_campaigns", "renewals")
        )

    def _rename_first_call_case_only(self) -> None:
        data = self._yaml()
        self._node(data, "First call")["name"] = "First Call"
        self._node(data, "Trigger")["routes"] = [{"next": "First Call"}]
        self._write_yaml(data)
        self._write_function(
            "first_call", "def call_args(outbound_contact, outbound_campaign):\n    return {}\n"
        )

    def test_pushed_change_leaves_nothing_to_push(self):
        def node_ids() -> list[str]:
            return sorted(self.project.resources[OutboundCampaignNode])

        cases = {
            "trigger rename": (
                lambda: self._rename_trigger("Start"),
                lambda: self.assertEqual(
                    self.project.resources[OutboundCampaignNode]["CMPGN-ONE:trigger-1"].name,
                    "Start",
                ),
            ),
            "type change": (
                self._retype_end_to_wait,
                lambda: self.assertNotIn("CMPGN-ONE:end-1", node_ids()),
            ),
            "folder rename": (
                lambda: self._rename_campaign("Monthly reminders", "monthly_reminders"),
                lambda: (
                    self.assertEqual(list(self.project.resources[OutboundCampaign]), ["CMPGN-ONE"]),
                    self.assertEqual(
                        node_ids(),
                        ["CMPGN-ONE:call-1", "CMPGN-ONE:end-1", "CMPGN-ONE:trigger-1"],
                    ),
                ),
            ),
            "new campaign and node": (
                self._add_campaign_and_node,
                lambda: self.assertEqual(len(self.project.resources[OutboundCampaign]), 2),
            ),
        }
        for case, (change, check) in cases.items():
            with self.subTest(case=case):
                self.setUp()
                change()

                success, message = self._push_for_real()

                self.assertTrue(success, message)
                check()
                self.assertEqual(self.project.project_status(), ([], [], [], []))

    def test_every_node_type_round_trips_through_a_push_and_a_pull(self):
        folder = os.path.join(self.root, "outbound_campaigns", "appointment_reminders")
        shutil.copytree(
            os.path.join(TEST_DIR, "outbound_campaigns", "appointment_reminders"), folder
        )
        data = self._yaml(folder)
        del data["settings"]["default_variant"]
        self._node(data, "Wait a day")["next"] = "Save rows"
        data["nodes"].insert(
            -1,
            {
                "name": "Save rows",
                "type": "writeback",
                "target": "csv",
                "function": {"name": "export_rows", "description": ""},
                "next": "Done",
            },
        )
        self._write_yaml(data, folder)
        self._write_function(
            "save_rows",
            "def export_rows(outbound_contacts, outbound_campaign):\n    return {}\n",
            folder,
        )
        code = {
            name: self._read("appointment_reminders", "functions", name)
            for name in os.listdir(os.path.join(folder, "functions"))
        }

        created = {
            next(key for key in NODE_FIELDS if key in payload["node"])
            for command_type, payload in self._push()
            if command_type == "outbound_campaign_create_node"
        }
        self.assertEqual(created, set(NODE_FIELDS))

        success, message = self._push_for_real()
        self.assertTrue(success, message)
        self._handler_patch.stop()
        conflicts, _ = self.project.pull_project(projection_json=self._projection_from_state())

        self.assertEqual(conflicts, [])
        self.assertEqual(self._yaml(folder), data)
        self.assertEqual(
            {name: self._read("appointment_reminders", "functions", name) for name in code}, code
        )
        self.assertEqual(self.project.project_status(), ([], [], [], []))
        self.assertEqual(self.project.push_project(dry_run=True)[1], "No changes detected")

    def test_diff_shows_yaml_and_code_changes(self):
        data = self._yaml()
        self._node(data, "First call")["greeting"] = "Hello"
        self._write_yaml(data)
        self._write_function("trigger", "def map_contacts():\n    pass\n")

        diffs = "\n".join(self.project.get_diffs().values())

        self.assertIn("-greeting: Hi", diffs)
        self.assertIn("+greeting: Hello", diffs)
        self.assertIn("+    pass", diffs)

    @staticmethod
    def _entity(projection: dict) -> dict:
        return projection["outboundCampaigns"]["outboundCampaigns"]["entities"]["CMPGN-ONE"]

    def _read(self, *parts: str) -> str:
        with open(os.path.join(self.root, "outbound_campaigns", *parts), encoding="utf-8") as file:
            return file.read()

    def _projection_from_state(
        self, labels: Optional[dict[str, str]] = None, names: Optional[dict[str, str]] = None
    ) -> dict:
        """The saved state as Dialog Studio would serve it, with nodes and campaigns renamed."""
        labels, names = labels or {}, names or {}
        entities = {}
        for campaign_id, campaign in self.project.resources[OutboundCampaign].items():
            nodes = [
                node
                for node in self.project.resources[OutboundCampaignNode].values()
                if node.campaign_id == campaign_id
            ]
            entities[campaign_id] = {
                "id": campaign_id,
                "name": names.get(campaign_id, campaign.name),
                "description": campaign.description,
                "settings": campaign.settings,
                "nodes": {
                    "ids": [node.node_id for node in nodes],
                    "entities": {
                        node.node_id: {
                            "id": node.node_id,
                            "label": labels.get(node.node_id, node.platform_name),
                            "position": node.position or {"x": 0, "y": 0},
                            "data": {
                                **node.data,
                                **(
                                    {"function": {**node.data["function"], "code": node.code}}
                                    if node.data.get("function")
                                    else {}
                                ),
                            },
                        }
                        for node in nodes
                    },
                },
                "archived": False,
            }
        return {
            "outboundCampaigns": {
                "outboundCampaigns": {"ids": list(entities), "entities": entities}
            }
        }

    def _assert_pushed_code_survives_a_remote_rename(
        self, folder: str, node_name: str, new_label: str
    ) -> None:
        """After a push, a local code edit merges into the file of a node renamed remotely."""
        success, message = self._push_for_real()
        self.assertTrue(success, message)
        self._handler_patch.stop()
        node = next(
            node
            for node in self.project.resources[OutboundCampaignNode].values()
            if node.name == node_name
        )
        stem = resource_utils.clean_name(node_name)
        old_path = os.path.join(self.root, "outbound_campaigns", folder, "functions", f"{stem}.py")
        with open(old_path, encoding="utf-8") as file:
            self.assertEqual(file.read(), node.code)
        edited = node.code + "\n\ndef local_helper():\n    pass\n"
        with open(old_path, "w", encoding="utf-8") as file:
            file.write(edited)

        conflicts, _ = self.project.pull_project(
            projection_json=self._projection_from_state({node.node_id: new_label})
        )

        new_stem = resource_utils.clean_name(new_label)
        self.assertEqual(conflicts, [])
        self.assertFalse(os.path.exists(old_path))
        self.assertEqual(self._read(folder, "functions", f"{new_stem}.py"), edited)
        renamed = self.project.resources[OutboundCampaignNode][node.resource_id]
        self.assertEqual(renamed.name, new_label)
        self.assertEqual(renamed.code, node.code)
        _, modified, new, deleted = self.project.project_status()
        self.assertEqual(
            modified,
            [os.path.join(self.root, "outbound_campaigns", folder, "functions", f"{new_stem}.py")],
        )
        self.assertEqual((new, deleted), ([], []))

    def test_code_follows_a_remote_rename_after_a_push(self):
        cases = {
            "campaign rename": (
                lambda: self._rename_campaign("Monthly reminders", "monthly_reminders"),
                ("monthly_reminders", "Trigger", "Begin"),
            ),
            "trigger rename": (
                lambda: self._rename_trigger("Start"),
                ("reminders", "Start", "Begin"),
            ),
            "retype": (self._retype_first_call_to_sms, ("reminders", "First call", "Text")),
            "case-only rename": (
                self._rename_first_call_case_only,
                ("reminders", "First Call", "Second"),
            ),
        }
        for case, (change, args) in cases.items():
            with self.subTest(case=case):
                self.setUp()
                change()
                self._assert_pushed_code_survives_a_remote_rename(*args)

    def test_retyped_node_with_a_legacy_def_line_fails_validation(self):
        """A retype is pushed as a create, and Dialog Studio checks the def line on create."""
        projection = campaign_projection()
        self._entity(projection)["nodes"]["entities"]["call-1"]["data"]["function"]["code"] = (
            "def call_args(contact):\n    return {}\n"
        )
        self._pull_into_new_project(projection)
        data = self._yaml()
        index = data["nodes"].index(self._node(data, "First call"))
        data["nodes"][index] = {
            "name": "First call",
            "type": "sms",
            "function": {"name": "call_args", "description": ""},
            "message_template": "Hi",
            "default_route": "End",
        }
        self._write_yaml(data)

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertEqual(commands, [])
        self.assertIn("call_args must take exactly", message)

    CALL_CODE = "def call_args(outbound_contact, outbound_campaign):\n    return {}\n"

    def _pull_with_call_code(self) -> None:
        projection = campaign_projection()
        self._entity(projection)["nodes"]["entities"]["call-1"]["data"]["function"]["code"] = (
            self.CALL_CODE
        )
        self._pull_into_new_project(projection)

    def test_node_recreated_remotely_under_the_same_name_takes_its_code(self):
        for code in (self.CALL_CODE,):
            with self.subTest(code=code):
                self._pull_with_call_code()
                projection = self._projection_from_state()
                nodes = self._entity(projection)["nodes"]
                call = nodes["entities"].pop("call-1")
                call["id"] = "call-2"
                call["data"]["function"]["code"] = code
                nodes["entities"]["call-2"] = call
                nodes["ids"] = [
                    node_id if node_id != "call-1" else "call-2" for node_id in nodes["ids"]
                ]
                nodes["entities"]["trigger-1"]["data"]["routes"] = [{"targetNodeId": "call-2"}]

                conflicts, _ = self.project.pull_project(projection_json=projection)

                self.assertEqual(conflicts, [])
                self.assertEqual(self._read("reminders", "functions", "first_call.py"), code)
                self.assertEqual(self.project.project_status(), ([], [], [], []))

    def test_code_conflict_from_a_pull_is_listed_and_stops_the_push(self):
        self._write_function("trigger", self.TRIGGER_CODE + "    # local\n")

        conflicts, _ = self.project.pull_project(
            projection_json=campaign_projection(trigger_code=self.TRIGGER_CODE + "    # remote\n")
        )

        trigger_file = os.path.join(self.folder, "functions", "trigger.py")
        self.assertEqual(conflicts, [trigger_file])
        self.assertEqual(self.project.project_status()[0], [trigger_file])
        with self.assertRaises(resource_utils.MergeConflictError):
            self.project.push_project(dry_run=True)

    def test_force_pull_removes_function_files_no_node_owns(self):
        data = self._yaml()
        data["nodes"].append(
            {
                "name": "Spare",
                "type": "end",
                "exit_reason": "spare",
                "writeback_enabled": False,
                "function": {"name": "spare", "description": ""},
            }
        )
        self._write_yaml(data)
        self._write_function("spare", "def spare(outbound_contact, outbound_campaign):\n    pass\n")
        self._write_function("stray", "x = 1\n")

        self.project.pull_project(projection_json=campaign_projection(), force=True)

        self.assertEqual(os.listdir(os.path.join(self.folder, "functions")), ["trigger.py"])
        self.assertEqual(self.project.validate_project(), [])

    def test_revert_by_entry_or_by_code_file_reverts_only_that(self):
        data = self._yaml()
        self._node(data, "Trigger")["source_type"] = "api"
        self._write_yaml(data)
        self._write_function("trigger", "def map_contacts(outbound_campaign, sync):\n    pass\n")
        trigger_file = os.path.join(self.folder, "functions", "trigger.py")
        trigger_entry = os.path.join(self.folder, "campaign.yaml", "nodes", "Trigger")

        self.project.revert_changes([trigger_entry])

        self.assertEqual(self._node(self._yaml(), "Trigger")["source_type"], "csv")
        self.assertIn("sync", self._read("reminders", "functions", "trigger.py"))

        self.project.revert_changes([trigger_file])

        self.assertEqual(self._read("reminders", "functions", "trigger.py"), self.TRIGGER_CODE)
        self.assertEqual(self.project.project_status(), ([], [], [], []))

    def test_revert_of_everything_keeps_locally_added_nodes_and_their_code(self):
        data = self._yaml()
        self._node(data, "Trigger")["ingest_interval"] = "hourly"
        data["nodes"].append(
            {
                "name": "Spare",
                "type": "end",
                "exit_reason": "spare",
                "writeback_enabled": False,
                "function": {"name": "spare", "description": ""},
            }
        )
        self._write_yaml(data)
        spare_code = "def spare(outbound_contact, outbound_campaign):\n    pass\n"
        self._write_function("spare", spare_code)
        self._write_function("trigger", self.TRIGGER_CODE + "    # local\n")

        self.project.revert_changes()

        self.assertNotEqual(self._node(self._yaml(), "Trigger").get("ingest_interval"), "hourly")
        self.assertEqual(self._node(self._yaml(), "Spare")["exit_reason"], "spare")
        self.assertEqual(self._read("reminders", "functions", "spare.py"), spare_code)
        self.assertEqual(self._read("reminders", "functions", "trigger.py"), self.TRIGGER_CODE)
        spare_entry = os.path.join(self.folder, "campaign.yaml", "nodes", "Spare")
        self.assertIn(spare_entry, self.project.project_status()[2])

    def test_stray_function_file_shows_as_new_and_fails_validation(self):
        self._write_function("stray", "x = 1\n")
        stray = os.path.join(self.folder, "functions", "stray.py")

        self.assertEqual(self.project.project_status(), ([], [], [stray], []))
        self.assertIn("+x = 1", self.project.get_diffs()[os.path.relpath(stray, self.root)])
        self.assertIn(
            "functions/stray.py has no node of that name",
            "\n".join(self.project.validate_project()),
        )

    def test_format_includes_campaign_function_files(self):
        self._write_function(
            "trigger", "def map_contacts(contacts,outbound_campaign):\n  return {}\n"
        )
        trigger_file = os.path.join(self.folder, "functions", "trigger.py")

        affected, errors = self.project.format_files([trigger_file])

        self.assertEqual((affected, errors), ([trigger_file], []))
        self.assertEqual(self._read("reminders", "functions", "trigger.py"), self.TRIGGER_CODE)

    def _rename_locally(self, old: str, new: str) -> dict:
        data = self._yaml()
        self._node(data, old)["name"] = new
        for node in data["nodes"]:
            for key in ("default_route",):
                if node.get(key) == old:
                    node[key] = new
            for route in node.get("routes") or []:
                if route.get("next") == old:
                    route["next"] = new
        self._write_yaml(data)
        old_path = os.path.join(self.folder, "functions", f"{resource_utils.clean_name(old)}.py")
        if os.path.exists(old_path):
            shutil.move(
                old_path,
                os.path.join(self.folder, "functions", f"{resource_utils.clean_name(new)}.py"),
            )
        return data

    def test_node_renamed_alike_on_both_sides_keeps_its_code(self):
        self._pull_with_call_code()
        self._rename_locally("First call", "Dial")

        conflicts, _ = self.project.pull_project(
            projection_json=self._projection_from_state({"call-1": "Dial"})
        )

        self.assertEqual(conflicts, [])
        self.assertEqual(self._read("reminders", "functions", "dial.py"), self.CALL_CODE)
        success, message, _ = self.project.push_project(dry_run=True)
        self.assertEqual((success, message), (True, "No changes detected"))

    def test_node_renamed_alike_with_different_code_on_both_sides_conflicts(self):
        self._pull_with_call_code()
        self._rename_locally("First call", "Dial")
        self._write_function("dial", self.CALL_CODE + "    # local\n")
        projection = self._projection_from_state({"call-1": "Dial"})
        self._entity(projection)["nodes"]["entities"]["call-1"]["data"]["function"]["code"] = (
            self.CALL_CODE + "    # remote\n"
        )

        conflicts, _ = self.project.pull_project(projection_json=projection)

        dial = os.path.join(self.folder, "functions", "dial.py")
        self.assertIn(dial, conflicts)
        self.assertIn("# local", self._read("reminders", "functions", "dial.py"))
        self.assertIn("# remote", self._read("reminders", "functions", "dial.py"))

    def test_node_added_on_both_sides_under_one_name_conflicts_on_its_code(self):
        spare = {
            "name": "Spare",
            "type": "end",
            "exit_reason": "spare",
            "writeback_enabled": False,
            "function": {"name": "spare", "description": ""},
        }
        data = self._yaml()
        data["nodes"].append(spare)
        self._write_yaml(data)
        self._write_function("spare", "def spare(outbound_contact, outbound_campaign):\n    1\n")
        projection = self._projection_with(
            {
                "id": "end-2",
                "label": "Spare",
                "position": {"x": 0, "y": 600},
                "data": {
                    "type": "end",
                    "exitReason": "spare",
                    "writebackEnabled": False,
                    "function": {
                        "name": "spare",
                        "description": "",
                        "code": "def spare(outbound_contact, outbound_campaign):\n    2\n",
                    },
                },
            }
        )

        conflicts, _ = self.project.pull_project(projection_json=projection)

        spare_file = os.path.join(self.folder, "functions", "spare.py")
        self.assertIn(spare_file, conflicts)
        code = self._read("reminders", "functions", "spare.py")
        self.assertIn("    1", code)
        self.assertIn("    2", code)

    def test_format_pull_removes_the_unedited_file_of_a_removed_node(self):
        unformatted = "def call_args(outbound_contact,outbound_campaign):\n  return {}\n"
        projection = campaign_projection()
        self._entity(projection)["nodes"]["entities"]["call-1"]["data"]["function"]["code"] = (
            unformatted
        )
        self._pull_into_new_project(projection)
        self._write_function("first_call", self.CALL_CODE)
        removed = self._projection_from_state()
        nodes = self._entity(removed)["nodes"]
        nodes["ids"].remove("call-1")
        nodes["entities"].pop("call-1")
        nodes["entities"]["trigger-1"]["data"]["routes"] = []

        self.project.pull_project(projection_json=removed, format=True)

        self.assertEqual(os.listdir(os.path.join(self.folder, "functions")), ["trigger.py"])

    def test_environment_pull_removes_function_files_no_node_owns(self):
        self._write_function("stray", "x = 1\n")
        incoming = deepcopy(self.project.resources)
        with (
            patch.object(
                AgentStudioProject, "get_remote_resources_by_name", return_value=(incoming, [])
            ),
            patch.object(AgentStudioProject, "api_handler", new_callable=MagicMock),
        ):
            self.project.pull_project_from_env("sandbox")

        self.assertEqual(os.listdir(os.path.join(self.folder, "functions")), ["trigger.py"])

    def test_code_merge_by_saved_local_and_remote_code(self):
        """Each row: saved code, local code (None: no file), remote code, then the outcome."""
        a = "def call_args(outbound_contact, outbound_campaign):\n    return 'a'\n"
        b = a.replace("'a'", "'b'")
        c = a.replace("'a'", "'c'")
        rows = [
            (a, a, a, a, False),
            (a, b, a, b, False),
            (a, a, b, b, False),
            (a, b, b, b, False),
            (a, b, c, None, True),
            (a, None, a, None, False),
            (a, None, b, None, False),
            ("", b, "", b, False),
            ("", "", b, b, False),
        ]
        for saved, local, remote, expected, conflict in rows:
            with self.subTest(saved=saved, local=local, remote=remote):
                projection = campaign_projection()
                call = self._entity(projection)["nodes"]["entities"]["call-1"]
                call["data"]["function"]["code"] = saved
                self._pull_into_new_project(projection)
                path = os.path.join(self.folder, "functions", "first_call.py")
                if local is None:
                    if os.path.exists(path):
                        os.remove(path)
                else:
                    self._write_function("first_call", local)
                incoming = self._projection_from_state()
                self._entity(incoming)["nodes"]["entities"]["call-1"]["data"]["function"][
                    "code"
                ] = remote
                self._entity(incoming)["name"] = "Reminders"
                self._entity(incoming)["description"] = "pulled"

                conflicts, _ = self.project.pull_project(projection_json=incoming)

                self.assertEqual(path in conflicts, conflict)
                if expected is not None:
                    self.assertEqual(
                        self._read("reminders", "functions", "first_call.py"), expected
                    )
                elif not conflict:
                    self.assertFalse(os.path.exists(path))

    def test_force_pull_after_a_local_trigger_rename_restores_the_trigger_code(self):
        for format in (False, True):
            with self.subTest(format=format):
                self._pull_into_new_project(campaign_projection())
                self._rename_locally("Trigger", "Start")

                self.project.pull_project(
                    projection_json=campaign_projection(), force=True, format=format
                )

                self.assertEqual(os.listdir(os.path.join(self.folder, "functions")), ["trigger.py"])
                self.assertEqual(
                    self._read("reminders", "functions", "trigger.py"), self.TRIGGER_CODE
                )
                self.assertEqual(self.project.project_status(), ([], [], [], []))

    def _conflict_a_topic(self) -> None:
        topics = os.path.join(self.root, "topics")
        os.makedirs(topics, exist_ok=True)
        with open(os.path.join(topics, "faq.yaml"), "w", encoding="utf-8") as file:
            file.write("<<<<<<< local\nname: a\n=======\nname: b\n>>>>>>> remote\n")

    def test_revert_of_a_campaign_file_works_beside_an_unrelated_conflict(self):
        self._conflict_a_topic()
        self._write_function("trigger", self.TRIGGER_CODE + "    # local\n")
        trigger_file = os.path.join(self.folder, "functions", "trigger.py")

        self.project.revert_changes([trigger_file])

        self.assertEqual(self._read("reminders", "functions", "trigger.py"), self.TRIGGER_CODE)

    def test_revert_of_a_conflicted_function_file_restores_it(self):
        self._write_function("trigger", "<<<<<<<\na\n=======\nb\n>>>>>>>\n")
        trigger_file = os.path.join(self.folder, "functions", "trigger.py")

        self.project.revert_changes([trigger_file])

        self.assertEqual(self._read("reminders", "functions", "trigger.py"), self.TRIGGER_CODE)
        self.assertEqual(self.project.project_status(), ([], [], [], []))

    def test_remote_node_rename_carries_a_local_code_edit_to_the_new_file(self):
        edited = self.TRIGGER_CODE + "\n\ndef helper():\n    pass\n"
        self._write_function("trigger", edited)
        projection = campaign_projection()
        self._entity(projection)["nodes"]["entities"]["trigger-1"]["label"] = "Start"

        conflicts, _ = self.project.pull_project(projection_json=projection)

        self.assertEqual(conflicts, [])
        self.assertEqual(self._read("reminders", "functions", "start.py"), edited)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "functions", "trigger.py")))

    def test_remote_campaign_rename_carries_local_code_and_yaml_edits(self):
        edited = self.TRIGGER_CODE + "\n\ndef helper():\n    pass\n"
        self._write_function("trigger", edited)
        data = self._yaml()
        self._node(data, "First call")["greeting"] = "Hello there"
        self._write_yaml(data)

        conflicts, _ = self.project.pull_project(
            projection_json=campaign_projection(name="Monthly")
        )

        self.assertEqual(conflicts, [])
        self.assertFalse(os.path.exists(self.folder))
        self.folder = os.path.join(self.root, "outbound_campaigns", "monthly")
        self.assertEqual(self._read("monthly", "functions", "trigger.py"), edited)
        pulled = self._yaml()
        self.assertEqual(pulled["name"], "Monthly")
        self.assertEqual(self._node(pulled, "First call")["greeting"], "Hello there")
        self.assertEqual(
            [kind for kind, _ in self._push()],
            ["outbound_campaign_update_node", "outbound_campaign_update_node"],
        )

    def test_status_lists_a_campaign_file_left_in_conflict_by_a_pull(self):
        data = self._yaml()
        self._node(data, "First call")["greeting"] = "Hello there"
        self._write_yaml(data)
        projection = campaign_projection()
        self._entity(projection)["nodes"]["entities"]["call-1"]["data"]["greeting"] = "Howdy"

        conflicts, _ = self.project.pull_project(projection_json=projection)

        campaign_file = os.path.join(self.folder, "campaign.yaml")
        self.assertEqual(conflicts, [campaign_file])
        self.assertIn(campaign_file, self.project.project_status()[0])

    def test_function_file_edit_shows_in_status_only_as_the_file(self):
        self._write_function("trigger", self.TRIGGER_CODE + "    # edited\n")

        _, modified, new, deleted = self.project.project_status()

        self.assertEqual(modified, [os.path.join(self.folder, "functions", "trigger.py")])
        self.assertEqual((new, deleted), ([], []))

    def _pull_with_a_draft_problem(self, change) -> None:
        projection = campaign_projection()
        change(self._entity(projection)["nodes"]["entities"])
        other = campaign_projection(campaign_id="CMPGN-TWO", name="Renewals")
        campaigns = projection["outboundCampaigns"]["outboundCampaigns"]
        campaigns["ids"].append("CMPGN-TWO")
        campaigns["entities"]["CMPGN-TWO"] = other["outboundCampaigns"]["outboundCampaigns"][
            "entities"
        ]["CMPGN-TWO"]
        self._pull_into_new_project(projection)

    def _edit_other_campaign_pushes(self) -> None:
        folder = os.path.join(self.root, "outbound_campaigns", "renewals")
        data = self._yaml(folder)
        self._node(data, "First call")["greeting"] = "Hello"
        self._write_yaml(data, folder)

        self.assertEqual(self._summary(self._push()), [("outbound_campaign_update_node", "call-1")])
        self._node(data, "First call")["greeting"] = "Hi"
        self._write_yaml(data, folder)

    def test_pulled_dangling_route_only_fails_when_its_routes_change(self):
        """Dialog Studio leaves routes dangling when a node is deleted."""

        def dangle(nodes: dict) -> None:
            nodes["trigger-1"]["data"]["routes"].append({"targetNodeId": "gone-1"})

        self._pull_with_a_draft_problem(dangle)
        self._edit_other_campaign_pushes()

        data = self._yaml()
        self._node(data, "Trigger")["routes"] = [{"next": "gone-1"}]
        self._write_yaml(data)
        success, message, _ = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertIn("'gone-1' is not a node in this campaign.", message)

    def test_pulled_legacy_def_line_only_fails_when_its_code_changes(self):
        """Dialog Studio checks the def line only when the code or its contract changes."""
        legacy = "def map_contacts(rows):\n    return {}\n"

        def legacy_code(nodes: dict) -> None:
            nodes["trigger-1"]["data"]["function"]["code"] = legacy

        self._pull_with_a_draft_problem(legacy_code)
        self._edit_other_campaign_pushes()

        self._write_function("trigger", legacy + "\n# edited\n")
        success, message, _ = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertIn("map_contacts must take exactly", message)

    def test_remote_rename_moves_the_folder(self):
        self.project.pull_project(projection_json=campaign_projection(name="Monthly"))

        self.assertFalse(os.path.exists(self.folder))
        moved = os.path.join(self.root, "outbound_campaigns", "monthly")
        self.assertTrue(os.path.isfile(os.path.join(moved, "campaign.yaml")))
        self.assertTrue(os.path.isfile(os.path.join(moved, "functions", "trigger.py")))
        self.assertEqual(self.project.project_status(), ([], [], [], []))

    def test_folder_renamed_alike_on_both_sides_merges_a_local_edit_without_a_conflict(self):
        data = self._yaml()
        data["name"] = "Monthly"
        self._node(data, "First call")["greeting"] = "Hello there"
        moved = os.path.join(self.root, "outbound_campaigns", "monthly")
        shutil.move(self.folder, moved)
        self._write_yaml(data, folder=moved)

        conflicts, _ = self.project.pull_project(
            projection_json=campaign_projection(name="Monthly")
        )

        self.assertEqual(conflicts, [])
        self.assertEqual(self._node(self._yaml(moved), "First call")["greeting"], "Hello there")
        self.assertFalse(os.path.exists(self.folder))

    def test_remote_delete_removes_the_folder(self):
        self.project.pull_project(
            projection_json={
                "outboundCampaigns": {"outboundCampaigns": {"ids": [], "entities": {}}}
            }
        )

        self.assertFalse(os.path.exists(self.folder))
        self.assertEqual(self.project.project_status(), ([], [], [], []))

    def test_campaigns_with_the_same_name_are_both_pulled_and_the_rename_pushed(self):
        """Dialog Studio allows duplicate names; one must not stop the pull for the project."""
        other = campaign_projection(campaign_id="CMPGN-TWO")["outboundCampaigns"][
            "outboundCampaigns"
        ]
        projection = campaign_projection(extra_campaigns=(other["entities"]["CMPGN-TWO"],))

        conflicts, _ = self.project.pull_project(projection_json=projection)

        renamed = os.path.join(self.root, "outbound_campaigns", "reminders_1", "campaign.yaml")
        self.assertEqual(conflicts, [])
        self.assertTrue(os.path.isfile(renamed))
        self.assertEqual(self.project.project_status()[1], [os.path.join(renamed, "campaign")])
        update = [payload for kind, payload in self._push() if kind == "outbound_campaign_update"]
        self.assertEqual(
            update, [{"id": "CMPGN-TWO", "name": "Reminders (1)", "clearDescription": True}]
        )
        success, message = self._push_for_real()
        self.assertTrue(success, message)
        self.assertEqual(self.project.project_status(), ([], [], [], []))

    def test_campaign_yaml_that_is_not_yaml_stops_the_push(self):
        with open(os.path.join(self.folder, "campaign.yaml"), "w", encoding="utf-8") as file:
            file.write("name: [unclosed\n")

        with self.assertRaises(ValueError) as error:
            self.project.push_project(dry_run=True)

        self.assertIn("campaign.yaml", str(error.exception))

    def test_invalid_node_list_fails_validation_before_anything_is_sent(self):
        data = self._yaml()
        self._write_yaml({**data, "nodes": ["Trigger", *data["nodes"][1:]]})

        success, error, commands = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertEqual(commands, [])
        self.assertIn("Node 1 must be a mapping.", error)
        self.assertIn("Node 1 must be a mapping.", "\n".join(self.project.validate_project()))
        self.project.project_status()

    def test_duplicate_node_name_is_reported_once(self):
        data = self._yaml()
        for duplicate in ("End", "end!"):
            with self.subTest(duplicate=duplicate):
                self._write_yaml(
                    {
                        **deepcopy(data),
                        "nodes": [*data["nodes"], {**data["nodes"][2], "name": duplicate}],
                    }
                )

                errors = [
                    error
                    for error in self.project.validate_project()
                    if "more than once" in error or "Duplicate name" in error
                ]

                self.assertEqual(
                    errors,
                    [
                        "Validation error in "
                        f"{os.path.join('outbound_campaigns', 'reminders', 'campaign.yaml', 'campaign')}: "
                        f"Node name '{duplicate}' is used more than once."
                    ],
                )

    def test_function_file_left_behind_by_a_node_rename_fails_validation(self):
        data = self._yaml()
        self._node(data, "Trigger")["name"] = "Start"
        self._write_yaml(data)

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertEqual(commands, [])
        self.assertIn("functions/trigger.py has no node of that name", message)


_STATUS_QUERY = {"type": "object", "properties": {"include_history": {"type": "boolean"}}}
_BOOKING_BODY = {
    "type": "object",
    "required": ["customer_id"],
    "properties": {
        "customer_id": {"type": "string"},
        "notes": {"type": "string", "maxLength": 500},
    },
    "additionalProperties": False,
}
_BOOKING_CREATED = {"type": "object", "properties": {"booking_id": {"type": "string"}}}
_BOOKING_ERROR = {"type": "object", "properties": {"error": {"type": "string"}}}


def _api_integration_projection() -> dict:
    """A REST integration and an MCP one, shaped as the platform serves the projection.

    Schemas travel as JSON text, and a request schema that is unset has no key at all.
    """
    return {
        "apiIntegrations": {
            "apiIntegrations": {
                "ids": ["INT-1", "INT-2"],
                "entities": {
                    "INT-1": {
                        "id": "INT-1",
                        "name": "customer_api",
                        "description": "Bookings",
                        "environments": {
                            "sandbox": {"baseUrl": "https://dev-customer.com", "authType": "basic"},
                            "preRelease": {
                                "baseUrl": "https://dev-customer.com",
                                "authType": "basic",
                            },
                            "live": {"baseUrl": "https://customer.com", "authType": "apiKey"},
                        },
                        "operations": {
                            "OP-GET": {
                                "id": "OP-GET",
                                "name": "get_confirmation_status",
                                "method": "GET",
                                "resource": "/bookings/{booking_id}/confirmation-status",
                                "description": "Confirmation status of a booking",
                                "headers": {"Accept": "application/json"},
                                "requestQuerySchema": json.dumps(_STATUS_QUERY),
                                "responseSchemas": {},
                                "schemaSource": "observed",
                            },
                            "OP-POST": {
                                "id": "OP-POST",
                                "name": "create_booking",
                                "method": "POST",
                                "resource": "/bookings",
                                "description": "",
                                "headers": {},
                                "requestBodySchema": json.dumps(_BOOKING_BODY),
                                "responseSchemas": {
                                    "201": json.dumps(_BOOKING_CREATED),
                                    "default": json.dumps(_BOOKING_ERROR),
                                },
                                "schemaSource": "openapi",
                            },
                            "OP-DELETE": {
                                "id": "OP-DELETE",
                                "name": "cancel_booking",
                                "method": "DELETE",
                                "resource": "/bookings/{booking_id}",
                                "description": "",
                                "headers": {},
                                "responseSchemas": {"204": "{}"},
                                "schemaSource": "manual",
                            },
                        },
                    },
                    "INT-2": {
                        "id": "INT-2",
                        "name": "weather_tools",
                        "description": "Forecasts",
                        "kind": "mcp",
                        "environments": {
                            "sandbox": {"baseUrl": "https://mcp.example.com", "authType": "none"},
                            "preRelease": {
                                "baseUrl": "https://mcp.example.com",
                                "authType": "none",
                            },
                            "live": {"baseUrl": "https://mcp.example.com", "authType": "none"},
                        },
                        "operations": {
                            "OP-TOOL": {
                                "id": "OP-TOOL",
                                "name": "get_forecast",
                                "method": "POST",
                                "resource": "get-forecast",
                                "description": "Forecast for a city",
                                "headers": {},
                                "requestBodySchema": json.dumps(
                                    {"type": "object", "properties": {"city": {"type": "string"}}}
                                ),
                                "responseSchemas": {},
                                "schemaSource": "observed",
                                "mcpAnnotations": {"readOnlyHint": True, "title": "Forecast"},
                            },
                        },
                    },
                },
            }
        }
    }


def _with_connected_apps(projection: dict) -> dict:
    """The same projection with two apps connected in Agent Studio listed beside its APIs.

    One is named like its provider and has no operations; the other has neither in common.
    """
    projection = deepcopy(projection)
    integrations = projection["apiIntegrations"]["apiIntegrations"]
    connected = {"baseUrl": "", "authType": "oauth2", "connectionId": "conn-1"}
    not_connected = {"baseUrl": "", "authType": "none"}
    list_events = {
        "id": "OP-EVENTS",
        "name": "list_events",
        "method": "GET",
        "resource": "/events",
        "description": "",
        "headers": {},
        "responseSchemas": {},
    }
    for provider, name, operations in (
        ("slack", "slack", {}),
        ("googleCalendar", "google_calendar", {"OP-EVENTS": list_events}),
    ):
        app_id = f"app-{provider}"
        integrations["ids"].append(app_id)
        integrations["entities"][app_id] = {
            "id": app_id,
            "name": name,
            "provider": provider,
            "kind": "rest",
            "description": "",
            "environments": {
                "sandbox": connected,
                "preRelease": not_connected,
                "live": connected,
            },
            "operations": operations,
        }
    return projection


class ApiIntegrationSyncTest(unittest.TestCase):
    """Pull, push and diff of an API integration's operations in a real temp project."""

    def setUp(self):
        patch.object(AgentStudioProject, "save_config").start()
        self.addCleanup(patch.stopall)
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.project = AgentStudioProject(
            region="us-1",
            account_id="account",
            project_id="project",
            root_path=self.root,
            resources={},
            last_updated=datetime.now(),
            branch_id="main",
            file_structure_info={},
        )
        conflicts, _ = self.project.pull_project(projection_json=_api_integration_projection())
        self.assertEqual(conflicts, [])
        self.path = os.path.join(self.root, "config", "api_integrations.yaml")

    def _yaml(self) -> dict:
        with open(self.path, encoding="utf-8") as file:
            return resource_utils.load_yaml(file.read())

    def _write_yaml(self, data: dict) -> None:
        with open(self.path, "w", encoding="utf-8") as file:
            file.write(resource_utils.dump_yaml(data))

    def _edit_operations(self, edit) -> None:
        """Apply `edit(operation_dict)` to every operation in the pulled file and write it back."""
        data = self._yaml()
        for operation in data["api_integrations"][0]["operations"]:
            edit(operation)
        self._write_yaml(data)

    def _operations(self) -> dict[str, dict]:
        return {op["name"]: op for op in self._yaml()["api_integrations"][0]["operations"]}

    def _push(self) -> dict[str, list]:
        """A dry-run push, as {command type: [payload protos]}."""
        success, message, commands = self.project.push_project(dry_run=True)
        self.assertTrue(success, message)
        grouped: dict[str, list] = {}
        for command in commands:
            grouped.setdefault(command.type, []).append(getattr(command, command.type))
        return grouped

    def test_pull_writes_description_and_headers_only_where_set(self):
        """The pulled file carries both fields on the operation that has them and neither elsewhere."""
        ops = self._operations()
        self.assertEqual(
            ops["get_confirmation_status"]["description"], "Confirmation status of a booking"
        )
        self.assertEqual(ops["get_confirmation_status"]["headers"], {"Accept": "application/json"})
        self.assertNotIn("description", ops["create_booking"])
        self.assertNotIn("headers", ops["create_booking"])
        self.assertEqual(list(ops["get_confirmation_status"])[:2], ["name", "description"])

    def test_pull_then_push_round_trips_with_no_changes(self):
        """Pushing straight after a pull finds nothing to send."""
        self.assertEqual(self.project.project_status(), ([], [], [], []))
        self.assertEqual(self.project.get_diffs(), {})

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")
        self.assertEqual(commands, [])

    def _pull_with_connected_apps(self) -> None:
        conflicts, _ = self.project.pull_project(
            projection_json=_with_connected_apps(_api_integration_projection())
        )
        self.assertEqual(conflicts, [])

    def test_pull_with_connected_apps_writes_only_the_apis_and_pushes_nothing(self):
        """Apps stay out of the file, and their absence from it isn't read as a deletion."""
        self._pull_with_connected_apps()

        self.assertEqual(
            [integration["name"] for integration in self._yaml()["api_integrations"]],
            ["customer_api", "weather_tools"],
        )
        self.assertEqual(self.project.project_status(), ([], [], [], []))
        success, message, commands = self.project.push_project(dry_run=True)
        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")
        self.assertEqual(commands, [])

    def test_api_edit_beside_connected_apps_sends_only_that_edit(self):
        """Editing an API sends one update, and nothing for the apps listed beside it."""
        self._pull_with_connected_apps()

        data = self._yaml()
        self._integration(data, "customer_api")["description"] = "Bookings and refunds"
        self._write_yaml(data)

        pushed = self._push()

        self.assertEqual(list(pushed), ["update_api_integration"])
        [update] = pushed["update_api_integration"]
        self.assertEqual((update.id, update.description), ("INT-1", "Bookings and refunds"))

    def test_api_named_like_a_connected_app_is_still_pulled_and_pushed(self):
        """Only the app is left out when a project also has an API of the same name."""
        projection = _with_connected_apps(_api_integration_projection())
        projection["apiIntegrations"]["apiIntegrations"]["entities"]["INT-1"]["name"] = "slack"
        conflicts, _ = self.project.pull_project(projection_json=projection)
        self.assertEqual(conflicts, [])

        data = self._yaml()
        self.assertCountEqual(
            [integration["name"] for integration in data["api_integrations"]],
            ["slack", "weather_tools"],
        )
        self._integration(data, "slack")["description"] = "Bookings and refunds"
        self._write_yaml(data)

        pushed = self._push()

        self.assertEqual(list(pushed), ["update_api_integration"])
        [update] = pushed["update_api_integration"]
        self.assertEqual((update.id, update.description), ("INT-1", "Bookings and refunds"))

    def test_connecting_an_app_shows_no_diff(self):
        """Two projections that differ only in their connected apps render the same."""
        without_apps = _api_integration_projection()
        with_apps = _with_connected_apps(without_apps)

        self.assertIsNone(self.project.diff_projections(without_apps, with_apps))
        self.assertIsNone(self.project.diff_projections(with_apps, without_apps))

    def test_header_edit_sends_the_operation_with_all_its_headers(self):
        """Adding a header sends one operation update carrying the whole header map."""

        def add_version(op):
            if op["name"] == "get_confirmation_status":
                op["headers"]["X-Api-Version"] = "2024-01-01"

        self._edit_operations(add_version)

        [update] = self._push()["update_api_integration_operation"]
        self.assertEqual(update.id, "OP-GET")
        self.assertEqual(
            dict(update.headers.entries),
            {"Accept": "application/json", "X-Api-Version": "2024-01-01"},
        )
        self.assertEqual(update.description, "Confirmation status of a booking")

    def test_removing_description_and_headers_sends_a_clearing_update(self):
        """Deleting both keys sends an empty headers wrapper and an empty description."""

        def drop_both(op):
            op.pop("description", None)
            op.pop("headers", None)

        self._edit_operations(drop_both)

        [update] = self._push()["update_api_integration_operation"]
        self.assertEqual(update.id, "OP-GET")
        self.assertTrue(update.HasField("headers"))
        self.assertEqual(len(update.headers.entries), 0)
        self.assertTrue(update.HasField("description"))
        self.assertEqual(update.description, "")

    def test_reserved_header_fails_push_validation(self):
        """A header the platform would refuse stops the push locally."""

        def add_authorization(op):
            op.setdefault("headers", {})["Authorization"] = "Bearer token"

        self._edit_operations(add_authorization)

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertIn("header 'Authorization' is set from the environment config", message)
        self.assertEqual(commands, [])

    def test_unquoted_header_value_fails_push_validation(self):
        """`1.10` would reach the platform as "1.1", so it stops the push until quoted."""
        with open(self.path, encoding="utf-8") as file:
            text = file.read()
        self.assertEqual(text.count("Accept: application/json\n"), 1)
        with open(self.path, "w", encoding="utf-8") as file:
            file.write(
                text.replace(
                    "Accept: application/json\n",
                    "Accept: application/json\n      X-Version: 1.10\n",
                )
            )

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertIn("header 'X-Version' value must be text; quote it in YAML", message)
        self.assertEqual(commands, [])

    def test_pull_writes_schemas_as_nested_yaml_with_quoted_status_keys(self):
        """Schemas land as mappings, status keys quoted, and only where the platform has them."""
        ops = self._operations()
        self.assertEqual(ops["create_booking"]["request_body_schema"], _BOOKING_BODY)
        self.assertEqual(
            ops["create_booking"]["response_schemas"],
            {"201": _BOOKING_CREATED, "default": _BOOKING_ERROR},
        )
        self.assertEqual(ops["create_booking"]["schema_source"], "openapi")
        self.assertNotIn("request_query_schema", ops["create_booking"])
        self.assertEqual(ops["get_confirmation_status"]["request_query_schema"], _STATUS_QUERY)
        self.assertEqual(ops["get_confirmation_status"]["schema_source"], "observed")
        self.assertNotIn("request_body_schema", ops["get_confirmation_status"])
        self.assertNotIn("response_schemas", ops["get_confirmation_status"])
        # `manual` is the default, so the file doesn't spell it out.
        self.assertEqual(ops["cancel_booking"]["response_schemas"], {"204": {}})
        self.assertNotIn("schema_source", ops["cancel_booking"])

        with open(self.path, encoding="utf-8") as file:
            text = file.read()
        self.assertIn("'201':", text)
        self.assertNotIn('"{', text)

    def test_schema_edit_sends_the_new_schema_with_its_source(self):
        """Changing one keyword sends the operation with its full schema state and source."""

        def tighten_notes(op):
            if op["name"] == "create_booking":
                op["request_body_schema"]["properties"]["notes"]["maxLength"] = 200

        self._edit_operations(tighten_notes)

        [update] = self._push()["update_api_integration_operation"]
        self.assertEqual(update.id, "OP-POST")
        body = json.loads(update.request_body_schema)
        self.assertEqual(body["properties"]["notes"]["maxLength"], 200)
        self.assertEqual(json.loads(update.response_schemas.entries["201"]), _BOOKING_CREATED)
        self.assertEqual(update.request_query_schema, "")
        # The label is sent as the file has it, so a writer updating its own schema keeps it.
        self.assertEqual(update.schema_source, "openapi")

    def test_removing_all_schemas_sends_a_clearing_update_without_a_source(self):
        """Deleting every schema key sends empty values and leaves the stored source alone."""

        def drop_schemas(op):
            if op["name"] == "create_booking":
                for key in ("request_body_schema", "response_schemas", "schema_source"):
                    op.pop(key, None)

        self._edit_operations(drop_schemas)

        [update] = self._push()["update_api_integration_operation"]
        self.assertEqual(update.id, "OP-POST")
        self.assertEqual(update.request_body_schema, "")
        self.assertTrue(update.HasField("response_schemas"))
        self.assertEqual(len(update.response_schemas.entries), 0)
        self.assertFalse(update.HasField("schema_source"))

    def test_new_operation_with_a_schema_and_no_source_creates_with_the_default(self):
        """A schema written without schema_source is created labelled as a hand edit."""
        data = self._yaml()
        data["api_integrations"][0]["operations"].append(
            {
                "name": "list_bookings",
                "method": "GET",
                "resource": "/bookings",
                "response_schemas": {"200": {}},
            }
        )
        self._write_yaml(data)

        [create] = self._push()["create_api_integration_operation"]
        self.assertEqual(create.name, "list_bookings")
        self.assertEqual(dict(create.response_schemas), {"200": "{}"})
        self.assertEqual(create.schema_source, HAND_WRITTEN_SCHEMA_SOURCE)

    def test_dropping_only_the_source_relabels_with_the_default(self):
        """Removing schema_source while keeping the schema sends the default label."""

        def drop_source(op):
            if op["name"] == "get_confirmation_status":
                op.pop("schema_source")

        self._edit_operations(drop_source)

        [update] = self._push()["update_api_integration_operation"]
        self.assertEqual(update.id, "OP-GET")
        self.assertEqual(json.loads(update.request_query_schema), _STATUS_QUERY)
        self.assertEqual(update.schema_source, HAND_WRITTEN_SCHEMA_SOURCE)

    def test_unquoted_status_key_is_read_as_text_and_pushes_nothing(self):
        """A hand-typed `201:` is an int to YAML; it is read as '201' and is not a change."""
        with open(self.path, encoding="utf-8") as file:
            text = file.read()
        self.assertIn("'201':", text)
        with open(self.path, "w", encoding="utf-8") as file:
            file.write(text.replace("'201':", "201:"))

        self.assertEqual(self.project.project_status(), ([], [], [], []))
        success, message, _ = self.project.push_project(dry_run=True)
        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")

    def test_body_schema_on_get_fails_push_validation(self):
        """A body schema the platform would refuse on a GET stops the push locally."""

        def add_body(op):
            if op["name"] == "get_confirmation_status":
                op["request_body_schema"] = {"type": "object"}

        self._edit_operations(add_body)

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertIn("GET requests have no body", message)
        self.assertEqual(commands, [])

    def _integration(self, data: dict, name: str) -> dict:
        return next(i for i in data["api_integrations"] if i["name"] == name)

    def _pull_with_mcp_mock(self) -> str:
        """Pulls again with a test case mocking the MCP tool; returns the test case file's path."""
        projection = _api_integration_projection()
        projection["testing"] = {
            "testCases": {
                "entities": {
                    "TEST-forecast": {
                        "name": "Forecast test",
                        "scenario": "Caller asks for the forecast.",
                        "channel": "chat.polyai",
                        "language": "en-GB",
                        "apiMocks": {
                            "weather_tools": {
                                "get_forecast": [
                                    {
                                        "respond": {
                                            "status": 200,
                                            "body": json.dumps(
                                                {"content": [{"type": "text", "text": "Sunny"}]}
                                            ),
                                        }
                                    }
                                ]
                            }
                        },
                    }
                }
            }
        }
        conflicts, _ = self.project.pull_project(projection_json=projection)
        self.assertEqual(conflicts, [])
        return os.path.join(self.root, "test_suite", "forecast_test.yaml")

    def test_mcp_tool_mock_round_trips(self):
        """A pulled MCP tool mock is written as the tool result and pushes nothing back."""
        path = self._pull_with_mcp_mock()
        with open(path, encoding="utf-8") as file:
            case = resource_utils.load_yaml(file.read())

        [rule] = case["api_mocks"]["weather_tools"]["get_forecast"]
        self.assertEqual(
            rule["respond"],
            {"status": 200, "body": {"content": [{"type": "text", "text": "Sunny"}]}},
        )
        success, message, _ = self.project.push_project(dry_run=True)
        self.assertTrue(success)
        self.assertEqual(message, "No changes detected")

    def test_mcp_tool_mock_that_is_not_a_tool_result_fails_validation(self):
        """A REST-shaped mock on an MCP tool stops the push before anything is sent."""
        path = self._pull_with_mcp_mock()
        with open(path, encoding="utf-8") as file:
            case = resource_utils.load_yaml(file.read())
        case["api_mocks"]["weather_tools"]["get_forecast"][0]["respond"] = {
            "status": 201,
            "body": {"forecast": "Sunny"},
        }
        with open(path, "w", encoding="utf-8") as file:
            file.write(resource_utils.dump_yaml(case))

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertIn("an MCP tool's mock response is always 200", message)
        self.assertEqual(commands, [])

    def test_pull_writes_kind_and_annotations_only_for_the_mcp_integration(self):
        """The REST integration's entry is unchanged; the MCP one carries kind and annotations."""
        data = self._yaml()
        self.assertNotIn("kind", self._integration(data, "customer_api"))
        mcp = self._integration(data, "weather_tools")
        self.assertEqual(mcp["kind"], "mcp")
        [tool] = mcp["operations"]
        self.assertEqual(tool["method"], "POST")
        self.assertEqual(tool["resource"], "get-forecast")
        self.assertEqual(tool["mcp_annotations"], {"readOnlyHint": True, "title": "Forecast"})

    def test_removing_mcp_annotations_sends_them_cleared(self):
        """Deleting a tool's annotations from the file clears them on push."""
        data = self._yaml()
        del self._integration(data, "weather_tools")["operations"][0]["mcp_annotations"]
        self._write_yaml(data)

        [update] = self._push()["update_api_integration_operation"]

        self.assertEqual(update.name, "get_forecast")
        self.assertTrue(update.HasField("mcp_annotations"))
        self.assertEqual(dict(update.mcp_annotations), {})

    def test_new_mcp_integration_creates_with_its_kind_and_tool(self):
        """A new `kind: mcp` entry creates the integration as MCP, then its tool under it."""
        data = self._yaml()
        added = deepcopy(self._integration(data, "weather_tools"))
        added["name"] = "tide_tools"
        data["api_integrations"].append(added)
        self._write_yaml(data)

        pushed = self._push()

        [create] = pushed["create_api_integration"]
        self.assertEqual(create.name, "tide_tools")
        self.assertEqual(create.kind, "mcp")
        [tool] = pushed["create_api_integration_operation"]
        self.assertEqual(tool.integration_id, create.id)
        self.assertEqual((tool.name, tool.method, tool.resource), ("get_forecast", "POST", "get-forecast"))
        self.assertEqual(dict(tool.mcp_annotations), {"readOnlyHint": True, "title": "Forecast"})

    def test_changing_kind_replaces_the_operations_around_the_kind_update(self):
        """The old operations are deleted before the kind update and the file's created after it."""
        data = self._yaml()
        integration = self._integration(data, "customer_api")
        old_operations = len(integration["operations"])
        integration["kind"] = "mcp"
        integration["operations"] = [
            {
                "name": "lookup",
                "method": "POST",
                "resource": "lookup",
                "request_body_schema": {"type": "object"},
            }
        ]
        self._write_yaml(data)

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertTrue(success, message)
        types = [command.type for command in commands]
        update_at = types.index("update_api_integration")
        self.assertEqual(commands[update_at].update_api_integration.kind, "mcp")
        deletes = [i for i, t in enumerate(types) if t == "delete_api_integration_operation"]
        creates = [i for i, t in enumerate(types) if t == "create_api_integration_operation"]
        self.assertEqual(len(deletes), old_operations)
        self.assertTrue(all(i < update_at for i in deletes))
        self.assertEqual(
            [commands[i].create_api_integration_operation.name for i in creates], ["lookup"]
        )
        self.assertTrue(all(i > update_at for i in creates))

    def test_changing_kind_resends_unchanged_test_case_mocks_after_the_operations(self):
        """A mock left as it was is sent again once its operation is created under the new kind."""
        self._pull_with_mcp_mock()
        data = self._yaml()
        integration = self._integration(data, "weather_tools")
        del integration["kind"]
        [tool] = integration["operations"]
        tool["resource"] = "/forecast"
        del tool["mcp_annotations"]
        self._write_yaml(data)

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertTrue(success, message)
        types = [command.type for command in commands]
        create_at = types.index("create_api_integration_operation")
        [mock_at] = [i for i, t in enumerate(types) if t == "update_test_case_api_operation_mock"]
        self.assertGreater(mock_at, create_at)
        self.assertGreater(mock_at, types.index("update_api_integration"))
        mock = commands[mock_at].update_test_case_api_operation_mock
        self.assertEqual(
            (mock.id, mock.integration_name, mock.operation_name),
            ("TEST-forecast", "weather_tools", "get_forecast"),
        )
        self.assertEqual(len(mock.responses), 1)

    def test_changing_kind_with_an_operation_that_does_not_fit_fails_validation(self):
        """An operation left in the old kind's shape stops the push before anything is sent."""
        data = self._yaml()
        self._integration(data, "customer_api")["kind"] = "mcp"
        self._write_yaml(data)

        success, message, commands = self.project.push_project(dry_run=True)

        self.assertFalse(success)
        self.assertIn("an MCP integration's operations are always POST", message)
        self.assertEqual(commands, [])


def _handoff_destination(name: str, *, is_default: bool = False, skip_test_calls=None) -> dict:
    state = {
        "id": name,
        "name": name,
        "description": f"{name} team",
        "active": True,
        "isDefault": is_default,
        "sipConfig": {"config": {"$case": "refer", "value": {"phoneNumber": "+441234567890"}}},
        "sipHeaders": {"headers": []},
    }
    if skip_test_calls is not None:
        state["skipTestCallTransfers"] = skip_test_calls
    return state


def _reason_outcome(case: str, value: Optional[dict] = None) -> dict:
    return {"outcome": {"$case": case, "value": value or {}}}


def _reason_state(reason_id: str, key: str, name: str, description: str, **outcomes) -> dict:
    return {
        "id": reason_id,
        "key": key,
        "name": name,
        "description": description,
        "active": True,
        "outcomes": outcomes,
    }


class HandoffReasonsPullPushTest(unittest.TestCase):
    """Reasons, the transfer message and transfer_test_calls through a real pull and push.

    Each test renders a projection to files, edits config/handoffs.yaml, then dry-run pushes
    it back against the same projection, entirely offline.
    """

    HANDOFFS = os.path.join("config", "handoffs.yaml")

    @staticmethod
    def _projection() -> dict:
        return {
            "specialFunctions": {
                "startFunction": {
                    "id": "FUNCTION-start",
                    "name": "start_function",
                    "description": "",
                    "code": (
                        "def start_function(conv: Conversation):\n"
                        "    conv.state.caller_name = 'Sam'\n"
                    ),
                }
            },
            "variables": {
                "variables": {"ids": ["VAR-1"], "entities": {"VAR-1": {"name": "caller_name"}}}
            },
            "handoff": {
                "handoffs": {
                    "ids": ["HANDOFF-1", "HANDOFF-2"],
                    "entities": {
                        "HANDOFF-1": _handoff_destination("Front desk", is_default=True),
                        "HANDOFF-2": _handoff_destination("Billing", skip_test_calls=True),
                    },
                },
                "reasons": {
                    "ids": ["REASON-1", "REASON-2", "REASON-3"],
                    "entities": {
                        "REASON-1": _reason_state(
                            "REASON-1",
                            "BILLING",
                            "Billing dispute",
                            "The caller disputes a charge.",
                            call=_reason_outcome(
                                "transfer",
                                {"destinationId": "HANDOFF-2", "wording": "One moment."},
                            ),
                            chat=_reason_outcome(
                                "message", {"message": "Point them to the billing page."}
                            ),
                        ),
                        "REASON-2": _reason_state(
                            "REASON-2",
                            "SPEAK_TO",
                            "Speak to a person",
                            "The caller asks for a person.",
                            call=_reason_outcome("transfer", {"destinationId": "HANDOFF-1"}),
                            chat=_reason_outcome("notOffered"),
                        ),
                        "REASON-3": _reason_state(
                            "REASON-3",
                            "OPENING_HOURS",
                            "Opening hours",
                            "The caller asks when you are open.",
                            call=_reason_outcome(
                                "message", {"message": "Open 9 to 5, {{vrbl:VAR-1}}."}
                            ),
                        ),
                    },
                },
                "settings": {"callTransferMessage": "One moment, {{vrbl:VAR-1}}."},
            },
        }

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.addCleanup(MultiResourceYamlResource._file_cache.clear)
        config = {"region": "dev", "account_id": "dummy", "project_id": "dummy"}
        with open(os.path.join(self.root, "project.yaml"), "w", encoding="utf-8") as f:
            f.write(resource_utils.dump_yaml({**config, "branch_id": "main"}))
        self.projection = self._projection()

    def _pull(self) -> dict:
        project = AgentStudioProject.from_file_path(self.root)
        conflicts, _ = project.pull_project(projection_json=self.projection, force=True)
        self.assertEqual(conflicts, [])
        MultiResourceYamlResource._file_cache.clear()
        return self._read()

    def _read(self) -> dict:
        with open(os.path.join(self.root, self.HANDOFFS), encoding="utf-8") as f:
            return resource_utils.load_yaml(f.read()) or {}

    def _write(self, data: dict) -> None:
        with open(os.path.join(self.root, self.HANDOFFS), "w", encoding="utf-8") as f:
            f.write(resource_utils.dump_yaml(data))
        MultiResourceYamlResource._file_cache.clear()

    def _push(self) -> tuple[bool, str, list[Command]]:
        project = AgentStudioProject.from_file_path(self.root)
        return project.push_project(projection_json=self.projection, dry_run=True)

    def _edit_and_push(self, change) -> list[Command]:
        data = self._pull()
        change(data)
        self._write(data)
        success, message, commands = self._push()
        self.assertTrue(success, message)
        return commands

    def test_pull_writes_destinations_reasons_and_message_by_name(self):
        """Destinations and variables appear by name, and test-call transfers only when off."""
        data = self._pull()
        self.assertEqual(list(data), ["handoffs", "reasons", "transfer_message"])
        front_desk, billing = data["handoffs"]
        self.assertNotIn("transfer_test_calls", front_desk)
        self.assertIs(billing["transfer_test_calls"], False)
        self.assertEqual(
            data["reasons"][0],
            {
                "name": "Billing dispute",
                "key": "BILLING",
                "description": "The caller disputes a charge.",
                "call": {"transfer_to": "Billing", "wording": "One moment."},
                "chat": {"message": "Point them to the billing page."},
            },
        )
        self.assertEqual(data["reasons"][1]["call"], {"transfer_to": "Front desk"})
        self.assertEqual(data["reasons"][1]["chat"], "not_offered")
        self.assertEqual(
            data["reasons"][2]["call"], {"message": "Open 9 to 5, {{vrbl:caller_name}}."}
        )
        self.assertNotIn("chat", data["reasons"][2])
        self.assertEqual(data["transfer_message"], {"call": "One moment, {{vrbl:caller_name}}."})

    def test_pull_then_push_changes_nothing(self):
        """A pulled file pushes back with no commands."""
        self._pull()
        success, message, commands = self._push()
        self.assertTrue(success, message)
        self.assertEqual(commands, [])

    def test_project_without_reasons_writes_no_reasons(self):
        """No reasons and no message on the platform means neither section in the file."""
        del self.projection["handoff"]["reasons"]
        del self.projection["handoff"]["settings"]
        self.projection["handoff"]["handoffs"]["entities"]["HANDOFF-2"].pop("skipTestCallTransfers")
        data = self._pull()
        self.assertEqual(list(data), ["handoffs"])
        self.assertTrue(all("transfer_test_calls" not in h for h in data["handoffs"]))

    def test_missing_sections_delete_the_reasons_and_unset_the_message(self):
        """A file without `reasons` or `transfer_message` has none, like any other resource."""

        def drop(data):
            del data["reasons"]
            del data["transfer_message"]

        commands = self._edit_and_push(drop)
        self.assertEqual(
            sorted(
                c.handoff_reason_delete.id for c in commands if c.type == "handoff_reason_delete"
            ),
            ["REASON-1", "REASON-2", "REASON-3"],
        )
        (unset,) = [c for c in commands if c.type == "handoff_settings_set_transfer_message"]
        self.assertFalse(unset.handoff_settings_set_transfer_message.HasField("message"))

    def test_transfer_test_calls_round_trips(self):
        """Turning test-call transfers off and on updates each destination."""

        def flip(data):
            data["handoffs"][0]["transfer_test_calls"] = False
            del data["handoffs"][1]["transfer_test_calls"]

        commands = self._edit_and_push(flip)
        updates = {c.handoff_update.id: c.handoff_update for c in commands}
        self.assertIs(updates["HANDOFF-1"].skip_test_call_transfers, True)
        self.assertIs(updates["HANDOFF-2"].skip_test_call_transfers, False)

    def test_new_reason_and_destination_in_one_push(self):
        """A reason can transfer to a destination created in the same push."""

        def add(data):
            data["handoffs"].append(
                {
                    "name": "Sales",
                    "description": "Sales team",
                    "is_default": False,
                    "sip_config": {"method": "bye"},
                }
            )
            data["reasons"].append(
                {
                    "name": "Buy something",
                    "description": "The caller wants to buy.",
                    "call": {"transfer_to": "Sales", "wording": "Hold on, {{vrbl:caller_name}}."},
                    "chat": "not_offered",
                }
            )

        commands = self._edit_and_push(add)
        self.assertEqual([c.type for c in commands], ["handoff_create", "handoff_reason_create"])
        create = commands[1].handoff_reason_create
        self.assertEqual(
            create.outcomes.call.transfer.destination_id, commands[0].handoff_create.id
        )
        self.assertEqual(create.outcomes.call.transfer.wording, "Hold on, {{vrbl:VAR-1}}.")
        self.assertTrue(create.outcomes.chat.HasField("not_offered"))
        self.assertFalse(create.HasField("key"))

    def test_unknown_variable_stops_the_push(self):
        """A `{{vrbl:}}` the project doesn't have fails validation before anything is sent."""
        data = self._pull()
        data["reasons"][0]["call"]["wording"] = "Hold on, {{vrbl:nobody}}."
        self._write(data)
        success, message, commands = self._push()
        self.assertFalse(success)
        self.assertIn("invalid references", message)
        self.assertEqual(commands, [])

    def test_edited_reason_and_message_are_updated(self):
        """Changes to a reason and the message are sent as updates."""

        def edit(data):
            data["reasons"][0]["description"] = "The caller disputes a charge on their bill."
            data["reasons"][0]["call"] = {"transfer_to": "Front desk"}
            data["transfer_message"]["call"] = ""

        commands = self._edit_and_push(edit)
        by_type = {c.type: c for c in commands}
        self.assertEqual(
            set(by_type), {"handoff_reason_update", "handoff_settings_set_transfer_message"}
        )
        update = by_type["handoff_reason_update"].handoff_reason_update
        self.assertEqual(update.id, "REASON-1")
        self.assertEqual(update.description, "The caller disputes a charge on their bill.")
        self.assertEqual(update.outcomes.call.transfer.destination_id, "HANDOFF-1")
        self.assertFalse(update.outcomes.call.transfer.HasField("wording"))
        message = by_type["handoff_settings_set_transfer_message"]
        self.assertEqual(message.handoff_settings_set_transfer_message.message, "")
        self.assertTrue(message.handoff_settings_set_transfer_message.HasField("message"))

    def test_reasons_are_deleted_before_their_destination(self):
        """The platform refuses to delete a destination a reason still transfers to."""

        def remove(data):
            del data["handoffs"][1]
            data["reasons"] = [r for r in data["reasons"] if r["name"] != "Billing dispute"]

        commands = self._edit_and_push(remove)
        self.assertEqual([c.type for c in commands], ["handoff_reason_delete", "handoff_delete"])
        self.assertEqual(commands[0].handoff_reason_delete.id, "REASON-1")
        self.assertEqual(commands[1].handoff_delete.id, "HANDOFF-2")

    def test_deleting_a_destination_a_reason_uses_fails_validation(self):
        """A reason left pointing at a removed destination is caught locally."""
        commands_data = self._pull()
        del commands_data["handoffs"][1]
        self._write(commands_data)
        success, message, commands = self._push()
        self.assertFalse(success)
        self.assertIn("not a destination", message)
        self.assertEqual(commands, [])

    def test_renamed_reason_is_replaced_and_keeps_its_key(self):
        """A rename is a delete and a create; the create carries the key from the file."""
        commands = self._edit_and_push(
            lambda data: data["reasons"][1].update(name="Talk to a human")
        )
        self.assertEqual(
            [c.type for c in commands], ["handoff_reason_delete", "handoff_reason_create"]
        )
        self.assertEqual(commands[0].handoff_reason_delete.id, "REASON-2")
        self.assertEqual(commands[1].handoff_reason_create.name, "Talk to a human")
        self.assertEqual(commands[1].handoff_reason_create.key, "SPEAK_TO")

    def test_pull_keeps_a_reason_whose_destination_is_gone(self):
        """The platform's id is written as-is: a pull then push sends nothing, validate flags it."""
        reason = self.projection["handoff"]["reasons"]["entities"]["REASON-1"]
        reason["outcomes"]["call"]["outcome"]["value"]["destinationId"] = "HANDOFF-GONE"
        data = self._pull()
        self.assertEqual(data["reasons"][0]["call"]["transfer_to"], "HANDOFF-GONE")
        success, message, commands = self._push()
        self.assertTrue(success, message)
        self.assertEqual(commands, [])
        errors = AgentStudioProject.from_file_path(self.root).validate_project()
        self.assertTrue(any("HANDOFF-GONE" in e and "not a destination" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
