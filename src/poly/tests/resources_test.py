"""Unit tests for ADK Resources

Copyright PolyAI Limited
"""

import dataclasses
import datetime
import functools
import json
import os
import re
import shutil
import tempfile
import threading
import typing
import unittest
from typing import Optional
from unittest.mock import patch

import yaml
from google.protobuf.json_format import MessageToDict
from jsonschema import ValidationError

import poly.resources.resource_utils as resource_utils
from poly.handlers.protobuf.channels_pb2 import ChannelType
from poly.handlers.protobuf.handoff_pb2 import HANDOFF_CHANNEL_CALL
from poly.handlers.protobuf.knowledge_base_pb2 import KnowledgeBase_DeleteTopic
from poly.handlers.protobuf.variant_pb2 import Variant_UpdateVariant
from poly.resources.agent_settings import (
    SettingsPersona,
    SettingsRules,
)
from poly.resources.api_integration import (
    AVAILABLE_AUTH_TYPES,
    AVAILABLE_OPERATIONS,
    HAND_WRITTEN_SCHEMA_SOURCE,
    HEADER_VALUE_MAX,
    MAX_OPERATION_HEADERS,
    MAX_SCHEMA_BYTES,
    MAX_SCHEMA_DEPTH,
    OPERATION_DESCRIPTION_MAX,
    URL_PATTERN,
    ApiIntegration,
    ApiIntegrationConfig,
    ApiIntegrationEnvironments,
    ApiIntegrationOperation,
)
from poly.resources.asr_settings import (
    ASRModelConfig,
    AsrSettings,
    BargeIn,
    VoiceASRModel,
    VoiceBargeInConfig,
)
from poly.resources.channel_settings import (
    ChatGreeting,
    ChatLLMSettings,
    ChatStylePrompt,
    VoiceBackgroundAmbience,
    VoiceDisclaimerMessage,
    VoiceFillerPhrases,
    VoiceGreeting,
    VoiceLLMSettings,
    VoiceStylePrompt,
)
from poly.resources.child_topic import ChildTopic
from poly.resources.documents import Document
from poly.resources.entities import Entity, EntityType
from poly.resources.experimental_config import ExperimentalConfig
from poly.resources.flows import (
    ASRBiasing,
    ASRConfig,
    BargeInConfig,
    Condition,
    ConditionType,
    DTMFConfig,
    FlowConfig,
    FlowSettings,
    FlowStep,
    FunctionStep,
    LLMConfig,
    ReasoningEffort,
    StepType,
    VADConfig,
    parse_reasoning_effort,
)
from poly.resources.function import (
    FUNCTION_HEADER,
    Function,
    FunctionDelayResponse,
    FunctionLatencyControl,
    FunctionParameters,
    FunctionType,
    LatencyControl,
)
from poly.resources.guardrails import MAX_CUSTOM_GUARDRAILS, CustomGuardrail, PlatformGuardrail
from poly.resources.handoff import Handoff, HandoffReason, HandoffTransferMessage, ReasonOutcome
from poly.resources.keyphrase_boosting import KeyphraseBoosting
from poly.resources.languages import (
    AdditionalLanguage,
    DefaultLanguage,
)
from poly.resources.mcp import MCPAuth, MCPOAuth, MCPServer
from poly.resources.outbound_campaign import (
    OutboundCampaign,
    OutboundCampaignFunction,
    OutboundCampaignNode,
    OutboundCampaignSettings,
    campaign_names,
    def_line_error,
    function_file_stem,
    function_parameters,
    node_data_errors,
    node_data_proto,
    node_names,
    normalise_node_data,
    normalise_settings,
    restore_def_line,
    route_targets,
    settings_proto,
    timezones,
)
from poly.resources.phrase_filter import PhraseFilter
from poly.resources.pronunciation import Pronunciation
from poly.resources.resource import (
    MultiResourceYamlResource,
    Resource,
    ResourceMapping,
    _parse_multi_resource_path,
    load_resources_from_projection,
)
from poly.resources.safety_filters import (
    ChatSafetyFilters,
    GeneralSafetyFilters,
    SafetyFilterCategory,
    VoiceSafetyFilters,
    parse_safety_filter_config,
)
from poly.resources.sms import EnvPhoneNumbers, SMSTemplate
from poly.resources.test_suite import (
    ApiResponse,
    ApiResponseRule,
    FunctionCallArgumentAssertion,
    FunctionCallAssertion,
    TestCase,
    TestCaseAgentMemory,
    TestCaseApiMocks,
    TestCaseApiOperationMock,
    TestCaseAssertion,
    TestCaseIntegrationAttributes,
    TestCaseSipHeaders,
    TestCaseTags,
)
from poly.resources.topic import (
    FUNCTION_REGEX,
    Topic,
    TopicTags,
)
from poly.resources.transcript_correction import RegularExpressionRule, TranscriptCorrection
from poly.resources.translations import Translation
from poly.resources.variable import Variable
from poly.resources.variant_attributes import (
    AttributeKind,
    Variant,
    VariantAttribute,
    _read_attribute_type,
)
from poly.tests.library_test import make_library
from poly.tests.testing_utils import (
    campaign_entity,
    campaigns_projection,
    mock_read_from_file,
    mock_variant_attributes_file,
)

TEST_CODE = """import random

@utils.test_decorator
def test_code(conv: Conversation, test_param: int):
    print(random.randint(1, test_param))
"""

TEST_CODE_RAW = """import random

@func_description('A test function')
@func_parameter('test_param', 'test parameter')
@utils.test_decorator
def test_code(conv: Conversation, test_param: int):
    print(random.randint(1, test_param))
"""

TEST_CODE_PRETTY = """from _gen import *  # <AUTO GENERATED>
import random

@func_description('A test function')
@func_parameter('test_param', 'test parameter')
@utils.test_decorator
def test_code(conv: Conversation, test_param: int):
    print(random.randint(1, test_param))
"""

TEST_FUNCTION = Function(
    resource_id="123",
    name="test_code",
    description="A test function",
    code=TEST_CODE,
    parameters=[
        FunctionParameters(name="test_param", description="test parameter", type="integer")
    ],
    latency_control=FunctionLatencyControl(),
    flow_id=None,
    function_type=None,
)


class FunctionTests(unittest.TestCase):
    def test_get_raw(self):
        self.assertEqual(TEST_FUNCTION.raw, TEST_CODE_RAW)

    def test_to_pretty(self):
        pretty_code = TEST_FUNCTION.to_pretty(resource_mappings=[])
        self.assertEqual(
            pretty_code,
            TEST_CODE_PRETTY,
        )

    def test_to_pretty_import_after_docstring(self):
        function_with_docstring = Function(
            resource_id="123",
            name="test_code",
            description="A test function",
            code='"""This is a docstring."""\n\n' + TEST_CODE,
            parameters=[
                FunctionParameters(name="test_param", description="test parameter", type="integer")
            ],
            latency_control=FunctionLatencyControl(),
            flow_id=None,
            function_type=None,
        )
        pretty_code = function_with_docstring.to_pretty(resource_mappings=[])
        expected_code = '"""This is a docstring."""\n\n' + TEST_CODE_PRETTY
        self.assertEqual(pretty_code, expected_code)

    def test_blank_lines_after_docstring_survive_round_trip(self):
        for body in ("def test_code(conv: Conversation):\n    pass\n", TEST_CODE):
            for newlines in (1, 2, 3, 4):
                with self.subTest(body=body[:6], newlines=newlines):
                    code = '"""This is a docstring."""' + "\n" * newlines + body
                    pretty = Function.make_pretty(code, resource_mappings=[])
                    self.assertIn(FUNCTION_HEADER, pretty)
                    self.assertEqual(Function.from_pretty(pretty, resource_mappings=[]), code)

    def test_leading_blank_lines_are_dropped_so_code_round_trips(self):
        function = Function(
            resource_id="123",
            name="test_code",
            code="\n\ndef test_code(conv: Conversation):\n    pass\n",
        )

        self.assertEqual(function.code, "def test_code(conv: Conversation):\n    pass\n")
        pretty = function.to_pretty(resource_mappings=[])
        self.assertEqual(Function.from_pretty(pretty, resource_mappings=[]), function.raw)

    def test_to_pretty_keeps_header_one_line_after_docstring(self):
        code = '"""This is a docstring."""\n\ndef test_code(conv: Conversation):\n    pass\n'
        self.assertEqual(
            Function.make_pretty(code, resource_mappings=[]),
            '"""This is a docstring."""\n'
            + FUNCTION_HEADER
            + "\ndef test_code(conv: Conversation):\n    pass\n",
        )

    def test_to_pretty_convert_flow_import(self):
        function_code = """import random
from functions.flow_id.flow_utils import helper_function

def test_code(conv: Conversation, flow: Flow, test_param: int):
    print(random.randint(1, test_param))
"""

        expected_pretty_code = """from _gen import *  # <AUTO GENERATED>
import random
from flows.flow_name.functions.flow_utils import helper_function

def test_code(conv: Conversation, flow: Flow, test_param: int):
    print(random.randint(1, test_param))
"""

        resource_mappings = [
            ResourceMapping(
                resource_id="flow_id",
                resource_name="Flow Name",
                resource_type=FlowConfig,
                file_path="flows/flow_name/flow_config.yaml",
                flow_name="Flow Name",
                resource_prefix=None,
            )
        ]

        pretty_code = Function.make_pretty(function_code, resource_mappings=resource_mappings)
        self.assertEqual(pretty_code, expected_pretty_code)

    def test_convert_and_unconvert_code(self):
        converted_code = TEST_FUNCTION.to_pretty(resource_mappings=[])
        reverted_code = TEST_FUNCTION.from_pretty(converted_code, resource_mappings=[])
        self.assertNotEqual(reverted_code, TEST_FUNCTION.code)

        # NOTE: For local representation, we add decorators to denote things like:
        # Function Description
        # Function Parameters
        # Latency Control
        self.assertEqual(reverted_code, TEST_CODE_RAW)

    def test_validate_function_code(self):
        test_function = Function(
            resource_id="",
            name="test_code",
            description="Test description",
            code=TEST_CODE,
            parameters=[
                {
                    "name": "test_param",
                    "type": "integer",
                    "description": "A test parameter",
                }
            ],
            latency_control=FunctionLatencyControl(),
            function_type=FunctionType.GLOBAL,
        )
        self.assertIsNone(test_function.validate())

        # Test with missing function description
        test_function.description = ""
        with self.assertRaises(ValueError) as cm:
            test_function.validate()
        self.assertIn("Function description cannot be empty", str(cm.exception))
        test_function.description = "Test description"

        # Test with a syntax error
        test_function.code = "print('hel\n"
        with self.assertRaises(ValueError) as cm:
            test_function.validate()
        self.assertIn("Syntax error in function code", str(cm.exception))

        # Test with a missing function definition
        test_function.code = "print('Hello World')"

        with self.assertRaises(ValueError) as cm:
            test_function.validate()
        self.assertIn(
            "Function definition 'def test_code(conv: Conversation, "
            "test_param: int)' not found in code",
            str(cm.exception),
        )

        # Test flow_id handling
        test_function.flow_id = "test_flow"
        test_function.function_type = FunctionType.TRANSITION
        test_function.code = (
            "def test_code(conv: Conversation, flow: Flow, test_param: int):\n"
            "    print(random.randint(1, test_param))"
        )
        self.assertIsNone(test_function.validate())

        # Test with missing flow_id for transition function
        test_function.flow_id = None
        with self.assertRaises(ValueError) as cm:
            test_function.validate()
        self.assertIn("Can't find flow_id for transition function.", str(cm.exception))

        # Test with wrong parameter type
        test_function.parameters = [
            FunctionParameters(
                name="test_param",
                type="string",
                description="A test parameter",
            )
        ]
        with self.assertRaises(ValueError) as cm:
            test_function.validate()
        self.assertIn(
            "Function definition 'def test_code(conv: Conversation, "
            "flow: Flow, test_param: str)' not found in code",
            str(cm.exception),
        )

        # Test with ADK decorators in raw code
        test_function.function_type = FunctionType.GLOBAL
        test_function.code = "@func_description('A test function')\n@func_parameter('test_param', 'test parameter')\n@utils.test_decorator\ndef test_code(conv: Conversation, test_param: str):\n    print(random.randint(1, test_param))"
        with self.assertRaises(ValueError) as cm:
            test_function.validate()
        self.assertIn(
            "ADK decorators found in raw code. This might be because of a parameter mismatch.",
            str(cm.exception),
        )

    def test_validate_reports_compile_errors_whether_or_not_it_parses_a_tree(self):
        """Code calling .functions is compiled from its parsed tree, other code from its source."""
        bodies = [
            "    print('hel\n",
            "    return 1\nnonlocal x\n",
            "    pass\nreturn 1\n",
        ]
        for body in bodies:
            for call in ("", "    conv.functions.other()\n"):
                code = f"def test_code(conv: Conversation):\n{call}{body}"
                with self.subTest(code=code):
                    function = Function(
                        resource_id="",
                        name="test_code",
                        description="Test description",
                        code=code,
                        parameters=[],
                        latency_control=FunctionLatencyControl(),
                        function_type=FunctionType.GLOBAL,
                    )
                    with self.assertRaises(SyntaxError) as expected:
                        compile(code, "test_code", "exec")
                    with self.assertRaises(ValueError) as cm:
                        function.validate()
                    self.assertEqual(
                        str(cm.exception), f"Syntax error in function code: {expected.exception}"
                    )

    def test_read_local_resource(self):
        test_file_pretty_content = """from _gen import *  # <AUTO GENERATED>
import random


def another_function():
    pass

@func_description('A test function')
@func_parameter('test_param', 'test parameter')
@utils.test_decorator
def test_code(conv: Conversation, test_param: int):
    print(random.randint(1, test_param))
"""

        test_file_true_content = """import random


def another_function():
    pass

@utils.test_decorator
def test_code(conv: Conversation, test_param: int):
    print(random.randint(1, test_param))
"""

        with mock_read_from_file(test_file_pretty_content):
            result = Function.read_local_resource(
                file_path="functions/test_code.py",
                resource_id="func-123",
                resource_name="test_code",
                resource_mappings=[],
                known_parameters=[
                    FunctionParameters(
                        id="param-123",
                        name="test_param",
                        description="test parameter",
                        type="integer",
                    )
                ],
                known_latency_control=FunctionLatencyControl(),
            )

            self.assertEqual(result.function_type, FunctionType.GLOBAL)
            self.assertEqual(result.resource_id, "func-123")
            self.assertEqual(result.name, "test_code")
            self.assertEqual(result.description, "A test function")
            self.assertEqual(result.code, test_file_true_content)
            self.assertEqual(
                result.parameters,
                [
                    FunctionParameters(
                        id="param-123",
                        name="test_param",
                        description="test parameter",
                        type="integer",
                    )
                ],
            )

    def test_read_local_resource_flow_function(self):
        test_file_pretty_content = """from _gen import *  # <AUTO GENERATED>
import random

@func_description('A test function')
@func_parameter('test_param', 'test parameter')
@func_parameter('another_param', 'another parameter')
@utils.test_decorator
def test_code(conv: Conversation, flow: Flow, test_param: int, another_param: str):
    print(random.randint(1, test_param))
"""

        test_file_true_content = """import random

@utils.test_decorator
def test_code(conv: Conversation, flow: Flow, test_param: int, another_param: str):
    print(random.randint(1, test_param))
"""

        with mock_read_from_file(test_file_pretty_content):
            result = Function.read_local_resource(
                file_path="flows/flow_1/functions/test_code.py",
                resource_id="func-123",
                resource_name="test_code",
                resource_mappings=[
                    ResourceMapping(
                        resource_id="flow_1",
                        resource_name="Flow 1",
                        resource_type=FlowConfig,
                        file_path="flows/flow_1/flow_config.yaml",
                        flow_name="Flow 1",
                        resource_prefix=None,
                    )
                ],
                known_parameters=[
                    FunctionParameters(
                        id="param-123",
                        name="test_param",
                        description="test parameter",
                        type="integer",
                    ),
                    FunctionParameters(
                        id="param-456",
                        name="another_param",
                        description="another parameter",
                        type="string",
                    ),
                ],
                known_latency_control=FunctionLatencyControl(),
            )

            self.assertEqual(result.function_type, FunctionType.TRANSITION)
            self.assertEqual(result.resource_id, "func-123")
            self.assertEqual(result.name, "test_code")
            self.assertEqual(result.description, "A test function")
            self.assertEqual(result.code, test_file_true_content)
            self.assertEqual(
                result.parameters,
                [
                    FunctionParameters(
                        id="param-123",
                        name="test_param",
                        description="test parameter",
                        type="integer",
                    ),
                    FunctionParameters(
                        id="param-456",
                        name="another_param",
                        description="another parameter",
                        type="string",
                    ),
                ],
            )
            self.assertEqual(result.flow_id, "flow_1")
            self.assertEqual(result.flow_name, "Flow 1")

    def test_read_local_resource_start_function(self):
        # Example of how to use the mock_read_from_file context manager
        test_file_pretty_content = """from _gen import *  # <AUTO GENERATED>
import random

def start_function(conv: Conversation, test_param: int):
    print(random.randint(1, test_param))
"""

        with mock_read_from_file(test_file_pretty_content):
            result = Function.read_local_resource(
                file_path="functions/start_function.py",
                resource_id="func-123",
                resource_name="start_function",
                resource_mappings=[],
                known_parameters=[
                    FunctionParameters(
                        id="param-123",
                        name="test_param",
                        description="test parameter",
                        type="integer",
                    )
                ],
                known_latency_control=FunctionLatencyControl(),
            )

            self.assertEqual(result.function_type, FunctionType.START)

    def test_read_local_resource_end_function(self):
        test_file_pretty_content = """from _gen import *  # <AUTO GENERATED>
import random

def end_function(conv: Conversation, test_param: int):
    print(random.randint(1, test_param))
"""

        with mock_read_from_file(test_file_pretty_content):
            result = Function.read_local_resource(
                file_path="functions/end_function.py",
                resource_id="func-123",
                resource_name="end_function",
                resource_mappings=[],
                known_parameters=[
                    FunctionParameters(
                        id="param-123",
                        name="test_param",
                        description="test parameter",
                        type="integer",
                    )
                ],
                known_latency_control=FunctionLatencyControl(),
            )

            self.assertEqual(result.function_type, FunctionType.END)

    # ------------------------------------------------------------------
    # Latency-control decorator tests
    # ------------------------------------------------------------------

    def test_raw_includes_latency_control_decorator(self):
        """When latency_control.enabled is True, @func_latency_control appears in raw."""
        func = Function(
            resource_id="123",
            name="test_code",
            description="A test function",
            code=TEST_CODE,
            parameters=[],
            latency_control=FunctionLatencyControl(
                enabled=True,
                initial_delay=5000,
                interval=3000,
                delay_responses=[
                    FunctionDelayResponse(message="Please hold...", duration=5000),
                    FunctionDelayResponse(message="Still looking...", duration=8000),
                ],
            ),
            function_type=FunctionType.GLOBAL,
        )
        raw = func.raw
        self.assertIn("@func_latency_control(", raw)
        self.assertIn("delay_before_responses_start=5000", raw)
        self.assertIn("silence_after_each_response=3000", raw)
        self.assertIn("('Please hold...', 5000)", raw)
        self.assertIn("('Still looking...', 8000)", raw)
        self.assertNotIn("randomize=", raw)

    def test_raw_includes_randomize_when_enabled(self):
        """randomize=True is rendered on @func_latency_control when set."""
        func = Function(
            resource_id="123",
            name="test_code",
            description="A test function",
            code=TEST_CODE,
            parameters=[],
            latency_control=FunctionLatencyControl(
                enabled=True,
                initial_delay=0,
                interval=2,
                delay_responses=[
                    FunctionDelayResponse(message="One...", duration=3000),
                    FunctionDelayResponse(message="Two...", duration=2000),
                ],
                randomize=True,
            ),
            function_type=FunctionType.GLOBAL,
        )
        raw = func.raw
        self.assertIn("randomize=True", raw)

    def test_raw_omits_latency_control_when_disabled(self):
        """When latency_control.enabled is False, no decorator is rendered."""
        func = Function(
            resource_id="123",
            name="test_code",
            description="A test function",
            code=TEST_CODE,
            parameters=[
                FunctionParameters(name="test_param", description="test parameter", type="integer")
            ],
            latency_control=FunctionLatencyControl(enabled=False),
            function_type=FunctionType.GLOBAL,
        )
        raw = func.raw
        self.assertNotIn("@func_latency_control", raw)

    def test_extract_latency_control_decorator(self):
        """_extract_decorators parses @func_latency_control and strips it."""
        code_with_decorator = """@func_latency_control(delay_before_responses_start=5000, silence_after_each_response=3000, delay_responses=[('Hold on...', 5000)])
def my_func(conv: Conversation):
    pass
"""
        code, params, desc, lc = Function._extract_decorators(code_with_decorator, "my_func", [])
        self.assertTrue(lc.enabled)
        self.assertEqual(lc.initial_delay, 5000)
        self.assertEqual(lc.interval, 3000)
        self.assertFalse(lc.randomize)
        self.assertEqual(len(lc.delay_responses), 1)
        self.assertEqual(lc.delay_responses[0].message, "Hold on...")
        self.assertEqual(lc.delay_responses[0].duration, 5000)
        # Decorator should be stripped from code
        self.assertNotIn("func_latency_control", code)

    def test_extract_latency_control_randomize(self):
        """_extract_decorators parses randomize from @func_latency_control."""
        code_with_decorator = """@func_latency_control(delay_before_responses_start=0, silence_after_each_response=2, delay_responses=[('Hold on...', 3000)], randomize=True)
def my_func(conv: Conversation):
    pass
"""
        _, _, _, lc = Function._extract_decorators(code_with_decorator, "my_func", [])
        self.assertTrue(lc.enabled)
        self.assertTrue(lc.randomize)

    def test_extract_preserves_known_delay_response_ids(self):
        """Existing delay-response IDs are preserved by message match."""
        code_with_decorator = """@func_latency_control(delay_before_responses_start=1000, silence_after_each_response=2000, delay_responses=[('Hold on...', 5000)])
def my_func(conv: Conversation):
    pass
"""
        known_lc = FunctionLatencyControl(
            enabled=True,
            initial_delay=1000,
            interval=2000,
            delay_responses=[
                FunctionDelayResponse(id="DELAY-existing", message="Hold on...", duration=5000),
            ],
        )
        _, _, _, lc = Function._extract_decorators(code_with_decorator, "my_func", [], known_lc)
        self.assertEqual(lc.delay_responses[0].id, "DELAY-existing")

    def test_two_identical_delay_responses_get_distinct_ids(self):
        """Same message and same duration twice is two delays, so it must be two ids.

        Delay ids are derived from the delay's contents, so deriving from message and
        duration alone collapsed duplicates onto one id and lost one of the two.
        """
        code_with_decorator = """@func_latency_control(delay_responses=[('One moment.', 2), ('One moment.', 2)])
def my_func(conv: Conversation):
    pass
"""
        _, _, _, lc = Function._extract_decorators(code_with_decorator, "my_func", [])

        first, second = lc.delay_responses
        self.assertNotEqual(first.id, second.id)

    def test_extract_gives_delay_responses_the_same_ids_on_every_read(self):
        """Unchanged decorator code reads back the same delay ids every time."""
        code_with_decorator = """@func_latency_control(delay_responses=[('One moment.', 2), ('One moment.', 2)])
def my_func(conv: Conversation):
    pass
"""
        _, _, _, first_read = Function._extract_decorators(code_with_decorator, "my_func", [])
        _, _, _, second_read = Function._extract_decorators(code_with_decorator, "my_func", [])

        first_ids = [dr.id for dr in first_read.delay_responses]
        second_ids = [dr.id for dr in second_read.delay_responses]
        self.assertEqual(first_ids, second_ids)
        for delay_id in first_ids:
            self.assertRegex(delay_id, r"^DELAY-[a-f0-9]{8}$")

    def test_one_known_id_is_claimed_by_the_first_of_two_identical_delays(self):
        """A known id is used once, and the duplicate falls back to a derived id."""
        code_with_decorator = """@func_latency_control(delay_responses=[('One moment.', 2), ('One moment.', 2)])
def my_func(conv: Conversation):
    pass
"""
        known_lc = FunctionLatencyControl(
            enabled=True,
            delay_responses=[
                FunctionDelayResponse(id="DELAY-existing", message="One moment.", duration=2),
            ],
        )

        _, _, _, lc = Function._extract_decorators(code_with_decorator, "my_func", [], known_lc)

        first, second = lc.delay_responses
        self.assertEqual(first.id, "DELAY-existing")
        self.assertRegex(second.id, r"^DELAY-[a-f0-9]{8}$")
        self.assertNotEqual(first.id, second.id)

    def test_latency_control_roundtrip(self):
        """to_pretty -> from_pretty -> _extract_decorators round-trip."""
        lc = FunctionLatencyControl(
            enabled=True,
            initial_delay=4000,
            interval=2000,
            delay_responses=[
                FunctionDelayResponse(id="DR-1", message="One moment...", duration=4000),
                FunctionDelayResponse(id="DR-2", message="Almost there...", duration=6000),
            ],
            randomize=True,
        )
        func = Function(
            resource_id="123",
            name="test_code",
            description="A test function",
            code=TEST_CODE,
            parameters=[
                FunctionParameters(name="test_param", description="test parameter", type="integer")
            ],
            latency_control=lc,
            function_type=FunctionType.GLOBAL,
        )
        pretty = func.to_pretty(resource_mappings=[])
        self.assertIn("randomize=True", pretty)
        reverted = Function.from_pretty(pretty, resource_mappings=[])
        code, params, desc, extracted_lc = Function._extract_decorators(
            reverted, "test_code", [], lc
        )
        self.assertTrue(extracted_lc.enabled)
        self.assertEqual(extracted_lc.initial_delay, 4000)
        self.assertEqual(extracted_lc.interval, 2000)
        self.assertTrue(extracted_lc.randomize)
        self.assertEqual(len(extracted_lc.delay_responses), 2)
        self.assertEqual(extracted_lc.delay_responses[0].message, "One moment...")
        self.assertEqual(extracted_lc.delay_responses[1].message, "Almost there...")
        # IDs are preserved
        self.assertEqual(extracted_lc.delay_responses[0].id, "DR-1")
        self.assertEqual(extracted_lc.delay_responses[1].id, "DR-2")

    def test_latency_control_to_proto_includes_randomize(self):
        """LatencyControl.to_proto sets randomize on the update command."""
        sub = LatencyControl(
            function_id="fn-1",
            latency_control=FunctionLatencyControl(
                enabled=True,
                initial_delay=0,
                interval=2,
                delay_responses=[
                    FunctionDelayResponse(id="DR-1", message="One...", duration=3000),
                ],
                randomize=True,
            ),
        )
        proto = sub.to_proto()
        self.assertTrue(proto.randomize)
        self.assertTrue(proto.HasField("randomize"))

    def test_read_local_resource_with_latency_control(self):
        """read_local_resource correctly extracts latency control from file."""
        test_file_content = """from _gen import *  # <AUTO GENERATED>

@func_description('A test function')
@func_parameter('test_param', 'test parameter')
@func_latency_control(delay_before_responses_start=3000, silence_after_each_response=2000, delay_responses=[('Please wait...', 3000)])
def test_code(conv: Conversation, test_param: int):
    pass
"""
        known_lc = FunctionLatencyControl(
            enabled=True,
            initial_delay=3000,
            interval=2000,
            delay_responses=[
                FunctionDelayResponse(id="DR-known", message="Please wait...", duration=3000),
            ],
        )
        with mock_read_from_file(test_file_content):
            result = Function.read_local_resource(
                file_path="functions/test_code.py",
                resource_id="func-123",
                resource_name="test_code",
                resource_mappings=[],
                known_parameters=[
                    FunctionParameters(
                        id="param-123",
                        name="test_param",
                        description="test parameter",
                        type="integer",
                    )
                ],
                known_latency_control=known_lc,
            )
            self.assertTrue(result.latency_control.enabled)
            self.assertEqual(result.latency_control.initial_delay, 3000)
            self.assertEqual(result.latency_control.interval, 2000)
            self.assertEqual(len(result.latency_control.delay_responses), 1)
            self.assertEqual(result.latency_control.delay_responses[0].id, "DR-known")
            # Decorator should be stripped from the code
            self.assertNotIn("func_latency_control", result.code)

    def test_get_new_updated_deleted_subresources_latency_control(self):
        """Function detects latency-control changes as sub-resources."""
        old = Function(
            resource_id="fn-1",
            name="my_func",
            description="desc",
            code="def my_func(conv: Conversation):\n    pass\n",
            parameters=[],
            latency_control=FunctionLatencyControl(enabled=False),
            function_type=FunctionType.GLOBAL,
        )
        new_with_lc = Function(
            resource_id="fn-1",
            name="my_func",
            description="desc",
            code="def my_func(conv: Conversation):\n    pass\n",
            parameters=[],
            latency_control=FunctionLatencyControl(
                enabled=True,
                initial_delay=5000,
                interval=3000,
            ),
            function_type=FunctionType.GLOBAL,
        )

        # Enable latency control -> updated sub-resource
        new_subs, updated_subs, deleted_subs = new_with_lc.get_new_updated_deleted_subresources(old)
        self.assertEqual(len(new_subs), 0)
        self.assertEqual(len(updated_subs), 1)
        self.assertEqual(updated_subs[0].command_type, "latency_control")
        self.assertEqual(len(deleted_subs), 0)

        # Disable latency control -> update sub-resource
        new_subs, updated_subs, deleted_subs = old.get_new_updated_deleted_subresources(new_with_lc)
        self.assertEqual(len(new_subs), 0)
        self.assertEqual(len(updated_subs), 1)
        self.assertEqual(len(deleted_subs), 0)

        # Modify latency control -> updated sub-resource
        modified = Function(
            resource_id="fn-1",
            name="my_func",
            description="desc",
            code="def my_func(conv: Conversation):\n    pass\n",
            parameters=[],
            latency_control=FunctionLatencyControl(
                enabled=True,
                initial_delay=9000,
                interval=3000,
            ),
            function_type=FunctionType.GLOBAL,
        )
        new_subs, updated_subs, deleted_subs = modified.get_new_updated_deleted_subresources(
            new_with_lc
        )
        self.assertEqual(len(new_subs), 0)
        self.assertEqual(len(updated_subs), 1)
        self.assertEqual(len(deleted_subs), 0)

        # No change -> no sub-resources
        new_subs, updated_subs, deleted_subs = new_with_lc.get_new_updated_deleted_subresources(
            new_with_lc
        )
        self.assertEqual(len(new_subs), 0)
        self.assertEqual(len(updated_subs), 0)
        self.assertEqual(len(deleted_subs), 0)

    def test_validate_goto_step(self):
        """Test validation of flow.goto_step() references."""
        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
            ResourceMapping(
                resource_id="flow-123_step-1",
                resource_name="Step One",
                resource_type=FlowStep,
                file_path="flows/test_flow/steps/step_one.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
            ResourceMapping(
                resource_id="flow-123_process_payment",
                resource_name="process_payment",
                resource_type=FunctionStep,
                file_path="flows/test_flow/function_steps/process_payment.py",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
            ResourceMapping(
                resource_id="flow-123_dont_know",
                resource_name="Don't know/ Can't Find",
                resource_type=FlowStep,
                file_path="flows/test_flow/steps/dont_know.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
        ]

        # Valid goto_step to a FlowStep
        func = Function(
            resource_id="func-1",
            name="my_func",
            description="desc",
            code='def my_func(conv: Conversation, flow: Flow):\n    flow.goto_step("Step One")\n',
            parameters=[],
            latency_control=FunctionLatencyControl(),
            flow_id="flow-123",
            flow_name="Test Flow",
            function_type=FunctionType.TRANSITION,
        )
        self.assertIsNone(func.validate(resource_mappings=resource_mappings))

        # Valid goto_step to a FunctionStep
        func.code = (
            'def my_func(conv: Conversation, flow: Flow):\n    flow.goto_step("process_payment")\n'
        )
        self.assertIsNone(func.validate(resource_mappings=resource_mappings))

        # Valid goto_step with label argument
        func.code = 'def my_func(conv: Conversation, flow: Flow):\n    flow.goto_step("Step One", "my_label")\n'
        self.assertIsNone(func.validate(resource_mappings=resource_mappings))

        # Valid goto_step with apostrophes in step name (double-quoted string)
        func.code = "def my_func(conv: Conversation, flow: Flow):\n    flow.goto_step(\"Don't know/ Can't Find\")\n"
        self.assertIsNone(func.validate(resource_mappings=resource_mappings))

        # Invalid goto_step
        func.code = (
            'def my_func(conv: Conversation, flow: Flow):\n    flow.goto_step("Nonexistent Step")\n'
        )
        with self.assertRaises(ValueError) as cm:
            func.validate(resource_mappings=resource_mappings)
        self.assertIn("flow.goto_step('Nonexistent Step')", str(cm.exception))
        self.assertIn("does not exist", str(cm.exception))

        # No error when no resource_mappings provided
        func.code = (
            'def my_func(conv: Conversation, flow: Flow):\n    flow.goto_step("Nonexistent Step")\n'
        )
        self.assertIsNone(func.validate(resource_mappings=[]))

        # No error for global functions (no flow_name)
        global_func = Function(
            resource_id="func-2",
            name="global_func",
            description="desc",
            code="def global_func(conv: Conversation):\n    pass\n",
            parameters=[],
            latency_control=FunctionLatencyControl(),
            function_type=FunctionType.GLOBAL,
        )
        self.assertIsNone(global_func.validate(resource_mappings=resource_mappings))

        # No error when goto_step is commented out
        func.code = 'def my_func(conv: Conversation, flow: Flow):\n    # flow.goto_step("Nonexistent Step")\n    flow.goto_step("Step One")\n'
        self.assertIsNone(func.validate(resource_mappings=resource_mappings))

    def test_validate_goto_flow(self):
        """Test validation of conv.goto_flow() references."""
        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
            ResourceMapping(
                resource_id="flow-456",
                resource_name="Other Flow",
                resource_type=FlowConfig,
                file_path="flows/other_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Other Flow",
            ),
        ]

        # Valid goto_flow
        func = Function(
            resource_id="func-1",
            name="my_func",
            description="desc",
            code='def my_func(conv: Conversation):\n    conv.goto_flow("Other Flow")\n',
            parameters=[],
            latency_control=FunctionLatencyControl(),
            function_type=FunctionType.GLOBAL,
        )
        self.assertIsNone(func.validate(resource_mappings=resource_mappings))

        # Invalid goto_flow
        func.code = 'def my_func(conv: Conversation):\n    conv.goto_flow("Missing Flow")\n'
        with self.assertRaises(ValueError) as cm:
            func.validate(resource_mappings=resource_mappings)
        self.assertIn("conv.goto_flow('Missing Flow')", str(cm.exception))
        self.assertIn("does not exist", str(cm.exception))

        # Variable arguments should not be checked
        func.code = "def my_func(conv: Conversation):\n    conv.goto_flow(flow_name)\n"
        self.assertIsNone(func.validate(resource_mappings=resource_mappings))

        # No error when no resource_mappings provided
        func.code = 'def my_func(conv: Conversation):\n    conv.goto_flow("Missing Flow")\n'
        self.assertIsNone(func.validate(resource_mappings=[]))

        # Valid goto_flow from transition function
        func = Function(
            resource_id="func-2",
            name="trans_func",
            description="desc",
            code='def trans_func(conv: Conversation, flow: Flow):\n    conv.goto_flow("Test Flow")\n',
            parameters=[],
            latency_control=FunctionLatencyControl(),
            flow_id="flow-123",
            flow_name="Test Flow",
            function_type=FunctionType.TRANSITION,
        )
        self.assertIsNone(func.validate(resource_mappings=resource_mappings))

        # No error when goto_flow is commented out
        func.code = 'def trans_func(conv: Conversation, flow: Flow):\n    # conv.goto_flow("Missing Flow")\n    conv.goto_flow("Other Flow")\n'
        self.assertIsNone(func.validate(resource_mappings=resource_mappings))

    @staticmethod
    def _global_function(
        name: str = "my_func",
        parameters: list[FunctionParameters] | None = None,
        latency_control: FunctionLatencyControl | None = None,
        function_type: FunctionType = FunctionType.GLOBAL,
    ) -> Function:
        """Build a function whose code matches its name, type and parameters."""
        signature = ["conv: Conversation"]
        if function_type == FunctionType.TRANSITION:
            signature.append("flow: Flow")
        signature.extend(Function._param_def_string(p) for p in parameters or [])
        return Function(
            resource_id="fn-1",
            name=name,
            description="desc",
            code=f"def {name}({', '.join(signature)}):\n    pass\n",
            parameters=parameters or [],
            latency_control=latency_control or FunctionLatencyControl(),
            function_type=function_type,
            flow_id="flow-1" if function_type == FunctionType.TRANSITION else None,
            flow_name="Test Flow" if function_type == FunctionType.TRANSITION else None,
        )

    def _callees(self) -> tuple[list[ResourceMapping], dict[str, Function]]:
        """A global and a transition function that the tests call, with their mappings."""
        callees = [
            (
                Function(
                    resource_id="FUNCTION-lookup_booking",
                    name="lookup_booking",
                    description="desc",
                    code="",
                    parameters=[
                        FunctionParameters(
                            id="p1", name="booking_ref", description="d", type="string"
                        ),
                        FunctionParameters(id="p2", name="surname", description="d", type="string"),
                    ],
                    latency_control=FunctionLatencyControl(),
                    function_type=FunctionType.GLOBAL,
                ),
                "fn",
            ),
            (
                Function(
                    resource_id="FUNCTION-confirm",
                    name="confirm",
                    description="desc",
                    code="",
                    parameters=[
                        FunctionParameters(id="p3", name="answer", description="d", type="string"),
                    ],
                    latency_control=FunctionLatencyControl(),
                    function_type=FunctionType.TRANSITION,
                    flow_id="flow-1",
                    flow_name="Test Flow",
                ),
                "ft",
            ),
        ]
        mappings = [
            ResourceMapping(
                resource_id=function.resource_id,
                resource_name=function.name,
                resource_type=Function,
                file_path=f"{function.name}.py",
                resource_prefix=prefix,
                flow_name=function.flow_name,
            )
            for function, prefix in callees
        ]
        return mappings, {function.resource_id: function for function, _ in callees}

    def _calling(self, call: str, function_type: FunctionType = FunctionType.GLOBAL) -> Function:
        """A function whose body is the given call."""
        func = self._global_function(function_type=function_type)
        func.code += f"    {call}\n"
        return func

    def test_validate_function_calls_that_fit_pass(self):
        """Calls that bind to the called function's own arguments validate."""
        mappings, functions = self._callees()
        for call, function_type in [
            ("conv.functions.lookup_booking('AB12', 'Smith')", FunctionType.GLOBAL),
            (
                "conv.functions.lookup_booking(booking_ref='AB12', surname='Smith')",
                FunctionType.GLOBAL,
            ),
            ("conv.functions.lookup_booking(*refs)", FunctionType.GLOBAL),
            ("flow.functions.confirm(answer='yes')", FunctionType.TRANSITION),
        ]:
            with self.subTest(call=call):
                func = self._calling(call, function_type)
                self.assertIsNone(func.validate(resource_mappings=mappings, functions=functions))

    def test_validate_function_call_with_wrong_arguments_raises(self):
        """A call the called function's def can't accept is reported with the reason."""
        mappings, functions = self._callees()
        for call, function_type, reason in [
            (
                "conv.functions.lookup_booking('AB12', 'Smith', mock_scenario='')",
                FunctionType.GLOBAL,
                "got an unexpected keyword argument 'mock_scenario'",
            ),
            (
                "conv.functions.lookup_booking('AB12')",
                FunctionType.GLOBAL,
                "missing a required argument: 'surname'",
            ),
            (
                "conv.functions.lookup_booking('AB12', 'Smith', 'extra')",
                FunctionType.GLOBAL,
                "too many positional arguments",
            ),
            (
                "flow.functions.confirm(conv, flow, 'yes')",
                FunctionType.TRANSITION,
                "too many positional arguments",
            ),
        ]:
            with self.subTest(call=call):
                func = self._calling(call, function_type)
                with self.assertRaises(ValueError) as cm:
                    func.validate(resource_mappings=mappings, functions=functions)
                self.assertIn(f"{call.split('(')[0]}(...) {reason}", str(cm.exception))

    def test_validate_call_to_a_missing_function_raises(self):
        """conv.functions needs a global function, and flow.functions one in the same flow."""
        mappings, functions = self._callees()
        for call, function_type in [
            ("conv.functions.missing()", FunctionType.GLOBAL),
            ("conv.functions.confirm(answer='yes')", FunctionType.TRANSITION),
            ("flow.functions.lookup_booking('AB12', 'Smith')", FunctionType.TRANSITION),
        ]:
            with self.subTest(call=call):
                func = self._calling(call, function_type)
                with self.assertRaises(ValueError) as cm:
                    func.validate(resource_mappings=mappings, functions=functions)
                self.assertIn("calls a function that does not exist", str(cm.exception))

    @staticmethod
    def _entity_mappings(*names: str) -> list[ResourceMapping]:
        """Mappings for entities with the given names."""
        return [
            ResourceMapping(
                resource_id=f"ENTITY-{i}",
                resource_name=name,
                resource_type=Entity,
                file_path="config/entities.yaml",
                resource_prefix="entity",
                flow_name=None,
            )
            for i, name in enumerate(names)
        ]

    def test_validate_references_to_existing_entities_pass(self):
        """Entities read by name pass when declared, as do dict methods and guarded reads."""
        mappings = self._entity_mappings("order_id", "Phone Number")
        for line in [
            "x = conv.entities.order_id.value",
            "x = conv.entities['Phone Number'].value",
            "x = conv.entities.get('order_id')",
            "x = conv.entities.items()",
            "x = 'missing' in conv.entities",
            "x = getattr(conv.entities, 'missing', None)",
            "conv.entities.order_id.value = None",
            "x = 'conv.entities.missing'  # conv.entities.missing",
        ]:
            with self.subTest(line=line):
                func = self._calling(line, FunctionType.TRANSITION)
                self.assertIsNone(func.validate(resource_mappings=mappings))

    def test_validate_reference_to_a_missing_entity_raises(self):
        """An entity read by attribute, key or get must exist, in every kind of function."""
        mappings = self._entity_mappings("order_id")
        for line, function_type, reference in [
            ("x = conv.entities.ordr_id.value", FunctionType.GLOBAL, "conv.entities.ordr_id"),
            ("x = conv.entities['Order ID']", FunctionType.TRANSITION, "conv.entities['Order ID']"),
            (
                "x = conv.entities.get('ordr_id')",
                FunctionType.START,
                "conv.entities.get('ordr_id')",
            ),
            ("conv.entities.ordr_id.value = None", FunctionType.END, "conv.entities.ordr_id"),
        ]:
            with self.subTest(line=line):
                func = self._calling(line, function_type)
                with self.assertRaises(ValueError) as cm:
                    func.validate(resource_mappings=mappings)
                self.assertIn(
                    f"{reference} references an entity that does not exist", str(cm.exception)
                )

    def test_validate_entity_references_skipped_without_entities(self):
        """With no entities known, entity reads are not checked."""
        func = self._calling("x = conv.entities.order_id.value")
        self.assertIsNone(func.validate(resource_mappings=self._callees()[0]))

    def test_validate_ascii_function_and_parameter_names_pass(self):
        """ASCII identifiers are accepted for the function and its parameters."""
        func = self._global_function(
            name="_lookup_booking2",
            parameters=[FunctionParameters(name="booking_ref", description="Ref", type="string")],
        )
        self.assertIsNone(func.validate())

    def test_validate_non_ascii_function_name_raises(self):
        """Python compiles a non-ASCII function name, but the platform rejects it."""
        func = self._global_function(name="café")
        with self.assertRaises(ValueError) as cm:
            func.validate()
        self.assertIn("Function name 'café' must be a valid Python identifier", str(cm.exception))

    def test_validate_reserved_word_state_variable_raises(self):
        """A conv.state name is checked wherever it is written, including in a comment."""
        func = self._global_function()
        func.code += "    # conv.state.class is set elsewhere\n"
        with self.assertRaises(ValueError) as cm:
            func.validate()
        self.assertIn("State variable name 'class' is a reserved word in Python", str(cm.exception))

    def test_validate_reserved_word_function_name_raises(self):
        """A reserved word is reported as such rather than as a syntax error."""
        func = self._global_function(name="class")
        with self.assertRaises(ValueError) as cm:
            func.validate()
        self.assertIn("Function name 'class' is a reserved word in Python", str(cm.exception))

    def test_validate_non_ascii_parameter_name_raises(self):
        """Parameter names follow the same rule as function names."""
        func = self._global_function(
            parameters=[FunctionParameters(name="número", description="Ref", type="string")]
        )
        with self.assertRaises(ValueError) as cm:
            func.validate()
        self.assertIn(
            "Parameter name 'número' must be a valid Python identifier", str(cm.exception)
        )

    def test_validate_blank_parameter_description_raises(self):
        """A parameter description needs at least one visible character."""
        for description in ("", "   ", None):
            with self.subTest(description=description):
                func = self._global_function(
                    parameters=[
                        FunctionParameters(
                            name="booking_ref", description=description, type="string"
                        )
                    ]
                )
                with self.assertRaises(ValueError) as cm:
                    func.validate()
                self.assertIn(
                    "Parameter 'booking_ref' description cannot be empty", str(cm.exception)
                )

    def test_validate_integer_latency_control_passes(self):
        """Whole-number delays and durations, including zero, are accepted."""
        func = self._global_function(
            latency_control=FunctionLatencyControl(
                enabled=True,
                initial_delay=0,
                interval=10,
                delay_responses=[
                    FunctionDelayResponse(message="One moment.", duration=0),
                    FunctionDelayResponse(message="Still checking.", duration=3),
                ],
            )
        )
        self.assertIsNone(func.validate())

    def test_validate_non_integer_latency_control_delays_raise(self):
        """delay_before_responses_start and silence_after_each_response must be integers."""
        for field_name, argument, value in [
            ("initial_delay", "delay_before_responses_start", 1.5),
            ("interval", "silence_after_each_response", 2.0),
            ("initial_delay", "delay_before_responses_start", "2"),
            ("interval", "silence_after_each_response", True),
        ]:
            with self.subTest(argument=argument, value=value):
                latency_control = FunctionLatencyControl(
                    enabled=True,
                    delay_responses=[FunctionDelayResponse(message="One moment.", duration=1)],
                )
                setattr(latency_control, field_name, value)
                func = self._global_function(latency_control=latency_control)
                with self.assertRaises(ValueError) as cm:
                    func.validate()
                self.assertIn(f"{argument} must be an integer, got {value!r}", str(cm.exception))

    def test_validate_out_of_range_latency_control_delay_still_raises(self):
        """The 0-10 range applies to integer delays."""
        func = self._global_function(
            latency_control=FunctionLatencyControl(
                enabled=True,
                initial_delay=11,
                delay_responses=[FunctionDelayResponse(message="One moment.", duration=1)],
            )
        )
        with self.assertRaises(ValueError) as cm:
            func.validate()
        self.assertIn(
            "delay_before_responses_start must be between 0 and 10, got 11", str(cm.exception)
        )

    def test_validate_bad_delay_response_duration_raises(self):
        """A delay response duration must be an integer of 0 or more."""
        for duration in (-1, 1.5, "2", True):
            with self.subTest(duration=duration):
                func = self._global_function(
                    latency_control=FunctionLatencyControl(
                        enabled=True,
                        delay_responses=[
                            FunctionDelayResponse(message="One moment.", duration=duration)
                        ],
                    )
                )
                with self.assertRaises(ValueError) as cm:
                    func.validate()
                self.assertIn(
                    "Delay response duration must be an integer of 0 or more, "
                    f"got {duration!r} for 'One moment.'",
                    str(cm.exception),
                )

    def test_validate_plain_start_and_end_functions_pass(self):
        """Start and end functions take only conv and need no decorators."""
        for name, function_type in [
            ("start_function", FunctionType.START),
            ("end_function", FunctionType.END),
        ]:
            with self.subTest(name=name):
                func = self._global_function(name=name, function_type=function_type)
                self.assertIsNone(func.validate())

    def test_validate_start_and_end_functions_with_parameters_raise(self):
        """The platform has no parameters on a start or end function update."""
        for name, function_type in [
            ("start_function", FunctionType.START),
            ("end_function", FunctionType.END),
        ]:
            with self.subTest(name=name):
                func = self._global_function(
                    name=name,
                    function_type=function_type,
                    parameters=[
                        FunctionParameters(name="caller", description="Caller", type="string")
                    ],
                )
                with self.assertRaises(ValueError) as cm:
                    func.validate()
                self.assertIn(
                    "Start and end functions do not support @func_parameter", str(cm.exception)
                )

    def test_validate_start_and_end_functions_with_latency_control_raise(self):
        """The platform only finds global functions when updating latency control."""
        for name, function_type in [
            ("start_function", FunctionType.START),
            ("end_function", FunctionType.END),
        ]:
            with self.subTest(name=name):
                func = self._global_function(
                    name=name,
                    function_type=function_type,
                    latency_control=FunctionLatencyControl(
                        enabled=True,
                        delay_responses=[FunctionDelayResponse(message="One moment.", duration=1)],
                    ),
                )
                with self.assertRaises(ValueError) as cm:
                    func.validate()
                self.assertIn(
                    "Start and end functions do not support @func_latency_control",
                    str(cm.exception),
                )

    def test_validate_start_function_read_from_a_decorated_file_raises(self):
        """Decorators in a start function file are parsed on read and rejected by validate."""
        content = (
            FUNCTION_HEADER
            + "\n\n@func_parameter('caller', 'The caller')\n"
            + "def start_function(conv: Conversation, caller: str):\n    pass\n"
        )
        with mock_read_from_file(content):
            func = Function.read_local_resource(
                file_path=os.path.join("functions", "start_function.py"),
                resource_id="fn-start",
                resource_name="start_function",
                resource_mappings=[],
                known_parameters=[],
            )
        with self.assertRaises(ValueError) as cm:
            func.validate()
        self.assertIn("Start and end functions do not support @func_parameter", str(cm.exception))

    def test_extract_decorators_reads_negative_latency_values(self):
        """A negative number is read as written, so validation can reject it."""
        code = (
            "@func_latency_control(delay_before_responses_start=-1, "
            "silence_after_each_response=1, delay_responses=[('One moment', -1)])\n"
            "def lookup(conv: Conversation):\n    pass\n"
        )

        _, _, _, latency_control = Function._extract_decorators(code, "lookup", [], None)

        self.assertEqual(latency_control.initial_delay, -1)
        self.assertEqual(latency_control.delay_responses[0].duration, -1)

    def test_validate_latency_value_that_is_not_a_literal_raises(self):
        """A name or expression is not read as 0, so validation can reject it."""
        code = (
            "@func_latency_control(delay_before_responses_start=DELAY, "
            "silence_after_each_response=1, delay_responses=[('One moment', WAIT * 2)])\n"
            "def lookup(conv: Conversation):\n    pass\n"
        )

        _, _, _, latency_control = Function._extract_decorators(code, "lookup", [], None)

        self.assertEqual(latency_control.initial_delay, "DELAY")
        self.assertEqual(latency_control.delay_responses[0].duration, "WAIT * 2")
        func = self._global_function(latency_control=latency_control)
        with self.assertRaises(ValueError) as cm:
            func.validate()
        self.assertIn(
            "delay_before_responses_start must be an integer, got 'DELAY'", str(cm.exception)
        )

    def test_extract_decorators_untyped_parameter_raises_value_error(self):
        """A parameter without a type annotation raises ValueError."""
        code = """@func_description('Book a table')
@func_parameter('booking_ref', 'The booking reference')
def my_func(conv: Conversation, booking_ref):
    pass
"""
        with self.assertRaises(ValueError) as ctx:
            Function._extract_decorators(code, "my_func", [])
        self.assertIn("booking_ref", str(ctx.exception))
        self.assertIn("has no type annotation", str(ctx.exception))

    def test_extract_decorators_complex_type_annotation_raises_value_error(self):
        """A parameter with a complex annotation (e.g. Optional[str]) raises ValueError."""
        code = """@func_description('Book a table')
@func_parameter('booking_ref', 'The booking reference')
def my_func(conv: Conversation, booking_ref: Optional[str]):
    pass
"""
        with self.assertRaises(ValueError) as ctx:
            Function._extract_decorators(code, "my_func", [])
        self.assertIn("booking_ref", str(ctx.exception))
        self.assertIn("unsupported type annotation", str(ctx.exception))

    # -- _swap_latency_control_references tests --

    def _make_variable_mapping(self, resource_id: str, resource_name: str) -> ResourceMapping:
        """Helper to build a Variable ResourceMapping."""
        return ResourceMapping(
            resource_id=resource_id,
            resource_name=resource_name,
            resource_type=Variable,
            file_path=f"variables/{resource_name.lower().replace(' ', '_')}.yaml",
            resource_prefix="vrbl",
            flow_name=None,
        )

    def _make_translation_mapping(self, resource_id: str, resource_name: str) -> ResourceMapping:
        """Helper to build a Translation ResourceMapping."""
        return ResourceMapping(
            resource_id=resource_id,
            resource_name=resource_name,
            resource_type=Translation,
            file_path=f"translations/{resource_name.lower().replace(' ', '_')}.yaml",
            resource_prefix="tn",
            flow_name=None,
        )

    def test_swap_ids_replaced_with_names_in_decorator_message(self):
        """A variable ID reference in a delay_responses message is swapped to its name."""
        code = (
            "from _gen import *  # <AUTO GENERATED>\n\n"
            "@func_latency_control(delay_responses=[('Hello {{vrbl:var-1}}', 5)])\n"
            "def my_func(conv: Conversation):\n"
            "    pass\n"
        )
        mappings = [self._make_variable_mapping("var-1", "My Variable")]

        result = Function._swap_latency_control_references(code, mappings, names_to_ids=False)

        self.assertIn("{{vrbl:My Variable}}", result)
        self.assertNotIn("{{vrbl:var-1}}", result)

    def test_swap_names_replaced_with_ids_in_decorator_message(self):
        """A variable name reference in a delay_responses message is swapped to its ID."""
        code = (
            "@func_latency_control(delay_responses=[('Hello {{vrbl:My Variable}}', 5)])\n"
            "def my_func(conv: Conversation):\n"
            "    pass\n"
        )
        mappings = [self._make_variable_mapping("var-1", "My Variable")]

        result = Function._swap_latency_control_references(code, mappings, names_to_ids=True)

        self.assertIn("{{vrbl:var-1}}", result)
        self.assertNotIn("{{vrbl:My Variable}}", result)

    def test_swap_body_references_not_swapped(self):
        """References inside the function body must NOT be touched."""
        code = (
            "@func_latency_control(delay_responses=[('decorator {{vrbl:var-1}}', 5)])\n"
            "def my_func(conv: Conversation):\n"
            "    msg = '{{vrbl:var-1}}'\n"
        )
        mappings = [self._make_variable_mapping("var-1", "My Variable")]

        result = Function._swap_latency_control_references(code, mappings, names_to_ids=False)

        self.assertIn("{{vrbl:My Variable}}", result)
        body_line = [line for line in result.splitlines() if "msg = " in line][0]
        self.assertIn("{{vrbl:var-1}}", body_line)

    def test_swap_multiple_delay_responses_all_swapped(self):
        """Every message in the delay_responses list is processed."""
        code = (
            "@func_latency_control(delay_responses=["
            "('First {{vrbl:var-1}}', 3), "
            "('Second {{tn:tn-1}}', 5)])\n"
            "def my_func(conv: Conversation):\n"
            "    pass\n"
        )
        mappings = [
            self._make_variable_mapping("var-1", "My Variable"),
            self._make_translation_mapping("tn-1", "Greeting"),
        ]

        result = Function._swap_latency_control_references(code, mappings, names_to_ids=False)

        self.assertIn("{{vrbl:My Variable}}", result)
        self.assertIn("{{tn:Greeting}}", result)

    def test_swap_no_decorator_returns_unchanged(self):
        """Code without @func_latency_control is returned as-is."""
        code = "def my_func(conv: Conversation):\n    msg = '{{vrbl:var-1}}'\n"
        mappings = [self._make_variable_mapping("var-1", "My Variable")]

        result = Function._swap_latency_control_references(code, mappings, names_to_ids=False)

        self.assertEqual(result, code)

    def test_swap_decorator_without_delay_responses_returns_unchanged(self):
        """@func_latency_control with no delay_responses keyword is returned as-is."""
        code = (
            "@func_latency_control(delay_before_responses_start=3)\n"
            "def my_func(conv: Conversation):\n"
            "    pass\n"
        )
        mappings = [self._make_variable_mapping("var-1", "My Variable")]

        result = Function._swap_latency_control_references(code, mappings, names_to_ids=False)

        self.assertEqual(result, code)

    def test_swap_syntax_error_returns_unchanged(self):
        """Unparseable code is returned as-is without raising."""
        code = "def broken(:\n"
        mappings = [self._make_variable_mapping("var-1", "My Variable")]

        result = Function._swap_latency_control_references(code, mappings, names_to_ids=False)

        self.assertEqual(result, code)

    def test_swap_no_matching_mapping_leaves_reference_unchanged(self):
        """References with no corresponding ResourceMapping are left intact."""
        code = (
            "@func_latency_control(delay_responses=[('Hello {{vrbl:unknown-id}}', 5)])\n"
            "def my_func(conv: Conversation):\n"
            "    pass\n"
        )
        mappings = [self._make_variable_mapping("var-1", "My Variable")]

        result = Function._swap_latency_control_references(code, mappings, names_to_ids=False)

        self.assertIn("{{vrbl:unknown-id}}", result)

    def test_swap_async_function_decorator_swapped(self):
        """References in async function decorators are also swapped."""
        code = (
            "@func_latency_control(delay_responses=[('Wait {{vrbl:var-1}}', 2)])\n"
            "async def my_func(conv: Conversation):\n"
            "    pass\n"
        )
        mappings = [self._make_variable_mapping("var-1", "My Variable")]

        result = Function._swap_latency_control_references(code, mappings, names_to_ids=False)

        self.assertIn("{{vrbl:My Variable}}", result)
        self.assertNotIn("{{vrbl:var-1}}", result)

    def test_swap_empty_mappings_returns_unchanged(self):
        """An empty mappings list means nothing can match, so code is unchanged."""
        code = (
            "@func_latency_control(delay_responses=[('Hello {{vrbl:var-1}}', 5)])\n"
            "def my_func(conv: Conversation):\n"
            "    pass\n"
        )

        result = Function._swap_latency_control_references(code, [], names_to_ids=False)

        self.assertEqual(result, code)

    def test_swap_message_without_references_unchanged(self):
        """A plain-text delay message with no references passes through unchanged."""
        code = (
            "@func_latency_control(delay_responses=[('Please hold', 5)])\n"
            "def my_func(conv: Conversation):\n"
            "    pass\n"
        )
        mappings = [self._make_variable_mapping("var-1", "My Variable")]

        result = Function._swap_latency_control_references(code, mappings, names_to_ids=False)

        self.assertEqual(result, code)

    def test_swap_roundtrip_ids_to_names_and_back(self):
        """Swapping IDs to names and back yields the original code."""
        original = (
            "@func_latency_control(delay_responses=[('Hello {{vrbl:var-1}}', 5)])\n"
            "def my_func(conv: Conversation):\n"
            "    pass\n"
        )
        mappings = [self._make_variable_mapping("var-1", "My Variable")]

        pretty = Function._swap_latency_control_references(original, mappings, names_to_ids=False)
        restored = Function._swap_latency_control_references(pretty, mappings, names_to_ids=True)

        self.assertEqual(restored, original)

    def test_swap_finds_definitions_nested_in_statements(self):
        """Decorated definitions below the top level are still found.

        _iter_function_defs skips expressions for speed, so every statement container that
        can hold a definition needs covering — otherwise the swap silently misses them.
        """
        decorator = "@func_latency_control(delay_responses=[('Hi {{vrbl:var-1}}', 5)])\n"
        bodies = {
            "nested in a function": (
                "def outer(conv: Conversation):\n"
                f"    {decorator}"
                "    def inner(conv: Conversation):\n"
                "        pass\n"
            ),
            "method on a class": (
                f"class Handler:\n    {decorator}    def method(self, conv: Conversation):\n"
                "        pass\n"
            ),
            "guarded by if": (
                f"if True:\n    {decorator}    def my_func(conv: Conversation):\n        pass\n"
            ),
            "inside try/except": (
                f"try:\n    {decorator}    def my_func(conv: Conversation):\n        pass\n"
                "except ValueError:\n    pass\n"
            ),
            "inside a with block": (
                f"with open('f') as fh:\n    {decorator}"
                "    def my_func(conv: Conversation):\n        pass\n"
            ),
        }
        mappings = [self._make_variable_mapping("var-1", "My Variable")]

        for label, code in bodies.items():
            with self.subTest(label):
                result = Function._swap_latency_control_references(
                    code, mappings, names_to_ids=False
                )
                self.assertIn("{{vrbl:My Variable}}", result)
                self.assertNotIn("{{vrbl:var-1}}", result)

    def test_equality_ignores_variable_references(self):
        """variable_references must not affect equality.

        read_local_resource always derives it from code, from_projection never sets it, so
        including it in the generated __eq__ made every disk-read function compare unequal
        to its projection-read counterpart. sync_ids_with_sandbox compares whole objects,
        so that rewrote every function in the project on any id sync.
        """

        def build(variable_references):
            return Function(
                resource_id="fn-1",
                name="my_func",
                description="desc",
                code="def my_func(conv: Conversation):\n    pass\n",
                parameters=[
                    FunctionParameters(id="param-1", name="p", description="a param", type="string")
                ],
                latency_control=FunctionLatencyControl(),
                function_type=FunctionType.GLOBAL,
                variable_references=variable_references,
            )

        from_projection = build(None)
        from_disk = build({})
        self.assertEqual(from_disk, from_projection)
        self.assertEqual(build({"VARIABLE-abc": True}), from_projection)

        # Real changes must still be detected. Sub-resource id drift matters most: a
        # parameter deleted and recreated renders identically and leaves the parent id
        # untouched, so only the whole-object comparison catches it.
        drifted = build({})
        drifted.parameters[0].id = "param-2"
        self.assertNotEqual(drifted, from_projection)

        renamed_param = build({})
        renamed_param.parameters[0].name = "other"
        self.assertNotEqual(renamed_param, from_projection)

        recoded = build({})
        recoded.code += "\n# changed\n"
        self.assertNotEqual(recoded, from_projection)

        redescribed = build({})
        redescribed.description = "different"
        self.assertNotEqual(redescribed, from_projection)

        relatency = build({})
        relatency.latency_control.enabled = True
        self.assertNotEqual(relatency, from_projection)

    def test_missing_description_reads_as_empty_string(self):
        """A function with no @func_description must read back as "", not None.

        Dialog Studio stores an absent description as "", so returning None made every
        such function (start/end functions in practice) compare unequal to its
        projection-read counterpart. "" also stops _generate_raw_output emitting a
        literal @func_description(None) that cannot be parsed back.
        """
        code = "def start_function(conv: Conversation):\n    pass\n"
        _, _, description, _ = Function._extract_decorators(code, "start_function", [])
        self.assertEqual(description, "")


TEST_TOPIC = Topic(
    resource_id="123",
    name="test_topic",
    actions="Run function {{fn:test_id}}",
    content="Test content",
    example_queries=["What is the capital of France?", "Who wrote '1984'?"],
    enabled=True,
)

TEST_TOPIC_RAW = """name: test_topic
enabled: true
actions: Run function {{fn:test_id}}
content: Test content
example_queries:
- What is the capital of France?
- Who wrote '1984'?
"""

TEST_TOPIC_PRETTY = """name: test_topic
enabled: true
actions: Run function {{fn:test_function}}
content: Test content
example_queries:
- What is the capital of France?
- Who wrote '1984'?
"""


class TopicTests(unittest.TestCase):
    def test_get_raw(self):
        """Test that raw property returns correct YAML representation."""
        self.assertEqual(TEST_TOPIC.raw, TEST_TOPIC_RAW)

    def test_to_pretty(self):
        """Test converting topic to pretty format with function name mapping."""
        resource_mappings = [
            ResourceMapping(
                resource_id="test_id",
                resource_name="test_function",
                resource_type=Function,
                file_path="functions/test_function.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]
        pretty_content = TEST_TOPIC.to_pretty(resource_mappings=resource_mappings)
        # Verify function ID is replaced with name
        self.assertIn("{{fn:test_function}}", pretty_content)
        self.assertNotIn("{{fn:test_id}}", pretty_content)

    def test_to_pretty_no_mappings(self):
        """Test to_pretty with no resource mappings."""
        pretty_content = TEST_TOPIC.to_pretty(resource_mappings=[])
        # Without mappings, IDs should remain unchanged
        self.assertIn("{{fn:test_id}}", pretty_content)

    def test_convert_and_unconvert_topic(self):
        """Test roundtrip conversion: to_pretty -> from_pretty."""
        resource_mappings = [
            ResourceMapping(
                resource_id="test_id",
                resource_name="test_function",
                resource_type=Function,
                file_path="functions/test_function.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]
        converted_topic = TEST_TOPIC.to_pretty(resource_mappings=resource_mappings)
        reverted_topic = Topic.from_pretty(converted_topic, resource_mappings=resource_mappings)
        # Should roundtrip back to original raw format
        self.assertEqual(reverted_topic, TEST_TOPIC.raw)

    def test_function_regex_pattern(self):
        """Test the function regex pattern."""
        # Test various patterns
        test_cases = [
            ("{{fn:func-123}}", ["func-123"]),
            ("Use {{fn:func-123}} and {{fn:func-456}}", ["func-123", "func-456"]),
            ("No functions here", []),
            ("{{fn:simple_name}}", ["simple_name"]),
            ("{{fn:name-with-dashes}}", ["name-with-dashes"]),
        ]

        for test_string, expected_matches in test_cases:
            matches = FUNCTION_REGEX.findall(test_string)
            self.assertEqual(matches, expected_matches)

    def test_validate_topic_ok(self):
        """Test validation with valid function references."""
        resource_mapping = [
            ResourceMapping(
                resource_id="test_id",
                resource_name="test_function",
                resource_type=Function,
                file_path="functions/test_function.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]
        self.assertIsNone(TEST_TOPIC.validate(resource_mappings=resource_mapping))

    def test_validate_topic_no_mappings(self):
        """Test validation with no resource mappings (should pass)."""
        with self.assertRaises(ValueError) as cm:
            TEST_TOPIC.validate(resource_mappings=[])
        self.assertIn("Invalid references: ['global_functions: test_id']", str(cm.exception))

    def test_validate_function_references(self):
        """Test validation of function references."""
        # Valid function references
        valid_topic = Topic(
            resource_id="789",
            name="valid_topic",
            actions="Use {{fn:func-123}}",
            content="Valid function references",
            example_queries=["Test query"],
        )

        resource_mapping = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="process_data",
                resource_type=Function,
                file_path="functions/process_data.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]
        self.assertIsNone(valid_topic.validate(resource_mappings=resource_mapping))

        # Invalid function references
        invalid_topic = Topic(
            resource_id="789",
            name="invalid_topic",
            actions="Use {{fn:func-123}} and {{fn:func-456}}",
            content="Invalid function references",
            example_queries=["Test query"],
        )

        # Only provide func-123, not func-456
        resource_mapping = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="process_data",
                resource_type=Function,
                file_path="functions/process_data.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]

        with self.assertRaises(ValueError) as cm:
            invalid_topic.validate(resource_mappings=resource_mapping)
        self.assertIn("Invalid references: ['global_functions: func-456']", str(cm.exception))

    def test_validate_variable_references(self):
        """Test validation of variable (vrbl) references."""
        topic_with_var = Topic(
            resource_id="789",
            name="topic_with_var",
            actions="Use {{vrbl:VAR-customer_name}} for personalization",
            content="Variable reference",
            example_queries=["Test query"],
        )
        with self.assertRaises(ValueError) as cm:
            topic_with_var.validate(resource_mappings=[])
        self.assertIn("Invalid references: ['variables: VAR-customer_name']", str(cm.exception))

        valid_mapping = [
            ResourceMapping(
                resource_id="VAR-customer_name",
                resource_name="customer_name",
                resource_type=Variable,
                file_path="variables/customer_name",
                flow_name=None,
                resource_prefix="vrbl",
            )
        ]
        self.assertIsNone(topic_with_var.validate(resource_mappings=valid_mapping))

        invalid_topic = Topic(
            resource_id="789",
            name="invalid_topic",
            actions="Use {{vrbl:VAR-customer_name}} and {{vrbl:VAR-nonexistent}}",
            content="One valid one invalid",
            example_queries=["Test query"],
        )
        with self.assertRaises(ValueError) as cm:
            invalid_topic.validate(resource_mappings=valid_mapping)
        self.assertIn("Invalid references: ['variables: VAR-nonexistent']", str(cm.exception))

    def test_validate_attribute_references(self):
        """Test validation of attribute (attr) / variant attribute references."""
        topic_with_attr = Topic(
            resource_id="789",
            name="topic_with_attr",
            actions="Check {{attr:attr-customer_name}} status",
            content="Attribute reference",
            example_queries=["Test query"],
        )
        with self.assertRaises(ValueError) as cm:
            topic_with_attr.validate(resource_mappings=[])
        self.assertIn("Invalid references: ['attributes: attr-customer_name']", str(cm.exception))

        valid_mapping = [
            ResourceMapping(
                resource_id="attr-customer_name",
                resource_name="customer_name",
                resource_type=VariantAttribute,
                file_path="config/variant_attributes.yaml/variant_attributes/customer_name",
                flow_name=None,
                resource_prefix="attr",
            )
        ]
        self.assertIsNone(topic_with_attr.validate(resource_mappings=valid_mapping))

    def test_validate_sms_references(self):
        """Test validation of SMS template (twilio_sms) references."""
        topic_with_sms = Topic(
            resource_id="789",
            name="topic_with_sms",
            actions="Send via {{twilio_sms:SMS_TEMPLATE-123}}",
            content="SMS reference",
            example_queries=["Test query"],
        )
        with self.assertRaises(ValueError) as cm:
            topic_with_sms.validate(resource_mappings=[])
        self.assertIn("Invalid references: ['sms: SMS_TEMPLATE-123']", str(cm.exception))

        valid_mapping = [
            ResourceMapping(
                resource_id="SMS_TEMPLATE-123",
                resource_name="template_123",
                resource_type=SMSTemplate,
                file_path="config/sms_templates.yaml/sms_templates/template_123",
                flow_name=None,
                resource_prefix="twilio_sms",
            )
        ]
        self.assertIsNone(topic_with_sms.validate(resource_mappings=valid_mapping))

    def test_validate_handoff_references(self):
        """Test validation of handoff (ho) references."""
        topic_with_handoff = Topic(
            resource_id="789",
            name="topic_with_handoff",
            actions="Transfer with {{ho:handoff-1}}",
            content="Handoff reference",
            example_queries=["Test query"],
        )
        with self.assertRaises(ValueError) as cm:
            topic_with_handoff.validate(resource_mappings=[])
        self.assertIn("Invalid references: ['handoff: handoff-1']", str(cm.exception))

        valid_mapping = [
            ResourceMapping(
                resource_id="handoff-1",
                resource_name="default",
                resource_type=Handoff,
                file_path="config/handoffs.yaml/handoffs/default",
                flow_name=None,
                resource_prefix="ho",
            )
        ]
        self.assertIsNone(topic_with_handoff.validate(resource_mappings=valid_mapping))

    def test_validate_entity_references(self):
        """Test validation of entity references (used in FlowStep no_code steps)."""
        step_with_entity = FlowStep(
            resource_id="step-1",
            step_id="step-1",
            name="Collect",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            prompt="What is your {{entity:ENTITY-customer_name}}?",
            position={"x": 0.0, "y": 0.0},
            conditions=[],
            extracted_entities=["ENTITY-customer_name"],
        )
        flow_mapping = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                flow_name="Test Flow",
                resource_prefix=None,
            )
        ]
        with self.assertRaises(ValueError) as cm:
            step_with_entity.validate(resource_mappings=flow_mapping)
        self.assertIn("Invalid references: ['entities: ENTITY-customer_name']", str(cm.exception))

        valid_mapping = flow_mapping + [
            ResourceMapping(
                resource_id="ENTITY-customer_name",
                resource_name="customer_name",
                resource_type=Entity,
                file_path="config/entities.yaml/entities/customer_name",
                flow_name=None,
                resource_prefix="entity",
            )
        ]
        self.assertIsNone(step_with_entity.validate(resource_mappings=valid_mapping))

    def test_validate_transition_function_references(self):
        """Test validation of transition function (ft) references in flow steps."""
        step_with_ft = FlowStep(
            resource_id="step-1",
            step_id="step-1",
            name="Process",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            prompt="Call {{ft:FUNCTION-flow_process}} to process",
            position={"x": 0.0, "y": 0.0},
        )
        flow_mapping = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                flow_name="Test Flow",
                resource_prefix=None,
            )
        ]
        with self.assertRaises(ValueError) as cm:
            step_with_ft.validate(resource_mappings=flow_mapping)
        self.assertIn(
            "Invalid references: ['transition_functions: FUNCTION-flow_process']",
            str(cm.exception),
        )

        valid_mapping = flow_mapping + [
            ResourceMapping(
                resource_id="FUNCTION-flow_process",
                resource_name="flow_process",
                resource_type=Function,
                file_path="flows/test_flow/functions/flow_process.py",
                flow_name="Test Flow",
                resource_prefix="ft",
            )
        ]
        self.assertIsNone(step_with_ft.validate(resource_mappings=valid_mapping))

    def test_validate_transition_function_flow_name_scoping(self):
        """Flow step only accepts ft references from the same flow."""
        step_in_flow_a = FlowStep(
            resource_id="step-1",
            step_id="step-1",
            name="Process",
            flow_id="flow-123",
            flow_name="Flow A",
            step_type=StepType.ADVANCED_STEP,
            prompt="Call {{ft:FUNCTION-flow_b_func}} to process",
            position={"x": 0.0, "y": 0.0},
        )
        flow_mapping = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Flow A",
                resource_type=FlowConfig,
                file_path="flows/flow_a/flow_config.yaml",
                flow_name="Flow A",
                resource_prefix=None,
            ),
            ResourceMapping(
                resource_id="FUNCTION-flow_b_func",
                resource_name="flow_b_func",
                resource_type=Function,
                file_path="flows/flow_b/functions/flow_b_func.py",
                flow_name="Flow B",
                resource_prefix="ft",
            ),
        ]
        with self.assertRaises(ValueError) as cm:
            step_in_flow_a.validate(resource_mappings=flow_mapping)
        self.assertIn(
            "Invalid references: ['transition_functions: FUNCTION-flow_b_func']",
            str(cm.exception),
        )

    def test_validate_flow_function_reference(self):
        """Test validation rejects flow function references."""
        topic_with_flow_function = Topic(
            resource_id="789",
            name="invalid_topic",
            actions="Use {{ft:flow-func-123}}",
            content="Invalid flow function reference",
            example_queries=["Test query"],
        )

        with self.assertRaises(ValueError) as cm:
            topic_with_flow_function.validate(resource_mappings=[])
        self.assertIn(
            "Invalid reference type: transition_functions is not a valid reference type for this resource.",
            str(cm.exception),
        )

    def test_validate_topic_example_queries(self):
        """Test validation rejects topic with too many example queries."""
        topic_with_too_many_example_queries = Topic(
            resource_id="789",
            name="invalid_topic",
            actions="",
            content="Invalid flow function reference",
            example_queries=["Test query"] * 21,
        )

        with self.assertRaises(ValueError) as cm:
            topic_with_too_many_example_queries.validate(resource_mappings=[])
        self.assertIn("Example queries must be less than 20", str(cm.exception))

    def _topic(self, name: str = "Opening hours", example_queries: list[str] = None) -> Topic:
        return Topic(
            resource_id="TOPIC-1",
            name=name,
            actions="",
            content="We open at 9.",
            example_queries=example_queries or [],
        )

    def test_validate_accepts_name_that_only_mentions_guardrail(self):
        """Only the reserved prefix is rejected, not the word itself."""
        for name in ("Guardrail questions", "About Guardrail - policies", "Guardrail -"):
            with self.subTest(name=name):
                self._topic(name=name).validate(resource_mappings=[])

    def test_validate_rejects_guardrail_name_prefix_in_any_case(self):
        """Dialog Studio reserves the `Guardrail - ` prefix for guardrails."""
        for name in ("Guardrail - Refunds", "guardrail - refunds", "  GUARDRAIL - Refunds"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError) as cm:
                    self._topic(name=name).validate(resource_mappings=[])
                self.assertIn("cannot start with 'Guardrail - '", str(cm.exception))

    def test_validate_accepts_plain_example_queries(self):
        self._topic(example_queries=["When do you open?", "Are you open on Sunday?"]).validate(
            resource_mappings=[]
        )

    def test_validate_rejects_blank_example_query(self):
        for query in ("", "   "):
            with self.subTest(query=query):
                with self.assertRaises(ValueError) as cm:
                    self._topic(example_queries=["When do you open?", query]).validate(
                        resource_mappings=[]
                    )
                self.assertIn("Example queries must not be empty", str(cm.exception))

    def test_validate_rejects_pipe_in_example_query(self):
        with self.assertRaises(ValueError) as cm:
            self._topic(example_queries=["open | closed"]).validate(resource_mappings=[])
        self.assertIn(
            "Example query 'open | closed' must not contain the '|' character", str(cm.exception)
        )

    def test_read_local_resource(self):
        """Test reading a topic from a YAML file."""
        test_file_pretty_content = """actions: Run function {{fn:test_function}}
content: Test content for the topic
example_queries:
- What is the capital of France?
- Who wrote '1984'?
"""

        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="test_function",
                resource_type=Function,
                file_path="functions/test_function.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]

        with mock_read_from_file(test_file_pretty_content):
            result = Topic.read_local_resource(
                file_path="topics/test_topic.yaml",
                resource_id="topic-123",
                resource_name="test_topic",
                resource_mappings=resource_mappings,
            )

            self.assertEqual(result.resource_id, "topic-123")
            self.assertEqual(result.name, "test_topic")
            # Function name should be converted back to ID
            self.assertIn("{{fn:func-123}}", result.actions)
            self.assertEqual(result.content, "Test content for the topic")
            self.assertEqual(len(result.example_queries), 2)
            self.assertIn("What is the capital of France?", result.example_queries)

    def test_read_local_resource_no_function_references(self):
        """Test reading a topic with no function references."""
        test_file_pretty_content = """actions: Simple action without functions
content: Test content
example_queries:
- Query 1
- Query 2
"""

        with mock_read_from_file(test_file_pretty_content):
            result = Topic.read_local_resource(
                file_path="topics/simple_topic.yaml",
                resource_id="topic-456",
                resource_name="simple_topic",
                resource_mappings=[],
            )

            self.assertEqual(result.resource_id, "topic-456")
            self.assertEqual(result.name, "simple_topic")
            self.assertEqual(result.actions, "Simple action without functions")
            self.assertEqual(result.content, "Test content")
            self.assertEqual(len(result.example_queries), 2)

    def test_read_local_resource_empty_fields(self):
        """Test reading a topic with empty optional fields."""
        test_file_pretty_content = """actions: ''
content: ''
example_queries: []
"""

        with mock_read_from_file(test_file_pretty_content):
            result = Topic.read_local_resource(
                file_path="topics/empty_topic.yaml",
                resource_id="topic-789",
                resource_name="empty_topic",
                resource_mappings=[],
            )

            self.assertEqual(result.resource_id, "topic-789")
            self.assertEqual(result.name, "empty_topic")
            self.assertEqual(result.actions, "")
            self.assertEqual(result.content, "")
            self.assertEqual(result.example_queries, [])


# A child topic has its own platform ID, independent of any base topic, so resource_id is
# just that ID. Its name is unique across the base topics and its own variant's child topics.
TEST_CHILD_TOPIC = ChildTopic(
    resource_id="TOPIC-es-1",
    name="Opening Hours",
    variant_id="VARIANT-es",
    variant_name="Spanish",
    actions="Responde en español",
    content="Abrimos a las 9",
    example_queries=["¿a qué hora abren?"],
    enabled=True,
)

# The variants child topics can be scoped to. ChildTopic resolves the variant from the
# file's enclosing folder, so the variant must be in the mappings.
CHILD_TOPIC_MAPPINGS = [
    ResourceMapping(
        resource_id="VARIANT-es",
        resource_name="Spanish",
        resource_type=Variant,
        file_path="config/variant_attributes.yaml/variants/Spanish",
        resource_prefix="variant",
        flow_name=None,
    ),
    ResourceMapping(
        resource_id="VARIANT-fr",
        resource_name="French",
        resource_type=Variant,
        file_path="config/variant_attributes.yaml/variants/French",
        resource_prefix="variant",
        flow_name=None,
    ),
]


class ChildTopicTests(unittest.TestCase):
    """Tests for the ChildTopic resource."""

    CHILD_TOPIC_YAML = """name: Opening Hours
enabled: true
actions: Responde en español
content: Abrimos a las 9
example_queries:
- ¿a qué hora abren?
"""

    def test_to_yaml_dict_omits_identity_fields(self):
        """variant_id and variant_name come from the path, not the YAML body."""
        yaml_dict = TEST_CHILD_TOPIC.to_yaml_dict()

        self.assertEqual(
            yaml_dict,
            {
                "name": "Opening Hours",
                "enabled": True,
                "actions": "Responde en español",
                "content": "Abrimos a las 9",
                "example_queries": ["¿a qué hora abren?"],
            },
        )

    def test_yaml_round_trip_preserves_content_and_identity(self):
        """to_yaml_dict -> from_yaml_dict restores the resource when identity is passed back in."""
        yaml_dict = TEST_CHILD_TOPIC.to_yaml_dict()

        restored = ChildTopic.from_yaml_dict(
            yaml_dict,
            resource_id="TOPIC-es-1",
            name="Opening Hours",
            variant_id="VARIANT-es",
            variant_name="Spanish",
        )

        self.assertEqual(restored.to_yaml_dict(), yaml_dict)
        self.assertEqual(restored.resource_id, "TOPIC-es-1")
        self.assertEqual(restored.variant_id, "VARIANT-es")
        self.assertEqual(restored.variant_name, "Spanish")

    def test_from_yaml_dict_defaults_missing_fields(self):
        """Missing optional fields fall back to empty values and enabled=True."""
        restored = ChildTopic.from_yaml_dict(
            {},
            resource_id="TOPIC-es-1",
            name="Opening Hours",
            variant_id="VARIANT-es",
            variant_name="Spanish",
        )

        self.assertEqual(restored.name, "Opening Hours")
        self.assertEqual(restored.actions, "")
        self.assertEqual(restored.content, "")
        self.assertEqual(restored.example_queries, [])
        self.assertTrue(restored.enabled)

    def test_file_path_nests_topic_under_variant_folder(self):
        """Child topics live at child_topics/<variant>/<topic>.yaml."""
        self.assertEqual(
            TEST_CHILD_TOPIC.file_path,
            os.path.join("child_topics", "spanish", "opening_hours.yaml"),
        )

    def test_file_path_lowercases_the_variant_folder(self):
        """The variant folder is lowercased like every other name in a topic path."""
        child_topic = ChildTopic(
            resource_id="TOPIC-v1-1",
            name="Opening Hours",
            variant_id="VARIANT-1",
            variant_name="Variant 1",
            actions="",
            content="",
            example_queries=[],
        )

        self.assertEqual(
            child_topic.file_path,
            os.path.join("child_topics", "variant_1", "opening_hours.yaml"),
        )

    def test_file_path_cleans_variant_and_topic_names(self):
        """Names with spaces and punctuation are cleaned into path-safe segments."""
        child_topic = ChildTopic(
            resource_id="TOPIC-latam-2",
            name="Billing & Refunds",
            variant_id="VARIANT-2",
            variant_name="Latin America",
            actions="",
            content="",
            example_queries=[],
        )

        self.assertEqual(
            child_topic.file_path,
            os.path.join("child_topics", "latin_america", "billing_refunds.yaml"),
        )

    def test_returns_empty_when_child_topics_folder_missing(self):
        """A project with no child_topics folder discovers nothing."""
        self.assertEqual(ChildTopic.discover_resources("/nonexistent"), [])

    def test_finds_yaml_files_in_each_variant_folder(self):
        """Every YAML file inside a subdirectory of child_topics/ is discovered."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            spanish_dir = os.path.join(tmpdir, "child_topics", "Spanish")
            french_dir = os.path.join(tmpdir, "child_topics", "French")
            os.makedirs(spanish_dir)
            os.makedirs(french_dir)
            open(os.path.join(spanish_dir, "opening_hours.yaml"), "w").close()
            open(os.path.join(french_dir, "billing.yml"), "w").close()

            discovered = ChildTopic.discover_resources(tmpdir)

            self.assertEqual(
                sorted(discovered),
                sorted(
                    [
                        os.path.join(spanish_dir, "opening_hours.yaml"),
                        os.path.join(french_dir, "billing.yml"),
                    ]
                ),
            )

    def test_skips_files_sitting_directly_in_the_child_topics_folder(self):
        """A child topic must be inside a variant folder, so loose files are ignored."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            child_topics_dir = os.path.join(tmpdir, "child_topics")
            spanish_dir = os.path.join(child_topics_dir, "Spanish")
            os.makedirs(spanish_dir)
            open(os.path.join(child_topics_dir, "stray.yaml"), "w").close()
            open(os.path.join(spanish_dir, "opening_hours.yaml"), "w").close()

            discovered = ChildTopic.discover_resources(tmpdir)

            self.assertEqual(discovered, [os.path.join(spanish_dir, "opening_hours.yaml")])

    def test_skips_non_yaml_files_inside_variant_folders(self):
        """Only .yaml/.yml files inside a variant folder are discovered."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            spanish_dir = os.path.join(tmpdir, "child_topics", "Spanish")
            os.makedirs(spanish_dir)
            open(os.path.join(spanish_dir, "opening_hours.yaml"), "w").close()
            open(os.path.join(spanish_dir, "README.md"), "w").close()

            discovered = ChildTopic.discover_resources(tmpdir)

            self.assertEqual(discovered, [os.path.join(spanish_dir, "opening_hours.yaml")])

    def test_resolves_variant_from_enclosing_folder(self):
        """The enclosing folder gives the variant; the topic ID is the resource's own ID."""
        with mock_read_from_file(self.CHILD_TOPIC_YAML):
            child_topic = ChildTopic.read_local_resource(
                file_path=os.path.join("child_topics", "Spanish", "opening_hours.yaml"),
                resource_id="TOPIC-es-1",
                resource_name="opening_hours",
                resource_mappings=CHILD_TOPIC_MAPPINGS,
            )

        self.assertEqual(child_topic.resource_id, "TOPIC-es-1")
        self.assertEqual(child_topic.name, "Opening Hours")
        self.assertEqual(child_topic.variant_id, "VARIANT-es")
        self.assertEqual(child_topic.variant_name, "Spanish")
        self.assertEqual(child_topic.content, "Abrimos a las 9")

    def test_unresolved_variant_is_deferred_to_validate(self):
        """Reading with no mappings recovers the name without raising, leaving the variant unset.

        Project discovery does exactly this to learn a resource's real name before the
        full resource mapping exists, so it must not raise here.
        """
        with mock_read_from_file(self.CHILD_TOPIC_YAML):
            child_topic = ChildTopic.read_local_resource(
                file_path=os.path.join("child_topics", "Spanish", "opening_hours.yaml"),
                resource_id="temp_id",
                resource_name="opening_hours",
                resource_mappings=[],
            )

        self.assertEqual(child_topic.name, "Opening Hours")
        self.assertIsNone(child_topic.variant_id)
        # The folder is kept as a fallback so file_path stays usable during discovery.
        self.assertEqual(child_topic.variant_name, "Spanish")
        self.assertEqual(
            child_topic.file_path, os.path.join("child_topics", "spanish", "opening_hours.yaml")
        )

    def test_unknown_variant_folder_leaves_variant_unresolved(self):
        """A folder that matches no known variant resolves to no variant ID."""
        with mock_read_from_file(self.CHILD_TOPIC_YAML):
            child_topic = ChildTopic.read_local_resource(
                file_path=os.path.join("child_topics", "Klingon", "opening_hours.yaml"),
                resource_id="TOPIC-es-1",
                resource_name="opening_hours",
                resource_mappings=CHILD_TOPIC_MAPPINGS,
            )

        self.assertIsNone(child_topic.variant_id)
        self.assertEqual(child_topic.variant_name, "Klingon")

        # It still fails validation, since the folder names no known variant.
        with self.assertRaises(ValueError) as cm:
            child_topic.validate(resource_mappings=CHILD_TOPIC_MAPPINGS)
        self.assertIn("not inside a known variant folder", str(cm.exception))

    def test_file_name_not_matching_topic_name_raises(self):
        """The file name must match the cleaned name declared inside the YAML."""
        with mock_read_from_file(self.CHILD_TOPIC_YAML):
            with self.assertRaises(ValueError) as cm:
                ChildTopic.read_local_resource(
                    file_path=os.path.join("child_topics", "Spanish", "wrong_name.yaml"),
                    resource_id="TOPIC-es-1",
                    resource_name="wrong_name",
                    resource_mappings=CHILD_TOPIC_MAPPINGS,
                )

        self.assertIn(
            "Topic name 'Opening Hours' in file wrong_name.yaml does not match "
            "expected filename: opening_hours.yaml",
            str(cm.exception),
        )

    def test_fully_resolved_child_topic_is_valid(self):
        """A child topic with a resolved variant passes validation."""
        self.assertIsNone(TEST_CHILD_TOPIC.validate(resource_mappings=CHILD_TOPIC_MAPPINGS))

    def test_unresolved_variant_raises(self):
        """A child topic outside a known variant folder is a validation error."""
        child_topic = ChildTopic(
            resource_id="TOPIC-es-1",
            name="Opening Hours",
            variant_id=None,
            variant_name=None,
            actions="",
            content="",
            example_queries=[],
        )

        with self.assertRaises(ValueError) as cm:
            child_topic.validate(resource_mappings=CHILD_TOPIC_MAPPINGS)

        self.assertIn(
            "Child topic 'Opening Hours' is not inside a known variant folder",
            str(cm.exception),
        )

    def test_variant_id_missing_from_mappings_raises(self):
        """A variant that was deleted from variant_attributes.yaml is not a known variant."""
        child_topic = ChildTopic(
            resource_id="TOPIC-de-1",
            name="Opening Hours",
            variant_id="VARIANT-deleted",
            variant_name="German",
            actions="",
            content="",
            example_queries=[],
        )

        with self.assertRaises(ValueError) as cm:
            child_topic.validate(resource_mappings=CHILD_TOPIC_MAPPINGS)

        self.assertIn(
            "Child topic 'Opening Hours' is not inside a known variant folder",
            str(cm.exception),
        )

    def test_name_matching_a_base_topic_raises(self):
        """A child topic may not reuse the name of a base topic."""
        mappings = CHILD_TOPIC_MAPPINGS + [
            ResourceMapping(
                resource_id="TOPIC-base-1",
                resource_name="Opening Hours",
                resource_type=Topic,
                file_path=os.path.join("topics", "opening_hours.yaml"),
                resource_prefix="topic",
                flow_name=None,
            ),
        ]

        with self.assertRaises(ValueError) as cm:
            TEST_CHILD_TOPIC.validate(resource_mappings=mappings)

        self.assertIn(
            "Child topic 'Opening Hours' has the same name as base topic 'Opening Hours'",
            str(cm.exception),
        )

    def test_name_matching_another_child_topic_in_same_variant_raises(self):
        """Two child topics in the same variant folder may not share a name."""
        mappings = CHILD_TOPIC_MAPPINGS + [
            ResourceMapping(
                resource_id="TOPIC-es-2",
                resource_name="Opening Hours",
                resource_type=ChildTopic,
                file_path=os.path.join("child_topics", "Spanish", "opening_hours.yaml"),
                resource_prefix="topic",
                flow_name=None,
            ),
        ]

        with self.assertRaises(ValueError) as cm:
            TEST_CHILD_TOPIC.validate(resource_mappings=mappings)

        self.assertIn(
            "Child topic 'Opening Hours' has the same name as child topic 'Opening Hours' "
            "in variant 'spanish'",
            str(cm.exception),
        )

    def test_name_matching_a_child_topic_in_a_different_variant_raises(self):
        """Name uniqueness spans every variant, so another variant may not reuse the name."""
        mappings = CHILD_TOPIC_MAPPINGS + [
            ResourceMapping(
                resource_id="TOPIC-fr-1",
                resource_name="Opening Hours",
                resource_type=ChildTopic,
                file_path=os.path.join("child_topics", "French", "opening_hours.yaml"),
                resource_prefix="topic",
                flow_name=None,
            ),
        ]

        with self.assertRaises(ValueError) as cm:
            TEST_CHILD_TOPIC.validate(resource_mappings=mappings)

        self.assertIn(
            "Child topic 'Opening Hours' has the same name as child topic 'Opening Hours' "
            "in variant 'french'",
            str(cm.exception),
        )

    def test_name_not_used_by_any_other_topic_is_valid(self):
        """A name no other base or child topic uses passes validation."""
        mappings = CHILD_TOPIC_MAPPINGS + [
            ResourceMapping(
                resource_id="TOPIC-fr-1",
                resource_name="Closing Times",
                resource_type=ChildTopic,
                file_path=os.path.join("child_topics", "French", "closing_times.yaml"),
                resource_prefix="topic",
                flow_name=None,
            ),
        ]

        self.assertIsNone(TEST_CHILD_TOPIC.validate(resource_mappings=mappings))

    def test_child_topics_own_mapping_does_not_count_as_a_duplicate(self):
        """A child topic already registered in the mappings does not collide with itself."""
        mappings = CHILD_TOPIC_MAPPINGS + [
            ResourceMapping(
                resource_id=TEST_CHILD_TOPIC.resource_id,
                resource_name=TEST_CHILD_TOPIC.name,
                resource_type=ChildTopic,
                file_path=TEST_CHILD_TOPIC.file_path,
                resource_prefix="topic",
                flow_name=None,
            ),
        ]

        self.assertIsNone(TEST_CHILD_TOPIC.validate(resource_mappings=mappings))

    def test_more_than_twenty_example_queries_raises(self):
        """Example queries are capped at 20, matching the base Topic limit."""
        child_topic = ChildTopic(
            resource_id="TOPIC-es-1",
            name="Opening Hours",
            variant_id="VARIANT-es",
            variant_name="Spanish",
            actions="",
            content="",
            example_queries=[f"query {i}" for i in range(21)],
        )

        with self.assertRaises(ValueError) as cm:
            child_topic.validate(resource_mappings=CHILD_TOPIC_MAPPINGS)

        self.assertIn("Example queries must be less than 20", str(cm.exception))

    def test_topic_name_and_example_query_rules_apply_to_child_topics(self):
        """A child topic is held to the same name and example query rules as a base topic."""
        cases = {
            "cannot start with 'Guardrail - '": {"name": "Guardrail - Horario"},
            "Example queries must not be empty": {"example_queries": ["  "]},
            "must not contain the '|' character": {"example_queries": ["abren | cierran"]},
        }
        for message, overrides in cases.items():
            with self.subTest(message=message):
                fields = {
                    "resource_id": "TOPIC-es-1",
                    "name": "Opening Hours",
                    "variant_id": "VARIANT-es",
                    "variant_name": "Spanish",
                    "actions": "",
                    "content": "",
                    "example_queries": ["¿a qué hora abren?"],
                }
                fields.update(overrides)
                with self.assertRaises(ValueError) as cm:
                    ChildTopic(**fields).validate(resource_mappings=CHILD_TOPIC_MAPPINGS)
                self.assertIn(message, str(cm.exception))

    def test_unknown_reference_raises(self):
        """References in actions/content must resolve, as they do for a base topic."""
        child_topic = ChildTopic(
            resource_id="TOPIC-es-1",
            name="Opening Hours",
            variant_id="VARIANT-es",
            variant_name="Spanish",
            actions="Use {{fn:FUNCTION-missing}}",
            content="",
            example_queries=[],
        )

        with self.assertRaises(ValueError) as cm:
            child_topic.validate(resource_mappings=CHILD_TOPIC_MAPPINGS)

        self.assertIn(
            "Invalid references: ['global_functions: FUNCTION-missing']", str(cm.exception)
        )

    def test_create_proto_targets_own_id_scoped_to_variant(self):
        """The proto carries the child topic's own ID and the variant it is scoped to."""
        proto = TEST_CHILD_TOPIC.build_create_proto()

        self.assertEqual(proto.id, "TOPIC-es-1")
        self.assertEqual(proto.variant_id, "VARIANT-es")
        self.assertEqual(proto.name, "Opening Hours")
        self.assertEqual(proto.content, "Abrimos a las 9")
        self.assertEqual(list(proto.example_queries.queries), ["¿a qué hora abren?"])
        self.assertTrue(proto.is_active)

    def test_update_proto_targets_own_id_scoped_to_variant(self):
        """The update proto is likewise keyed on the child topic's own ID."""
        proto = TEST_CHILD_TOPIC.build_update_proto()

        self.assertEqual(proto.id, "TOPIC-es-1")
        self.assertEqual(proto.variant_id, "VARIANT-es")
        self.assertEqual(proto.actions, "Responde en español")

    def test_delete_proto_targets_own_id(self):
        """Delete reuses Topic's proto; the child_topic command scopes it to child topics."""
        proto = TEST_CHILD_TOPIC.build_delete_proto()

        self.assertIsInstance(proto, KnowledgeBase_DeleteTopic)
        self.assertEqual(proto.id, "TOPIC-es-1")

    def test_command_type_is_child_topic(self):
        """Child topics route to the child topic commands, not the base topic commands."""
        self.assertEqual(TEST_CHILD_TOPIC.command_type, "child_topic")
        self.assertEqual(TEST_CHILD_TOPIC.create_command_type, "create_child_topic")
        self.assertEqual(TEST_CHILD_TOPIC.update_command_type, "update_child_topic")
        self.assertEqual(TEST_CHILD_TOPIC.delete_command_type, "delete_child_topic")


TEST_DISCLAIMER = VoiceDisclaimerMessage(
    resource_id="disclaimer_123",
    name="disclaimer_message",
    message="This call may be recorded for quality purposes.",
    enabled=True,
    language_code="en-GB",
)

DISCLAIMER_RAW = """message: This call may be recorded for quality purposes.
enabled: true
language_code: en-GB
"""


class VoiceDisclaimerMessageTests(unittest.TestCase):
    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_get_raw(self):
        """Test that raw property returns correct YAML representation."""
        self.assertEqual(TEST_DISCLAIMER.raw, DISCLAIMER_RAW)

    def test_to_pretty(self):
        """Test converting disclaimer to pretty format."""
        pretty_content = TEST_DISCLAIMER.to_pretty()
        # Should return YAML with function IDs replaced (if any)
        self.assertIn("This call may be recorded", pretty_content)

    def test_convert_and_unconvert_disclaimer(self):
        """Test roundtrip conversion: to_pretty -> from_pretty."""
        converted_disclaimer = TEST_DISCLAIMER.to_pretty()
        reverted_disclaimer = VoiceDisclaimerMessage.from_pretty(converted_disclaimer)
        self.assertEqual(reverted_disclaimer, TEST_DISCLAIMER.raw)

    def test_validate_disclaimer_message(self):
        """Test validation of disclaimer message."""
        self.assertIsNone(TEST_DISCLAIMER.validate(resource_mappings=[]))

        # Test with invalid function reference
        invalid_disclaimer = VoiceDisclaimerMessage(
            resource_id="disclaimer_123",
            name="disclaimer_message",
            message="Use {{fn:func-123}} in disclaimer",
            enabled=True,
            language_code="en-GB",
        )
        with self.assertRaises(ValueError) as cm:
            invalid_disclaimer.validate(resource_mappings=[])
        self.assertIn(
            "Invalid reference type: global_functions is not a valid reference type for this resource.",
            str(cm.exception),
        )

        # Test with invalid handoff reference
        handoff_disclaimer = VoiceDisclaimerMessage(
            resource_id="disclaimer_123",
            name="disclaimer_message",
            message="Hand off to {{ho:some-handoff}}",
            enabled=True,
            language_code="en-GB",
        )
        with self.assertRaises(ValueError) as cm:
            handoff_disclaimer.validate(resource_mappings=[])
        self.assertIn(
            "Invalid reference type: handoff is not a valid reference type for this resource.",
            str(cm.exception),
        )

        # Test with invalid attribute reference ID (attr exists in prompt but not in mappings)
        attr_disclaimer = VoiceDisclaimerMessage(
            resource_id="disclaimer_123",
            name="disclaimer_message",
            message="Your status is {{attr:attr-nonexistent}}.",
            enabled=True,
            language_code="en-GB",
        )
        with self.assertRaises(ValueError) as cm:
            attr_disclaimer.validate(resource_mappings=[])
        self.assertIn(
            "Invalid references: ['attributes: attr-nonexistent']",
            str(cm.exception),
        )

        # Valid attr reference
        valid_attr_mapping = [
            ResourceMapping(
                resource_id="attr-customer_name",
                resource_name="customer_name",
                resource_type=VariantAttribute,
                file_path="config/variant_attributes.yaml/variant_attributes/customer_name",
                flow_name=None,
                resource_prefix="attr",
            )
        ]
        valid_attr_disclaimer = VoiceDisclaimerMessage(
            resource_id="disclaimer_123",
            name="disclaimer_message",
            message="Your status is {{attr:attr-customer_name}}.",
            enabled=True,
            language_code="en-GB",
        )
        self.assertIsNone(valid_attr_disclaimer.validate(resource_mappings=valid_attr_mapping))

        # Test with empty language code
        empty_lang_disclaimer = VoiceDisclaimerMessage(
            resource_id="disclaimer_123",
            name="disclaimer_message",
            message="This call may be recorded.",
            enabled=True,
            language_code="",
        )
        with self.assertRaises(ValueError) as cm:
            empty_lang_disclaimer.validate(resource_mappings=[])
        self.assertIn("Language code cannot be empty.", str(cm.exception))

    def test_read_local_resource(self):
        """Test reading a disclaimer from a YAML file."""
        test_file_content = """disclaimer_messages:
  message: This call may be recorded.
  enabled: true
  language_code: en-GB
"""

        def exists_config(path):
            return "configuration.yaml" in str(path) or os.path.exists(path)

        def isfile_config(path):
            return "configuration.yaml" in str(path) or os.path.isfile(path)

        def getmtime_config(path):
            return 1.0 if "configuration.yaml" in str(path) else os.path.getmtime(path)

        config_path = os.path.join("voice", "configuration.yaml")
        with mock_read_from_file({config_path: test_file_content}):
            with (
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_config
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_config
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_config
                ),
            ):
                result = VoiceDisclaimerMessage.read_local_resource(
                    file_path=os.path.join("voice", "configuration.yaml", "disclaimer_messages"),
                    resource_id="disclaimer_123",
                    resource_name="disclaimer_message",
                )

            self.assertEqual(result.resource_id, "disclaimer_123")
            self.assertEqual(result.name, "disclaimer_message")
            self.assertEqual(result.message, "This call may be recorded.")
            self.assertEqual(result.enabled, True)
            self.assertEqual(result.language_code, "en-GB")


TEST_GREETING = VoiceGreeting(
    resource_id="greeting_123",
    name="greeting",
    welcome_message="Hello! How can I help you today?",
    language_code="en-GB",
)

GREETING_RAW = """welcome_message: Hello! How can I help you today?
language_code: en-GB
"""


class VoiceGreetingTests(unittest.TestCase):
    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_get_raw(self):
        """Test that raw property returns correct YAML representation."""
        self.assertEqual(TEST_GREETING.raw, GREETING_RAW)

    def test_to_pretty(self):
        """Test converting greeting to pretty format."""
        pretty_content = TEST_GREETING.to_pretty()
        self.assertIn("Hello! How can I help you today?", pretty_content)

    def test_convert_and_unconvert_greeting(self):
        """Test roundtrip conversion: to_pretty -> from_pretty."""
        converted_greeting = TEST_GREETING.to_pretty()
        reverted_greeting = VoiceGreeting.from_pretty(converted_greeting)
        self.assertEqual(reverted_greeting, TEST_GREETING.raw)

    def test_validate_greeting_message(self):
        """Test validation of greeting message."""
        self.assertIsNone(TEST_GREETING.validate(resource_mappings=[]))

        # An empty message is valid
        empty_greeting = VoiceGreeting(
            resource_id="greeting_123",
            name="greeting",
            welcome_message="",
            language_code="en-GB",
        )
        self.assertIsNone(empty_greeting.validate(resource_mappings=[]))

        # Test with invalid function reference
        invalid_greeting = VoiceGreeting(
            resource_id="greeting_123",
            name="greeting",
            welcome_message="Use {{fn:func-123}} in greeting",
            language_code="en-GB",
        )
        with self.assertRaises(ValueError) as cm:
            invalid_greeting.validate(resource_mappings=[])
        self.assertIn(
            "Invalid reference type: global_functions is not a valid reference type for this resource.",
            str(cm.exception),
        )

        # Test with invalid handoff reference
        handoff_greeting = VoiceGreeting(
            resource_id="greeting_123",
            name="greeting",
            welcome_message="Transfer to {{ho:human-agent}}",
            language_code="en-GB",
        )
        with self.assertRaises(ValueError) as cm:
            handoff_greeting.validate()
        self.assertIn(
            "Invalid reference type: handoff is not a valid reference type for this resource.",
            str(cm.exception),
        )

        # Test with empty language code
        empty_lang_greeting = VoiceGreeting(
            resource_id="greeting_123",
            name="greeting",
            welcome_message="Hello!",
            language_code="",
        )
        with self.assertRaises(ValueError) as cm:
            empty_lang_greeting.validate()
        self.assertIn("Language code cannot be empty.", str(cm.exception))

    def test_empty_welcome_message_round_trips(self):
        """A greeting pulled with an empty welcome message reads back from YAML unchanged."""
        pulled = VoiceGreeting.from_projection(
            {
                "channels": {
                    "voice": {
                        "config": {"greeting": {"welcomeMessage": "", "languageCode": "en-GB"}}
                    }
                }
            }
        )["voice_greeting"]

        yaml_dict = resource_utils.load_yaml(resource_utils.dump_yaml(pulled.to_yaml_dict()))
        read_back = VoiceGreeting.from_yaml_dict(
            yaml_dict, resource_id="voice_greeting", name="voice_greeting"
        )

        self.assertEqual(yaml_dict["welcome_message"], "")
        self.assertEqual(read_back, pulled)
        self.assertIsNone(read_back.validate(resource_mappings=[]))

    def test_welcome_message_key_without_value_reads_as_empty(self):
        """`welcome_message:` with nothing after it reads as an empty message."""
        greeting = VoiceGreeting.from_yaml_dict(
            {"welcome_message": None, "language_code": "en-GB"},
            resource_id="voice_greeting",
            name="voice_greeting",
        )

        self.assertEqual(greeting.welcome_message, "")
        self.assertIsNone(greeting.validate(resource_mappings=[]))

    def test_read_local_resource(self):
        """Test reading a greeting from a YAML file."""
        test_file_content = """greeting:
  welcome_message: Hello! How can I help you?
  language_code: en-GB
"""

        def exists_config(path):
            return "configuration.yaml" in str(path) or os.path.exists(path)

        def isfile_config(path):
            return "configuration.yaml" in str(path) or os.path.isfile(path)

        def getmtime_config(path):
            return 1.0 if "configuration.yaml" in str(path) else os.path.getmtime(path)

        config_path = os.path.join("voice", "configuration.yaml")
        with mock_read_from_file({config_path: test_file_content}):
            with (
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_config
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_config
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_config
                ),
            ):
                result = VoiceGreeting.read_local_resource(
                    file_path=os.path.join("voice", "configuration.yaml", "greeting"),
                    resource_id="greeting_123",
                    resource_name="greeting",
                )

            self.assertEqual(result.resource_id, "greeting_123")
            self.assertEqual(result.name, "greeting")
            self.assertEqual(result.welcome_message, "Hello! How can I help you?")
            self.assertEqual(result.language_code, "en-GB")

    @staticmethod
    def _pull(greeting: dict) -> VoiceGreeting:
        return VoiceGreeting.from_projection(
            {"channels": {"voice": {"config": {"greeting": greeting}}}}
        )["voice_greeting"]

    def test_greeting_without_mode_keeps_its_yaml_shape(self):
        """A greeting that never used the toggle pulls and pushes without mode or prompt."""
        pulled = self._pull({"welcomeMessage": "Hello!", "languageCode": "en-GB"})

        self.assertIsNone(pulled.mode)
        self.assertIsNone(pulled.prompt)
        self.assertEqual(
            pulled.to_yaml_dict(), {"welcome_message": "Hello!", "language_code": "en-GB"}
        )
        greeting = pulled.build_update_proto().greeting
        self.assertFalse(greeting.HasField("mode"))
        self.assertFalse(greeting.HasField("prompt"))

    def test_prompt_mode_round_trips(self):
        """A generated greeting pulls as mode `prompt` and reads back from YAML unchanged."""
        pulled = self._pull(
            {
                "welcomeMessage": "Thanks for calling.",
                "languageCode": "en-GB",
                "mode": 1,
                "prompt": "Greet the caller and ask how you can help.",
            }
        )

        yaml_dict = resource_utils.load_yaml(resource_utils.dump_yaml(pulled.to_yaml_dict()))
        read_back = VoiceGreeting.from_yaml_dict(
            yaml_dict, resource_id="voice_greeting", name="voice_greeting"
        )

        self.assertEqual(yaml_dict["mode"], "prompt")
        self.assertEqual(yaml_dict["prompt"], "Greet the caller and ask how you can help.")
        self.assertEqual(read_back, pulled)
        self.assertIsNone(read_back.validate(resource_mappings=[]))

    def test_mode_names_from_the_projection(self):
        """The projection's mode reads as a number or a name; an unknown one is left out."""
        self.assertEqual(self._pull({"welcomeMessage": "Hi", "mode": 0}).mode, "utterance")
        self.assertEqual(self._pull({"welcomeMessage": "Hi", "mode": "PROMPT"}).mode, "prompt")
        with self.assertLogs("poly.resources.channel_settings", level="WARNING"):
            self.assertIsNone(self._pull({"welcomeMessage": "Hi", "mode": 7}).mode)

    def test_build_update_proto_sends_mode_and_prompt(self):
        """Push sends the mode as the proto enum, along with the prompt."""
        from poly.handlers.protobuf.agent_settings_pb2 import Greeting

        greeting = VoiceGreeting(
            resource_id="voice_greeting",
            name="voice_greeting",
            welcome_message="Thanks for calling.",
            mode="prompt",
            prompt="Greet the caller.",
        )
        update = greeting.build_update_proto().greeting

        self.assertEqual(update.mode, Greeting.PROMPT)
        self.assertEqual(update.prompt, "Greet the caller.")
        self.assertEqual(update.welcome_message, "Thanks for calling.")

    def test_validate_mode_and_prompt(self):
        """Validation rejects an unknown mode, prompt mode with no prompt, and bad references."""

        def greeting(**kwargs) -> VoiceGreeting:
            return VoiceGreeting(
                resource_id="voice_greeting", name="voice_greeting", welcome_message="Hi", **kwargs
            )

        self.assertIsNone(greeting(mode="utterance", prompt="").validate(resource_mappings=[]))
        with self.assertRaisesRegex(ValueError, "Greeting mode must be one of"):
            greeting(mode="generated").validate(resource_mappings=[])
        with self.assertRaisesRegex(ValueError, "cannot be empty when mode is 'prompt'"):
            greeting(mode="prompt", prompt="  ").validate(resource_mappings=[])
        with self.assertRaisesRegex(ValueError, "global_functions is not a valid reference type"):
            greeting(mode="prompt", prompt="Use {{fn:func-123}}").validate(resource_mappings=[])

    def test_mode_from_yaml_is_case_insensitive(self):
        """`mode: Prompt` in the YAML reads as `prompt`."""
        greeting = VoiceGreeting.from_yaml_dict(
            {"welcome_message": "Hi", "mode": "Prompt", "prompt": "Greet the caller."},
            resource_id="voice_greeting",
            name="voice_greeting",
        )

        self.assertEqual(greeting.mode, "prompt")
        self.assertIsNone(greeting.validate(resource_mappings=[]))


TEST_RULES = SettingsRules(
    resource_id="rules_123",
    name="rules",
    behaviour="Always be polite and helpful. Use {{fn:func-123}} when needed.",
)


class SettingsRulesTests(unittest.TestCase):
    def test_get_raw(self):
        """Test that raw property returns the behaviour string."""
        self.assertEqual(TEST_RULES.raw, TEST_RULES.behaviour)

    def test_to_pretty(self):
        """Test converting rules to pretty format with function name mapping."""
        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="test_function",
                resource_type=Function,
                file_path="functions/test_function.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]
        pretty_content = TEST_RULES.to_pretty(resource_mappings=resource_mappings)
        # Verify function ID is replaced with name
        self.assertIn("{{fn:test_function}}", pretty_content)
        self.assertNotIn("{{fn:func-123}}", pretty_content)

    def test_to_pretty_no_mappings(self):
        """Test to_pretty with no resource mappings."""
        pretty_content = TEST_RULES.to_pretty(resource_mappings=[])
        # Without mappings, IDs should remain unchanged
        self.assertIn("{{fn:func-123}}", pretty_content)

    def test_convert_and_unconvert_rules(self):
        """Test roundtrip conversion: to_pretty -> from_pretty."""
        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="test_function",
                resource_type=Function,
                file_path="functions/test_function.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]
        converted_rules = TEST_RULES.to_pretty(resource_mappings=resource_mappings)
        reverted_rules = SettingsRules.from_pretty(
            converted_rules, resource_mappings=resource_mappings
        )
        # Should roundtrip back to original raw format
        self.assertEqual(reverted_rules, TEST_RULES.raw)

    def test_function_name_swapping(self):
        """Test the core function name swapping functionality."""
        original_content = "Use {{fn:func-123}} and {{fn:func-456}}"

        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="process_data",
                resource_type=Function,
                file_path="functions/process_data.py",
                resource_prefix="fn",
                flow_name=None,
            ),
            ResourceMapping(
                resource_id="func-456",
                resource_name="validate_input",
                resource_type=Function,
                file_path="functions/validate_input.py",
                resource_prefix="fn",
                flow_name=None,
            ),
        ]

        # Test make_pretty (function IDs -> names)
        pretty_content = SettingsRules.make_pretty(
            original_content, resource_mappings=resource_mappings
        )
        expected_pretty = "Use {{fn:process_data}} and {{fn:validate_input}}"
        self.assertEqual(pretty_content, expected_pretty)

        # Test from_pretty (function names -> IDs)
        restored_content = SettingsRules.from_pretty(
            pretty_content, resource_mappings=resource_mappings
        )
        self.assertEqual(restored_content, original_content)

    def test_validate_rules_behaviour(self):
        """Test validation of rules behaviour."""
        # Test with valid function reference
        resource_mapping = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="test_function",
                resource_type=Function,
                file_path="functions/test_function.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]
        self.assertIsNone(TEST_RULES.validate(resource_mappings=resource_mapping))

        # Test with invalid function reference
        resource_mapping = [
            ResourceMapping(
                resource_id="func-456",
                resource_name="other_function",
                resource_type=Function,
                file_path="functions/other_function.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]

        with self.assertRaises(ValueError) as cm:
            TEST_RULES.validate(resource_mappings=resource_mapping)
        self.assertIn("Invalid references: ['global_functions: func-123']", str(cm.exception))

        # Test with invalid attribute reference
        rules_with_attr = SettingsRules(
            resource_id="rules_123",
            name="rules",
            behaviour="Use {{attr:attr-nonexistent}} for personalization.",
        )
        with self.assertRaises(ValueError) as cm:
            rules_with_attr.validate(resource_mappings=[])
        self.assertIn(
            "Invalid references: ['attributes: attr-nonexistent']",
            str(cm.exception),
        )

        # Test with invalid variable reference
        rules_with_var = SettingsRules(
            resource_id="rules_123",
            name="rules",
            behaviour="Hello {{vrbl:VAR-nonexistent}}.",
        )
        with self.assertRaises(ValueError) as cm:
            rules_with_var.validate(resource_mappings=[])
        self.assertIn(
            "Invalid references: ['variables: VAR-nonexistent']",
            str(cm.exception),
        )

    def test_read_local_resource(self):
        """Test reading rules from a text file."""
        test_file_pretty_content = """Always be polite and helpful. Use {{fn:test_function}} when needed.
"""

        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="test_function",
                resource_type=Function,
                file_path="functions/test_function.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]

        with mock_read_from_file(test_file_pretty_content):
            result = SettingsRules.read_local_resource(
                file_path="agent_settings/rules.txt",
                resource_id="rules_123",
                resource_name="rules",
                resource_mappings=resource_mappings,
            )

            self.assertEqual(result.resource_id, "rules_123")
            self.assertEqual(result.name, "rules")
            # Function name should be converted back to ID
            self.assertIn("{{fn:func-123}}", result.behaviour)
            self.assertIn("Always be polite", result.behaviour)


TEST_FLOW_CONFIG = FlowConfig(
    resource_id="flow-123",
    name="Test Flow",
    description="A test flow description",
    start_step="step-1",
)

TEST_PERSONA = SettingsPersona(
    resource_id="persona_123",
    name="persona",
    content="You are a calm concierge. Greet {{vrbl:VAR-customer_name}} by name.",
)

PERSONA_VARIABLE_MAPPING = [
    ResourceMapping(
        resource_id="VAR-customer_name",
        resource_name="customer_name",
        resource_type=Variable,
        file_path="variables/customer_name",
        resource_prefix="vrbl",
        flow_name=None,
    ),
    ResourceMapping(
        resource_id="ATTR-brand_name",
        resource_name="brand_name",
        resource_type=VariantAttribute,
        file_path="config/variant_attributes.yaml",
        resource_prefix="attr",
        flow_name=None,
    ),
]


def _persona_projection(persona: dict | None) -> dict:
    agent_settings = {"rules": {"behaviour": "Be polite and helpful"}}
    if persona is not None:
        agent_settings["persona"] = persona
    return {"agentSettings": agent_settings}


class SettingsPersonaTests(unittest.TestCase):
    def test_get_raw(self):
        """Test that raw property returns the content string."""
        self.assertEqual(TEST_PERSONA.raw, TEST_PERSONA.content)

    def test_file_path(self):
        """Test that the persona is stored as plain text next to the other settings."""
        self.assertEqual(TEST_PERSONA.file_path, os.path.join("agent_settings", "persona.txt"))

    def test_convert_and_unconvert_persona(self):
        """Test roundtrip conversion: to_pretty -> from_pretty."""
        pretty_content = TEST_PERSONA.to_pretty(resource_mappings=PERSONA_VARIABLE_MAPPING)
        self.assertIn("{{vrbl:customer_name}}", pretty_content)
        self.assertNotIn("{{vrbl:VAR-customer_name}}", pretty_content)

        reverted = SettingsPersona.from_pretty(
            pretty_content, resource_mappings=PERSONA_VARIABLE_MAPPING
        )
        self.assertEqual(reverted, TEST_PERSONA.raw)

    def test_validate_variable_reference(self):
        """Test validation accepts a known variable and rejects an unknown one."""
        self.assertIsNone(TEST_PERSONA.validate(resource_mappings=PERSONA_VARIABLE_MAPPING))

        with self.assertRaises(ValueError) as cm:
            TEST_PERSONA.validate(resource_mappings=[])
        self.assertIn("Invalid references: ['variables: VAR-customer_name']", str(cm.exception))

    def test_validate_attribute_reference(self):
        """Test that attributes are accepted, as they were on personality and role."""
        persona_with_attr = SettingsPersona(
            resource_id="persona_123",
            name="persona",
            content="You are a concierge for {{attr:ATTR-brand_name}}.",
        )
        self.assertIsNone(persona_with_attr.validate(resource_mappings=PERSONA_VARIABLE_MAPPING))

        with self.assertRaises(ValueError) as cm:
            persona_with_attr.validate(resource_mappings=[])
        self.assertIn("Invalid references: ['attributes: ATTR-brand_name']", str(cm.exception))

    def test_validate_rejects_behavioural_references(self):
        """Test that behavioural references belong in rules.txt, not the persona."""
        persona_with_fn = SettingsPersona(
            resource_id="persona_123",
            name="persona",
            content="You are a concierge. Use {{fn:book_table}}.",
        )
        with self.assertRaises(ValueError) as cm:
            persona_with_fn.validate(resource_mappings=[])
        self.assertIn("Invalid reference type: global_functions", str(cm.exception))

    def test_build_update_proto_omits_attribute_references(self):
        """Test that attribute references stay in the content, untracked.

        PersonaReferences has a variables map and nothing else — the same shape
        PersonalityReferences and RoleReferences had.
        """
        proto = SettingsPersona(
            resource_id="persona_123",
            name="persona",
            content="You are a concierge for {{attr:ATTR-brand_name}}.",
        ).build_update_proto()
        self.assertIn("{{attr:ATTR-brand_name}}", proto.content)
        self.assertEqual(dict(proto.references.variables), {})

    def test_build_update_proto(self):
        """Test building the update proto, including variable references."""
        proto = TEST_PERSONA.build_update_proto()
        self.assertEqual(proto.content, TEST_PERSONA.content)
        self.assertEqual(dict(proto.references.variables), {"VAR-customer_name": True})

    def test_build_update_proto_without_references(self):
        """Test that references are always sent, even when empty."""
        proto = SettingsPersona(
            resource_id="persona_123",
            name="persona",
            content="You are a calm concierge.",
        ).build_update_proto()
        self.assertEqual(dict(proto.references.variables), {})

    def test_command_type(self):
        """Test that pushing a persona sends update_persona."""
        self.assertEqual(TEST_PERSONA.command_type, "persona")
        self.assertEqual(TEST_PERSONA.update_command_type, "update_persona")

    def test_create_and_delete_not_supported(self):
        """Test that the platform offers no create or delete for the persona."""
        with self.assertRaises(NotImplementedError):
            TEST_PERSONA.build_create_proto()
        with self.assertRaises(NotImplementedError):
            TEST_PERSONA.build_delete_proto()

    def test_from_projection(self):
        """Test that persona content becomes a SettingsPersona resource."""
        resources = SettingsPersona.from_projection(
            _persona_projection({"content": "You are a calm Consultant."})
        )
        self.assertEqual(
            resources["persona"],
            SettingsPersona(
                resource_id="persona",
                name="persona",
                content="You are a calm Consultant.",
            ),
        )

    def test_from_projection_without_content(self):
        """Test a persona object that carries no content."""
        self.assertEqual(
            SettingsPersona.from_projection(
                _persona_projection(
                    {"createdAt": "", "createdBy": "", "references": {"variables": {}}}
                )
            ),
            {},
        )

    def test_from_projection_without_persona(self):
        """Test a projection with no persona key at all."""
        self.assertEqual(SettingsPersona.from_projection(_persona_projection(None)), {})

    def test_from_projection_with_empty_content(self):
        """Test that an authored but empty persona is still a resource."""
        resources = SettingsPersona.from_projection(_persona_projection({"content": ""}))
        self.assertEqual(resources["persona"].content, "")


FLOW_CONFIG_RAW = """name: Test Flow
description: A test flow description
start_step: step-1
"""


class FlowConfigTests(unittest.TestCase):
    def test_get_raw(self):
        """Test that raw property returns correct YAML representation."""
        self.assertEqual(TEST_FLOW_CONFIG.raw, FLOW_CONFIG_RAW)

    def test_to_pretty(self):
        """Test converting flow config to pretty format with start_step name mapping."""
        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123_step-1",
                resource_name="Start Step",
                resource_type=FlowStep,
                file_path="flows/test_flow/steps/start_step.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            )
        ]
        pretty_content = TEST_FLOW_CONFIG.to_pretty(
            resource_name="Test Flow", resource_mappings=resource_mappings
        )
        # Verify start_step ID is replaced with name
        self.assertIn("start_step: Start Step", pretty_content)
        self.assertNotIn("start_step: step-1", pretty_content)

    def test_to_pretty_no_mappings(self):
        """Test to_pretty with no resource mappings."""
        pretty_content = TEST_FLOW_CONFIG.to_pretty(resource_mappings=[])
        # Without mappings, IDs should remain unchanged
        self.assertIn("start_step: step-1", pretty_content)

    def test_convert_and_unconvert_flow_config(self):
        """Test roundtrip conversion: to_pretty -> from_pretty."""
        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123_step-1",
                resource_name="Start Step",
                resource_type=FlowStep,
                file_path="flows/test_flow/steps/start_step.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            )
        ]
        converted_config = TEST_FLOW_CONFIG.to_pretty(
            resource_name="Test Flow", resource_mappings=resource_mappings
        )
        reverted_config = FlowConfig.from_pretty(
            converted_config,
            resource_name="Test Flow",
            resource_mappings=resource_mappings,
        )
        # Should roundtrip back to original raw format
        self.assertEqual(reverted_config, TEST_FLOW_CONFIG.raw)

    def test_start_step_swapping(self):
        """Test the core start_step name swapping functionality."""
        original_content = "start_step: step-1\n"

        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123_step-1",
                resource_name="Start Step",
                resource_type=FlowStep,
                file_path="flows/test_flow/steps/start_step.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
            ResourceMapping(
                resource_id="flow-123_step-2",
                resource_name="Start Step",
                resource_type=FlowStep,
                file_path="flows/test_flow_2/steps/start_step.yaml",
                resource_prefix=None,
                flow_name="Test Flow 2",
            ),
        ]

        # Test make_pretty (step ID -> name)
        pretty_content = FlowConfig.make_pretty(
            original_content,
            resource_name="Test Flow",
            resource_mappings=resource_mappings,
        )
        expected_pretty = "start_step: Start Step\n"
        self.assertEqual(pretty_content, expected_pretty)

        # Test from_pretty (step name -> ID)
        restored_content = FlowConfig.from_pretty(
            pretty_content,
            resource_name="Test Flow",
            resource_mappings=resource_mappings,
        )
        self.assertEqual(restored_content, original_content)

    def test_validate_flow_config(self):
        """Test validation of flow config."""
        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123_step-1",
                resource_name="Start Step",
                resource_type=FlowStep,
                file_path="flows/test_flow/steps/start_step.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            )
        ]
        self.assertIsNone(TEST_FLOW_CONFIG.validate(resource_mappings=resource_mappings))

        # Test with empty start_step
        invalid_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow description",
            start_step="",
        )
        with self.assertRaises(ValueError) as cm:
            invalid_config.validate(resource_mappings=resource_mappings)
        self.assertIn("Start step cannot be empty.", str(cm.exception))

        # Test with missing start_step in mappings
        invalid_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="A test flow description",
            start_step="missing-step",
        )
        with self.assertRaises(ValueError) as cm:
            invalid_config.validate(resource_mappings=resource_mappings)
        self.assertIn("Start step 'missing-step' not found.", str(cm.exception))

        # An empty description is valid
        empty_description_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description="",
            start_step="step-1",
        )
        self.assertIsNone(empty_description_config.validate(resource_mappings=resource_mappings))

        # Test with invalid description
        invalid_config = FlowConfig(
            resource_id="flow-123",
            name="Test Flow",
            description=" A test flow description",
            start_step="step-1",
        )
        with self.assertRaises(ValueError) as cm:
            invalid_config.validate(resource_mappings=resource_mappings)
        self.assertIn(
            "Description cannot contain leading or trailing whitespace.", str(cm.exception)
        )

    @staticmethod
    def _step_mapping(
        resource_type: type, step_id: str, name: str, folder: str, flow_id: str = "flow-123"
    ) -> ResourceMapping:
        """Build a mapping for a step file in the given flow."""
        extension = "py" if resource_type is FunctionStep else "yaml"
        return ResourceMapping(
            resource_id=f"{flow_id}_{step_id}",
            resource_name=name,
            resource_type=resource_type,
            file_path=f"flows/test_flow/{folder}/{name}.{extension}",
            resource_prefix=None,
            flow_name="Test Flow" if flow_id == "flow-123" else "Other Flow",
            flow_id=flow_id,
        )

    def test_validate_distinct_step_names_across_types_passes(self):
        """Steps of different types with different names validate."""
        resource_mappings = [
            self._step_mapping(FlowStep, "step-1", "lookup", "steps"),
            self._step_mapping(FunctionStep, "step-2", "process", "function_steps"),
            # The same name in another flow is not a clash.
            self._step_mapping(FunctionStep, "step-9", "lookup", "function_steps", "flow-456"),
        ]

        self.assertIsNone(TEST_FLOW_CONFIG.validate(resource_mappings=resource_mappings))

    def test_validate_step_name_shared_across_types_raises(self):
        """A function step named like a YAML step in the same flow is reported once."""
        resource_mappings = [
            self._step_mapping(FlowStep, "step-1", "lookup", "steps"),
            self._step_mapping(FunctionStep, "step-2", "lookup", "function_steps"),
        ]

        with self.assertRaises(ValueError) as cm:
            TEST_FLOW_CONFIG.validate(resource_mappings=resource_mappings)

        self.assertEqual(
            str(cm.exception),
            "Step names must be unique within a flow. Duplicates: ['lookup']",
        )

    def test_empty_description_round_trips(self):
        """A flow pulled with an empty description reads back from YAML unchanged."""
        pulled = FlowConfig.from_projection(
            {
                "flows": {
                    "flows": {
                        "entities": {
                            "FLOW-1": {
                                "name": "Booking",
                                "description": "",
                                "startStepId": "STEP-A",
                                "steps": {"entities": {}},
                            }
                        }
                    }
                }
            }
        )["FLOW-1"]

        yaml_dict = resource_utils.load_yaml(resource_utils.dump_yaml(pulled.to_yaml_dict()))
        read_back = FlowConfig.from_yaml_dict(yaml_dict, resource_id="FLOW-1", name="Booking")

        self.assertEqual(yaml_dict["description"], "")
        self.assertEqual(read_back, pulled)

    def test_read_local_resource(self):
        """Test reading a flow config from a YAML file."""
        test_file_pretty_content = """name: Test Flow
description: A test flow description
start_step: Start Step
"""

        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
            ResourceMapping(
                resource_id="flow-123_step-1",
                resource_name="Start Step",
                resource_type=FlowStep,
                file_path="flows/test_flow/steps/start_step.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
        ]

        with mock_read_from_file(test_file_pretty_content):
            result = FlowConfig.read_local_resource(
                file_path="flows/test_flow/flow_config.yaml",
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_mappings=resource_mappings,
            )

            self.assertEqual(result.resource_id, "flow-123")
            self.assertEqual(result.name, "Test Flow")
            # Start step name should be converted back to ID
            self.assertEqual(result.start_step, "step-1")
            self.assertEqual(result.description, "A test flow description")

    def test_read_local_resource_flow_name_mismatch(self):
        """Test reading flow config with mismatched flow folder name."""
        test_file_pretty_content = """name: Different Flow Name
description: A test flow description
start_step: step-1
"""

        with mock_read_from_file(test_file_pretty_content):
            with self.assertRaises(ValueError) as cm:
                FlowConfig.read_local_resource(
                    file_path="flows/test_flow/flow_config.yaml",
                    resource_id="flow-123",
                    resource_name="Different Flow Name",
                )
            self.assertIn("Flow folder name does not match flow name in config", str(cm.exception))

    def test_start_step_with_colon_in_name(self):
        """Test that flow names with colons are properly quoted in YAML."""
        original_content = "name: Test Flow\ndescription: A test flow\nstart_step: step-1\n"

        resource_mappings = [
            ResourceMapping(
                resource_id="flow-colon_step-1",
                resource_name="Step: Start",
                resource_type=FlowStep,
                file_path="flows/test_flow_main/steps/start_step.yaml",
                resource_prefix=None,
                flow_name="Test Flow: Main",
                flow_id="flow-colon",
            )
        ]

        # Test make_pretty (step ID -> name with colon)
        pretty_content = FlowConfig.make_pretty(
            original_content,
            resource_name="Test Flow: Main",
            resource_mappings=resource_mappings,
        )
        # YAML should properly quote the value with colon
        yaml_dict = yaml.safe_load(pretty_content)
        self.assertEqual(yaml_dict["start_step"], "Step: Start")
        # Verify it's valid YAML that can be parsed
        self.assertIsNotNone(yaml_dict)

        # Test from_pretty (step name with colon -> ID)
        restored_content = FlowConfig.from_pretty(
            pretty_content,
            resource_name="Test Flow: Main",
            resource_mappings=resource_mappings,
        )
        restored_yaml = yaml.safe_load(restored_content)
        self.assertEqual(restored_yaml["start_step"], "step-1")


TEST_FLOW_STEP = FlowStep(
    resource_id="flow-123_step-1",
    step_id="step-1",
    name="Test Step",
    flow_id="flow-123",
    flow_name="Test Flow",
    step_type=StepType.ADVANCED_STEP,
    settings=FlowSettings(
        flow_id="flow-123",
        step_id="step-1",
        asr_biasing=ASRBiasing(
            custom_keywords=["Hello", "Help", "Support"],
            is_enabled=True,
        ),
        # Enabled so it survives to_yaml_dict, which omits disabled sections.
        dtmf=DTMFConfig(
            is_enabled=True,
            max_digits=4,
        ),
    ),
    conditions=[],
    prompt="Hello, how can I help you?",
    position={"x": 0.0, "y": 0.0},
)

FLOW_STEP_RAW = """step_type: advanced_step
name: Test Step
asr_biasing:
  is_enabled: true
  alphanumeric: false
  name_spelling: false
  numeric: false
  party_size: false
  precise_date: false
  relative_date: false
  single_number: false
  time: false
  yes_no: false
  address: false
  custom_keywords:
  - Hello
  - Help
  - Support
dtmf_config:
  is_enabled: true
  inter_digit_timeout: 0
  max_digits: 4
  end_key: '#'
  collect_while_agent_speaking: false
  is_pii: false
prompt: Hello, how can I help you?
"""

FLOW_STEP_RAW_NO_ASR_DTMF = """step_type: advanced_step
name: Test Step
prompt: Hello, how can I help you?
"""

TEST_NO_CODE_FLOW_STEP = FlowStep(
    resource_id="flow-123_step-1",
    step_id="step-1",
    name="Test Step",
    flow_id="flow-123",
    flow_name="Test Flow",
    step_type=StepType.DEFAULT_STEP,
    conditions=[
        Condition(
            resource_id="cond-1",
            name="has_option",
            description="User selected option",
            condition_type=ConditionType.STEP,
            child_step="step-2",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=[],
            position={"x": 0.0, "y": 0.0},
        )
    ],
    prompt="Hello, how can I help you?",
    position={"x": 0.0, "y": 0.0},
    extracted_entities=["customer_name"],
)

FLOW_NO_CODE_STEP_RAW = """step_type: default_step
name: Test Step
conditions:
- name: has_option
  condition_type: step_condition
  description: User selected option
  child_step: step-2
  required_entities: []
extracted_entities:
- customer_name
prompt: Hello, how can I help you?
"""


class FlowStepTests(unittest.TestCase):
    def test_missing_flow_config_falls_back_to_the_folder_name(self):
        """Reading with no flow mapping keeps the folder, so file_path stays usable.

        Project discovery reads a step before the flow mappings exist. Leaving flow_name
        unset made file_path raise AttributeError while diffing.
        """
        with mock_read_from_file(FLOW_STEP_RAW):
            step = FlowStep.read_local_resource(
                file_path=os.path.join("flows", "orphan_flow", "steps", "test_step.yaml"),
                resource_id="temp_id",
                resource_name="Test Step",
                resource_mappings=[],
            )

        self.assertEqual(step.flow_name, "orphan_flow")
        self.assertEqual(
            step.file_path, os.path.join("flows", "orphan_flow", "steps", "test_step.yaml")
        )

    def test_get_raw(self):
        """Test that raw property returns correct YAML representation."""
        self.assertEqual(TEST_FLOW_STEP.raw, FLOW_STEP_RAW)

    def test_get_raw_no_code_step(self):
        """Test that raw property returns correct YAML representation for no code step."""
        self.assertEqual(TEST_NO_CODE_FLOW_STEP.raw, FLOW_NO_CODE_STEP_RAW)

    def test_conditions_sorted_by_name(self):
        """Test that conditions are serialized in alphabetical order by name."""
        step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            conditions=[
                Condition(
                    resource_id=f"cond-{name}",
                    name=name,
                    description="",
                    condition_type=ConditionType.STEP,
                    child_step="step-2",
                    step_id="step-1",
                    flow_id="flow-123",
                )
                for name in ["zebra", "apple", "monkey"]
            ],
            prompt="Hello, how can I help you?",
            position={"x": 0.0, "y": 0.0},
            extracted_entities=[],
        )

        condition_names = [c["name"] for c in step.to_yaml_dict()["conditions"]]
        self.assertEqual(condition_names, ["apple", "monkey", "zebra"])

    def test_to_pretty(self):
        """Test converting flow step to pretty format with function name mapping."""
        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="test_function",
                resource_type=Function,
                file_path="functions/test_function.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]
        pretty_content = TEST_FLOW_STEP.to_pretty(resource_mappings=resource_mappings)
        # Should return YAML with function IDs replaced (if any)
        self.assertIn("Test Step", pretty_content)

    def test_to_pretty_no_code_step(self):
        """Test converting no code step to pretty format."""
        resource_mappings = [
            ResourceMapping(
                resource_id="customer_name",
                resource_name="Customer Name",
                resource_type=Entity,
                file_path="entities/customer_name.yaml",
                resource_prefix="entity",
                flow_name=None,
            )
        ]
        pretty_content = TEST_NO_CODE_FLOW_STEP.to_pretty(resource_mappings=resource_mappings)
        # Should return YAML with entity IDs replaced (if any)
        self.assertIn("Customer Name", pretty_content)

    def test_convert_and_unconvert_flow_step(self):
        """Test roundtrip conversion: to_pretty -> from_pretty."""
        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="test_function",
                resource_type=Function,
                file_path="functions/test_function.py",
                resource_prefix="fn",
                flow_name=None,
            )
        ]
        converted_step = TEST_FLOW_STEP.to_pretty(resource_mappings=resource_mappings)
        reverted_step = FlowStep.from_pretty(
            converted_step,
            file_path=TEST_FLOW_STEP.file_path,
            resource_mappings=resource_mappings,
        )
        # Should roundtrip back to original raw format
        self.assertEqual(reverted_step, TEST_FLOW_STEP.raw)

    def test_convert_and_unconvert_no_code_step(self):
        """Test roundtrip conversion: to_pretty -> from_pretty."""
        resource_mappings = [
            ResourceMapping(
                resource_id="entity-123",
                resource_name="Customer Name",
                resource_type=Entity,
                file_path="entities/customer_name.yaml",
                resource_prefix="entity",
                flow_name=None,
            )
        ]
        converted_step = TEST_NO_CODE_FLOW_STEP.to_pretty(resource_mappings=resource_mappings)
        reverted_step = FlowStep.from_pretty(
            converted_step,
            file_path=TEST_NO_CODE_FLOW_STEP.file_path,
            resource_mappings=resource_mappings,
        )
        # Should roundtrip back to original raw format
        self.assertEqual(reverted_step, TEST_NO_CODE_FLOW_STEP.raw)

    def test_read_step_with_no_asr_dtmf(self):
        """Test reading a flow step with no ASR or DTMF config."""
        yaml_dict = yaml.safe_load(FLOW_STEP_RAW_NO_ASR_DTMF)
        step = FlowStep.from_yaml_dict(
            yaml_dict,
            resource_id="flow-123_step-1",
            file_name="test_step",
            flow_id="flow-123",
            flow_name="Test Flow",
            resource_mappings=[],
        )
        # Absent sections read as disabled — they can't be cleared on the backend,
        # so absence and disabled are the same state.
        self.assertFalse(step.settings.asr_biasing.is_enabled)
        self.assertFalse(step.settings.dtmf.is_enabled)

    def test_prompt_whitespace_is_stripped(self):
        """Prompts with leading/trailing whitespace are stripped on read."""
        yaml_dict = yaml.safe_load(
            "step_type: advanced_step\nname: Test Step\nprompt: '  Hello  '\n"
        )
        step = FlowStep.from_yaml_dict(
            yaml_dict,
            resource_id="flow-123_step-1",
            file_name="test_step",
            flow_id="flow-123",
            flow_name="Test Flow",
            resource_mappings=[],
        )
        self.assertEqual(step.prompt, "Hello")

    def test_missing_prompt_defaults_to_empty_string(self):
        """Steps without a prompt field default to an empty string rather than None."""
        yaml_dict = yaml.safe_load("step_type: advanced_step\nname: Test Step\n")
        step = FlowStep.from_yaml_dict(
            yaml_dict,
            resource_id="flow-123_step-1",
            file_name="test_step",
            flow_id="flow-123",
            flow_name="Test Flow",
            resource_mappings=[],
        )
        self.assertEqual(step.prompt, "")

    def test_function_name_swapping(self):
        """Test the core function name swapping functionality."""
        original_content = "prompt: Use {{fn:func-123}} and {{fn:func-456}}\n"

        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="process_data",
                resource_type=Function,
                file_path="functions/process_data.py",
                resource_prefix="fn",
                flow_name=None,
            ),
            ResourceMapping(
                resource_id="func-456",
                resource_name="validate_input",
                resource_type=Function,
                file_path="functions/validate_input.py",
                resource_prefix="fn",
                flow_name=None,
            ),
        ]

        # Test make_pretty (function IDs -> names)
        pretty_content = FlowStep.make_pretty(
            original_content,
            file_path="flows/test_flow/steps/test_step.yaml",
            resource_mappings=resource_mappings,
        )
        self.assertIn("{{fn:process_data}}", pretty_content)
        self.assertIn("{{fn:validate_input}}", pretty_content)

        # Test from_pretty (function names -> IDs)
        restored_content = FlowStep.from_pretty(
            pretty_content,
            file_path="flows/test_flow/steps/test_step.yaml",
            resource_mappings=resource_mappings,
        )
        self.assertEqual(restored_content, original_content)

    def test_child_step_with_colon_in_name(self):
        """Test that flow step names with colons are properly quoted in YAML."""
        original_content = """step_type: default_step
name: Test Step
prompt: What would you like to do?
conditions:
  - name: has_option
    condition_type: step_condition
    description: User selected option
    required_entities: []
    child_step: step-2
"""

        resource_mappings = [
            ResourceMapping(
                resource_id="flow-colon_step-2",
                resource_name="Step: Next",
                resource_type=FlowStep,
                file_path="flows/test_flow_main/steps/next_step.yaml",
                resource_prefix=None,
                flow_name="Test Flow: Main",
                flow_id="flow-colon",
            ),
            ResourceMapping(
                resource_id="entity-123",
                resource_name="Customer: Name",
                resource_type=Entity,
                file_path="entities/customer_name.yaml",
                resource_prefix="entity",
                flow_name=None,
            ),
        ]

        # Test make_pretty (step ID -> name with colon)
        pretty_content = FlowStep.make_pretty(
            original_content,
            file_path="flows/test_flow_main/steps/test_step.yaml",
            resource_mappings=resource_mappings,
        )
        # YAML should properly quote the value with colon
        yaml_dict = yaml.safe_load(pretty_content)
        self.assertEqual(yaml_dict["conditions"][0]["child_step"], "Step: Next")
        # Verify it's valid YAML that can be parsed
        self.assertIsNotNone(yaml_dict)

        # Test from_pretty (step name with colon -> ID)
        restored_content = FlowStep.from_pretty(
            pretty_content,
            file_path="flows/test_flow_main/steps/test_step.yaml",
            resource_mappings=resource_mappings,
        )
        restored_yaml = yaml.safe_load(restored_content)
        self.assertEqual(restored_yaml["conditions"][0]["child_step"], "step-2")

    def test_validate_flow_step(self):
        """Test validation of flow step."""
        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            )
        ]
        self.assertIsNone(TEST_FLOW_STEP.validate(resource_mappings=resource_mappings))

        # An empty prompt is valid
        for prompt in (None, "", "   "):
            with self.subTest(prompt=prompt):
                empty_prompt_step = FlowStep(
                    resource_id="flow-123_step-1",
                    step_id="step-1",
                    name="Test Step",
                    flow_id="flow-123",
                    flow_name="Test Flow",
                    step_type=StepType.ADVANCED_STEP,
                    conditions=[],
                    prompt=prompt,
                    position={"x": 0.0, "y": 0.0},
                )
                self.assertIsNone(empty_prompt_step.validate(resource_mappings=resource_mappings))

        # Test with missing flow config
        invalid_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="missing-flow",
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            conditions=[],
            prompt="Test prompt",
            position={"x": 0.0, "y": 0.0},
        )
        with self.assertRaises(ValueError) as cm:
            invalid_step.validate(resource_mappings=resource_mappings)
        self.assertIn("Flow config not found.", str(cm.exception))

        # Test default step cannot reference functions
        default_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            conditions=[],
            prompt="Use {{fn:func-123}}",
            position={"x": 0.0, "y": 0.0},
        )
        with self.assertRaises(ValueError) as cm:
            default_step.validate(resource_mappings=resource_mappings)
        self.assertIn("Default steps cannot reference functions.", str(cm.exception))

        # Test with invalid extracted entities
        invalid_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            conditions=[],
            prompt="Hello, how can I help you?",
            position={"x": 0.0, "y": 0.0},
            extracted_entities=["customer_name"],
        )
        with self.assertRaises(ValueError) as cm:
            invalid_step.validate(resource_mappings=resource_mappings)
        self.assertIn("Requested entity 'customer_name' not found.", str(cm.exception))

    def test_flow_step_name_must_match_pattern(self):
        """Test flow step name must match allowed pattern (letters, numbers, _ & , / . -)."""
        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            )
        ]
        for valid_name in ("Test Step", "Step_1", "Step & 2", "Step 1, 2", "a/b", "v1.0", "café"):
            step = FlowStep(
                resource_id="flow-123_step-1",
                step_id="step-1",
                name=valid_name,
                flow_id="flow-123",
                flow_name="Test Flow",
                step_type=StepType.ADVANCED_STEP,
                conditions=[],
                prompt="Prompt",
                position={"x": 0.0, "y": 0.0},
            )
            step.validate(resource_mappings=resource_mappings)

        for invalid_name in ("Step#1", "Step@2", "Step\n", "Step(two)"):
            step = FlowStep(
                resource_id="flow-123_step-1",
                step_id="step-1",
                name=invalid_name,
                flow_id="flow-123",
                flow_name="Test Flow",
                step_type=StepType.ADVANCED_STEP,
                conditions=[],
                prompt="Prompt",
                position={"x": 0.0, "y": 0.0},
            )
            with self.assertRaises(ValueError) as cm:
                step.validate(resource_mappings=resource_mappings)
            self.assertIn("Name must contain only", str(cm.exception))

    def test_validate_conditions(self):
        """Test validation of flow step conditions."""
        # Create resource mappings with correct format (flow_name_step_id)
        resource_mappings_with_correct_format = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
            ResourceMapping(
                resource_id="flow-123_step-2",  # Format: flow_id_step_id
                resource_name="Step 2",
                resource_type=FlowStep,
                file_path="flows/test_flow/steps/step_2.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
        ]

        # Test with valid condition
        # child_step should match the step_id part after removing flow_id prefix from resource_id
        valid_condition = Condition(
            resource_id="cond-1",
            name="Valid Condition",
            description="A valid condition",
            condition_type=ConditionType.STEP,
            child_step="step-2",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=[],
            position={"x": 0.0, "y": 0.0},
        )
        self.assertIsNone(
            valid_condition.validate(resource_mappings=resource_mappings_with_correct_format)
        )

        # Test with empty name
        invalid_condition = Condition(
            resource_id="cond-2",
            name="",
            description="Invalid condition",
            condition_type=ConditionType.STEP,
            child_step="step-2",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=[],
            position={"x": 0.0, "y": 0.0},
        )
        with self.assertRaises(ValueError) as cm:
            invalid_condition.validate(resource_mappings=resource_mappings_with_correct_format)
        self.assertIn("Condition name cannot be empty.", str(cm.exception))

        # Test with missing child step
        invalid_condition = Condition(
            resource_id="cond-3",
            name="Invalid Condition",
            description="Missing child step",
            condition_type=ConditionType.STEP,
            child_step="missing-step",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=[],
            position={"x": 0.0, "y": 0.0},
        )
        with self.assertRaises(ValueError) as cm:
            invalid_condition.validate(resource_mappings=resource_mappings_with_correct_format)
        self.assertIn("Step 'missing-step' not found", str(cm.exception))

        # Test exit flow condition (no child step required)
        exit_condition = Condition(
            resource_id="cond-4",
            name="Exit Flow",
            description="Exit the flow",
            condition_type=ConditionType.EXIT_FLOW,
            child_step="",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=[],
            position={"x": 0.0, "y": 0.0},
        )
        self.assertIsNone(
            exit_condition.validate(resource_mappings=resource_mappings_with_correct_format)
        )

        # Test with missing required entities
        resource_mappings_with_entities = resource_mappings_with_correct_format + [
            ResourceMapping(
                resource_id="entity-1",
                resource_name="Entity 1",
                resource_type=Entity,
                file_path="entities/entity_1.yaml",
                resource_prefix=None,
                flow_name=None,
            ),
        ]
        condition_with_missing_entities = Condition(
            resource_id="cond-5",
            name="Condition with Missing Entities",
            description="A condition with missing required entities",
            condition_type=ConditionType.STEP,
            child_step="step-2",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=["entity-1", "entity-2"],  # entity-2 is missing
            position={"x": 0.0, "y": 0.0},
        )
        with self.assertRaises(ValueError) as cm:
            condition_with_missing_entities.validate(
                resource_mappings=resource_mappings_with_entities
            )
        self.assertIn("Required entities not found: {'entity-2'}", str(cm.exception))

        # Test with all required entities present
        resource_mappings_with_all_entities = resource_mappings_with_correct_format + [
            ResourceMapping(
                resource_id="entity-1",
                resource_name="Entity 1",
                resource_type=Entity,
                file_path="entities/entity_1.yaml",
                resource_prefix=None,
                flow_name=None,
            ),
            ResourceMapping(
                resource_id="entity-2",
                resource_name="Entity 2",
                resource_type=Entity,
                file_path="entities/entity_2.yaml",
                resource_prefix=None,
                flow_name=None,
            ),
        ]
        condition_with_all_entities = Condition(
            resource_id="cond-6",
            name="Condition with All Entities",
            description="A condition with all required entities present",
            condition_type=ConditionType.STEP,
            child_step="step-2",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=["entity-1", "entity-2"],
            position={"x": 0.0, "y": 0.0},
        )
        self.assertIsNone(
            condition_with_all_entities.validate(
                resource_mappings=resource_mappings_with_all_entities
            )
        )

    FLOW_CONFIG_MAPPING = ResourceMapping(
        resource_id="flow-123",
        resource_name="Test Flow",
        resource_type=FlowConfig,
        file_path="flows/test_flow/flow_config.yaml",
        resource_prefix=None,
        flow_name="Test Flow",
        flow_id="flow-123",
    )

    @staticmethod
    def _default_step_with_conditions(*condition_names: str) -> FlowStep:
        """Build a default step with one exit-flow condition per name."""
        return FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            conditions=[
                Condition(
                    resource_id=f"cond-{index}",
                    name=condition_name,
                    condition_type=ConditionType.EXIT_FLOW,
                    step_id="step-1",
                    flow_id="flow-123",
                )
                for index, condition_name in enumerate(condition_names)
            ],
            prompt="Hello, how can I help you?",
        )

    def test_validate_condition_name_at_length_limit_passes(self):
        """A 50-character condition name validates, ignoring surrounding whitespace."""
        step = self._default_step_with_conditions(f"  {'a' * 50}  ")

        self.assertIsNone(step.validate(resource_mappings=[self.FLOW_CONFIG_MAPPING]))

    def test_validate_condition_name_outside_length_limit_raises(self):
        """Whitespace-only names and names over 50 characters are rejected."""
        cases = {
            "   ": "Condition name cannot be empty.",
            "a" * 51: "Condition name cannot be longer than 50 characters.",
        }
        for condition_name, expected_error in cases.items():
            with self.subTest(condition_name=condition_name):
                step = self._default_step_with_conditions(condition_name)

                with self.assertRaises(ValueError) as cm:
                    step.validate(resource_mappings=[self.FLOW_CONFIG_MAPPING])

                self.assertIn(expected_error, str(cm.exception))

    def test_validate_distinct_condition_names_passes(self):
        """Condition names that differ, even only by case, validate."""
        step = self._default_step_with_conditions("yes", "Yes", "no")

        self.assertIsNone(step.validate(resource_mappings=[self.FLOW_CONFIG_MAPPING]))

    def test_validate_duplicate_condition_names_raises(self):
        """Two conditions in a step with the same trimmed name are rejected."""
        step = self._default_step_with_conditions("yes", " yes ", "no")

        with self.assertRaises(ValueError) as cm:
            step.validate(resource_mappings=[self.FLOW_CONFIG_MAPPING])

        self.assertEqual(
            str(cm.exception),
            "Condition names must be unique within a step. Duplicates: ['yes']",
        )

    def _step_condition_to(self, child_step: str) -> Condition:
        """Build a step condition in flow-123 pointing at the given step id."""
        return Condition(
            resource_id="cond-1",
            name="Next",
            condition_type=ConditionType.STEP,
            child_step=child_step,
            step_id="step-1",
            flow_id="flow-123",
        )

    def _step_mappings_in_two_flows(self) -> list[ResourceMapping]:
        """Mappings for step-2 in flow-123 and step-9 in flow-456."""
        return [
            ResourceMapping(
                resource_id=f"{flow_id}_{step_id}",
                resource_name=step_id,
                resource_type=FlowStep,
                file_path=f"flows/{flow_id}/steps/{step_id}.yaml",
                resource_prefix=None,
                flow_name=flow_id,
                flow_id=flow_id,
            )
            for flow_id, step_id in (("flow-123", "step-2"), ("flow-456", "step-9"))
        ]

    def test_validate_condition_child_step_in_same_flow_passes(self):
        """A condition pointing at a step in its own flow validates."""
        condition = self._step_condition_to("step-2")

        self.assertIsNone(condition.validate(resource_mappings=self._step_mappings_in_two_flows()))

    def test_validate_condition_child_step_in_other_flow_raises(self):
        """A condition pointing at another flow's step is rejected."""
        condition = self._step_condition_to("step-9")

        with self.assertRaises(ValueError) as cm:
            condition.validate(resource_mappings=self._step_mappings_in_two_flows())

        self.assertEqual(str(cm.exception), "Step 'step-9' not found in this flow")

    def test_get_new_updated_deleted_subresources(self):
        """Test get_new_updated_deleted_subresources for flow step.

        Advanced steps only check settings (updates only).
        Default steps only check conditions (new/updated/deleted).
        """
        # ===== ADVANCED STEP TESTS (settings only, updates only) =====

        # Test Advanced step with no old resource: settings differ from the empty
        # baseline, so they are pushed as a single update alongside the step create.
        new, updated, deleted = TEST_FLOW_STEP.get_new_updated_deleted_subresources(
            old_resource=None
        )
        self.assertEqual(len(new), 0)
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0].command_type, "flow_settings")
        self.assertEqual(len(deleted), 0)

        # Test Advanced step with same resource (no changes)
        new, updated, deleted = TEST_FLOW_STEP.get_new_updated_deleted_subresources(
            old_resource=TEST_FLOW_STEP
        )
        self.assertEqual(len(new), 0)
        self.assertEqual(len(updated), 0)  # Settings unchanged
        self.assertEqual(len(deleted), 0)

        # Test Advanced step with no settings at all: nothing to push
        step_no_settings = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            conditions=[],
            prompt="Test prompt",
            position={"x": 0.0, "y": 0.0},
        )
        new, updated, deleted = step_no_settings.get_new_updated_deleted_subresources(
            old_resource=None
        )
        self.assertEqual(len(new), 0)
        self.assertEqual(len(updated), 0)
        self.assertEqual(len(deleted), 0)

        # Test Advanced step: ASR biasing changed (update)
        new_asr = ASRBiasing(
            alphanumeric=True,
            name_spelling=False,
            numeric=True,
            party_size=False,
            precise_date=False,
            relative_date=False,
            single_number=False,
            time=False,
            yes_no=False,
            address=False,
            custom_keywords=["keyword1"],
            is_enabled=True,
        )
        new_dtmf = DTMFConfig(
            is_enabled=True,
            inter_digit_timeout=5,
            max_digits=4,
            end_key="#",
            collect_while_agent_speaking=False,
            is_pii=False,
        )

        def advanced_step_with(**settings_kwargs) -> FlowStep:
            return FlowStep(
                resource_id="flow-123_step-1",
                step_id="step-1",
                name="Test Step",
                flow_id="flow-123",
                flow_name="Test Flow",
                step_type=StepType.ADVANCED_STEP,
                settings=FlowSettings(step_id="step-1", flow_id="flow-123", **settings_kwargs),
                conditions=[],
                prompt="Test prompt",
                position={"x": 0.0, "y": 0.0},
            )

        # Every settings change collapses into a single flow_settings update, because
        # the platform takes the whole block in one update_step_settings command.
        for description, step in [
            ("ASR biasing changed", advanced_step_with(asr_biasing=new_asr)),
            ("DTMF changed", advanced_step_with(dtmf=new_dtmf)),
            ("both changed", advanced_step_with(asr_biasing=new_asr, dtmf=new_dtmf)),
            # Deleting the blocks reads as disabled, which still differs from the
            # enabled originals and must go out as a settings update.
            ("both deleted", advanced_step_with()),
        ]:
            with self.subTest(description):
                new, updated, deleted = step.get_new_updated_deleted_subresources(
                    old_resource=TEST_FLOW_STEP
                )
                self.assertEqual(len(new), 0)
                self.assertEqual(len(updated), 1)
                self.assertEqual(updated[0].command_type, "flow_settings")
                self.assertEqual(updated[0].update_command_type, "update_step_settings")
                self.assertEqual(updated[0].resource_id, "flow-123_step-1_settings")
                self.assertEqual(len(deleted), 0)

        self.assertEqual(advanced_step_with(dtmf=new_dtmf).settings.dtmf.max_digits, 4)
        self.assertEqual(len(deleted), 0)

        # ===== DEFAULT STEP TESTS (Conditions only, new/updated/deleted) =====

        # Test Default step with no old resource
        default_step_empty = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            conditions=[],
            prompt="Test prompt",
            position={"x": 0.0, "y": 0.0},
        )

        new, updated, deleted = default_step_empty.get_new_updated_deleted_subresources(
            old_resource=None
        )
        self.assertEqual(len(new), 0)
        self.assertEqual(len(updated), 0)
        self.assertEqual(len(deleted), 0)

        # Test Default step: New condition
        new_condition = Condition(
            resource_id="cond-1",
            name="New Condition",
            description="A new condition",
            condition_type=ConditionType.STEP,
            child_step="step-2",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=[],
            position={"x": 0.0, "y": 0.0},
        )

        step_with_condition = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            conditions=[new_condition],
            prompt="Test prompt",
            position={"x": 0.0, "y": 0.0},
        )

        new, updated, deleted = step_with_condition.get_new_updated_deleted_subresources(
            old_resource=default_step_empty
        )
        self.assertEqual(len(new), 1)  # New condition
        self.assertEqual(new[0].resource_id, "cond-1")
        self.assertEqual(new[0].command_type, "no_code_condition")
        self.assertEqual(len(updated), 0)
        self.assertEqual(len(deleted), 0)

        # Test Default step: Updated condition
        updated_condition = Condition(
            resource_id="cond-1",
            name="Updated Condition",
            description="An updated condition",
            condition_type=ConditionType.STEP,
            child_step="step-3",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=["entity-1"],
            position={"x": 1.0, "y": 1.0},
        )

        step_with_updated_condition = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            conditions=[updated_condition],
            prompt="Test prompt",
            position={"x": 0.0, "y": 0.0},
        )

        new, updated, deleted = step_with_updated_condition.get_new_updated_deleted_subresources(
            old_resource=step_with_condition
        )
        self.assertEqual(len(new), 0)
        self.assertEqual(len(updated), 1)  # Condition updated
        self.assertEqual(updated[0].resource_id, "cond-1")
        self.assertEqual(updated[0].name, "Updated Condition")
        self.assertEqual(updated[0].child_step, "step-3")
        self.assertEqual(len(deleted), 0)

        # Test Default step: Deleted condition
        new, updated, deleted = default_step_empty.get_new_updated_deleted_subresources(
            old_resource=step_with_condition
        )
        self.assertEqual(len(new), 0)
        self.assertEqual(len(updated), 0)
        self.assertEqual(len(deleted), 1)  # Condition deleted
        self.assertEqual(deleted[0].resource_id, "cond-1")

        # Test Default step: Multiple conditions (new, updated, deleted)
        condition_1 = Condition(
            resource_id="cond-1",
            name="Condition 1",
            description="Condition 1",
            condition_type=ConditionType.STEP,
            child_step="step-2",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=[],
            position={"x": 0.0, "y": 0.0},
        )
        condition_2 = Condition(
            resource_id="cond-2",
            name="Condition 2",
            description="Condition 2",
            condition_type=ConditionType.STEP,
            child_step="step-3",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=[],
            position={"x": 1.0, "y": 0.0},
        )
        condition_3 = Condition(
            resource_id="cond-3",
            name="Condition 3",
            description="Condition 3",
            condition_type=ConditionType.STEP,
            child_step="step-4",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=[],
            position={"x": 2.0, "y": 0.0},
        )

        old_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            conditions=[condition_1, condition_2, condition_3],
            prompt="Test prompt",
            position={"x": 0.0, "y": 0.0},
        )

        # Updated condition_1, keep condition_2, delete condition_3, add condition_4
        updated_condition_1 = Condition(
            resource_id="cond-1",
            name="Updated Condition 1",
            description="Updated Condition 1",
            condition_type=ConditionType.STEP,
            child_step="step-5",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=["entity-1"],
            position={"x": 0.0, "y": 1.0},
        )
        condition_4 = Condition(
            resource_id="cond-4",
            name="Condition 4",
            description="Condition 4",
            condition_type=ConditionType.STEP,
            child_step="step-6",
            step_id="step-1",
            flow_id="flow-123",
            required_entities=[],
            position={"x": 3.0, "y": 0.0},
        )

        new_step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            conditions=[updated_condition_1, condition_2, condition_4],
            prompt="Test prompt",
            position={"x": 0.0, "y": 0.0},
        )

        new, updated, deleted = new_step.get_new_updated_deleted_subresources(old_resource=old_step)
        self.assertEqual(len(new), 1)  # condition_4 is new
        self.assertEqual(new[0].resource_id, "cond-4")
        self.assertEqual(len(updated), 1)  # condition_1 is updated
        self.assertEqual(updated[0].resource_id, "cond-1")
        self.assertEqual(updated[0].name, "Updated Condition 1")
        self.assertEqual(len(deleted), 1)  # condition_3 is deleted
        self.assertEqual(deleted[0].resource_id, "cond-3")

    def test_empty_prompt_round_trips(self):
        """A step pulled with an empty prompt reads back from YAML unchanged."""
        for step_type in ("advanced_step", "default_step"):
            with self.subTest(step_type=step_type):
                pulled = FlowStep.from_projection(
                    {
                        "flows": {
                            "flows": {
                                "entities": {
                                    "FLOW-1": {
                                        "name": "Booking",
                                        "steps": {
                                            "entities": {
                                                "STEP-A": {
                                                    "name": "greet",
                                                    "type": step_type,
                                                    "prompt": "",
                                                    "conditions": [],
                                                }
                                            }
                                        },
                                    }
                                }
                            }
                        }
                    }
                )["FLOW-1_STEP-A"]

                yaml_dict = resource_utils.load_yaml(
                    resource_utils.dump_yaml(pulled.to_yaml_dict())
                )
                read_back = FlowStep.from_yaml_dict(
                    yaml_dict,
                    resource_id="FLOW-1_STEP-A",
                    file_name="greet",
                    flow_id="FLOW-1",
                    flow_name="Booking",
                )

                self.assertEqual(yaml_dict["prompt"], "")
                self.assertEqual(read_back.prompt, "")
                self.assertEqual(read_back.to_yaml_dict(), pulled.to_yaml_dict())

    def test_read_local_resource_advanced_step(self):
        """Test reading a flow step from a YAML file with ASR and DTMF."""
        test_file_pretty_content = """step_type: advanced_step
name: Test Step
prompt: Hello, how can I help you?
asr_biasing:
  is_enabled: true
  alphanumeric: true
  name_spelling: false
  numeric: true
  custom_keywords:
    - keyword1
    - keyword2
dtmf_config:
  is_enabled: true
  inter_digit_timeout: 5
  max_digits: 4
  end_key: "#"
  collect_while_agent_speaking: false
  is_pii: false
"""

        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            )
        ]

        with mock_read_from_file(test_file_pretty_content):
            result = FlowStep.read_local_resource(
                file_path="flows/test_flow/steps/test_step.yaml",
                resource_id="flow-123_step-1",
                resource_name="test_step",
                resource_mappings=resource_mappings,
            )

            self.assertEqual(result.resource_id, "flow-123_step-1")
            self.assertEqual(result.name, "Test Step")
            self.assertEqual(result.flow_id, "flow-123")
            self.assertEqual(result.flow_name, "Test Flow")
            self.assertEqual(result.step_type, StepType.ADVANCED_STEP)
            self.assertEqual(result.prompt, "Hello, how can I help you?")
            # Verify ASR biasing
            self.assertIsNotNone(result.settings.asr_biasing)
            self.assertEqual(result.settings.asr_biasing.is_enabled, True)
            self.assertEqual(result.settings.asr_biasing.alphanumeric, True)
            self.assertEqual(result.settings.asr_biasing.custom_keywords, ["keyword1", "keyword2"])
            # Verify DTMF config
            self.assertIsNotNone(result.settings.dtmf)
            self.assertEqual(result.settings.dtmf.is_enabled, True)
            self.assertEqual(result.settings.dtmf.max_digits, 4)
            self.assertEqual(result.settings.dtmf.end_key, "#")

    def test_read_local_resource_default_step(self):
        """Test reading a flow step with conditions."""
        test_file_pretty_content = """step_type: default_step
name: Test Step
prompt: Please select an option
conditions:
  - name: Option 1
    condition_type: step_condition
    description: Go to step 2
    child_step: Step 2
    required_entities: []
"""

        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
            ResourceMapping(
                resource_id="flow-123_step-2",
                resource_name="Step 2",
                resource_type=FlowStep,
                file_path="flows/test_flow/steps/step_2.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
        ]

        # Mock the child step file to avoid recursion
        step_2_content = """step_type: advanced_step
name: Step 2
prompt: This is step 2
"""
        file_content_map = {
            "flows/test_flow/steps/test_step.yaml": test_file_pretty_content,
            "flows/test_flow/steps/step_2.yaml": step_2_content,
        }

        with mock_read_from_file(file_content_map):
            result = FlowStep.read_local_resource(
                file_path="flows/test_flow/steps/test_step.yaml",
                resource_id="flow-123_step-1",
                resource_name="test_step",
                resource_mappings=resource_mappings,
            )

            self.assertEqual(result.resource_id, "flow-123_step-1")
            self.assertEqual(len(result.conditions), 1)
            self.assertEqual(result.conditions[0].name, "Option 1")
            self.assertEqual(result.conditions[0].child_step, "step-2")
            self.assertEqual(result.conditions[0].condition_type, ConditionType.STEP)

    def test_read_local_resource_conditions(self):
        """Test reading a flow step with multiple condition types."""
        test_file_pretty_content = """step_type: default_step
name: Test Step
prompt: Please select an option
conditions:
  - name: Go to Advanced Step
    condition_type: step_condition
    description: Navigate to an advanced step
    child_step: Advanced Step
    required_entities: []
  - name: Go to Default Step
    condition_type: step_condition
    description: Navigate to a default step
    child_step: Default Step
    required_entities: [entity-1]
  - name: Go to Function Step
    condition_type: step_condition
    description: Navigate to a function step
    child_step: function_step
    required_entities: []
  - name: Exit Flow
    condition_type: exit_flow_condition
    description: Exit the flow
    required_entities: []
"""

        # Create known conditions with specific resource IDs
        # Note: Both step_condition types map to "step_condition" in YAML
        # The actual type (STEP vs NO_CODE_STEP) is determined by child_step_type
        known_conditions = [
            Condition(
                resource_id="cond-advanced-123",
                name="Go to Advanced Step",
                description="Navigate to an advanced step",
                condition_type=ConditionType.STEP,  # Routes to Advanced Step
                child_step="advanced-step-1",
                step_id="step-1",
                flow_id="flow-123",
                required_entities=[],
                position={"x": 0.0, "y": 0.0},
            ),
            Condition(
                resource_id="cond-default-456",
                name="Go to Default Step",
                description="Navigate to a default step",
                condition_type=ConditionType.NO_CODE_STEP,  # Routes to Default Step
                child_step="default-step-1",
                step_id="step-1",
                flow_id="flow-123",
                required_entities=["entity-1"],
                position={"x": 1.0, "y": 0.0},
            ),
            Condition(
                resource_id="cond-exit-789",
                name="Exit Flow",
                description="Exit the flow",
                condition_type=ConditionType.EXIT_FLOW,
                child_step="",
                step_id="step-1",
                flow_id="flow-123",
                required_entities=[],
                position={"x": 2.0, "y": 0.0},
                exit_flow_position={"x": 10.0, "y": 10.0},
            ),
            Condition(
                resource_id="cond-function-step-123",
                name="Go to Function Step",
                description="Navigate to a function step",
                condition_type=ConditionType.FUNCTION_STEP,
                child_step="function-step-1",
                step_id="step-1",
                flow_id="flow-123",
            ),
        ]

        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
            ResourceMapping(
                resource_id="flow-123_advanced-step-1",
                resource_name="Advanced Step",
                resource_type=FlowStep,
                file_path="flows/test_flow/steps/advanced_step.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
            ResourceMapping(
                resource_id="flow-123_default-step-1",
                resource_name="Default Step",
                resource_type=FlowStep,
                file_path="flows/test_flow/steps/default_step.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
            ResourceMapping(
                resource_id="flow-123_function-step-1",
                resource_name="function_step",
                resource_type=FunctionStep,
                file_path="flows/test_flow/function_steps/function_step.py",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            ),
        ]

        # Mock files for child steps so their step_type can be determined
        advanced_step_content = """step_type: advanced_step
name: Advanced Step
prompt: This is an advanced step
"""
        default_step_content = """step_type: default_step
name: Default Step
prompt: This is a default step
"""

        file_content_map = {
            "flows/test_flow/steps/test_step.yaml": test_file_pretty_content,
            "flows/test_flow/steps/advanced_step.yaml": advanced_step_content,
            "flows/test_flow/steps/default_step.yaml": default_step_content,
        }

        with mock_read_from_file(file_content_map):
            result = FlowStep.read_local_resource(
                file_path="flows/test_flow/steps/test_step.yaml",
                resource_id="flow-123_step-1",
                resource_name="test_step",
                resource_mappings=resource_mappings,
                known_conditions=known_conditions,
            )

            self.assertEqual(result.resource_id, "flow-123_step-1")
            self.assertEqual(len(result.conditions), 4)

            condition_by_resource_id = {c.resource_id: c for c in result.conditions}

            # Verify step condition that routes to Advanced Step
            # When child_step is an Advanced Step, condition_type becomes STEP
            advanced_cond = condition_by_resource_id["cond-advanced-123"]
            self.assertEqual(advanced_cond.resource_id, "cond-advanced-123")
            self.assertEqual(advanced_cond.name, "Go to Advanced Step")
            self.assertEqual(advanced_cond.condition_type, ConditionType.STEP)
            self.assertEqual(advanced_cond.child_step, "advanced-step-1")
            self.assertEqual(advanced_cond.description, "Navigate to an advanced step")
            self.assertEqual(advanced_cond.required_entities, [])

            # Verify step condition that routes to Default Step
            # When child_step is a Default Step, condition_type becomes NO_CODE_STEP
            default_cond = condition_by_resource_id["cond-default-456"]
            self.assertEqual(default_cond.resource_id, "cond-default-456")
            self.assertEqual(default_cond.name, "Go to Default Step")
            self.assertEqual(default_cond.condition_type, ConditionType.NO_CODE_STEP)
            self.assertEqual(default_cond.child_step, "default-step-1")
            self.assertEqual(default_cond.required_entities, ["entity-1"])
            self.assertEqual(default_cond.description, "Navigate to a default step")

            # Verify function step condition
            function_step_cond = condition_by_resource_id["cond-function-step-123"]
            self.assertEqual(function_step_cond.resource_id, "cond-function-step-123")
            self.assertEqual(function_step_cond.name, "Go to Function Step")
            self.assertEqual(function_step_cond.condition_type, ConditionType.FUNCTION_STEP)
            self.assertEqual(function_step_cond.child_step, "function-step-1")
            self.assertEqual(function_step_cond.required_entities, [])
            self.assertEqual(function_step_cond.description, "Navigate to a function step")

            # Verify exit flow condition
            # Exit flow condition name doesn't contain step names, so it matches known_condition
            exit_cond = condition_by_resource_id["cond-exit-789"]
            self.assertEqual(exit_cond.resource_id, "cond-exit-789")
            self.assertEqual(exit_cond.name, "Exit Flow")
            self.assertEqual(exit_cond.condition_type, ConditionType.EXIT_FLOW)
            self.assertEqual(exit_cond.exit_flow_position, {"x": 10.0, "y": 10.0})
            self.assertEqual(exit_cond.description, "Exit the flow")

    def test_to_yaml_dict_sorts_extracted_entities(self):
        """Extracted entities should be sorted alphabetically in YAML output."""
        step = FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.DEFAULT_STEP,
            conditions=[],
            extracted_entities=["zebra", "apple", "mango"],
            prompt="Extract some entities.",
            position={"x": 0.0, "y": 0.0},
        )

        result = step.to_yaml_dict()

        self.assertEqual(result["extracted_entities"], ["apple", "mango", "zebra"])


class FlowStepModelNamesTest(unittest.TestCase):
    """Step ASR and LLM overrides are written by model name when the library knows them."""

    FILE_PATH = os.path.join("flows", "test_flow", "steps", "test_step.yaml")

    def setUp(self):
        self.library = make_library()

    def _step(self, asr: ASRConfig = None, llm: LLMConfig = None) -> FlowStep:
        return FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="test_flow",
            step_type=StepType.ADVANCED_STEP,
            settings=FlowSettings(flow_id="flow-123", step_id="step-1", asr=asr, llm=llm),
            conditions=[],
            prompt="Hello",
            position={"x": 0.0, "y": 0.0},
        )

    def _pretty(self, step: FlowStep, library=None) -> dict:
        return yaml.safe_load(step.to_pretty(resource_mappings=[], library=library))

    def _read(self, raw: str, library=None) -> FlowStep:
        with mock_read_from_file(raw):
            return FlowStep.read_local_resource(
                file_path=self.FILE_PATH,
                resource_id="flow-123_step-1",
                resource_name="Test Step",
                resource_mappings=[],
                library=library,
            )

    def test_asr_override_is_written_by_name(self):
        """A known provider and model pair is written as the model's name alone."""
        step = self._step(asr=ASRConfig(provider="deepgram", model="nova-3"))

        self.assertEqual(self._pretty(step, self.library)["asr"], {"name": "Deepgram Nova 3"})

    def test_llm_override_is_written_by_name(self):
        """A known provider model ID is written as `name`, keeping reasoning effort."""
        step = self._step(
            llm=LLMConfig(provider_model_id="polywhirl-3-5", reasoning_effort=ReasoningEffort.HIGH)
        )

        self.assertEqual(
            self._pretty(step, self.library)["llm"],
            {"name": "PolyAI Raven 3.5", "reasoning_effort": "high"},
        )

    def test_unknown_models_are_written_as_stored(self):
        """Values missing from the library keep their raw IDs."""
        step = self._step(
            asr=ASRConfig(provider="deepgram", model="nova-9"),
            llm=LLMConfig(provider_model_id="custom-model"),
        )
        pretty = self._pretty(step, self.library)

        self.assertEqual(pretty["asr"], {"provider": "deepgram", "model": "nova-9"})
        self.assertEqual(pretty["llm"]["provider_model_id"], "custom-model")

    def test_models_sharing_a_name_are_written_as_ids(self):
        """When two models have the same name, the IDs are written so the push can't pick
        the wrong one."""
        library = make_library()
        library.asr_models.append(
            dataclasses.replace(library.asr_models[0], model="nova-3-medical")
        )
        library.llm_models.append(
            dataclasses.replace(library.llm_models[0], provider_model_id="other")
        )
        step = self._step(
            asr=ASRConfig(provider="deepgram", model="nova-3"),
            llm=LLMConfig(provider_model_id="polywhirl-3-5"),
        )
        pretty = self._pretty(step, library)

        self.assertEqual(pretty["asr"], {"provider": "deepgram", "model": "nova-3"})
        self.assertEqual(pretty["llm"]["provider_model_id"], "polywhirl-3-5")
        self.assertNotIn("name", pretty["llm"])

    def test_without_a_library_ids_are_written(self):
        """With no library, overrides are written exactly as before."""
        step = self._step(
            asr=ASRConfig(provider="deepgram", model="nova-3"),
            llm=LLMConfig(provider_model_id="polywhirl-3-5"),
        )
        pretty = self._pretty(step)

        self.assertEqual(pretty["asr"], {"provider": "deepgram", "model": "nova-3"})
        self.assertEqual(pretty["llm"]["provider_model_id"], "polywhirl-3-5")

    def test_names_are_read_back_as_ids(self):
        """Reading a file written by name resolves each name to the platform's IDs."""
        step = self._read(
            "step_type: advanced_step\nname: Test Step\nprompt: Hello\n"
            "asr:\n  name: Deepgram Nova 3\n"
            "llm:\n  name: PolyAI Raven 3.5\n  reasoning_effort: high\n",
            library=self.library,
        )

        self.assertEqual(step.settings.asr, ASRConfig(provider="deepgram", model="nova-3"))
        self.assertEqual(step.settings.llm.provider_model_id, "polywhirl-3-5")
        self.assertEqual(step.settings.llm.reasoning_effort, ReasoningEffort.HIGH)

    def test_llm_model_is_written_before_other_settings(self):
        """In the written file, the model name comes before reasoning_effort."""
        step = self._step(
            llm=LLMConfig(provider_model_id="polywhirl-3-5", reasoning_effort=ReasoningEffort.HIGH)
        )

        self.assertEqual(
            list(self._pretty(step, self.library)["llm"]), ["name", "reasoning_effort"]
        )

    def test_partial_asr_override_with_only_a_model_is_still_read(self):
        """An override that sets only the ASR model isn't mistaken for a name."""
        step = self._read(
            "step_type: advanced_step\nname: Test Step\nprompt: Hello\nasr:\n  model: nova-3\n",
            library=self.library,
        )

        self.assertEqual(step.settings.asr, ASRConfig(provider=None, model="nova-3"))

    def test_unresolved_names_are_kept_and_written_back(self):
        """A name the library doesn't know is read into the override and written back as is."""
        raw = (
            "step_type: advanced_step\nname: Test Step\nprompt: Hello\n"
            "asr:\n  name: Typo ASR\n"
            "llm:\n  name: Typo LLM\n"
        )
        step = self._read(raw, library=self.library)

        self.assertEqual(step.settings.asr.name, "Typo ASR")
        self.assertEqual(step.settings.llm.name, "Typo LLM")
        pretty = self._pretty(step, self.library)
        self.assertEqual(pretty["asr"], {"name": "Typo ASR"})
        self.assertEqual(pretty["llm"]["name"], "Typo LLM")

    def test_names_without_a_library_are_kept(self):
        """With no library, names stay as names for validate to report."""
        step = self._read(
            "step_type: advanced_step\nname: Test Step\nprompt: Hello\n"
            "asr:\n  name: Deepgram Nova 3\nllm:\n  name: PolyAI Raven 3.5\n"
        )

        self.assertEqual(step.settings.asr, ASRConfig(name="Deepgram Nova 3"))
        self.assertEqual(step.settings.llm.name, "PolyAI Raven 3.5")
        self.assertIsNone(step.settings.llm.provider_model_id)

    def test_ids_are_still_read(self):
        """A file that still holds raw IDs reads the same with a library loaded."""
        step = self._read(
            "step_type: advanced_step\nname: Test Step\nprompt: Hello\n"
            "asr:\n  provider: deepgram\n  model: nova-3\n"
            "llm:\n  provider_model_id: polywhirl-3-5\n",
            library=self.library,
        )

        self.assertEqual(step.settings.asr, ASRConfig(provider="deepgram", model="nova-3"))
        self.assertEqual(step.settings.llm.provider_model_id, "polywhirl-3-5")

    def test_named_overrides_round_trip(self):
        """Writing by name then reading back gives the same step settings."""
        step = self._step(
            asr=ASRConfig(provider="deepgram", model="nova-3"),
            llm=LLMConfig(provider_model_id="polywhirl-3-5", reasoning_effort=ReasoningEffort.LOW),
        )

        read_back = self._read(
            step.to_pretty(resource_mappings=[], library=self.library), self.library
        )

        self.assertEqual(read_back.settings.asr, step.settings.asr)
        self.assertEqual(read_back.settings.llm, step.settings.llm)


class ModelOverrideValidationTest(unittest.TestCase):
    """Step ASR and LLM overrides are checked against the model library in validate."""

    def setUp(self):
        self.library = make_library()

    def _settings(self, asr: ASRConfig = None, llm: LLMConfig = None) -> FlowSettings:
        return FlowSettings(flow_id="flow-123", step_id="step-1", asr=asr, llm=llm)

    def test_known_models_validate_without_warnings(self):
        """Overrides the library knows pass silently."""
        settings = self._settings(
            asr=ASRConfig(provider="deepgram", model="nova-3"),
            llm=LLMConfig(provider_model_id="polywhirl-3-5"),
        )

        with self.assertNoLogs("poly.resources.flows", level="WARNING"):
            settings.validate(library=self.library)

    def test_unresolved_llm_name_is_an_error(self):
        """A language model name the library doesn't know fails validation."""
        with self.assertRaisesRegex(ValueError, "Unknown language model 'Typo'"):
            LLMConfig(name="Typo").validate(library=self.library)

    def test_llm_name_without_a_library_says_to_refresh_it(self):
        """With no library a name can't become an ID, and the error says why."""
        with self.assertRaisesRegex(ValueError, "no model library is saved.*poly library refresh"):
            LLMConfig(name="PolyAI Raven 3.5").validate()

    def test_llm_name_shared_by_two_models_is_an_error(self):
        """A name more than one model has can't pick one, so validate asks for the ID."""
        library = make_library()
        library.llm_models.append(
            dataclasses.replace(library.llm_models[0], provider_model_id="other")
        )

        with self.assertRaisesRegex(ValueError, "More than one language model.*provider_model_id"):
            LLMConfig(name="PolyAI Raven 3.5").validate(library=library)

    def test_unresolved_llm_name_cannot_become_a_proto(self):
        """A name that never resolved can't be pushed, even with validation skipped."""
        with self.assertRaisesRegex(ValueError, "Use a known model name"):
            LLMConfig(name="PolyAI Raven 3.5").to_proto()

    def test_llm_model_and_provider_model_id_together_is_an_error(self):
        """An override can't give both a name and an ID."""
        with self.assertRaisesRegex(ValueError, "not both"):
            LLMConfig(name="PolyAI Raven 3.5", provider_model_id="polywhirl-3-5").validate(
                library=self.library
            )

    def test_llm_id_missing_from_the_library_only_warns(self):
        """An ID the list doesn't have, such as a deprecated model, warns but validates."""
        with self.assertLogs("poly.library", level="WARNING") as logs:
            LLMConfig(provider_model_id="old-model").validate(library=self.library)

        self.assertIn("old-model", logs.output[0])

    def test_llm_id_without_a_library_validates(self):
        """With no library, a raw ID can't be checked and passes."""
        LLMConfig(provider_model_id="anything").validate()

    def test_unresolved_asr_name_is_an_error(self):
        """An ASR name the library doesn't know fails validation."""
        with self.assertRaisesRegex(ValueError, "Unknown ASR model 'Typo'"):
            ASRConfig(name="Typo").validate(library=self.library)

    def test_asr_name_without_a_library_says_to_refresh_it(self):
        """With no library a name can't become IDs, and the error says why."""
        with self.assertRaisesRegex(ValueError, "no model library is saved.*poly library refresh"):
            ASRConfig(name="Deepgram Nova 3").validate()

    def test_unresolved_asr_name_cannot_become_a_proto(self):
        """A name that never resolved can't be pushed, even with validation skipped."""
        with self.assertRaisesRegex(ValueError, "Use a known model name"):
            ASRConfig(name="Deepgram Nova 3").to_proto()

    def test_resolved_overrides_become_protos(self):
        """Overrides holding IDs convert to protos as before."""
        self.assertEqual(ASRConfig(provider="deepgram", model="nova-3").to_proto().model, "nova-3")
        self.assertEqual(
            LLMConfig(provider_model_id="polywhirl-3-5").to_proto().provider_model_id,
            "polywhirl-3-5",
        )

    def test_asr_name_with_provider_or_model_is_an_error(self):
        """An ASR override can't give both a name and IDs."""
        with self.assertRaisesRegex(ValueError, "not both"):
            ASRConfig(name="Deepgram Nova 3", provider="deepgram").validate(library=self.library)

    def test_asr_pair_missing_from_the_library_only_warns(self):
        """A pair the list doesn't have warns but validates."""
        with self.assertLogs("poly.library", level="WARNING") as logs:
            ASRConfig(provider="deepgram", model="nova-9").validate(library=self.library)

        self.assertIn("nova-9", logs.output[0])

    def test_partial_asr_override_validates_without_warnings(self):
        """An override that sets only the model can't be checked on its own, so it passes."""
        with self.assertNoLogs("poly.resources.flows", level="WARNING"):
            ASRConfig(model="nova-3").validate(library=self.library)

    def test_settings_pass_the_library_to_both_overrides(self):
        """FlowSettings.validate checks each override against the library it's given."""
        with self.assertRaisesRegex(ValueError, "Unknown ASR model"):
            self._settings(asr=ASRConfig(name="Typo")).validate(library=self.library)
        with self.assertRaisesRegex(ValueError, "Unknown language model"):
            self._settings(llm=LLMConfig(name="Typo")).validate(library=self.library)


class AsrModelLibraryTest(unittest.TestCase):
    """asr_model by name, checked against the model library."""

    def setUp(self):
        self.library = make_library()

    def _settings(self, **fields) -> AsrSettings:
        return AsrSettings(resource_id="asr_settings", name="asr_settings", **fields)

    def _voice_llm(self, model_id: str) -> VoiceLLMSettings:
        return VoiceLLMSettings(
            resource_id="voice_llm_settings", name="voice_llm_settings", model_id=model_id
        )

    def test_known_pair_is_written_by_name(self):
        """Pull writes a provider and model the library knows as the model's name."""
        pretty = AsrSettings.to_pretty_dict(
            {"asr_model": {"provider": "deepgram", "model": "nova-3"}}, library=self.library
        )

        self.assertEqual(pretty["asr_model"], {"name": "Deepgram Nova 3"})

    def test_unknown_pair_is_written_as_stored(self):
        """A pair the library doesn't have keeps its IDs."""
        pretty = AsrSettings.to_pretty_dict(
            {"asr_model": {"provider": "deepgram", "model": "nova-9"}}, library=self.library
        )

        self.assertEqual(pretty["asr_model"], {"provider": "deepgram", "model": "nova-9"})

    def test_name_is_read_back_as_ids(self):
        """A known name resolves to the provider and model, ignoring case."""
        yaml_dict = AsrSettings.from_pretty_dict(
            {"asr_model": {"name": "deepgram nova 3"}}, library=self.library
        )

        self.assertEqual(yaml_dict["asr_model"], {"provider": "deepgram", "model": "nova-3"})

    def test_unknown_name_is_kept_for_validate(self):
        """A name the library doesn't know stays a name, and validate refuses it."""
        yaml_dict = AsrSettings.from_pretty_dict(
            {"asr_model": {"name": "Typo"}}, library=self.library
        )
        settings = self._settings(asr_model=yaml_dict["asr_model"])

        self.assertEqual(settings.asr_model, VoiceASRModel(name="Typo"))
        with self.assertRaisesRegex(ValueError, "Unknown ASR model 'Typo'"):
            settings.validate(library=self.library)

    def test_name_with_ids_is_an_error(self):
        """asr_model takes a name or IDs, not both."""
        settings = self._settings(asr_model={"name": "Deepgram Nova 3", "provider": "deepgram"})

        with self.assertRaisesRegex(ValueError, "not both"):
            settings.validate(library=self.library)

    def test_name_without_a_library_says_to_refresh_it(self):
        """With no library the name can't become IDs, and the error says why."""
        settings = self._settings(asr_model={"name": "Deepgram Nova 3"})

        with self.assertRaisesRegex(ValueError, "no model library is saved.*poly library refresh"):
            settings.validate()

    def test_pair_missing_from_the_library_warns(self):
        """A pair the list doesn't have warns but validates."""
        settings = self._settings(asr_model={"provider": "deepgram", "model": "nova-9"})

        with self.assertLogs("poly.library", level="WARNING"):
            settings.validate(library=self.library)

    def test_asr_model_with_end_to_end_voice_model_is_refused(self):
        """asr_model doesn't apply while the voice language model is end to end."""
        settings = self._settings(asr_model={"provider": "deepgram", "model": "nova-3"})

        with self.assertRaisesRegex(ValueError, "asr_model doesn't apply"):
            settings.validate(library=self.library, voice_llm_settings=self._voice_llm("MODEL-2"))

    def test_speech_end_delay_with_end_to_end_voice_model_is_refused(self):
        """speech_end_delay_ms doesn't apply while the voice language model is end to end."""
        settings = self._settings(speech_end_delay_ms=800)

        with self.assertRaisesRegex(ValueError, "speech_end_delay_ms doesn't apply"):
            settings.validate(library=self.library, voice_llm_settings=self._voice_llm("MODEL-2"))

    def test_settings_with_a_traditional_voice_model_validate(self):
        """With a voice model that isn't end to end, both settings are fine."""
        settings = self._settings(
            asr_model={"provider": "deepgram", "model": "nova-3"}, speech_end_delay_ms=800
        )

        settings.validate(library=self.library, voice_llm_settings=self._voice_llm("MODEL-1"))

    def test_end_to_end_check_needs_the_library(self):
        """Without a library there's no way to tell the model is end to end, so it passes."""
        settings = self._settings(speech_end_delay_ms=800)

        settings.validate(voice_llm_settings=self._voice_llm("MODEL-2"))


class ChannelLLMSettingsTests(unittest.TestCase):
    """The voice and web chat language models, by name."""

    def setUp(self):
        self.library = make_library()

    def _settings(self, cls=VoiceLLMSettings, **fields):
        resource_id = "voice_llm_settings" if cls is VoiceLLMSettings else "chat_llm_settings"
        return cls(resource_id=resource_id, name=resource_id, **fields)

    def test_from_projection_reads_each_channels_model(self):
        """Each channel's llmSettings.modelId becomes that channel's model_id."""
        projection = {
            "channels": {
                "voice": {"config": {"llmSettings": {"modelId": "MODEL-1"}}},
                "webChat": {"config": {"llmSettings": {"modelId": "MODEL-2"}}},
            }
        }

        voice = VoiceLLMSettings.from_projection(projection)["voice_llm_settings"]
        chat = ChatLLMSettings.from_projection(projection)["chat_llm_settings"]

        self.assertEqual(voice.model_id, "MODEL-1")
        self.assertEqual(chat.model_id, "MODEL-2")

    def test_no_channel_access_pulls_nothing(self):
        """Without the channels slice there's nothing to pull."""
        self.assertEqual(VoiceLLMSettings.from_projection({}), {})
        self.assertEqual(ChatLLMSettings.from_projection({}), {})

    def test_channel_with_no_model_pulls_nothing(self):
        """An empty stored model ID isn't pulled, so it can't show up as a local delete."""
        projection = {
            "channels": {
                "voice": {"config": {"llmSettings": {"modelId": ""}}},
                "webChat": {"config": {}},
            }
        }

        self.assertEqual(VoiceLLMSettings.from_projection(projection), {})
        self.assertEqual(ChatLLMSettings.from_projection(projection), {})

    def test_setting_a_model_on_a_channel_without_one_sends_the_update(self):
        """A new llm section pushes as the update command, since Dialog Studio has no create."""
        settings = self._settings(model_id="MODEL-1")

        self.assertEqual(settings.create_command_type, "channel_update_llm_settings")
        self.assertEqual(settings.build_create_proto(), settings.build_update_proto())

    def test_removing_a_channels_model_is_refused(self):
        """Dialog Studio can't unset a channel's model, so a removed llm section is an error."""
        errors = VoiceLLMSettings.validate_creates_and_deletes(
            {}, {VoiceLLMSettings: {"voice_llm_settings": self._settings(model_id="MODEL-1")}}
        )

        self.assertEqual(len(errors), 1)
        self.assertIn("llm can't be removed", errors[0])

    def test_known_model_id_is_written_by_name(self):
        """Pull writes a model ID the library knows as the model's name."""
        pretty = VoiceLLMSettings.to_pretty_dict({"model_id": "MODEL-1"}, library=self.library)

        self.assertEqual(pretty, {"name": "PolyAI Raven 3.5"})

    def test_unknown_model_id_is_written_as_stored(self):
        """A model ID the library doesn't have stays as the ID."""
        pretty = VoiceLLMSettings.to_pretty_dict({"model_id": "MODEL-9"}, library=self.library)

        self.assertEqual(pretty, {"model_id": "MODEL-9"})

    def test_name_is_read_back_as_the_model_id(self):
        """A known name resolves to the model ID, ignoring case."""
        yaml_dict = VoiceLLMSettings.from_pretty_dict(
            {"name": "polyai raven 3.5"}, library=self.library
        )

        self.assertEqual(yaml_dict, {"model_id": "MODEL-1"})

    def test_name_without_a_library_is_kept(self):
        """Loading never fails on a model name, even with no library."""
        self.assertEqual(
            VoiceLLMSettings.from_pretty_dict({"name": "PolyAI Raven 3.5"}),
            {"name": "PolyAI Raven 3.5"},
        )

    def test_yaml_round_trips_by_name_and_by_id(self):
        """The section is written back as it was read."""
        for yaml_dict in ({"name": "Typo"}, {"model_id": "MODEL-9"}):
            with self.subTest(yaml_dict=yaml_dict):
                settings = VoiceLLMSettings.from_yaml_dict(
                    yaml_dict, resource_id="voice_llm_settings", name="voice_llm_settings"
                )

                self.assertEqual(settings.to_yaml_dict(), yaml_dict)

    def test_update_proto_names_the_channel_and_model(self):
        """Push sends the model ID with the right channel type."""
        for cls, channel_type in (
            (VoiceLLMSettings, ChannelType.VOICE),
            (ChatLLMSettings, ChannelType.WEB_CHAT),
        ):
            with self.subTest(cls=cls.__name__):
                proto = self._settings(cls, model_id="MODEL-1").build_update_proto()

                self.assertEqual(proto.channel_type, channel_type)
                self.assertEqual(proto.llm_settings.model_id, "MODEL-1")

    def test_unresolved_name_cannot_be_pushed(self):
        """A name that never resolved can't become a command."""
        with self.assertRaisesRegex(ValueError, "Unknown language model 'Typo'"):
            self._settings(model_name="Typo").build_update_proto()

    def test_unknown_name_is_an_error(self):
        """A name the library doesn't know fails validation."""
        with self.assertRaisesRegex(ValueError, "Unknown language model 'Typo'"):
            self._settings(model_name="Typo").validate(library=self.library)

    def test_name_and_model_id_together_is_an_error(self):
        """The section takes a name or a model ID, not both."""
        with self.assertRaisesRegex(ValueError, "not both"):
            self._settings(model_name="PolyAI Raven 3.5", model_id="MODEL-1").validate(
                library=self.library
            )

    def test_name_without_a_library_says_to_refresh_it(self):
        """With no library a name can't become an ID, and the error says why."""
        with self.assertRaisesRegex(ValueError, "no model library is saved.*poly library refresh"):
            self._settings(model_name="PolyAI Raven 3.5").validate()

    def test_model_id_missing_from_the_library_warns(self):
        """An ID the list doesn't have warns but validates."""
        with self.assertLogs("poly.library", level="WARNING"):
            self._settings(model_id="MODEL-9").validate(library=self.library)

    def test_web_chat_refuses_a_model_without_web_chat_support(self):
        """Web chat only takes models that support it."""
        with self.assertRaisesRegex(ValueError, "does not support chat"):
            self._settings(ChatLLMSettings, model_id="MODEL-2").validate(library=self.library)

    def test_voice_takes_a_model_without_web_chat_support(self):
        """The voice channel takes any model."""
        self._settings(model_id="MODEL-2").validate(library=self.library)


class EntityTests(unittest.TestCase):
    def test_validate_entity(self):
        """Test validation of entity config fields."""
        # Test valid numeric entity
        valid_entity = Entity(
            resource_id="entity-123",
            name="test_entity",
            description="A test entity",
            entity_type=EntityType.NUMERIC,
            config={
                "has_decimal": True,
                "has_range": False,
                "min": 0.0,
                "max": 100.0,
            },
        )
        self.assertIsNone(valid_entity.validate())

        # Test invalid numeric entity - wrong type for has_decimal
        invalid_entity = Entity(
            resource_id="entity-123",
            name="test_entity",
            description="A test entity",
            entity_type=EntityType.NUMERIC,
            config={
                "has_decimal": "true",  # Should be bool, not str
                "has_range": False,
                "min": 0.0,
                "max": 100.0,
            },
        )
        with self.assertRaises(ValueError) as cm:
            invalid_entity.validate()
        self.assertIn(
            "Config field 'has_decimal' should be of type 'bool'",
            str(cm.exception),
        )

        # Test valid enum entity
        valid_enum_entity = Entity(
            resource_id="entity-456",
            name="test_enum",
            description="A test enum entity",
            entity_type=EntityType.ENUM,
            config={"options": ["option1", "option2"]},
        )
        self.assertIsNone(valid_enum_entity.validate())

        # Test invalid enum entity - wrong type for options
        invalid_enum_entity = Entity(
            resource_id="entity-456",
            name="test_enum",
            description="A test enum entity",
            entity_type=EntityType.ENUM,
            config={"options": "not a list"},  # Should be list, not str
        )
        with self.assertRaises(ValueError) as cm:
            invalid_enum_entity.validate()
        self.assertIn(
            "Config field 'options' should be of type 'list'",
            str(cm.exception),
        )

        # Test valid alphanumeric entity
        valid_alphanumeric_entity = Entity(
            resource_id="entity-789",
            name="test_alphanumeric",
            description="A test alphanumeric entity",
            entity_type=EntityType.ALPHANUMERIC,
            config={
                "enabled": True,
                "validation_type": "regex",
                "regular_expression": "[a-z]+",
            },
        )
        self.assertIsNone(valid_alphanumeric_entity.validate())

        # Test invalid alphanumeric entity - wrong type for enabled
        invalid_alphanumeric_entity = Entity(
            resource_id="entity-789",
            name="test_alphanumeric",
            description="A test alphanumeric entity",
            entity_type=EntityType.ALPHANUMERIC,
            config={
                "enabled": "yes",  # Should be bool, not str
                "validation_type": "regex",
                "regular_expression": "[a-z]+",
            },
        )
        with self.assertRaises(ValueError) as cm:
            invalid_alphanumeric_entity.validate()
        self.assertIn(
            "Config field 'enabled' should be of type 'bool'",
            str(cm.exception),
        )

        # Test entity with missing config field (should pass - fields are optional)
        entity_without_config = Entity(
            resource_id="entity-999",
            name="test_entity",
            description="A test entity",
            entity_type=EntityType.FREE_TEXT,
            config={},  # FREE_TEXT has no required config fields
        )
        self.assertIsNone(entity_without_config.validate())

    @staticmethod
    def _entity(entity_type: EntityType, config: dict, description: str = "A test entity"):
        return Entity(
            resource_id="entity-1",
            name="test_entity",
            description=description,
            entity_type=entity_type,
            config=config,
        )

    def test_validate_entity_with_description_passes(self):
        """An entity with a description is valid."""
        self.assertIsNone(self._entity(EntityType.FREE_TEXT, {}).validate())

    def test_validate_entity_with_empty_or_blank_description_raises_value_error(self):
        """The platform requires a description, so an empty or blank one fails locally."""
        for description in ("", "   "):
            with self.subTest(description=description):
                entity = self._entity(EntityType.FREE_TEXT, {}, description=description)
                with self.assertRaises(ValueError) as cm:
                    entity.validate()
                self.assertEqual("Description cannot be empty.", str(cm.exception))

    def test_validate_numeric_bounds_at_the_limits_pass(self):
        """A min of 0 and a max of 1,000,000 are the widest bounds allowed."""
        entity = self._entity(EntityType.NUMERIC, {"has_range": True, "min": 0, "max": 1_000_000})
        self.assertIsNone(entity.validate())

    def test_validate_numeric_min_below_zero_raises_value_error(self):
        """min cannot be negative, whether or not the range is on."""
        entity = self._entity(EntityType.NUMERIC, {"has_range": False, "min": -1, "max": 10})
        with self.assertRaises(ValueError) as cm:
            entity.validate()
        self.assertIn("'min' must be at least 0", str(cm.exception))

    def test_validate_numeric_max_above_limit_raises_value_error(self):
        """max cannot exceed 1,000,000, whether or not the range is on."""
        entity = self._entity(EntityType.NUMERIC, {"has_range": False, "max": 1_000_000.5})
        with self.assertRaises(ValueError) as cm:
            entity.validate()
        self.assertIn("'max' must be at most 1,000,000", str(cm.exception))

    def test_validate_numeric_range_with_max_equal_to_min_passes(self):
        """With the range on, max may equal min."""
        entity = self._entity(EntityType.NUMERIC, {"has_range": True, "min": 5, "max": 5})
        self.assertIsNone(entity.validate())

    def test_validate_numeric_range_with_max_below_min_raises_value_error(self):
        """With the range on, max cannot be less than min."""
        entity = self._entity(EntityType.NUMERIC, {"has_range": True, "min": 5, "max": 4})
        with self.assertRaises(ValueError) as cm:
            entity.validate()
        self.assertIn("'max' cannot be less than 'min'", str(cm.exception))

    def test_validate_numeric_max_below_min_without_range_passes(self):
        """The order of the bounds is only checked when the range is on."""
        entity = self._entity(EntityType.NUMERIC, {"has_range": False, "min": 5, "max": 4})
        self.assertIsNone(entity.validate())

    def test_validate_numeric_range_with_min_but_no_max_raises_value_error(self):
        """A missing max is pushed as 0, so a range with only a positive min says to set max."""
        entity = self._entity(EntityType.NUMERIC, {"has_range": True, "min": 5})
        with self.assertRaises(ValueError) as cm:
            entity.validate()
        self.assertIn("'max' cannot be less than 'min'", str(cm.exception))

    def test_validate_numeric_range_with_max_but_no_min_passes(self):
        """A missing min is pushed as 0, which any allowed max is at or above."""
        entity = self._entity(EntityType.NUMERIC, {"has_range": True, "max": 20})
        self.assertIsNone(entity.validate())

    def test_validate_alphanumeric_regular_expression_that_compiles_passes(self):
        """A regular expression that compiles is valid; so is an empty one."""
        for pattern in (r"^[A-Z]{2}\d{6}$", ""):
            with self.subTest(pattern=pattern):
                entity = self._entity(
                    EntityType.ALPHANUMERIC,
                    {"enabled": True, "validation_type": "regex", "regular_expression": pattern},
                )
                self.assertIsNone(entity.validate())

    def test_validate_alphanumeric_regular_expression_that_fails_to_compile_raises(self):
        """A regular expression that does not compile fails locally."""
        entity = self._entity(
            EntityType.ALPHANUMERIC,
            {"enabled": True, "validation_type": "regex", "regular_expression": "[a-z"},
        )
        with self.assertRaises(ValueError) as cm:
            entity.validate()
        self.assertIn("'regular_expression' is not a valid regular expression", str(cm.exception))

    def test_validate_text_list_config_with_strings_passes(self):
        """Enum options and phone number country codes that are all text are valid."""
        for entity_type, config in (
            (EntityType.ENUM, {"options": ["1", "2"]}),
            (EntityType.PHONE_NUMBER, {"enabled": True, "country_codes": ["US", "44"]}),
        ):
            with self.subTest(entity_type=entity_type):
                self.assertIsNone(self._entity(entity_type, config).validate())

    def test_validate_text_list_config_with_non_string_item_raises_value_error(self):
        """An unquoted number among enum options or country codes fails in validate."""
        for entity_type, config, config_field in (
            (EntityType.ENUM, {"options": ["one", 2]}, "options"),
            (EntityType.PHONE_NUMBER, {"country_codes": ["US", 44]}, "country_codes"),
        ):
            with self.subTest(entity_type=entity_type):
                with self.assertRaises(ValueError) as cm:
                    self._entity(entity_type, config).validate()
                self.assertIn(
                    f"Config field '{config_field}' must be a list of text values",
                    str(cm.exception),
                )


TEST_FUNCTION_STEP_CODE = """def process_data(conv: Conversation, flow: Flow):
    \"\"\"Process some data.\"\"\"
    return "processed"
"""

TEST_FUNCTION_STEP_RAW = """@func_latency_control(delay_before_responses_start=3, silence_after_each_response=0)
def process_data(conv: Conversation, flow: Flow):
    \"\"\"Process some data.\"\"\"
    return "processed"
"""

TEST_FUNCTION_STEP_CODE_PRETTY = """from _gen import *  # <AUTO GENERATED>


@func_latency_control(delay_before_responses_start=3, silence_after_each_response=0)
def process_data(conv: Conversation, flow: Flow):
    \"\"\"Process some data.\"\"\"
    return "processed"
"""

TEST_FUNCTION_STEP = FunctionStep(
    resource_id="test_flow_process_data",
    step_id="process_data",
    name="process_data",
    flow_id="test_flow",
    flow_name="Test Flow",
    function_id="FUNCTION-12345678",
    code=TEST_FUNCTION_STEP_CODE,
    parameters=[],
    latency_control=FunctionLatencyControl(
        enabled=True, initial_delay=3, interval=0, delay_responses=[]
    ),
    position={"x": 0.0, "y": 0.0},
)


class FunctionStepTests(unittest.TestCase):
    def test_get_raw(self):
        """Test that raw property returns the code with latency control decorator."""
        self.assertEqual(TEST_FUNCTION_STEP.raw, TEST_FUNCTION_STEP_RAW)

    def test_to_pretty(self):
        """Test converting function step to pretty format."""
        pretty_code = TEST_FUNCTION_STEP.to_pretty(resource_mappings=[])
        self.assertEqual(pretty_code, TEST_FUNCTION_STEP_CODE_PRETTY)

    def test_read_local_resource(self):
        """Test reading a function step from a Python file."""
        test_file_pretty_content = TEST_FUNCTION_STEP_CODE_PRETTY

        resource_mappings = [
            ResourceMapping(
                resource_id="test_flow",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="test_flow",
            )
        ]

        with mock_read_from_file(test_file_pretty_content):
            result = FunctionStep.read_local_resource(
                file_path="flows/test_flow/function_steps/process_data.py",
                resource_id="test_flow_process_data",
                resource_name="process_data",
                resource_mappings=resource_mappings,
                known_latency_control={},
            )

            self.assertEqual(result.resource_id, "test_flow_process_data")
            self.assertEqual(result.step_id, "process_data")
            self.assertEqual(result.name, "process_data")
            self.assertEqual(result.flow_id, "test_flow")
            self.assertEqual(result.flow_name, "Test Flow")
            self.assertEqual(result.step_type, StepType.FUNCTION_STEP)
            self.assertEqual(result.function_type, FunctionType.FUNCTION_STEP)
            self.assertEqual(result.code, TEST_FUNCTION_STEP_CODE)
            self.assertEqual(result.parameters, [])
            self.assertIsNotNone(result.function_id)
            self.assertRegex(result.function_id, r"^FUNCTION-[a-f0-9]{8}$")


class ExperimentalConfigTests(unittest.TestCase):
    def test_validate_experimental_config(self):
        """Test validation of experimental config."""
        experimental_config = ExperimentalConfig(
            resource_id="experimental-config-123",
            name="experimental_config",
            config={"asr": {"provider": "riva", "model": "poly-latency", "language": "en-GB"}},
        )
        self.assertIsNone(experimental_config.validate())

    def test_invalid_experimental_config(self):
        """Test validation of experimental config."""
        experimental_config = ExperimentalConfig(
            resource_id="experimental-config-123",
            name="experimental_config",
            config={"asr": {"provider": "fakegram", "model": "nova-2", "language": "en"}},
        )
        with self.assertRaises(ValidationError) as cm:
            experimental_config.validate()
        self.assertIn(
            "'fakegram' is not one of",
            str(cm.exception),
        )


TEST_SMS_TEMPLATE_1 = SMSTemplate(
    resource_id="sms-template-123",
    name="test_template_1",
    text="This is a test template",
    env_phone_numbers=EnvPhoneNumbers(
        sandbox="",
        pre_release="",
        live="+447700102347",
    ),
)

TEST_SMS_TEMPLATE_2 = SMSTemplate(
    resource_id="sms-template-456",
    name="test_template_2",
    text="This is a second test template",
    env_phone_numbers=EnvPhoneNumbers(
        sandbox="+447700102348",
        pre_release="+447700102349",
        live="+447700102347",
    ),
)

SMS_TEMPLATES_RAW = """name: test_template_1
text: This is a test template
env_phone_numbers:
  sandbox: ''
  pre_release: ''
  live: '+447700102347'
"""


class SMSTemplateTests(unittest.TestCase):
    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_get_raw(self):
        """Test that raw property returns correct YAML representation."""
        self.assertEqual(TEST_SMS_TEMPLATE_1.raw, SMS_TEMPLATES_RAW)

    def test_to_pretty(self):
        """Test converting SMS templates to pretty format."""
        pretty_content = TEST_SMS_TEMPLATE_1.to_pretty()
        # Should return YAML with resource IDs replaced (if any)
        self.assertIn("test_template_1", pretty_content)
        self.assertIn("This is a test template", pretty_content)

    def test_convert_and_unconvert_sms_templates(self):
        """Test roundtrip conversion: to_pretty -> from_pretty."""
        converted_templates = TEST_SMS_TEMPLATE_1.to_pretty()
        reverted_templates = SMSTemplate.from_pretty(converted_templates)
        self.assertEqual(reverted_templates, TEST_SMS_TEMPLATE_1.raw)

    def test_read_local_resource(self):
        """Test reading a single SMS template from the multi-resource YAML file."""
        test_file_pretty_content = """sms_templates:
- name: test_template_1
  text: This is a test template
  env_phone_numbers:
    sandbox: ''
    pre_release: ''
    live: '+447700102347'
- name: test_template_2
  text: This is a second test template
  env_phone_numbers:
    sandbox: '+447700102348'
    pre_release: '+447700102349'
    live: '+447700102347'
"""

        def exists_sms(path):
            return True if "sms_templates.yaml" in str(path) else os.path.exists(path)

        def isfile_sms(path):
            return True if "sms_templates.yaml" in str(path) else os.path.isfile(path)

        def getmtime_sms(path):
            return 1.0 if "sms_templates.yaml" in str(path) else os.path.getmtime(path)

        with mock_read_from_file(test_file_pretty_content):
            with (
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_sms
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_sms
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_sms
                ),
            ):
                result = SMSTemplate.read_local_resource(
                    file_path="config/sms_templates.yaml/sms_templates/test_template_1",
                    resource_id="sms-template-123",
                    resource_name="test_template_1",
                )

            self.assertEqual(result.resource_id, "sms-template-123")
            self.assertEqual(result.name, "test_template_1")
            self.assertEqual(result.text, "This is a test template")
            self.assertEqual(result.env_phone_numbers.live, "+447700102347")

    def test_discover_resources(self):
        """Test discovering SMS templates from the multi-resource YAML file."""
        test_file_content = """sms_templates:
- name: template_a
  text: Template A text
  env_phone_numbers:
    sandbox: ''
    pre_release: ''
    live: '+447700102347'
- name: template_b
  text: Template B text
  env_phone_numbers:
    sandbox: ''
    pre_release: ''
    live: '+447700102347'
"""
        base_path = "."
        sms_templates_path = os.path.join(base_path, "config", "sms_templates.yaml")

        def exists_sms(path):
            return True if "sms_templates.yaml" in str(path) else os.path.exists(path)

        def isfile_sms(path):
            return True if "sms_templates.yaml" in str(path) else os.path.isfile(path)

        def getmtime_sms(path):
            return 1.0 if "sms_templates.yaml" in str(path) else os.path.getmtime(path)

        with mock_read_from_file({sms_templates_path: test_file_content}):
            with (
                unittest.mock.patch("poly.resources.sms.os.path.exists", side_effect=exists_sms),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_sms
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_sms
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_sms
                ),
            ):
                discovered = SMSTemplate.discover_resources(base_path)
        self.assertEqual(len(discovered), 2)
        self.assertIn(os.path.join(sms_templates_path, "sms_templates", "template_a"), discovered)
        self.assertIn(os.path.join(sms_templates_path, "sms_templates", "template_b"), discovered)

    def test_discover_resources_encodes_slash_in_template_name(self):
        """Templates with '/' in the name should be discovered with path-safe encoding."""
        test_file_content = """sms_templates:
- name: merch/vouchers
  text: Voucher template
  env_phone_numbers:
    sandbox: ''
    pre_release: ''
    live: '+447700102347'
"""
        base_path = "."
        sms_templates_path = os.path.join(base_path, "config", "sms_templates.yaml")

        def exists_sms(path):
            return True if "sms_templates.yaml" in str(path) else os.path.exists(path)

        def isfile_sms(path):
            return True if "sms_templates.yaml" in str(path) else os.path.isfile(path)

        def getmtime_sms(path):
            return 1.0 if "sms_templates.yaml" in str(path) else os.path.getmtime(path)

        with mock_read_from_file({sms_templates_path: test_file_content}):
            with (
                unittest.mock.patch("poly.resources.sms.os.path.exists", side_effect=exists_sms),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_sms
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_sms
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_sms
                ),
            ):
                discovered = SMSTemplate.discover_resources(base_path)
        self.assertEqual(len(discovered), 1)
        self.assertIn(
            os.path.join(sms_templates_path, "sms_templates", "merch_vouchers"),
            discovered,
            "Slash in template name should be encoded via clean_name in discovered path",
        )

    def test_sms_template_with_slash_in_name_saves_correctly(self):
        """Templates with '/' in the name (e.g. merch/vouchers) should save without NotADirectoryError."""
        import tempfile

        base_path = tempfile.mkdtemp()
        sms_file = os.path.join(base_path, "config", "sms_templates.yaml")
        os.makedirs(os.path.dirname(sms_file), exist_ok=True)
        initial_content = """sms_templates:
- name: merch/vouchers
  text: Voucher template
  env_phone_numbers:
    sandbox: ''
    pre_release: ''
    live: '+447700102347'
"""
        with open(sms_file, "w") as f:
            f.write(initial_content)
        try:
            template = SMSTemplate.read_local_resource(
                file_path=os.path.join(sms_file, "sms_templates", "merch_vouchers"),
                resource_id="id-1",
                resource_name="merch/vouchers",
            )
            self.assertEqual(template.name, "merch/vouchers")
            template.text = "Updated voucher template"
            template.save(base_path)  # Should not raise NotADirectoryError
            with open(sms_file) as f:
                content = f.read()
            self.assertIn("merch/vouchers", content)
            self.assertIn("Updated voucher template", content)
        finally:
            import shutil

            shutil.rmtree(base_path, ignore_errors=True)

    def test_validate_sms_template(self):
        """Test validation of SMS template."""
        self.assertIsNone(TEST_SMS_TEMPLATE_1.validate())

        # Test with empty name
        invalid_template = SMSTemplate(
            resource_id="sms-template-999",
            name="",
            text="Template text",
            env_phone_numbers=EnvPhoneNumbers(
                sandbox="",
                pre_release="",
                live="+447700102347",
            ),
        )
        with self.assertRaises(ValueError) as cm:
            invalid_template.validate()
        self.assertIn("Name is required", str(cm.exception))

        # Test with empty text
        invalid_template = SMSTemplate(
            resource_id="sms-template-999",
            name="test_template",
            text="",
            env_phone_numbers=EnvPhoneNumbers(
                sandbox="",
                pre_release="",
                live="+447700102347",
            ),
        )
        with self.assertRaises(ValueError) as cm:
            invalid_template.validate()
        self.assertIn("Text is required", str(cm.exception))

        # Test with None env_phone_numbers
        invalid_template = SMSTemplate(
            resource_id="sms-template-999",
            name="test_template",
            text="Template text",
            env_phone_numbers=None,
        )
        with self.assertRaises(ValueError) as cm:
            invalid_template.validate()
        self.assertIn("Env phone numbers are required", str(cm.exception))

    def test_validate_variable_references(self):
        """Test validation when SMS template text references a variable."""
        default_env = EnvPhoneNumbers(
            sandbox="",
            pre_release="",
            live="+447700102347",
        )
        template_with_var = SMSTemplate(
            resource_id="sms-1",
            name="with_var",
            text="Hi {{vrbl:VAR-customer_name}}, your booking is confirmed.",
            env_phone_numbers=default_env,
        )
        with self.assertRaises(ValueError) as cm:
            template_with_var.validate(resource_mappings=[])
        self.assertIn("Invalid references: ['variables: VAR-customer_name']", str(cm.exception))

        valid_mapping = [
            ResourceMapping(
                resource_id="VAR-customer_name",
                resource_name="customer_name",
                resource_type=Variable,
                file_path="variables/customer_name",
                flow_name=None,
                resource_prefix="vrbl",
            )
        ]
        self.assertIsNone(template_with_var.validate(resource_mappings=valid_mapping))

        template_two_vars = SMSTemplate(
            resource_id="sms-2",
            name="two_vars",
            text="Hi {{vrbl:VAR-customer_name}}, order {{vrbl:VAR-order_id}}.",
            env_phone_numbers=default_env,
        )
        with self.assertRaises(ValueError) as cm:
            template_two_vars.validate(resource_mappings=valid_mapping)
        self.assertIn("Invalid references: ['variables: VAR-order_id']", str(cm.exception))

    def test_to_yaml_dict(self):
        """Test converting SMS template to YAML dictionary."""
        yaml_dict = TEST_SMS_TEMPLATE_1.to_yaml_dict()
        self.assertEqual(yaml_dict["name"], "test_template_1")
        self.assertEqual(yaml_dict["text"], "This is a test template")
        self.assertIn("env_phone_numbers", yaml_dict)
        self.assertEqual(yaml_dict["env_phone_numbers"]["live"], "+447700102347")

    def test_from_yaml(self):
        """Test creating SMS template from YAML dictionary."""
        yaml_data = {
            "name": "test_template",
            "text": "Template text",
            "env_phone_numbers": {
                "sandbox": "+447700102348",
                "pre_release": "+447700102349",
                "live": "+447700102347",
            },
        }
        template = SMSTemplate.from_yaml_dict(yaml_data, "sms-template-123", "test_template")
        self.assertEqual(template.resource_id, "sms-template-123")
        self.assertEqual(template.name, "test_template")
        self.assertEqual(template.text, "Template text")
        self.assertEqual(template.env_phone_numbers.sandbox, "+447700102348")
        self.assertEqual(template.env_phone_numbers.pre_release, "+447700102349")
        self.assertEqual(template.env_phone_numbers.live, "+447700102347")

    def test_env_phone_numbers_pre_release_alias(self):
        """Test that preRelease alias works for pre_release field."""
        yaml_data = {
            "name": "test_template",
            "text": "Template text",
            "env_phone_numbers": {
                "sandbox": "",
                "preRelease": "+447700102349",  # Using camelCase alias
                "live": "+447700102347",
            },
        }
        template = SMSTemplate.from_yaml_dict(yaml_data, "sms-template-123", "test_template")
        self.assertEqual(template.env_phone_numbers.pre_release, "+447700102349")


TEST_VARIANT = Variant(resource_id="VARIANT-default", name="default")
TEST_VARIANT_DEFAULT = Variant(resource_id="VARIANT-default", name="default", is_default=True)
TEST_VARIANT_ATTRIBUTE = VariantAttribute(
    resource_id="attr-customer_name",
    name="customer_name",
    mappings={"VARIANT-default": "value"},
)


class VariantTests(unittest.TestCase):
    """Tests for Variant resource."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_to_yaml_dict(self):
        """Test converting variant to YAML dictionary (returns name string)."""
        self.assertEqual(TEST_VARIANT.to_yaml_dict(), {"name": "default"})
        self.assertEqual(
            TEST_VARIANT_DEFAULT.to_yaml_dict(), {"name": "default", "is_default": True}
        )

    def test_from_yaml(self):
        """Test creating variant from YAML data"""
        variant = Variant.from_yaml_dict({"name": "test"}, "VARIANT-test", "test")
        self.assertEqual(variant.resource_id, "VARIANT-test")
        self.assertEqual(variant.name, "test")
        self.assertEqual(variant.is_default, False)

        variant_default: Variant = Variant.from_yaml_dict(
            {"name": "default", "is_default": True}, "VARIANT-default", "default"
        )
        self.assertEqual(variant_default.resource_id, "VARIANT-default")
        self.assertEqual(variant_default.name, "default")
        self.assertEqual(variant_default.is_default, True)

    def test_file_path(self):
        """Test file path property."""
        self.assertEqual(
            TEST_VARIANT.file_path,
            os.path.join("config", "variant_attributes.yaml", "variants", "default"),
        )

    def test_discover_resources(self):
        """Test discovering variants from the multi-resource YAML file."""
        test_file_content = """variants:
  - name: default
    is_default: true
  - name: production
"""
        base_path = "."
        variant_attributes_path = os.path.join(base_path, "config", "variant_attributes.yaml")

        with mock_variant_attributes_file(test_file_content, base_path):
            discovered = Variant.discover_resources(base_path)
        self.assertEqual(len(discovered), 2)
        self.assertIn(os.path.join(variant_attributes_path, "variants", "default"), discovered)
        self.assertIn(os.path.join(variant_attributes_path, "variants", "production"), discovered)

    def test_validate_duplicate_name(self):
        """Test validation fails when variant name already exists."""
        base_path = "."
        variant_attributes_path = os.path.join(base_path, "config", "variant_attributes.yaml")
        self_mapping = ResourceMapping(
            resource_id="VARIANT-default",
            resource_type=Variant,
            resource_name="default",
            file_path=os.path.join(variant_attributes_path, "variants", "default"),
            flow_name=None,
            resource_prefix=None,
        )
        duplicate_mapping = ResourceMapping(
            resource_id="VARIANT-other",
            resource_type=Variant,
            resource_name="default",
            file_path="",
            flow_name=None,
            resource_prefix=None,
        )
        with self.assertRaises(ValueError) as cm:
            TEST_VARIANT.validate(resource_mappings=[self_mapping, duplicate_mapping])
        self.assertIn("Variant default already exists", str(cm.exception))

    def test_validate_no_duplicate(self):
        """Test validation passes when no duplicate names and default variant exists."""
        base_path = "."
        variant_attributes_path = os.path.join(base_path, "config", "variant_attributes.yaml")
        test_file_content = """variants:
  - name: default
    is_default: true
  - name: production
"""
        self_mapping = ResourceMapping(
            resource_id="VARIANT-default",
            resource_type=Variant,
            resource_name="default",
            file_path=os.path.join(variant_attributes_path, "variants", "default"),
            flow_name=None,
            resource_prefix=None,
        )
        other_mapping = ResourceMapping(
            resource_id="VARIANT-other",
            resource_type=Variant,
            resource_name="production",
            file_path="",
            flow_name=None,
            resource_prefix=None,
        )

        with mock_variant_attributes_file(test_file_content, base_path):
            self.assertIsNone(
                TEST_VARIANT.validate(resource_mappings=[self_mapping, other_mapping])
            )

    def test_validate_multiple_default_variants(self):
        """Test validation fails when multiple variants have is_default true."""
        with self.assertRaises(ValueError) as cm:
            Variant.validate_collection(
                {"variant_1": TEST_VARIANT_DEFAULT, "variant_2": TEST_VARIANT_DEFAULT}
            )
        self.assertIn(
            "Multiple or zero default variants detected: ['default', 'default']. One variant must be set as default.",
            str(cm.exception),
        )

    def test_validate_no_default_variant(self):
        """Test validation fails when no variant has is_default true."""
        with self.assertRaises(ValueError) as cm:
            Variant.validate_collection({"variant_1": TEST_VARIANT, "variant_2": TEST_VARIANT})
        self.assertIn(
            "Multiple or zero default variants detected: []. One variant must be set as default.",
            str(cm.exception),
        )

    def test_update_command_type_is_variant_update_variant(self):
        """The update command type doubles as the Command oneof kwarg, so it must stay exact."""
        self.assertEqual(TEST_VARIANT.update_command_type, "variant_update_variant")

    def test_build_update_proto_carries_id_and_name(self):
        """An updated variant sends its new name so renames reach the platform."""
        renamed = Variant(resource_id="VARIANT-default", name="HME_Specialists - Inbound")

        proto = renamed.build_update_proto()

        self.assertIsInstance(proto, Variant_UpdateVariant)
        self.assertEqual(proto.id, "VARIANT-default")
        self.assertEqual(proto.name, "HME_Specialists - Inbound")

    def test_build_update_proto_leaves_attribute_values_unset(self):
        """Regression guard: setting attribute_values would wipe the variant's stored values.

        The platform only rewrites a variant's attribute values when the field is present on
        the wire, and a present map must cover every non-archived attribute or the command is
        rejected. Variant updates must therefore never populate it.
        """
        variant = Variant(resource_id="VARIANT-default", name="default")
        variant.attribute_ids = ["attr-customer_name"]

        proto = variant.build_update_proto()

        self.assertFalse(proto.HasField("attribute_values"))


class VariantAttributeTests(unittest.TestCase):
    """Tests for VariantAttribute resource."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_to_yaml_dict(self):
        """Test converting variant attribute to YAML dictionary."""
        yaml_dict = TEST_VARIANT_ATTRIBUTE.to_yaml_dict()
        self.assertEqual(yaml_dict["name"], "customer_name")
        self.assertEqual(yaml_dict["values"], {"VARIANT-default": "value"})

    def test_from_yaml(self):
        """Test creating variant attribute from YAML dictionary."""
        yaml_dict = {
            "name": "email_address",
            "values": {"VARIANT-default": "user@example.com"},
        }
        attr = VariantAttribute.from_yaml_dict(yaml_dict, "attr-email_address")
        self.assertEqual(attr.resource_id, "attr-email_address")
        self.assertEqual(attr.name, "email_address")
        self.assertEqual(attr.mappings, {"VARIANT-default": "user@example.com"})

    def test_file_path(self):
        """Test file path property."""
        self.assertEqual(
            TEST_VARIANT_ATTRIBUTE.file_path,
            os.path.join("config", "variant_attributes.yaml", "attributes", "customer_name"),
        )

    def test_discover_resources(self):
        """Test discovering variant attributes from the multi-resource YAML file."""
        test_file_content = """variants:
  - default
attributes:
  - name: customer_name
    values:
      VARIANT-default: ""
  - name: email_address
    values:
      VARIANT-default: ""
"""
        base_path = "."
        variant_attributes_path = os.path.join(base_path, "config", "variant_attributes.yaml")

        with mock_variant_attributes_file(test_file_content, base_path):
            discovered = VariantAttribute.discover_resources(base_path)
        self.assertEqual(len(discovered), 2)
        self.assertIn(
            os.path.join(variant_attributes_path, "attributes", "customer_name"), discovered
        )
        self.assertIn(
            os.path.join(variant_attributes_path, "attributes", "email_address"), discovered
        )

    def test_read_local_resource(self):
        """Test reading a single variant attribute from the multi-resource YAML file."""
        test_file_content = """variants:
  - default
attributes:
  - name: customer_name
    values:
      VARIANT-default: "test value"
  - name: email_address
    values:
      VARIANT-default: ""
"""
        variant_mapping = ResourceMapping(
            resource_id="VARIANT-default",
            resource_type=Variant,
            resource_name="default",
            file_path="",
            flow_name=None,
            resource_prefix=None,
        )

        with mock_variant_attributes_file(test_file_content):
            result = VariantAttribute.read_local_resource(
                file_path="config/variant_attributes.yaml/attributes/customer_name",
                resource_id="attr-customer_name",
                resource_name="customer_name",
                resource_mappings=[variant_mapping],
            )

        self.assertEqual(result.resource_id, "attr-customer_name")
        self.assertEqual(result.name, "customer_name")
        self.assertEqual(result.mappings, {"VARIANT-default": "test value"})

    def test_validate_empty_name(self):
        """Test validation fails when name is empty."""
        attr = VariantAttribute(
            resource_id="attr-test",
            name="",
            mappings={"VARIANT-default": ""},
        )
        with self.assertRaises(ValueError) as cm:
            attr.validate(resource_mappings=[])
        self.assertIn("Name is required", str(cm.exception))

    def test_validate_empty_mappings(self):
        """Test validation fails when mappings are empty."""
        attr = VariantAttribute(
            resource_id="attr-test",
            name="test_attr",
            mappings={},
        )
        variant_mapping = ResourceMapping(
            resource_id="VARIANT-default",
            resource_type=Variant,
            resource_name="default",
            file_path="",
            flow_name=None,
            resource_prefix=None,
        )
        with self.assertRaises(ValueError) as cm:
            attr.validate(resource_mappings=[variant_mapping])
        self.assertIn("Mappings are required", str(cm.exception))

    def test_validate_missing_variants(self):
        """Test validation fails when attribute is missing values for some variants."""
        attr = VariantAttribute(
            resource_id="attr-test",
            name="test_attr",
            mappings={"VARIANT-default": ""},
        )
        variant_mappings = [
            ResourceMapping(
                resource_id="VARIANT-default",
                resource_type=Variant,
                resource_name="default",
                file_path="",
                flow_name=None,
                resource_prefix=None,
            ),
            ResourceMapping(
                resource_id="VARIANT-production",
                resource_type=Variant,
                resource_name="production",
                file_path="",
                flow_name=None,
                resource_prefix=None,
            ),
        ]
        with self.assertRaises(ValueError) as cm:
            attr.validate(resource_mappings=variant_mappings)
        self.assertIn("Missing variants for variant attribute", str(cm.exception))

    def test_validate_additional_variants(self):
        """Test validation fails when attribute has values for unknown variants."""
        attr = VariantAttribute(
            resource_id="attr-test",
            name="test_attr",
            mappings={"VARIANT-default": "", "VARIANT-unknown": ""},
        )
        variant_mapping = ResourceMapping(
            resource_id="VARIANT-default",
            resource_type=Variant,
            resource_name="default",
            file_path="",
            flow_name=None,
            resource_prefix=None,
        )
        with self.assertRaises(ValueError) as cm:
            attr.validate(resource_mappings=[variant_mapping])
        self.assertIn("Additional variants found for attribute", str(cm.exception))

    def test_validate_valid(self):
        """Test validation passes when attribute has correct mappings."""
        variant_mapping = ResourceMapping(
            resource_id="VARIANT-default",
            resource_type=Variant,
            resource_name="default",
            file_path="",
            flow_name=None,
            resource_prefix=None,
        )
        self.assertIsNone(TEST_VARIANT_ATTRIBUTE.validate(resource_mappings=[variant_mapping]))

    def test_make_pretty_replaces_variant_ids_with_names(self):
        """Test make_pretty replaces variant IDs with names in values."""
        raw_content = "name: customer_name\nvalues:\n  VARIANT-default: hello\n"
        variant_mapping = ResourceMapping(
            resource_id="VARIANT-default",
            resource_type=Variant,
            resource_name="default",
            file_path="",
            flow_name=None,
            resource_prefix=None,
        )
        pretty = VariantAttribute.make_pretty(
            raw_content,
            resource_mappings=[variant_mapping],
        )
        self.assertIn("default:", pretty)
        self.assertNotIn("VARIANT-default:", pretty)

    def test_from_pretty_replaces_variant_names_with_ids(self):
        """Test from_pretty replaces variant names with IDs in values."""
        pretty_content = "name: customer_name\nvalues:\n  default: hello\n"
        variant_mapping = ResourceMapping(
            resource_id="VARIANT-default",
            resource_type=Variant,
            resource_name="default",
            file_path="",
            flow_name=None,
            resource_prefix=None,
        )
        raw = VariantAttribute.from_pretty(
            pretty_content,
            resource_mappings=[variant_mapping],
        )
        self.assertIn("VARIANT-default:", raw)
        # Values dict should use variant ID as key, not name
        self.assertIn("VARIANT-default: hello", raw)


class TypedVariantAttributeTests(unittest.TestCase):
    """Tests for typed variant attributes (kind + config)."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()
        self.variant_mapping = ResourceMapping(
            resource_id="VARIANT-default",
            resource_type=Variant,
            resource_name="default",
            file_path="",
            flow_name=None,
            resource_prefix=None,
        )

    @staticmethod
    def _attribute(kind, value, config=None, name="test_attr"):
        return VariantAttribute(
            resource_id="attr-test",
            name=name,
            mappings={"VARIANT-default": value},
            kind=kind,
            config=config,
        )

    def test_defaults_to_string_kind(self):
        """An attribute with no declared kind is a string attribute."""
        attr = VariantAttribute.from_yaml_dict(
            {"name": "greeting", "values": {"VARIANT-default": "hello"}}, "attr-greeting"
        )
        self.assertEqual(attr.kind, AttributeKind.STRING)
        self.assertEqual(attr.config, {})

    def test_string_attribute_omits_kind_from_yaml(self):
        """A string attribute serializes exactly as it did before types existed."""
        attr = self._attribute(AttributeKind.STRING, "hello")
        self.assertEqual(
            attr.to_yaml_dict(), {"name": "test_attr", "values": {"VARIANT-default": "hello"}}
        )

    def test_yaml_round_trip_preserves_kind_and_native_values(self):
        """Each kind survives to_yaml_dict -> from_yaml_dict with its value's type intact."""
        cases = [
            (AttributeKind.NUMBER, 3, None),
            (AttributeKind.NUMBER, 2.5, None),
            (AttributeKind.BOOLEAN, True, None),
            (AttributeKind.BOOLEAN, False, None),
            (AttributeKind.ENUM, "premium", {"values": ["basic", "premium"]}),
            (AttributeKind.OBJECT, {"currency": "USD"}, None),
        ]
        for kind, value, config in cases:
            with self.subTest(kind=kind, value=value):
                attr = self._attribute(kind, value, config)
                yaml_dict = attr.to_yaml_dict()
                self.assertEqual(yaml_dict["kind"], kind.value)

                round_tripped = VariantAttribute.from_yaml_dict(yaml_dict, "attr-test")
                self.assertEqual(round_tripped.kind, kind)
                self.assertEqual(round_tripped.config, attr.config)
                self.assertEqual(round_tripped.mappings["VARIANT-default"], value)

    def test_unknown_kind_is_rejected(self):
        """A kind that isn't one of the five is a validation error, not a silent string."""
        with self.assertRaises(ValueError) as cm:
            VariantAttribute.from_yaml_dict(
                {"name": "x", "kind": "integer", "values": {}}, "attr-x"
            )
        self.assertIn("Unknown attribute kind 'integer'", str(cm.exception))

    def test_whole_floats_collapse_to_int(self):
        """3.0 off the wire matches 3 in YAML, so a typed number doesn't diff every push."""
        attr = self._attribute(AttributeKind.NUMBER, 3.0)
        self.assertEqual(attr.mappings["VARIANT-default"], 3)
        self.assertNotIsInstance(attr.mappings["VARIANT-default"], float)
        self.assertEqual(
            self._attribute(AttributeKind.NUMBER, 2.5).mappings["VARIANT-default"], 2.5
        )

    def test_validate_accepts_matching_values(self):
        """A value of the declared type passes validation."""
        cases = [
            (AttributeKind.STRING, "hello", None),
            (AttributeKind.NUMBER, 3, None),
            (AttributeKind.NUMBER, 2.5, None),
            (AttributeKind.BOOLEAN, False, None),
            (AttributeKind.ENUM, "basic", {"values": ["basic", "premium"]}),
            (AttributeKind.OBJECT, {"a": 1}, None),
            (AttributeKind.OBJECT, [1, 2], None),
        ]
        for kind, value, config in cases:
            with self.subTest(kind=kind, value=value):
                attr = self._attribute(kind, value, config)
                self.assertIsNone(attr.validate(resource_mappings=[self.variant_mapping]))

    def test_validate_rejects_mismatched_values(self):
        """A value of the wrong type fails validation, naming the variant it came from."""
        cases = [
            (AttributeKind.NUMBER, "banana", None),
            # bool is an int subclass in Python, but is not a number here.
            (AttributeKind.NUMBER, True, None),
            (AttributeKind.BOOLEAN, "yes", None),
            (AttributeKind.BOOLEAN, 1, None),
            (AttributeKind.ENUM, "gold", {"values": ["basic", "premium"]}),
            (AttributeKind.OBJECT, "not an object", None),
            # The platform checks Number.isFinite, and neither survives JSON.
            (AttributeKind.NUMBER, float("inf"), None),
            (AttributeKind.NUMBER, float("nan"), None),
        ]
        for kind, value, config in cases:
            with self.subTest(kind=kind, value=value):
                attr = self._attribute(kind, value, config)
                with self.assertRaises(ValueError) as cm:
                    attr.validate(resource_mappings=[self.variant_mapping])
                self.assertIn("does not match the declared type", str(cm.exception))
                self.assertIn("default", str(cm.exception))

    def test_validate_accepts_unset_value_for_every_kind(self):
        """A blank value means "not set yet" and is valid for every kind."""
        for kind in AttributeKind:
            for unset in (None, ""):
                with self.subTest(kind=kind, unset=unset):
                    config = {"values": ["basic"]} if kind == AttributeKind.ENUM else None
                    attr = self._attribute(kind, unset, config)
                    self.assertIsNone(attr.validate(resource_mappings=[self.variant_mapping]))

    def test_validate_rejects_malformed_enum_config(self):
        """An enum needs a non-empty list of unique string values."""
        cases = [
            (None, "non-empty 'config.values' list"),
            ({"values": []}, "non-empty 'config.values' list"),
            ({"values": "basic"}, "non-empty 'config.values' list"),
            ({"values": [1, 2]}, "Enum values must be strings"),
            ({"values": ["a", "a"]}, "Duplicate enum values"),
        ]
        for config, message in cases:
            with self.subTest(config=config):
                attr = self._attribute(AttributeKind.ENUM, None, config)
                with self.assertRaises(ValueError) as cm:
                    attr.validate(resource_mappings=[self.variant_mapping])
                self.assertIn(message, str(cm.exception))

    def test_string_values_that_look_like_scalars_stay_strings(self):
        """A string attribute holding "3" or "true" must not be re-read as a number or bool.

        Otherwise every project with a numeric-looking ID or phone number would start
        failing type validation the first time it round-tripped through YAML.
        """
        values = {
            "VARIANT-default": "3",
            "VARIANT-b": "true",
            "VARIANT-c": "+12125551234",
            "VARIANT-d": "0123",
            "VARIANT-e": "1.0",
        }
        attr = VariantAttribute(resource_id="attr-test", name="test_attr", mappings=values)

        read_back = VariantAttribute.from_yaml_dict(
            resource_utils.load_yaml(resource_utils.dump_yaml(attr.to_yaml_dict())), "attr-test"
        )

        self.assertEqual(read_back.mappings, values)
        for value in read_back.mappings.values():
            self.assertIsInstance(value, str)

    def test_empty_values_key_reaches_validation(self):
        """`values:` with nothing under it parses as None, and must not crash the pretty path."""
        self.assertEqual(
            VariantAttribute.make_pretty("name: x\nvalues:\n", resource_mappings=[]).strip(),
            "name: x\nvalues: {}",
        )
        attr = VariantAttribute.from_yaml_dict({"name": "x", "values": None}, "attr-x")
        with self.assertRaises(ValueError) as cm:
            attr.validate(resource_mappings=[self.variant_mapping])
        self.assertIn("Mappings are required", str(cm.exception))

    def test_validate_rejects_a_name_the_platform_would_reject(self):
        """Attribute names are read as `conv.variant.<name>`, so they must be identifiers.

        The platform rejects these with a ZodValidationError on push; catching it here
        names the attribute and the rule instead.
        """
        for name, expected in [
            ("customer-name", "valid Python identifier"),
            ("1st_choice", "valid Python identifier"),
            ("has space", "valid Python identifier"),
            ("café", "valid Python identifier"),
            ("class", "reserved word"),
            ("lambda", "reserved word"),
        ]:
            with self.subTest(name=name):
                attr = self._attribute(AttributeKind.STRING, "x", name=name)
                with self.assertRaises(ValueError) as cm:
                    attr.validate(resource_mappings=[self.variant_mapping])
                self.assertIn(expected, str(cm.exception))

    def test_validate_accepts_identifier_names(self):
        """Anything Python would accept as a plain ASCII identifier is fine."""
        for name in ("customer_name", "_private", "x1", "lambda_ok", "CamelCase"):
            with self.subTest(name=name):
                attr = self._attribute(AttributeKind.STRING, "x", name=name)
                self.assertIsNone(attr.validate(resource_mappings=[self.variant_mapping]))

    def test_validate_rejects_config_on_a_kind_that_takes_none(self):
        """Only enum takes a config; a config anywhere else is a mistake worth surfacing."""
        attr = self._attribute(AttributeKind.NUMBER, 3, {"values": ["a"]})
        with self.assertRaises(ValueError) as cm:
            attr.validate(resource_mappings=[self.variant_mapping])
        self.assertIn("does not take a config", str(cm.exception))

    def test_build_create_proto_dual_writes_values(self):
        """A typed attribute writes both the stringified legacy map and the native one."""
        attr = self._attribute(AttributeKind.NUMBER, 3)
        proto = attr.build_create_proto()

        self.assertEqual(proto.type.kind, 1)
        self.assertEqual(dict(proto.variant_values.values), {"VARIANT-default": "3"})
        self.assertEqual(dict(proto.variant_values.typed_values), {"VARIANT-default": 3})

    def test_build_proto_stringifies_each_kind_for_legacy_readers(self):
        """The legacy string map mirrors the platform's stringifyValue."""
        cases = [
            (AttributeKind.BOOLEAN, True, None, "true"),
            (AttributeKind.BOOLEAN, False, None, "false"),
            (AttributeKind.NUMBER, 2.5, None, "2.5"),
            (AttributeKind.ENUM, "basic", {"values": ["basic"]}, "basic"),
            (AttributeKind.OBJECT, {"a": 1}, None, '{"a":1}'),
            (AttributeKind.NUMBER, None, None, ""),
        ]
        for kind, value, config, expected in cases:
            with self.subTest(kind=kind, value=value):
                proto = self._attribute(kind, value, config).build_create_proto()
                self.assertEqual(dict(proto.variant_values.values), {"VARIANT-default": expected})

    def test_build_create_proto_carries_enum_config(self):
        """An enum's allowed values reach the wire so the backend can validate against them."""
        attr = self._attribute(AttributeKind.ENUM, "premium", {"values": ["basic", "premium"]})
        proto = attr.build_create_proto()

        self.assertEqual(proto.type.kind, 3)
        self.assertEqual(list(proto.type.enum_config.values), ["basic", "premium"])

    def test_string_attribute_writes_no_typed_values(self):
        """A string attribute sends exactly what it always sent."""
        proto = self._attribute(AttributeKind.STRING, "hello").build_create_proto()

        self.assertEqual(proto.type.kind, 0)
        self.assertEqual(dict(proto.variant_values.values), {"VARIANT-default": "hello"})
        self.assertFalse(proto.variant_values.HasField("typed_values"))

    def test_update_proto_carries_type_and_values(self):
        """An update pushes the declared type alongside the values."""
        attr = self._attribute(AttributeKind.BOOLEAN, True)
        proto = attr.build_update_proto()

        self.assertEqual(proto.type.kind, 2)
        self.assertEqual(dict(proto.variant_values.values), {"VARIANT-default": "true"})
        self.assertEqual(dict(proto.variant_values.typed_values), {"VARIANT-default": True})


class TypedVariantAttributeYamlTests(unittest.TestCase):
    """Tests for how typed values are written to and read back from YAML."""

    ALL_KINDS = [
        (AttributeKind.STRING, "hello", None),
        (AttributeKind.NUMBER, 3, None),
        (AttributeKind.NUMBER, 2.5, None),
        (AttributeKind.BOOLEAN, True, None),
        (AttributeKind.BOOLEAN, False, None),
        (AttributeKind.ENUM, "premium", {"values": ["basic", "premium"]}),
        (AttributeKind.OBJECT, {"a": [1, 2]}, None),
        (AttributeKind.NUMBER, None, None),
    ]

    @staticmethod
    def _attribute(kind, value, config):
        return VariantAttribute(
            resource_id="attr-test",
            name="test_attr",
            mappings={"VARIANT-default": value},
            kind=kind,
            config=config,
        )

    def test_values_are_written_in_their_declared_type(self):
        """A number is written as a number, not as text."""
        for kind, value, config in self.ALL_KINDS:
            with self.subTest(kind=kind, value=value):
                written = self._attribute(kind, value, config).to_yaml_dict()["values"]
                self.assertEqual(written["VARIANT-default"], value)

    def test_round_trip_through_yaml_preserves_every_kind(self):
        """Dump then load gives back the same native value and the same hash."""
        for kind, value, config in self.ALL_KINDS:
            with self.subTest(kind=kind, value=value):
                attribute = self._attribute(kind, value, config)
                read_back = VariantAttribute.from_yaml_dict(
                    resource_utils.load_yaml(resource_utils.dump_yaml(attribute.to_yaml_dict())),
                    "attr-test",
                )
                self.assertEqual(read_back.mappings, attribute.mappings)
                self.assertEqual(read_back.kind, attribute.kind)
                self.assertEqual(read_back.compute_hash(), attribute.compute_hash())

    def test_quoted_values_are_still_accepted(self):
        """A hand-written or legacy quoted value reads as its declared type."""
        cases = [
            (AttributeKind.NUMBER, "3", None, 3),
            (AttributeKind.NUMBER, 3, None, 3),
            (AttributeKind.BOOLEAN, "true", None, True),
            (AttributeKind.BOOLEAN, True, None, True),
            (AttributeKind.OBJECT, '{"a":1}', None, {"a": 1}),
            (AttributeKind.OBJECT, {"a": 1}, None, {"a": 1}),
            # An unquoted scalar under a string attribute reads as its text rather
            # than failing validation for being a number.
            (AttributeKind.STRING, 8080, None, "8080"),
        ]
        for kind, written, config, expected in cases:
            with self.subTest(kind=kind, written=written):
                attribute = VariantAttribute.from_yaml_dict(
                    {
                        "name": "x",
                        "kind": kind.value,
                        "config": config,
                        "values": {"VARIANT-default": written},
                    },
                    "attr-x",
                )
                self.assertEqual(attribute.mappings["VARIANT-default"], expected)

    def test_both_spellings_hash_the_same(self):
        """`3` and `"3"` are the same attribute, so neither shows as a diff."""
        native = VariantAttribute.from_yaml_dict(
            {"name": "x", "kind": "number", "values": {"v": 3}}, "attr-x"
        )
        quoted = VariantAttribute.from_yaml_dict(
            {"name": "x", "kind": "number", "values": {"v": "3"}}, "attr-x"
        )
        self.assertEqual(native.compute_hash(), quoted.compute_hash())

    def test_string_values_that_look_like_scalars_stay_strings(self):
        """A string attribute holding "3" or "true" must not be re-read as a number or bool.

        Otherwise every project with a numeric-looking ID or phone number would start
        failing type validation the first time it round-tripped through YAML.
        """
        values = {
            "VARIANT-default": "3",
            "VARIANT-b": "true",
            "VARIANT-c": "+12125551234",
            "VARIANT-d": "0123",
            "VARIANT-e": "1.0",
        }
        attribute = VariantAttribute(resource_id="attr-test", name="test_attr", mappings=values)

        read_back = VariantAttribute.from_yaml_dict(
            resource_utils.load_yaml(resource_utils.dump_yaml(attribute.to_yaml_dict())),
            "attr-test",
        )

        self.assertEqual(read_back.mappings, values)
        for value in read_back.mappings.values():
            self.assertIsInstance(value, str)

    def test_an_untyped_attribute_is_written_exactly_as_before(self):
        """A project that never adopts a type sees no change to its file at all."""
        attribute = VariantAttribute(
            resource_id="attr-test",
            name="office_phone",
            mappings={"VARIANT-default": "+12125551234", "VARIANT-b": ""},
        )
        self.assertEqual(
            attribute.to_yaml_dict(),
            {
                "name": "office_phone",
                "values": {"VARIANT-default": "+12125551234", "VARIANT-b": ""},
            },
        )


class TypedVariantAttributeProjectionTests(unittest.TestCase):
    """Tests for reading typed variant attributes out of a projection."""

    variant_mapping = ResourceMapping(
        resource_id="VARIANT-default",
        resource_type=Variant,
        resource_name="default",
        file_path="",
        flow_name=None,
        resource_prefix=None,
    )

    @staticmethod
    def _projection(attribute_type, values, typed_values=None):
        variant_values = {"id": "VARIANT-default", "values": values}
        if typed_values is not None:
            variant_values["typedValues"] = typed_values
        attribute = {"name": "test_attr", "archived": False}
        if attribute_type is not None:
            attribute["type"] = attribute_type
        return {
            "variantManagement": {
                "attributes": {"entities": {"attr-test": attribute}},
                "variantAttributeValues": {"entities": {"VARIANT-default": variant_values}},
            }
        }

    def test_untyped_attribute_reads_as_string(self):
        """An attribute that predates types carries the schema's default and reads as STRING.

        `type` is never actually absent from a projection — the API schema defaults it to
        `{kind: STRING}`, which is also why `from_projection` can use a missing `type` as
        its auth-filtered sentinel. So a pre-types attribute arrives as kind 0, not as no
        type at all.
        """
        attributes = VariantAttribute.from_projection(
            self._projection({"kind": 0}, {"attr-test": "hello"})
        )
        attribute = attributes["attr-test"]
        self.assertEqual(attribute.kind, AttributeKind.STRING)
        self.assertEqual(attribute.mappings, {"VARIANT-default": "hello"})

    def test_attribute_with_no_type_is_withheld_not_untyped(self):
        """A missing `type` means auth-filtered, so the attribute is stubbed for references.

        Pins the boundary between this change and the auth-filtering in #299/#300: a
        missing `type` must not be read as "untyped", or a withheld attribute would come
        back as an empty STRING one and get pushed as a real edit.
        """
        attributes = VariantAttribute.from_projection(
            self._projection(None, {"attr-test": "hello"})
        )
        attribute = attributes["attr-test"]
        self.assertTrue(attribute.slim)
        self.assertEqual(attribute.mappings, {})

    def test_read_attribute_type_defaults_to_string(self):
        """The parser itself still tolerates a missing or malformed type."""
        for type_data in (None, {}, "nonsense"):
            with self.subTest(type_data=type_data):
                self.assertEqual(_read_attribute_type(type_data), (AttributeKind.STRING, {}))

    def test_stale_enum_config_is_dropped_when_the_kind_is_not_enum(self):
        """Changing an attribute away from enum leaves its old config on the platform.

        The kind is what the attribute is; a config that no longer belongs to it is
        stale data. Reading it back would write a config the kind can't have into the
        YAML, and the next push would fail its own validation.
        """
        for kind in (0, 1, 2, 4):
            with self.subTest(kind=kind):
                attributes = VariantAttribute.from_projection(
                    self._projection(
                        {
                            "kind": kind,
                            "config": {
                                "$case": "enumConfig",
                                "value": {"values": ["basic", "premium"]},
                            },
                        },
                        {"attr-test": ""},
                    )
                )
                attribute = attributes["attr-test"]
                self.assertEqual(attribute.config, {})
                self.assertNotIn("config", attribute.to_yaml_dict())
                self.assertIsNone(attribute.validate(resource_mappings=[self.variant_mapping]))

    def test_enum_config_is_still_read_for_an_enum(self):
        """The drop above must not take the config an enum actually needs with it."""
        attributes = VariantAttribute.from_projection(
            self._projection(
                {
                    "kind": 3,
                    "config": {"$case": "enumConfig", "value": {"values": ["basic"]}},
                },
                {"attr-test": "basic"},
            )
        )
        self.assertEqual(attributes["attr-test"].config, {"values": ["basic"]})
        self.assertEqual(attributes["attr-test"].enum_values, ["basic"])

    def test_kind_is_read_from_either_spelling(self):
        """`kind` is numeric on the wire, but a written-out token is accepted too."""
        for raw_kind in (3, "enum", "ENUM", "ATTRIBUTE_KIND_ENUM"):
            with self.subTest(raw_kind=raw_kind):
                kind, _ = _read_attribute_type({"kind": raw_kind})
                self.assertEqual(kind, AttributeKind.ENUM)

    def test_unknown_kind_falls_back_instead_of_failing_the_pull(self):
        """An unrecognised kind reads as string, whichever way it is spelled.

        Both spellings have to degrade the same way: a pull covers every attribute in
        the project, so raising here would fail the whole pull over one odd value —
        the crash-on-odd-projection-data that #299 removed from this read path.
        """
        for raw_kind in (99, -1, "garbage", "ATTRIBUTE_KIND_NONSENSE", ""):
            with self.subTest(raw_kind=raw_kind):
                self.assertEqual(
                    _read_attribute_type({"kind": raw_kind}), (AttributeKind.STRING, {})
                )

    def test_typed_values_win_over_the_legacy_string_map(self):
        """The native value is the source of truth when the two disagree."""
        attributes = VariantAttribute.from_projection(
            self._projection({"kind": 1}, {"attr-test": "3"}, {"attr-test": 7})
        )
        attribute = attributes["attr-test"]
        self.assertEqual(attribute.kind, AttributeKind.NUMBER)
        self.assertEqual(attribute.mappings, {"VARIANT-default": 7})

    def test_falls_back_to_the_string_map_when_typed_values_are_malformed(self):
        """A typedValues that isn't a mapping is discarded rather than merged.

        The fallback still reads as its declared kind — the legacy string map is the
        only place a pre-types project ever stored a value.
        """
        attributes = VariantAttribute.from_projection(
            self._projection({"kind": 1}, {"attr-test": "3"}, ["not", "a", "mapping"])
        )
        self.assertEqual(attributes["attr-test"].mappings, {"VARIANT-default": 3})

    def test_legacy_values_parse_against_the_declared_kind(self):
        """An attribute typed in the UI but never re-saved has values only in the string map."""
        cases = [
            ({"kind": 1}, "3", 3),
            ({"kind": 1}, "2.5", 2.5),
            ({"kind": 2}, "true", True),
            ({"kind": 2}, "false", False),
            ({"kind": 4}, '{"a":1}', {"a": 1}),
        ]
        for attribute_type, stored, expected in cases:
            with self.subTest(stored=stored):
                attributes = VariantAttribute.from_projection(
                    self._projection(attribute_type, {"attr-test": stored})
                )
                self.assertEqual(attributes["attr-test"].mappings["VARIANT-default"], expected)

    def test_reads_every_kind(self):
        """Each proto ordinal maps to its kind."""
        for ordinal, kind in enumerate(
            [
                AttributeKind.STRING,
                AttributeKind.NUMBER,
                AttributeKind.BOOLEAN,
                AttributeKind.ENUM,
                AttributeKind.OBJECT,
            ]
        ):
            with self.subTest(kind=kind):
                attributes = VariantAttribute.from_projection(
                    self._projection({"kind": ordinal}, {"attr-test": ""})
                )
                self.assertEqual(attributes["attr-test"].kind, kind)

    def test_reads_enum_config_from_the_oneof_wrapper(self):
        """Projections wrap the config oneof the way ts-proto does; it is flattened here."""
        attributes = VariantAttribute.from_projection(
            self._projection(
                {"kind": 3, "config": {"$case": "enumConfig", "value": {"values": ["a", "b"]}}},
                {"attr-test": "a"},
            )
        )
        attribute = attributes["attr-test"]
        self.assertEqual(attribute.kind, AttributeKind.ENUM)
        self.assertEqual(attribute.config, {"values": ["a", "b"]})
        self.assertEqual(attribute.enum_values, ["a", "b"])

    def test_reads_a_kind_given_as_a_token(self):
        """A token kind is accepted rather than silently read as STRING."""
        for token in ("ENUM", "enum", "ATTRIBUTE_KIND_ENUM"):
            with self.subTest(token=token):
                attributes = VariantAttribute.from_projection(
                    self._projection(
                        {"kind": token, "enumConfig": {"values": ["a"]}}, {"attr-test": "a"}
                    )
                )
                self.assertEqual(attributes["attr-test"].kind, AttributeKind.ENUM)

    def test_reads_enum_config_set_directly(self):
        """An older payload that sets the oneof member directly is still understood."""
        attributes = VariantAttribute.from_projection(
            self._projection({"kind": 3, "enumConfig": {"values": ["a"]}}, {"attr-test": "a"})
        )
        self.assertEqual(attributes["attr-test"].config, {"values": ["a"]})

    def test_whole_numbers_off_the_wire_stay_ints(self):
        """A Struct holds every number as a double; 3.0 must read back as 3."""
        attributes = VariantAttribute.from_projection(
            self._projection({"kind": 1}, {"attr-test": "3"}, {"attr-test": 3.0})
        )
        self.assertEqual(attributes["attr-test"].mappings["VARIANT-default"], 3)

    def test_save_and_read_round_trips_every_kind_through_a_real_file(self):
        """Every kind survives save -> disk -> read_local_resource with its type intact."""
        import tempfile

        mapping = ResourceMapping(
            resource_id="VARIANT-default",
            resource_type=Variant,
            resource_name="default",
            file_path="",
            flow_name=None,
            resource_prefix=None,
        )
        attributes = [
            VariantAttribute(
                resource_id="attr-retries",
                name="max_retries",
                mappings={"VARIANT-default": 3},
                kind=AttributeKind.NUMBER,
            ),
            VariantAttribute(
                resource_id="attr-alcohol",
                name="serves_alcohol",
                mappings={"VARIANT-default": True},
                kind=AttributeKind.BOOLEAN,
            ),
            VariantAttribute(
                resource_id="attr-tier",
                name="tier",
                mappings={"VARIANT-default": "premium"},
                kind=AttributeKind.ENUM,
                config={"values": ["basic", "premium"]},
            ),
            VariantAttribute(
                resource_id="attr-menu",
                name="menu",
                mappings={"VARIANT-default": {"categories": ["pizza"], "currency": "USD"}},
                kind=AttributeKind.OBJECT,
            ),
            VariantAttribute(
                resource_id="attr-greeting",
                name="greeting",
                mappings={"VARIANT-default": "hello"},
            ),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            MultiResourceYamlResource._file_cache.clear()
            for attribute in attributes:
                attribute.save(tmpdir, resource_mappings=[mapping])

            MultiResourceYamlResource._file_cache.clear()
            for attribute in attributes:
                with self.subTest(kind=attribute.kind):
                    read_back = VariantAttribute.read_local_resource(
                        file_path=os.path.join(tmpdir, attribute.file_path),
                        resource_id=attribute.resource_id,
                        resource_name=attribute.name,
                        resource_mappings=[mapping],
                    )
                    self.assertEqual(read_back.kind, attribute.kind)
                    self.assertEqual(read_back.mappings, attribute.mappings)
                    self.assertEqual(read_back.config, attribute.config)
                    # Equal hashes mean a pulled project shows no phantom diff on status.
                    self.assertEqual(read_back.compute_hash(), attribute.compute_hash())
                    read_back.validate(resource_mappings=[mapping])

    def test_projection_round_trips_through_yaml_without_diffing(self):
        """A typed attribute pulled and re-read produces the same hash, so status stays clean."""
        attributes = VariantAttribute.from_projection(
            self._projection(
                {"kind": 3, "config": {"$case": "enumConfig", "value": {"values": ["a", "b"]}}},
                {"attr-test": "a"},
                {"attr-test": "a"},
            )
        )
        pulled = attributes["attr-test"]
        reloaded = VariantAttribute.from_yaml_dict(pulled.to_yaml_dict(), "attr-test")
        self.assertEqual(pulled.compute_hash(), reloaded.compute_hash())


class MultiResourceYamlResourceCacheTests(unittest.TestCase):
    """Tests for MultiResourceYamlResource file cache behavior."""

    def setUp(self):
        """Clear the file cache before each test to avoid cross-test pollution."""
        MultiResourceYamlResource._file_cache.clear()

    def test_multiple_reads_from_same_file_only_read_once(self):
        """Multiple read_local_resource calls for the same file should only read from disk once."""
        content = """sms_templates:
- name: template_a
  text: Text A
  env_phone_numbers:
    sandbox: ''
    pre_release: ''
    live: '+447700102347'
- name: template_b
  text: Text B
  env_phone_numbers:
    sandbox: ''
    pre_release: ''
    live: '+447700102347'
"""
        read_count = 0

        def count_reads(path):
            nonlocal read_count
            read_count += 1
            return content

        def exists_sms(path):
            return "sms_templates.yaml" in str(path)

        def isfile_sms(path):
            return "sms_templates.yaml" in str(path)

        def getmtime_sms(path):
            return 1.0 if "sms_templates.yaml" in str(path) else os.path.getmtime(path)

        with (
            unittest.mock.patch("poly.resources.resource.os.path.exists", side_effect=exists_sms),
            unittest.mock.patch("poly.resources.resource.os.path.isfile", side_effect=isfile_sms),
            unittest.mock.patch(
                "poly.resources.resource.os.path.getmtime", side_effect=getmtime_sms
            ),
            unittest.mock.patch(
                "poly.resources.resource.Resource.read_from_file",
                side_effect=count_reads,
            ),
        ):
            SMSTemplate.read_local_resource(
                file_path="config/sms_templates.yaml/sms_templates/template_a",
                resource_id="id-a",
                resource_name="template_a",
            )
            SMSTemplate.read_local_resource(
                file_path="config/sms_templates.yaml/sms_templates/template_b",
                resource_id="id-b",
                resource_name="template_b",
            )
        self.assertEqual(read_count, 1, "read_from_file should be called once for both resources")

    def test_save_updates_cache_so_next_read_sees_new_content(self):
        """After save(), cache is updated so next read sees the written content without re-reading."""
        import tempfile

        base_path = tempfile.mkdtemp()
        sms_file = os.path.join(base_path, "config", "sms_templates.yaml")
        os.makedirs(os.path.dirname(sms_file), exist_ok=True)
        initial_content = """sms_templates:
- name: only_one
  text: Original
  env_phone_numbers:
    sandbox: ''
    pre_release: ''
    live: '+447700102347'
"""
        with open(sms_file, "w") as f:
            f.write(initial_content)
        try:
            r1 = SMSTemplate.read_local_resource(
                file_path=os.path.join(sms_file, "sms_templates", "only_one"),
                resource_id="id-1",
                resource_name="only_one",
            )
            self.assertEqual(r1.text, "Original")
            r1.text = "Updated"
            r1.save(base_path)
            r2 = SMSTemplate.read_local_resource(
                file_path=os.path.join(sms_file, "sms_templates", "only_one"),
                resource_id="id-1",
                resource_name="only_one",
            )
            self.assertEqual(r2.text, "Updated", "Next read after save should see updated content")
        finally:
            import shutil

            shutil.rmtree(base_path, ignore_errors=True)

    def test_mtime_change_refreshes_cache(self):
        """When file mtime changes (e.g. external edit), next read re-reads from disk."""
        content_v1 = """sms_templates:
- name: only
  text: First
  env_phone_numbers:
    sandbox: ''
    pre_release: ''
    live: '+447700102347'
"""
        content_v2 = """sms_templates:
- name: only
  text: Second
  env_phone_numbers:
    sandbox: ''
    pre_release: ''
    live: '+447700102347'
"""
        mtime = [1.0]

        def getmtime_sms(path):
            if "sms_templates.yaml" in str(path):
                return mtime[0]
            return os.path.getmtime(path)

        def exists_sms(path):
            return "sms_templates.yaml" in str(path)

        def isfile_sms(path):
            return "sms_templates.yaml" in str(path)

        def read_return_v1_or_v2(path):
            return content_v2 if mtime[0] == 2.0 else content_v1

        with (
            unittest.mock.patch("poly.resources.resource.os.path.exists", side_effect=exists_sms),
            unittest.mock.patch("poly.resources.resource.os.path.isfile", side_effect=isfile_sms),
            unittest.mock.patch(
                "poly.resources.resource.os.path.getmtime", side_effect=getmtime_sms
            ),
            unittest.mock.patch(
                "poly.resources.resource.Resource.read_from_file",
                side_effect=read_return_v1_or_v2,
            ),
        ):
            r1 = SMSTemplate.read_local_resource(
                file_path="config/sms_templates.yaml/sms_templates/only",
                resource_id="id-1",
                resource_name="only",
            )
            self.assertEqual(r1.text, "First")
            mtime[0] = 2.0
            r2 = SMSTemplate.read_local_resource(
                file_path="config/sms_templates.yaml/sms_templates/only",
                resource_id="id-1",
                resource_name="only",
            )
            self.assertEqual(r2.text, "Second", "After mtime change, read should see new content")


class MultiResourceYamlResourceIndexTests(unittest.TestCase):
    """Name lookups in a multi-resource file, against real files on disk."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()
        self.addCleanup(MultiResourceYamlResource._file_cache.clear)
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.base_path = tmpdir.name
        self.variants_file = os.path.join(self.base_path, "config", "variant_attributes.yaml")
        self.keyphrases_file = os.path.join(
            self.base_path, "voice", "speech_recognition", "keyphrase_boosting.yaml"
        )

    @staticmethod
    def _write(file_path: str, content: str) -> None:
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content)

    @staticmethod
    def _read_disk(file_path: str) -> dict:
        with open(file_path, encoding="utf-8") as f:
            return yaml.safe_load(f)

    def _variant_path(self, clean_name: str) -> str:
        return os.path.join(self.variants_file, "variants", clean_name)

    def _attribute_path(self, clean_name: str) -> str:
        return os.path.join(self.variants_file, "attributes", clean_name)

    def _keyphrase_path(self, clean_name: str) -> str:
        return os.path.join(self.keyphrases_file, "keyphrases", clean_name)

    def test_each_thread_keeps_its_own_index(self):
        """Indexing a list on another thread doesn't evict this thread's index."""
        mine = [{"name": "a"}, {"name": "b"}]
        self.assertEqual(Variant._find_matching(mine, "b"), {"name": "b"})

        thread = threading.Thread(target=Variant._find_matching, args=([{"name": "c"}], "c"))
        thread.start()
        thread.join()

        self.assertIs(Variant._match_index[(Variant.top_level_name, Variant.resource_key)][0], mine)

    def test_first_entry_wins_when_clean_names_collide(self):
        """Read, save and delete all act on the first entry sharing a clean name."""
        self._write(
            self.variants_file,
            "variants:\n"
            "  - name: Site A\n"
            "    is_default: true\n"
            "  - name: Site-A\n"
            "  - name: other\n",
        )

        self.assertEqual(
            Variant._read_yaml_dict(self._variant_path("Site_A")),
            {"name": "Site A", "is_default": True},
        )

        Variant(resource_id="v1", name="Site A").save(self.base_path)
        self.assertEqual(
            self._read_disk(self.variants_file)["variants"],
            [{"name": "Site A"}, {"name": "Site-A"}, {"name": "other"}],
        )

        Variant.delete_resource(self._variant_path("Site_A"))
        self.assertEqual(
            self._read_disk(self.variants_file)["variants"],
            [{"name": "Site-A"}, {"name": "other"}],
        )
        self.assertEqual(Variant._read_yaml_dict(self._variant_path("Site_A")), {"name": "Site-A"})

    def test_delete_then_append_keeps_every_lookup_pointing_at_its_entry(self):
        """Deleting shifts later entries down; a following append lands at the end."""
        self._write(
            self.variants_file,
            "variants:\n  - name: alpha\n  - name: beta\n  - name: gamma\n",
        )
        Variant._read_yaml_dict(self._variant_path("alpha"))

        Variant.delete_resource(self._variant_path("beta"))
        Variant(resource_id="v4", name="delta").save(self.base_path)
        Variant(resource_id="v3", name="gamma", is_default=True).save(self.base_path)

        self.assertEqual(
            self._read_disk(self.variants_file)["variants"],
            [{"name": "alpha"}, {"name": "gamma", "is_default": True}, {"name": "delta"}],
        )
        for name, expected in (
            ("alpha", {"name": "alpha"}),
            ("gamma", {"name": "gamma", "is_default": True}),
            ("delta", {"name": "delta"}),
        ):
            with self.subTest(name=name):
                self.assertEqual(Variant._read_yaml_dict(self._variant_path(name)), expected)
        with self.assertRaises(FileNotFoundError):
            Variant._read_yaml_dict(self._variant_path("beta"))

    def test_save_that_changes_an_entry_name_moves_its_lookup(self):
        """Replacing an entry under a new name finds it by the new name only."""
        self._write(
            self.keyphrases_file,
            "keyphrases:\n"
            "  - keyphrase: old phrase\n"
            "    level: default\n"
            "  - keyphrase: kept\n"
            "    level: default\n",
        )
        KeyphraseBoosting._read_yaml_dict(self._keyphrase_path("old_phrase"))

        KeyphraseBoosting(
            resource_id="kp-1", name="old phrase", keyphrase="new phrase", level="boosted"
        ).save(self.base_path)

        self.assertEqual(
            KeyphraseBoosting._read_yaml_dict(self._keyphrase_path("new_phrase")),
            {"keyphrase": "new phrase", "level": "boosted"},
        )
        self.assertEqual(
            KeyphraseBoosting._read_yaml_dict(self._keyphrase_path("kept"))["keyphrase"], "kept"
        )
        with self.assertRaises(FileNotFoundError):
            KeyphraseBoosting._read_yaml_dict(self._keyphrase_path("old_phrase"))

    def test_numeric_and_boolean_keyphrases_do_not_break_lookups(self):
        """A bare `2024` or `true` keyphrase is found by its text, as are entries after it."""
        self._write(
            self.keyphrases_file,
            "keyphrases:\n"
            "  - keyphrase: 2024\n"
            "    level: boosted\n"
            "  - keyphrase: true\n"
            "    level: default\n"
            "  - keyphrase: PolyAI\n"
            "    level: maximum\n",
        )

        discovered = KeyphraseBoosting.discover_resources(self.base_path)
        self.assertEqual(
            discovered,
            [self._keyphrase_path(name) for name in ("2024", "true", "PolyAI")],
        )
        for path, expected in zip(discovered, ("2024", "true", "PolyAI")):
            with self.subTest(keyphrase=expected):
                keyphrase = KeyphraseBoosting.read_local_resource(
                    file_path=path, resource_id="kp", resource_name=expected
                )
                self.assertEqual(keyphrase.keyphrase, expected)

    def test_external_edit_is_seen_after_the_file_changes_on_disk(self):
        """A rewritten file is reloaded, and lookups follow its new entries."""
        self._write(self.variants_file, "variants:\n  - name: alpha\n  - name: beta\n")
        self.assertEqual(Variant._read_yaml_dict(self._variant_path("alpha")), {"name": "alpha"})

        self._write(self.variants_file, "variants:\n  - name: gamma\n  - name: beta\n")
        mtime = os.path.getmtime(self.variants_file) + 10
        os.utime(self.variants_file, (mtime, mtime))

        self.assertEqual(Variant._read_yaml_dict(self._variant_path("gamma")), {"name": "gamma"})
        with self.assertRaises(FileNotFoundError):
            Variant._read_yaml_dict(self._variant_path("alpha"))

    def test_variants_and_attributes_in_one_file_are_looked_up_independently(self):
        """Interleaved lookups and saves across both lists each find their own entries."""
        self._write(
            self.variants_file,
            "variants:\n"
            "  - name: shared\n"
            "    is_default: true\n"
            "  - name: second\n"
            "attributes:\n"
            "  - name: shared\n"
            "    values: {}\n"
            "  - name: colour\n"
            "    values: {}\n",
        )

        self.assertEqual(
            Variant._read_yaml_dict(self._variant_path("shared")),
            {"name": "shared", "is_default": True},
        )
        self.assertEqual(
            VariantAttribute._read_yaml_dict(self._attribute_path("shared")),
            {"name": "shared", "values": {}},
        )

        VariantAttribute(resource_id="a3", name="size", mappings={}).save(self.base_path)
        Variant(resource_id="v3", name="third").save(self.base_path)
        VariantAttribute.delete_resource(self._attribute_path("shared"))

        self.assertEqual(Variant._read_yaml_dict(self._variant_path("second")), {"name": "second"})
        self.assertEqual(Variant._read_yaml_dict(self._variant_path("third")), {"name": "third"})
        self.assertEqual(
            VariantAttribute._read_yaml_dict(self._attribute_path("colour"))["name"], "colour"
        )
        self.assertEqual(
            VariantAttribute._read_yaml_dict(self._attribute_path("size"))["name"], "size"
        )
        with self.assertRaises(FileNotFoundError):
            VariantAttribute._read_yaml_dict(self._attribute_path("shared"))
        on_disk = self._read_disk(self.variants_file)
        self.assertEqual([v["name"] for v in on_disk["variants"]], ["shared", "second", "third"])
        self.assertEqual([a["name"] for a in on_disk["attributes"]], ["colour", "size"])


class ChannelSettingsDictFormatTests(unittest.TestCase):
    """Tests that channel greeting/style prompt save as dict format, not list format."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_voice_greeting_saves_as_dict_not_list(self):
        """VoiceGreeting.save() produces greeting: { key: value } not greeting: [ - key: value ]."""
        import shutil
        import tempfile

        base_path = tempfile.mkdtemp()
        config_file = os.path.join(base_path, "voice", "configuration.yaml")
        os.makedirs(os.path.dirname(config_file), exist_ok=True)
        try:
            greeting = VoiceGreeting(
                resource_id="voice_greeting",
                name="voice_greeting",
                welcome_message="Hello, I do want to help you",
                language_code="en-GB",
            )
            greeting.save(base_path)
            with open(config_file) as f:
                content = f.read()
            data = yaml.safe_load(content)
            self.assertIsInstance(data["greeting"], dict, "greeting should be a dict, not a list")
            self.assertEqual(data["greeting"]["welcome_message"], "Hello, I do want to help you")
            self.assertEqual(data["greeting"]["language_code"], "en-GB")
            self.assertNotIn("- welcome_message", content, "Should not have list format with '-'")
        finally:
            shutil.rmtree(base_path, ignore_errors=True)

    def test_voice_style_prompt_saves_as_dict_not_list(self):
        """VoiceStylePrompt.save() produces style_prompt: { key: value } not list format."""
        import shutil
        import tempfile

        base_path = tempfile.mkdtemp()
        config_file = os.path.join(base_path, "voice", "configuration.yaml")
        os.makedirs(os.path.dirname(config_file), exist_ok=True)
        try:
            style_prompt = VoiceStylePrompt.from_yaml_dict(
                {"prompt": "You are helpful."},
                resource_id="voice_style_prompt",
                name="voice_style_prompt",
            )
            style_prompt.save(base_path)
            with open(config_file) as f:
                content = f.read()
            data = yaml.safe_load(content)
            self.assertIsInstance(
                data["style_prompt"], dict, "style_prompt should be a dict, not a list"
            )
            self.assertEqual(data["style_prompt"]["prompt"], "You are helpful.")
            self.assertNotIn("- prompt", content, "Should not have list format with '-'")
        finally:
            shutil.rmtree(base_path, ignore_errors=True)

    def test_chat_greeting_saves_as_dict_not_list(self):
        """ChatGreeting.save() produces greeting: { key: value } in chat config."""
        import shutil
        import tempfile

        base_path = tempfile.mkdtemp()
        config_file = os.path.join(base_path, "chat", "configuration.yaml")
        os.makedirs(os.path.dirname(config_file), exist_ok=True)
        try:
            greeting = ChatGreeting(
                resource_id="chat_greeting",
                name="chat_greeting",
                welcome_message="Welcome to chat!",
                language_code="en-US",
            )
            greeting.save(base_path)
            with open(config_file) as f:
                content = f.read()
            data = yaml.safe_load(content)
            self.assertIsInstance(data["greeting"], dict, "greeting should be a dict, not a list")
            self.assertEqual(data["greeting"]["welcome_message"], "Welcome to chat!")
            self.assertEqual(data["greeting"]["language_code"], "en-US")
            self.assertNotIn("- welcome_message", content, "Should not have list format with '-'")
        finally:
            shutil.rmtree(base_path, ignore_errors=True)

    def test_chat_style_prompt_saves_as_dict_not_list(self):
        """ChatStylePrompt.save() produces style_prompt: { key: value } in chat config."""
        import shutil
        import tempfile

        base_path = tempfile.mkdtemp()
        config_file = os.path.join(base_path, "chat", "configuration.yaml")
        os.makedirs(os.path.dirname(config_file), exist_ok=True)
        try:
            style_prompt = ChatStylePrompt.from_yaml_dict(
                {"prompt": "You are a friendly assistant."},
                resource_id="chat_style_prompt",
                name="chat_style_prompt",
            )
            style_prompt.save(base_path)
            with open(config_file) as f:
                content = f.read()
            data = yaml.safe_load(content)
            self.assertIsInstance(
                data["style_prompt"], dict, "style_prompt should be a dict, not a list"
            )
            self.assertEqual(data["style_prompt"]["prompt"], "You are a friendly assistant.")
            self.assertNotIn("- prompt", content, "Should not have list format with '-'")
        finally:
            shutil.rmtree(base_path, ignore_errors=True)

    def test_channel_greeting_file_paths(self):
        """VoiceGreeting and ChatGreeting use correct channel config paths."""
        vg = VoiceGreeting(resource_id="vg", name="vg", welcome_message="Hi", language_code="en-GB")
        cg = ChatGreeting(
            resource_id="cg", name="cg", welcome_message="Hello", language_code="en-US"
        )
        self.assertIn("voice", vg.file_path)
        self.assertIn("chat", cg.file_path)
        self.assertIn("configuration.yaml", vg.file_path)
        self.assertIn("configuration.yaml", cg.file_path)


class HandoffTests(unittest.TestCase):
    def test_init_to_yaml_dict_roundtrip(self):
        """Init from kwargs (dict sip_config), to_yaml_dict has no references, from_yaml_dict roundtrip."""
        h = Handoff(
            resource_id="ho-1",
            name="Default",
            description="Main handoff",
            is_default=True,
            sip_config={
                "method": "invite",
                "phone_number": "+44",
                "outbound_endpoint": "sip:foo",
                "outbound_encryption": "TLS/SRTP",
            },
            sip_headers=[{"key": "X-Foo", "value": "bar"}],
        )
        d = h.to_yaml_dict()
        self.assertNotIn("references", d)
        self.assertEqual(d["name"], "Default")
        self.assertEqual(d["sip_config"]["method"], "invite")
        self.assertEqual(d["sip_headers"][0]["key"], "X-Foo")
        h2 = Handoff.from_yaml_dict(d, "ho-1", "Default")
        self.assertEqual(h2.name, h.name)
        self.assertEqual(h2.sip_config.method, h.sip_config.method)
        self.assertEqual(h2.sip_headers, h.sip_headers)

    def test_file_path_command_type_prefix(self):
        """file_path, command_type, get_resource_prefix return expected values."""
        h = Handoff(
            resource_id="ho-1", name="My Handoff", sip_config={"method": "bye"}, sip_headers=[]
        )
        self.assertIn("config", h.file_path)
        self.assertIn("handoffs.yaml", h.file_path)
        self.assertIn("handoffs", h.file_path)
        self.assertEqual(h.command_type, "handoff")
        self.assertEqual(Handoff.get_resource_prefix(), "ho")

    def test_build_protos(self):
        """build_create_proto, build_update_proto, build_delete_proto set id/name and sip_headers."""
        h = Handoff(
            resource_id="ho-id",
            name="Test",
            description="Desc",
            is_default=False,
            sip_config={"method": "refer", "phone_number": "+1"},
            sip_headers=[{"key": "K", "value": "V"}],
        )
        create = h.build_create_proto()
        update = h.build_update_proto()
        delete = h.build_delete_proto()
        self.assertEqual(create.id, "ho-id")
        self.assertEqual(create.name, "Test")
        self.assertEqual(update.description, "Desc")
        self.assertTrue(create.active and update.active)
        self.assertEqual(delete.id, "ho-id")
        self.assertEqual(len(create.sip_headers.headers), 1)
        self.assertEqual(create.sip_headers.headers[0].key, "K")

    def test_validate_and_validate_collection(self):
        """validate raises for missing name, invalid method, invalid encryption; validate_collection for 0/2 defaults."""
        with self.assertRaises(ValueError) as cm:
            Handoff(
                resource_id="x", name="", sip_config={"method": "bye"}, sip_headers=[]
            ).validate()
        self.assertIn("name is required", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            Handoff(
                resource_id="x", name="H", sip_config={"method": "invalid"}, sip_headers=[]
            ).validate()
        self.assertIn("Invalid SIP method", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            Handoff(
                resource_id="x",
                name="H",
                sip_config={"method": "invite", "outbound_encryption": "bad"},
                sip_headers=[],
            ).validate()
        self.assertIn("Invalid encryption", str(cm.exception))
        Handoff(resource_id="x", name="H", sip_config={"method": "bye"}, sip_headers=[]).validate()
        with self.assertRaises(ValueError):
            Handoff.validate_collection({})
        with self.assertRaises(ValueError):
            Handoff.validate_collection(
                {
                    "a": Handoff(
                        resource_id="1",
                        name="A",
                        sip_config={"method": "bye"},
                        sip_headers=[],
                        is_default=True,
                    ),
                    "b": Handoff(
                        resource_id="2",
                        name="B",
                        sip_config={"method": "bye"},
                        sip_headers=[],
                        is_default=True,
                    ),
                }
            )
        Handoff.validate_collection(
            {
                "a": Handoff(
                    resource_id="1",
                    name="A",
                    sip_config={"method": "bye"},
                    sip_headers=[],
                    is_default=True,
                ),
            }
        )

    @staticmethod
    def _handoff(**kwargs) -> Handoff:
        defaults = {"resource_id": "ho-1", "name": "H", "sip_config": {"method": "bye"}}
        defaults.update(kwargs)
        return Handoff(**defaults)

    def test_validate_refuses_a_non_bool_transfer_test_calls(self):
        """A quoted or empty value would silently change whether test calls transfer."""
        self._handoff(transfer_test_calls=False).validate()
        for value in ("false", None, 0):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "transfer_test_calls"):
                    self._handoff(transfer_test_calls=value).validate()

    def test_validate_fields_at_their_length_limits_pass(self):
        """Name, description, phone number and outbound endpoint at their limits are valid."""
        self._handoff(
            name="n" * 100,
            description="d" * 300,
            sip_config={
                "method": "invite",
                "phone_number": "1" * 100,
                "outbound_endpoint": "e" * 100,
                "outbound_encryption": "TLS/SRTP",
            },
        ).validate()
        self._handoff(sip_config={"method": "refer", "phone_number": "1" * 100}).validate()

    def test_validate_field_over_its_length_limit_raises_value_error(self):
        """Each length-limited field fails one character over its limit, naming the limit."""
        invite = {"method": "invite", "outbound_encryption": "TLS/SRTP"}
        cases = [
            ({"name": "n" * 101}, "name is longer than 100 characters"),
            ({"description": "d" * 301}, "description is longer than 300 characters"),
            (
                {"sip_config": {**invite, "phone_number": "1" * 101}},
                "phone_number is longer than 100 characters",
            ),
            (
                {"sip_config": {"method": "refer", "phone_number": "1" * 101}},
                "phone_number is longer than 100 characters",
            ),
            (
                {"sip_config": {**invite, "outbound_endpoint": "e" * 101}},
                "outbound_endpoint is longer than 100 characters",
            ),
        ]
        for kwargs, message in cases:
            with self.subTest(message=message):
                with self.assertRaises(ValueError) as cm:
                    self._handoff(**kwargs).validate()
                self.assertIn(message, str(cm.exception))

    def test_validate_sip_headers_within_the_limits_pass(self):
        """Header names of allowed characters and printable ASCII values are valid."""
        self._handoff(
            sip_headers=[
                {"key": "X-Reason", "value": "escalation"},
                {"key": "k" * 100, "value": "v" * 1000},
                {"key": "A!#$%&'*+-.^_~9", "value": ' ~ printable: {"a": 1}'},
            ]
        ).validate()

    def test_validate_sip_header_with_empty_key_is_ignored(self):
        """A header with an empty key is left out of the push, so it is not checked."""
        handoff = self._handoff(
            sip_headers=[{"key": "", "value": 5}, {"key": "X-Kept", "value": "v"}]
        )
        handoff.validate()
        self.assertEqual(
            [h.key for h in handoff.build_create_proto().sip_headers.headers], ["X-Kept"]
        )

    def test_validate_malformed_sip_header_raises_value_error(self):
        """A header that is not a text key and a text value fails in validate."""
        cases = [
            ([{"key": "X-Count", "value": 5}], "needs a text 'key' and 'value'"),
            ([{"key": 5, "value": "v"}], "needs a text 'key' and 'value'"),
            ([{"key": "X-No-Value"}], "needs a text 'key' and 'value'"),
        ]
        for sip_headers, message in cases:
            with self.subTest(sip_headers=sip_headers):
                with self.assertRaises(ValueError) as cm:
                    self._handoff(sip_headers=sip_headers).validate()
                self.assertIn(message, str(cm.exception))

    def test_validate_sip_header_outside_the_limits_raises_value_error(self):
        """A header name or value that is too long or has disallowed characters fails."""
        cases = [
            ("k" * 101, "v", "must be at most 100 letters, digits"),
            ("X Reason", "v", "must be at most 100 letters, digits"),
            ("X:Reason", "v", "must be at most 100 letters, digits"),
            ("X-Reason\n", "v", "must be at most 100 letters, digits"),
            ("X-Reason", "v" * 1001, "must be at most 1000 printable ASCII"),
            ("X-Reason", "caf\u00e9", "must be at most 1000 printable ASCII"),
            ("X-Reason", "a\tb", "must be at most 1000 printable ASCII"),
            ("X-Reason", "line\n", "must be at most 1000 printable ASCII"),
        ]
        for key, value, message in cases:
            with self.subTest(key=key, value=value):
                with self.assertRaises(ValueError) as cm:
                    self._handoff(sip_headers=[{"key": key, "value": value}]).validate()
                self.assertIn(message, str(cm.exception))

    def test_make_pretty_from_pretty_discover(self):
        """make_pretty/from_pretty pass through to utils; discover_resources returns [] when no file, paths when file exists."""
        content = "name: Test\nsip_config:\n  method: bye\n"
        self.assertEqual(Handoff.make_pretty(content, []), content)
        self.assertEqual(Handoff.from_pretty(content, []), content)
        self.assertEqual(Handoff.discover_resources("/nonexistent"), [])
        handoffs_yaml = "handoffs:\n- name: H1\n  description: ''\n  is_default: true\n  sip_config:\n    method: bye\n  sip_headers: []\n"
        base_path = "."
        path = os.path.join(base_path, "config", "handoffs.yaml")

        def exists_handoff(p):
            return path in str(p) or os.path.exists(p)

        def isfile_handoff(p):
            return path in str(p) or os.path.isfile(p)

        def getmtime_handoff(p):
            return 1.0 if path in str(p) else os.path.getmtime(p)

        with mock_read_from_file({path: handoffs_yaml}):
            with (
                unittest.mock.patch(
                    "poly.resources.handoff.os.path.exists", side_effect=exists_handoff
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_handoff
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_handoff
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_handoff
                ),
            ):
                discovered = Handoff.discover_resources(base_path)
        self.assertEqual(len(discovered), 1)
        self.assertIn("handoffs", discovered[0])
        self.assertIn("H1", discovered[0])


def _reason_mappings() -> list[ResourceMapping]:
    """A destination and a variable, as a project with both maps them."""
    return [
        ResourceMapping(
            resource_id="HANDOFF-1",
            resource_type=Handoff,
            resource_name="Front desk",
            file_path=None,
            flow_name=None,
            resource_prefix="ho",
        ),
        ResourceMapping(
            resource_id="VAR-1",
            resource_type=Variable,
            resource_name="caller_name",
            file_path=None,
            flow_name=None,
            resource_prefix="vrbl",
        ),
    ]


class HandoffReasonTests(unittest.TestCase):
    @staticmethod
    def _reason(**changes) -> HandoffReason:
        fields = {
            "resource_id": "R",
            "name": "Complaint",
            "description": "The caller complains.",
            "call": ReasonOutcome(kind="message", message="Apologise."),
        }
        return HandoffReason(**{**fields, **changes})

    def test_yaml_round_trip_keeps_every_outcome_shape(self):
        """to_yaml_dict -> from_yaml_dict gives back the same reason."""
        reason = self._reason(
            key="COMPLAINT",
            call=ReasonOutcome(kind="transfer", destination_id="HANDOFF-1", wording="Hold on."),
            chat=ReasonOutcome(kind="not_offered"),
        )
        again = HandoffReason.from_yaml_dict(reason.to_yaml_dict(), "R")
        self.assertEqual(again, reason)
        self.assertEqual(again.to_yaml_dict()["chat"], "not_offered")

    def test_file_path_is_inside_handoffs_yaml(self):
        """A reason lives under `reasons` in config/handoffs.yaml."""
        self.assertEqual(
            self._reason(name="Can't help").file_path,
            os.path.join("config", "handoffs.yaml", "reasons", "Can_t_help"),
        )

    def test_outcome_shape_is_strict(self):
        """Any outcome other than the three shapes is refused."""
        cases = [
            ({"transfer_to": "X", "message": "Y"}, "can't go with"),
            ({"kind": "transfer"}, "unknown keys"),
            ("transfer", "must be `not_offered`"),
            ({"wording": "Hi"}, "needs `transfer_to` or `message`"),
        ]
        for value, error in cases:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, error):
                    ReasonOutcome.from_yaml_value(value, "call", "R")

    def test_missing_call_is_refused(self):
        """A reason needs a call outcome."""
        with self.assertRaisesRegex(ValueError, "needs a `call` outcome"):
            HandoffReason.from_yaml_dict({"name": "R", "description": "d"}, "R")

    def test_validate_applies_the_platform_rules(self):
        """Keys, descriptions, chat transfers and destinations are checked."""
        self._reason().validate(resource_mappings=[])
        cases = [
            ({"key": "lower"}, "key"),
            ({"description": " "}, "needs a description"),
            ({"chat": ReasonOutcome(kind="transfer", destination_id="H")}, "chat can't transfer"),
            ({"call": ReasonOutcome(kind="transfer", destination_id="Nowhere")}, "not a dest"),
            ({"call": ReasonOutcome(kind="message", message=" ")}, "message is empty"),
            ({"call": ReasonOutcome(kind="message", message="x" * 301)}, "longer than 300"),
        ]
        for changes, error in cases:
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(ValueError, error):
                    self._reason(**changes).validate(resource_mappings=[])

    def test_validate_collection_refuses_duplicate_names_and_keys(self):
        """Names and keys are unique across reasons."""
        with self.assertRaisesRegex(ValueError, "keys must be unique"):
            HandoffReason.validate_collection(
                {"A": self._reason(key="K"), "B": self._reason(resource_id="B", name="B", key="K")}
            )
        with self.assertRaisesRegex(ValueError, "names must be unique"):
            HandoffReason.validate_collection(
                {"A": self._reason(), "B": self._reason(resource_id="B", name="complaint")}
            )

    def test_pretty_dict_shows_destination_and_variable_names(self):
        """Pull shows `transfer_to` and `{{vrbl:}}` by name; push turns them back into ids."""
        stored = {
            "name": "Complaint",
            "description": "The caller complains.",
            "call": {"transfer_to": "HANDOFF-1", "wording": "Hold on, {{vrbl:VAR-1}}."},
            "chat": {"message": "Sorry, {{vrbl:VAR-1}}."},
        }
        pretty = HandoffReason.to_pretty_dict(stored, resource_mappings=_reason_mappings())
        self.assertEqual(
            pretty["call"],
            {"transfer_to": "Front desk", "wording": "Hold on, {{vrbl:caller_name}}."},
        )
        self.assertEqual(pretty["chat"], {"message": "Sorry, {{vrbl:caller_name}}."})
        self.assertEqual(
            HandoffReason.from_pretty_dict(pretty, resource_mappings=_reason_mappings()), stored
        )

    def test_unknown_variable_fails_validation(self):
        """A `{{vrbl:}}` the project doesn't have is reported, as for other resources."""
        reason = HandoffReason.from_yaml_dict(
            HandoffReason.from_pretty_dict(
                {
                    "name": "Complaint",
                    "description": "The caller complains.",
                    "call": {"transfer_to": "Front desk", "wording": "Hi {{vrbl:nobody}}."},
                },
                resource_mappings=_reason_mappings(),
            ),
            "R",
        )
        with self.assertRaisesRegex(ValueError, "invalid references"):
            reason.validate(resource_mappings=_reason_mappings())

    def test_other_reference_types_fail_validation(self):
        """Wording and messages only take `{{vrbl:}}` references."""
        reason = self._reason(call=ReasonOutcome(kind="message", message="See {{fn:lookup}}."))
        with self.assertRaisesRegex(ValueError, "not a valid reference type"):
            reason.validate(resource_mappings=_reason_mappings())

    def test_from_projection_keeps_a_missing_destination(self):
        """A transfer to a deleted destination keeps its id, so validate reports it."""
        projection = {
            "handoff": {
                "handoffs": {"entities": {}},
                "reasons": {
                    "entities": {
                        "R": {
                            "name": "Complaint",
                            "key": "COMPLAINT",
                            "description": "d",
                            "active": True,
                            "outcomes": {
                                "call": {
                                    "outcome": {
                                        "$case": "transfer",
                                        "value": {"destinationId": "HANDOFF-GONE"},
                                    }
                                }
                            },
                        },
                        "OLD": {"name": "Old", "active": False},
                    }
                },
            }
        }
        reasons = HandoffReason.from_projection(projection)
        self.assertEqual(list(reasons), ["R"])
        self.assertEqual(reasons["R"].call.destination_id, "HANDOFF-GONE")
        self.assertIsNone(reasons["R"].chat)
        with self.assertRaisesRegex(ValueError, "HANDOFF-GONE.*not a destination"):
            reasons["R"].validate(resource_mappings=_reason_mappings())

    def test_from_projection_skips_a_reason_without_a_call_outcome(self):
        """A reason with no call outcome can't be written to the file."""
        projection = {"handoff": {"reasons": {"entities": {"R": {"name": "R", "active": True}}}}}
        with self.assertLogs("poly.resources.handoff", level="WARNING"):
            self.assertEqual(HandoffReason.from_projection(projection), {})

    def test_create_sends_the_key_and_update_does_not(self):
        """The key is set on create only; the platform fixes it afterwards."""
        reason = self._reason(key="COMPLAINT", chat=ReasonOutcome(kind="not_offered"))
        create = reason.build_create_proto()
        self.assertEqual(create.key, "COMPLAINT")
        self.assertTrue(create.outcomes.chat.HasField("not_offered"))
        self.assertFalse(self._reason().build_create_proto().HasField("key"))
        self.assertEqual(reason.build_update_proto().outcomes.call.message.message, "Apologise.")
        self.assertEqual(reason.build_delete_proto().id, "R")


class HandoffTransferMessageTests(unittest.TestCase):
    def test_chat_is_refused_when_read(self):
        """Chat has no default transfer message."""
        with self.assertRaisesRegex(ValueError, "only takes `call`"):
            HandoffTransferMessage.from_yaml_dict({"call": "Hi", "chat": "Hello"}, "id")

    def test_empty_call_transfers_without_a_line(self):
        """`call: ""` is sent as an empty message, which the platform keeps."""
        proto = HandoffTransferMessage.from_yaml_dict({"call": ""}, "id").build_update_proto()
        self.assertEqual(proto.channel, HANDOFF_CHANNEL_CALL)
        self.assertTrue(proto.HasField("message"))
        self.assertEqual(proto.message, "")

    def test_delete_unsets_the_message(self):
        """Removing the section unsets the message."""
        proto = HandoffTransferMessage(call="Hi").build_delete_proto()
        self.assertEqual(proto.channel, HANDOFF_CHANNEL_CALL)
        self.assertFalse(proto.HasField("message"))

    def test_pretty_dict_round_trips_variables(self):
        """`{{vrbl:}}` shows by name and goes back to an id."""
        stored = {"call": "One moment, {{vrbl:VAR-1}}."}
        pretty = HandoffTransferMessage.to_pretty_dict(stored, resource_mappings=_reason_mappings())
        self.assertEqual(pretty, {"call": "One moment, {{vrbl:caller_name}}."})
        self.assertEqual(
            HandoffTransferMessage.from_pretty_dict(pretty, resource_mappings=_reason_mappings()),
            stored,
        )

    def test_validate(self):
        """The message is at most 300 characters and references known variables."""
        HandoffTransferMessage(call="One moment, {{vrbl:VAR-1}}.").validate(
            resource_mappings=_reason_mappings()
        )
        with self.assertRaisesRegex(ValueError, "longer than 300"):
            HandoffTransferMessage(call="x" * 301).validate(resource_mappings=[])
        with self.assertRaisesRegex(ValueError, "invalid references"):
            HandoffTransferMessage(call="{{vrbl:nobody}}").validate(resource_mappings=[])

    def test_from_projection_reads_only_a_set_call_message(self):
        """An unset message, or a chat-only one, gives no resource."""
        settings = {"callTransferMessage": "Hi", "chatTransferMessage": "Hello"}
        messages = HandoffTransferMessage.from_projection({"handoff": {"settings": settings}})
        self.assertEqual(messages[HandoffTransferMessage.RESOURCE_ID].call, "Hi")
        chat_only = {"handoff": {"settings": {"chatTransferMessage": "Hello"}}}
        self.assertEqual(HandoffTransferMessage.from_projection(chat_only), {})

    def test_no_section_empty_section_and_null_call_are_one_state(self):
        """Each of these means the project has no default message."""
        for section in ("", "transfer_message:\n", "transfer_message:\n  call: null\n"):
            with self.subTest(section=section), tempfile.TemporaryDirectory() as base_path:
                os.makedirs(os.path.join(base_path, "config"))
                with open(
                    os.path.join(base_path, "config", "handoffs.yaml"), "w", encoding="utf-8"
                ) as f:
                    f.write("handoffs: []\n" + section)
                self.assertEqual(HandoffTransferMessage.discover_resources(base_path), [])
                MultiResourceYamlResource._file_cache.clear()


QUERY_SCHEMA = {"type": "object", "properties": {"family": {"type": "string"}}}
BODY_SCHEMA = {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}
OK_SCHEMA = {"type": "object", "properties": {"resourceType": {"const": "Bundle"}}}


def _operation(**kwargs) -> ApiIntegrationOperation:
    """An operation with plain defaults; pass fields to override them."""
    defaults = {"resource_id": "op-1", "name": "get", "method": "GET", "resource": "/a"}
    defaults.update(kwargs)
    return ApiIntegrationOperation(**defaults)


def _integration_with(op: ApiIntegrationOperation) -> ApiIntegration:
    return ApiIntegration(resource_id="int-1", name="api", operations=[op])


class ApiIntegrationTest(unittest.TestCase):
    """Tests for ApiIntegration, ApiIntegrationConfig, Environments, ApiIntegrationOperation."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_api_integration_config_from_dict_and_to_proto(self):
        """ApiIntegrationConfig from_dict handles None, empty, and camelCase; to_proto returns proto."""
        c = ApiIntegrationConfig.from_dict(None)
        self.assertEqual(c.base_url, "")
        self.assertEqual(c.auth_type, "none")
        c = ApiIntegrationConfig.from_dict(
            {"baseUrl": "https://api.example.com", "authType": "oauth2"}
        )
        self.assertEqual(c.base_url, "https://api.example.com")
        self.assertEqual(c.auth_type, "oauth2")
        proto = c.to_proto()
        self.assertEqual(proto.base_url, "https://api.example.com")
        self.assertEqual(proto.auth_type, "oauth2")

    def test_api_integration_config_build_config_update_proto(self):
        """build_config_update_proto returns ApiIntegrationConfig_Update with integration_id and environment."""
        c = ApiIntegrationConfig(base_url="https://sandbox.example.com", auth_type="api_key")
        update = c.build_config_update_proto("int-123", "sandbox")
        self.assertEqual(update.id, "int-123")
        self.assertEqual(update.environment, "sandbox")
        self.assertEqual(update.base_url, "https://sandbox.example.com")
        self.assertEqual(update.auth_type, "api_key")

    def test_environments_from_dict_and_to_proto(self):
        """Environments from_dict and to_proto roundtrip."""
        env = ApiIntegrationEnvironments.from_dict(None)
        self.assertEqual(env.sandbox.base_url, "")
        data = {
            "sandbox": {"base_url": "https://sb.com", "auth_type": "oauth2"},
            "live": {"base_url": "https://live.com", "auth_type": "none"},
        }
        env = ApiIntegrationEnvironments.from_dict(data)
        self.assertEqual(env.sandbox.base_url, "https://sb.com")
        self.assertEqual(env.live.auth_type, "none")
        proto = env.to_proto()
        self.assertEqual(proto.sandbox.base_url, "https://sb.com")
        self.assertEqual(proto.live.auth_type, "none")

    def test_api_integration_operation_from_dict_and_protos(self):
        """ApiIntegrationOperation from_dict sets resource_id from id; build_*_proto set integration_id."""
        op = ApiIntegrationOperation.from_dict(None)
        self.assertEqual(op.resource_id, "")
        self.assertEqual(op.name, "")
        op = ApiIntegrationOperation.from_dict(
            {
                "id": "op-abc",
                "name": "get_ticket",
                "method": "GET",
                "resource": "/tickets/{id}",
            }
        )
        self.assertEqual(op.resource_id, "op-abc")
        self.assertEqual(op.name, "get_ticket")
        self.assertEqual(op.method, "GET")
        self.assertEqual(op.resource, "/tickets/{id}")
        self.assertEqual(op.command_type, "api_integration_operation")
        op.integration_id = "int-1"
        create = op.build_create_proto()
        self.assertEqual(create.id, "op-abc")
        self.assertEqual(create.integration_id, "int-1")
        self.assertEqual(create.name, "get_ticket")
        update = op.build_update_proto()
        self.assertEqual(update.id, "op-abc")
        self.assertEqual(update.integration_id, "int-1")
        delete = op.build_delete_proto()
        self.assertEqual(delete.id, "op-abc")
        self.assertEqual(delete.integration_id, "int-1")

    def test_api_integration_file_path_and_command_type(self):
        """ApiIntegration file_path includes name segment; command_type and update_command_type."""
        i = ApiIntegration(resource_id="int-1", name="My API", description="Desc")
        self.assertIn("config", i.file_path)
        self.assertIn("api_integrations.yaml", i.file_path)
        self.assertIn("api_integrations", i.file_path)
        self.assertIn("My_API", i.file_path)
        self.assertEqual(i.command_type, "api_integration")
        self.assertEqual(i.update_command_type, "update_api_integration")

    def test_api_integration_to_yaml_dict_and_from_yaml_dict(self):
        """ApiIntegration to_yaml_dict and from_yaml_dict roundtrip with environments and operations."""
        env = ApiIntegrationEnvironments.from_dict(
            {
                "sandbox": {"base_url": "https://sb.com", "auth_type": "none"},
            }
        )
        ops = [
            ApiIntegrationOperation(resource_id="op-1", name="get", method="GET", resource="/x"),
        ]
        i = ApiIntegration(
            resource_id="int-1",
            name="TestAPI",
            description="Description",
            environments=env,
            operations=ops,
        )
        d = i.to_yaml_dict()
        self.assertEqual(d["name"], "TestAPI")
        self.assertEqual(d["description"], "Description")
        self.assertIn("environments", d)
        self.assertEqual(d["environments"]["sandbox"]["base_url"], "https://sb.com")
        self.assertEqual(len(d["operations"]), 1)
        self.assertEqual(d["operations"][0]["name"], "get")
        i2 = ApiIntegration.from_yaml_dict(d, resource_id="int-1", name="TestAPI")
        self.assertEqual(i2.resource_id, "int-1")
        self.assertEqual(i2.name, "TestAPI")
        self.assertEqual(i2.environments.sandbox.base_url, "https://sb.com")
        self.assertEqual(len(i2.operations), 1)
        self.assertEqual(i2.operations[0].name, "get")
        self.assertEqual(i2.operations[0].resource_id, "")

    def test_api_integration_operations_sorted_by_name(self):
        """Operations serialize in alphabetical order by name."""
        integration = ApiIntegration(
            resource_id="int-1",
            name="TestAPI",
            operations=[
                ApiIntegrationOperation(
                    resource_id=f"op-{name}", name=name, method="GET", resource="/x"
                )
                for name in ["refund", "charge", "get_customer"]
            ],
        )

        operation_names = [op["name"] for op in integration.to_yaml_dict()["operations"]]
        self.assertEqual(operation_names, ["charge", "get_customer", "refund"])

    def test_api_integration_build_protos(self):
        """ApiIntegration build_create_proto, build_update_proto, build_delete_proto set id and environments."""
        env = ApiIntegrationEnvironments.from_dict(
            {"sandbox": {"base_url": "https://x.com", "auth_type": "none"}}
        )
        i = ApiIntegration(resource_id="int-1", name="API", description="D", environments=env)
        create = i.build_create_proto()
        self.assertEqual(create.id, "int-1")
        self.assertEqual(create.name, "API")
        self.assertEqual(create.description, "D")
        self.assertEqual(create.environments.sandbox.base_url, "https://x.com")
        update = i.build_update_proto()
        self.assertEqual(update.id, "int-1")
        self.assertEqual(update.name, "API")
        delete = i.build_delete_proto()
        self.assertEqual(delete.id, "int-1")

    def test_api_integration_get_new_updated_deleted_subresources(self):
        """get_new_updated_deleted_subresources returns new/updated/deleted operations with integration_id set."""
        op1 = ApiIntegrationOperation(resource_id="op-1", name="get", method="GET", resource="/a")
        op2 = ApiIntegrationOperation(resource_id="op-2", name="post", method="POST", resource="/b")
        new_integration = ApiIntegration(
            resource_id="int-1",
            name="API",
            operations=[op1, op2],
        )
        new_ops, updated_ops, deleted_ops = new_integration.get_new_updated_deleted_subresources(
            None
        )
        self.assertEqual(len(new_ops), 2)
        self.assertEqual(len(updated_ops), 0)
        self.assertEqual(len(deleted_ops), 0)
        self.assertEqual(new_ops[0].integration_id, "int-1")
        self.assertEqual(new_ops[1].integration_id, "int-1")

        old_integration = ApiIntegration(
            resource_id="int-1",
            name="API",
            operations=[
                ApiIntegrationOperation(
                    resource_id="op-1", name="get", method="GET", resource="/a"
                ),
                ApiIntegrationOperation(
                    resource_id="op-3", name="delete", method="DELETE", resource="/c"
                ),
            ],
        )
        current = ApiIntegration(
            resource_id="int-1",
            name="API",
            operations=[
                ApiIntegrationOperation(
                    resource_id="op-1", name="get_renamed", method="GET", resource="/a"
                ),
                op2,
            ],
        )
        new_ops, updated_ops, deleted_ops = current.get_new_updated_deleted_subresources(
            old_integration
        )
        self.assertEqual(len(new_ops), 1)
        self.assertEqual(new_ops[0].name, "post")
        self.assertEqual(len(updated_ops), 1)
        self.assertEqual(updated_ops[0].name, "get_renamed")
        self.assertEqual(len(deleted_ops), 1)
        self.assertEqual(deleted_ops[0].name, "delete")
        self.assertEqual(deleted_ops[0].integration_id, "int-1")

    def test_api_integration_discover_resources(self):
        """discover_resources returns [] when no file; returns paths for each integration in the list."""
        import tempfile

        self.assertEqual(ApiIntegration.discover_resources("/nonexistent"), [])
        with tempfile.TemporaryDirectory() as tmpdir:
            config_dir = os.path.join(tmpdir, "config")
            os.makedirs(config_dir, exist_ok=True)
            yaml_path = os.path.join(config_dir, "api_integrations.yaml")
            with open(yaml_path, "w") as f:
                yaml.dump(
                    {
                        "api_integrations": [
                            {"name": "API One", "description": "First"},
                            {"name": "API Two", "description": "Second"},
                        ],
                    },
                    f,
                )
            discovered = ApiIntegration.discover_resources(tmpdir)
            self.assertEqual(len(discovered), 2)
            self.assertIn("api_integrations.yaml", discovered[0])
            self.assertIn("API_One", discovered[0])
            self.assertIn("API_Two", discovered[1])

    def test_api_integration_read_local_resource(self):
        """read_local_resource loads integration from multi-resource path and returns ApiIntegration."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            config_dir = os.path.join(tmpdir, "config")
            os.makedirs(config_dir, exist_ok=True)
            yaml_path = os.path.join(config_dir, "api_integrations.yaml")
            with open(yaml_path, "w") as f:
                yaml.dump(
                    {
                        "api_integrations": [
                            {
                                "name": "TestAPI",
                                "description": "A test",
                                "environments": {
                                    "sandbox": {"base_url": "https://sb.com", "auth_type": "none"},
                                },
                                "operations": [{"name": "get", "method": "GET", "resource": "/x"}],
                            },
                        ],
                    },
                    f,
                )
            resource_path = os.path.join(yaml_path, "api_integrations", "TestAPI")
            integration = ApiIntegration.read_local_resource(
                file_path=resource_path,
                resource_id="int-1",
                resource_name="TestAPI",
            )
            self.assertEqual(integration.resource_id, "int-1")
            self.assertEqual(integration.name, "TestAPI")
            self.assertEqual(integration.description, "A test")
            self.assertEqual(integration.environments.sandbox.base_url, "https://sb.com")
            self.assertEqual(len(integration.operations), 1)
            self.assertEqual(integration.operations[0].name, "get")
            self.assertEqual(integration.operations[0].method, "GET")

    def test_from_dict_reads_description_and_headers(self):
        """Bool header values become the platform's text; other non-text values are kept for validate()."""
        op = ApiIntegrationOperation.from_dict(
            {
                "id": "op-1",
                "name": "get_ticket",
                "method": "GET",
                "resource": "/tickets/{id}",
                "description": "Look up one ticket",
                "headers": {
                    "Accept": "application/json",
                    "X-Flag": True,
                    "X-Off": False,
                    "X-Version": 1.1,
                },
            }
        )
        self.assertEqual(op.description, "Look up one ticket")
        self.assertEqual(
            op.headers,
            {"Accept": "application/json", "X-Flag": "true", "X-Off": "false", "X-Version": 1.1},
        )

    def test_from_dict_without_the_keys_loads_empty_fields(self):
        """Minimal YAML, an old status file or explicit nulls give an empty description and headers."""
        for extra in (
            {},
            {"description": None, "headers": None},
            {"description": "", "headers": {}},
        ):
            with self.subTest(extra=extra):
                op = ApiIntegrationOperation.from_dict(
                    {"name": "get", "method": "GET", "resource": "/x", **extra}
                )
                self.assertEqual(op.description, "")
                self.assertEqual(op.headers, {})

    def test_to_yaml_dict_omits_empty_description_and_headers(self):
        """An operation without them writes only name, method and resource."""
        self.assertEqual(
            _operation().to_yaml_dict(), {"name": "get", "method": "GET", "resource": "/a"}
        )

    def test_to_yaml_dict_puts_description_straight_after_name(self):
        """The description reads as the operation's heading, ahead of method and resource."""
        op = _operation(description="Look up", headers={"Accept": "application/json"})
        self.assertEqual(
            list(op.to_yaml_dict()), ["name", "description", "method", "resource", "headers"]
        )

    def test_yaml_round_trip_keeps_description_and_headers(self):
        """to_yaml_dict → dump → load → from_dict gives back the same operation."""
        op = _operation(description="Look up", headers={"Accept": "application/json"})
        loaded = ApiIntegrationOperation.from_dict(
            resource_utils.load_yaml(resource_utils.dump_yaml(op.to_yaml_dict()))
        )
        self.assertEqual(loaded.description, "Look up")
        self.assertEqual(loaded.headers, {"Accept": "application/json"})
        self.assertTrue(loaded.same_definition(op))

    def test_build_create_proto_carries_description_and_headers(self):
        """A create sends the description and the bare headers map."""
        create = _operation(
            integration_id="int-1", description="Look up", headers={"Accept": "application/json"}
        ).build_create_proto()
        self.assertEqual(create.description, "Look up")
        self.assertEqual(dict(create.headers), {"Accept": "application/json"})

    def test_build_update_proto_sends_description_and_headers(self):
        """An update sends the description and the headers wrapper."""
        update = _operation(
            integration_id="int-1", description="Look up", headers={"Accept": "application/json"}
        ).build_update_proto()
        self.assertEqual(update.description, "Look up")
        self.assertEqual(dict(update.headers.entries), {"Accept": "application/json"})

    def test_build_update_proto_clears_removed_description_and_headers(self):
        """An operation without them still sends both, so the platform clears what it holds."""
        update = _operation(integration_id="int-1").build_update_proto()
        self.assertTrue(update.HasField("description"))
        self.assertEqual(update.description, "")
        self.assertTrue(update.HasField("headers"))
        self.assertEqual(len(update.headers.entries), 0)

    def test_subresources_detect_header_only_and_description_only_changes(self):
        """A change to just the headers or just the description is an update; no change is nothing."""
        old = ApiIntegration(
            resource_id="int-1",
            name="API",
            operations=[_operation(headers={"Accept": "text/plain"})],
        )

        same = ApiIntegration(
            resource_id="int-1",
            name="API",
            operations=[_operation(headers={"Accept": "text/plain"})],
        )
        self.assertEqual(same.get_new_updated_deleted_subresources(old), ([], [], []))

        header_change = ApiIntegration(
            resource_id="int-1",
            name="API",
            operations=[_operation(headers={"Accept": "application/json"})],
        )
        _, updated, _ = header_change.get_new_updated_deleted_subresources(old)
        self.assertEqual([op.headers for op in updated], [{"Accept": "application/json"}])

        description_change = ApiIntegration(
            resource_id="int-1",
            name="API",
            operations=[_operation(description="Fetch", headers={"Accept": "text/plain"})],
        )
        _, updated, _ = description_change.get_new_updated_deleted_subresources(old)
        self.assertEqual([op.description for op in updated], ["Fetch"])

    def test_subresources_carry_every_field_on_new_updated_and_deleted_operations(self):
        """Creates, name-matched updates and deletes keep description and headers (they used to be copied by hand)."""
        yaml_op = ApiIntegrationOperation(
            name="get", method="GET", resource="/a", description="Fetch", headers={"Accept": "a"}
        )
        new_ops, _, _ = ApiIntegration(
            resource_id="int-1", name="API", operations=[yaml_op]
        ).get_new_updated_deleted_subresources(None)
        self.assertEqual((new_ops[0].description, new_ops[0].headers), ("Fetch", {"Accept": "a"}))
        self.assertEqual(new_ops[0].integration_id, "int-1")
        self.assertTrue(new_ops[0].resource_id)

        old = ApiIntegration(
            resource_id="int-1",
            name="API",
            operations=[
                _operation(headers={"Accept": "text/plain"}),
                _operation(resource_id="op-2", name="gone", description="Old", headers={"X": "y"}),
            ],
        )
        _, updated, deleted = ApiIntegration(
            resource_id="int-1", name="API", operations=[yaml_op]
        ).get_new_updated_deleted_subresources(old)
        self.assertEqual(updated[0].resource_id, "op-1")
        self.assertEqual((updated[0].description, updated[0].headers), ("Fetch", {"Accept": "a"}))
        self.assertEqual((deleted[0].description, deleted[0].headers), ("Old", {"X": "y"}))
        self.assertEqual(deleted[0].integration_id, "int-1")

    def test_from_dict_parses_projection_json_strings_into_objects(self):
        """The projection carries schemas as JSON text; the operation holds them as objects."""
        op = ApiIntegrationOperation.from_dict(
            {
                "id": "op-1",
                "name": "search",
                "method": "POST",
                "resource": "/a",
                "requestQuerySchema": json.dumps(QUERY_SCHEMA),
                "requestBodySchema": json.dumps(BODY_SCHEMA),
                "responseSchemas": {"200": json.dumps(OK_SCHEMA), "4XX": "{}"},
                "schemaSource": "observed",
            }
        )
        self.assertEqual(op.request_query_schema, QUERY_SCHEMA)
        self.assertEqual(op.request_body_schema, BODY_SCHEMA)
        self.assertEqual(op.response_schemas, {"200": OK_SCHEMA, "4XX": {}})
        self.assertEqual(op.schema_source, "observed")
        self.assertTrue(op.has_schemas)

    def test_from_dict_without_schemas_drops_the_platform_default_source(self):
        """The platform labels every operation; without a schema the label stays out of the file."""
        op = ApiIntegrationOperation.from_dict(
            {
                "name": "get",
                "method": "GET",
                "resource": "/x",
                "responseSchemas": {},
                "schemaSource": "manual",
            }
        )
        self.assertFalse(op.has_schemas)
        self.assertEqual(op.schema_source, "")
        self.assertNotIn("schema_source", op.to_yaml_dict())

    def test_from_dict_treats_manual_as_the_implicit_default(self):
        """The platform's `manual` label is the ADK's default: not stored or written, still pushed."""
        pulled = ApiIntegrationOperation.from_dict(
            {
                "name": "search",
                "method": "POST",
                "resource": "/a",
                "requestBodySchema": json.dumps(BODY_SCHEMA),
                "schemaSource": "manual",
            }
        )
        self.assertEqual(pulled.schema_source, "")
        self.assertNotIn("schema_source", pulled.to_yaml_dict())
        self.assertEqual(pulled.build_update_proto().schema_source, HAND_WRITTEN_SCHEMA_SOURCE)

        # A YAML that spells the default out is the same operation, hash included.
        explicit = ApiIntegrationOperation.from_dict(
            {
                "name": "search",
                "method": "POST",
                "resource": "/a",
                "request_body_schema": BODY_SCHEMA,
                "schema_source": "manual",
            }
        )
        self.assertTrue(explicit.same_definition(pulled))
        self.assertEqual(
            resource_utils.compute_hash_from_dict(explicit.to_yaml_dict()),
            resource_utils.compute_hash_from_dict(pulled.to_yaml_dict()),
        )

    def test_from_dict_accepts_objects_and_treats_empty_values_as_unset(self):
        """YAML and status files give objects; None, "" and a null response entry mean no schema."""
        from_objects = ApiIntegrationOperation.from_dict(
            {
                "name": "search",
                "method": "POST",
                "resource": "/a",
                "request_body_schema": BODY_SCHEMA,
                "response_schemas": {"200": OK_SCHEMA, "404": None},
                "schema_source": "openapi",
            }
        )
        from_strings = ApiIntegrationOperation.from_dict(
            {
                "name": "search",
                "method": "POST",
                "resource": "/a",
                "requestQuerySchema": "",
                "requestBodySchema": json.dumps(BODY_SCHEMA),
                "responseSchemas": {"200": json.dumps(OK_SCHEMA), "404": ""},
                "schemaSource": "openapi",
            }
        )
        self.assertTrue(from_objects.same_definition(from_strings))
        self.assertIsNone(from_objects.request_query_schema)
        self.assertEqual(from_objects.response_schemas, {"200": OK_SCHEMA})

    def test_from_dict_stringifies_integer_keys_so_hashing_works(self):
        """YAML reads `200:` and `properties: {1: …}` as ints; as text the hash no longer raises."""
        op = ApiIntegrationOperation.from_dict(
            {
                "name": "search",
                "method": "POST",
                "resource": "/a",
                "response_schemas": {
                    200: {"type": "object", "properties": {1: {"type": "string"}}},
                    "default": {},
                },
            }
        )
        self.assertEqual(set(op.response_schemas), {"200", "default"})
        self.assertEqual(op.response_schemas["200"]["properties"], {"1": {"type": "string"}})
        resource_utils.compute_hash_from_dict(op.to_yaml_dict())  # mixed key types would raise

    def test_empty_object_is_a_schema_not_unset(self):
        """`{}` is the permissive schema and is kept, unlike a missing key."""
        op = _operation(request_query_schema={})
        self.assertTrue(op.has_schemas)
        self.assertEqual(op.to_yaml_dict()["request_query_schema"], {})
        self.assertEqual(op.build_create_proto().request_query_schema, "{}")

    def test_to_yaml_dict_omits_unset_schema_keys(self):
        """An operation without schemas writes only name, method and resource."""
        self.assertEqual(set(_operation().to_yaml_dict()), {"name", "method", "resource"})

    def test_yaml_round_trip_keeps_schemas_and_quotes_status_keys(self):
        """Dumped YAML quotes '200' so it reloads as text, and reloading gives the same operation."""
        op = _operation(
            request_body_schema=BODY_SCHEMA,
            response_schemas={"200": OK_SCHEMA, "4XX": {}, "default": {"type": "object"}},
            schema_source="openapi",
        )
        text = resource_utils.dump_yaml(op.to_yaml_dict())
        self.assertIn("'200':", text)
        self.assertIn("4XX:", text)
        self.assertIn("default:", text)
        loaded = ApiIntegrationOperation.from_dict(resource_utils.load_yaml(text))
        self.assertTrue(loaded.same_definition(op))
        self.assertEqual(loaded.schema_source, "openapi")

    def test_status_dict_round_trip_and_old_status_files_load(self):
        """The status file stores schemas as objects; a status file from before the fields loads."""
        op = _operation(request_query_schema=QUERY_SCHEMA, schema_source="manual")
        stored = resource_utils.resource_to_dict(op)
        self.assertEqual(stored["request_query_schema"], QUERY_SCHEMA)
        self.assertTrue(ApiIntegrationOperation.from_dict(stored).same_definition(op))

        legacy = ApiIntegration(
            resource_id="int-1",
            name="api",
            operations=[{"resource_id": "", "name": "get", "method": "GET", "resource": "/x"}],
        )
        self.assertFalse(legacy.operations[0].has_schemas)

    def test_build_create_proto_carries_schemas_as_compact_json(self):
        """A create sends each schema as compact JSON, in the bare response map, with the default source."""
        create = _operation(
            request_query_schema=QUERY_SCHEMA,
            request_body_schema=BODY_SCHEMA,
            response_schemas={"200": OK_SCHEMA},
        ).build_create_proto()
        self.assertEqual(
            create.request_query_schema, json.dumps(QUERY_SCHEMA, separators=(",", ":"))
        )
        self.assertEqual(json.loads(create.request_body_schema), BODY_SCHEMA)
        self.assertEqual(json.loads(create.response_schemas["200"]), OK_SCHEMA)
        self.assertEqual(create.schema_source, HAND_WRITTEN_SCHEMA_SOURCE)

    def test_build_create_proto_without_schemas_sends_no_schema_fields(self):
        """An operation without schemas creates without any schema field or source."""
        create = _operation().build_create_proto()
        self.assertFalse(create.HasField("request_query_schema"))
        self.assertFalse(create.HasField("request_body_schema"))
        self.assertEqual(len(create.response_schemas), 0)
        self.assertFalse(create.HasField("schema_source"))

    def test_build_update_proto_sends_full_schema_state(self):
        """An update sends every schema field: the unset query schema as "" and the source."""
        update = _operation(
            request_body_schema=BODY_SCHEMA,
            response_schemas={"200": OK_SCHEMA},
            schema_source="openapi",
        ).build_update_proto()
        self.assertTrue(update.HasField("request_query_schema"))
        self.assertEqual(update.request_query_schema, "")
        self.assertEqual(json.loads(update.request_body_schema), BODY_SCHEMA)
        self.assertEqual(json.loads(update.response_schemas.entries["200"]), OK_SCHEMA)
        self.assertEqual(update.schema_source, "openapi")

    def test_build_update_proto_clears_removed_schemas_without_a_source(self):
        """An operation without schemas sends empty values to clear them, and no source."""
        update = _operation().build_update_proto()
        for name in ("request_query_schema", "request_body_schema"):
            self.assertTrue(update.HasField(name))
            self.assertEqual(getattr(update, name), "")
        self.assertTrue(update.HasField("response_schemas"))
        self.assertEqual(len(update.response_schemas.entries), 0)
        self.assertFalse(update.HasField("schema_source"))

    def test_build_update_proto_defaults_the_source_when_yaml_omits_it(self):
        """A schema written without schema_source is pushed with the default label."""
        update = _operation(request_body_schema=BODY_SCHEMA).build_update_proto()
        self.assertEqual(update.schema_source, HAND_WRITTEN_SCHEMA_SOURCE)

    def test_subresources_detect_schema_and_source_changes_but_not_formatting(self):
        """Key order sends nothing; an edited schema or a new source sends an update."""
        body = {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}
        old = _integration_with(_operation(request_body_schema=body, schema_source="manual"))

        reordered = _integration_with(
            _operation(
                request_body_schema={
                    "required": ["id"],
                    "properties": {"id": {"type": "string"}},
                    "type": "object",
                }
            )  # no schema_source: equals the stored default
        )
        self.assertEqual(reordered.get_new_updated_deleted_subresources(old), ([], [], []))

        edited = _integration_with(_operation(request_body_schema={"type": "object"}))
        _, updated, _ = edited.get_new_updated_deleted_subresources(old)
        self.assertEqual([op.request_body_schema for op in updated], [{"type": "object"}])

        relabelled = _integration_with(
            _operation(request_body_schema=body, schema_source="openapi")
        )
        _, updated, _ = relabelled.get_new_updated_deleted_subresources(old)
        self.assertEqual([op.schema_source for op in updated], ["openapi"])

    def test_subresources_send_an_unchanged_label_with_an_edited_schema(self):
        """Updating an observed schema and keeping its label sends `observed`, as written."""
        old = _integration_with(
            _operation(request_body_schema={"type": "object"}, schema_source="observed")
        )
        edited = _integration_with(
            _operation(request_body_schema={"type": "array"}, schema_source="observed")
        )
        _, [update], _ = edited.get_new_updated_deleted_subresources(old)
        self.assertEqual(update.build_update_proto().schema_source, "observed")

    def test_from_projection_reads_kind_and_mcp_annotations(self):
        """An MCP integration keeps its kind and its tools' annotations; `{}` means none."""
        projection = {
            "apiIntegrations": {
                "apiIntegrations": {
                    "entities": {
                        "int-mcp": {
                            "name": "weather",
                            "kind": "mcp",
                            "operations": {
                                "op-1": {
                                    "id": "op-1",
                                    "name": "get_forecast",
                                    "method": "POST",
                                    "resource": "get-forecast",
                                    "mcpAnnotations": {"readOnlyHint": True, "title": "Forecast"},
                                },
                                "op-2": {
                                    "id": "op-2",
                                    "name": "alerts",
                                    "method": "POST",
                                    "resource": "alerts",
                                    "mcpAnnotations": {},
                                },
                            },
                        },
                        "int-rest": {"name": "crm", "operations": {}},
                    }
                }
            }
        }
        integrations = ApiIntegration.from_projection(projection)
        mcp = integrations["int-mcp"]
        self.assertEqual(mcp.kind, "mcp")
        by_name = {op.name: op for op in mcp.operations}
        self.assertEqual(
            by_name["get_forecast"].mcp_annotations, {"readOnlyHint": True, "title": "Forecast"}
        )
        self.assertIsNone(by_name["alerts"].mcp_annotations)
        self.assertEqual(integrations["int-rest"].kind, "rest")

    def test_yaml_writes_kind_only_for_mcp_and_round_trips(self):
        """A REST file never gains a `kind` key; an MCP one keeps it and its annotations."""
        rest = _integration_with(_operation())
        self.assertNotIn("kind", rest.to_yaml_dict())
        mcp = ApiIntegration(
            resource_id="int-1",
            name="weather",
            kind="mcp",
            operations=[
                _operation(
                    method="POST",
                    resource="get-forecast",
                    mcp_annotations={"readOnlyHint": True},
                )
            ],
        )
        data = mcp.to_yaml_dict()
        self.assertEqual(list(data)[:3], ["name", "description", "kind"])
        self.assertEqual(data["kind"], "mcp")
        self.assertEqual(data["operations"][0]["mcp_annotations"], {"readOnlyHint": True})
        reread = ApiIntegration.from_yaml_dict(data, resource_id="int-1", name="weather")
        self.assertEqual(reread.to_yaml_dict(), data)

    def test_create_protos_carry_kind_and_mcp_annotations(self):
        """kind is sent for an MCP integration only; annotations only when there are some."""
        self.assertEqual(_integration_with(_operation()).build_create_proto().kind, "")
        mcp = ApiIntegration(resource_id="int-1", name="weather", kind="mcp")
        self.assertEqual(mcp.build_create_proto().kind, "mcp")
        annotated = _operation(method="POST", resource="t", mcp_annotations={"title": "T"})
        self.assertEqual(dict(annotated.build_create_proto().mcp_annotations), {"title": "T"})
        self.assertFalse(_operation().build_create_proto().HasField("mcp_annotations"))

    def test_update_clears_removed_mcp_annotations_on_an_mcp_tool_only(self):
        """Removing annotations from an MCP tool sends `{}`; a REST update never sends the field."""

        def mcp_integration(annotations):
            return ApiIntegration(
                resource_id="int-1",
                name="weather",
                kind="mcp",
                operations=[_operation(method="POST", resource="t", mcp_annotations=annotations)],
            )

        _, [update], _ = mcp_integration(None).get_new_updated_deleted_subresources(
            mcp_integration({"readOnlyHint": True})
        )
        proto = update.build_update_proto()
        self.assertTrue(proto.HasField("mcp_annotations"))
        self.assertEqual(dict(proto.mcp_annotations), {})

        rest_update = _operation(description="new").build_update_proto()
        self.assertFalse(rest_update.HasField("mcp_annotations"))

    def test_annotation_change_is_an_update(self):
        """Editing a tool's annotations alone is a change to push."""
        old = _integration_with(_operation(mcp_annotations={"readOnlyHint": True}))
        new = _integration_with(_operation(mcp_annotations={"readOnlyHint": False}))
        _, updated, _ = new.get_new_updated_deleted_subresources(old)
        self.assertEqual([op.name for op in updated], ["get"])

    def test_kind_change_is_valid_and_sent_with_the_update(self):
        """A file whose kind differs from the pulled one is valid, and its update carries the kind."""
        integration = ApiIntegration.from_yaml_dict(
            {"name": "weather", "kind": "mcp"},
            resource_id="int-1",
            name="weather",
            known_kind="rest",
        )
        integration.validate()
        self.assertEqual(integration.build_update_proto().kind, "mcp")

    def test_unchanged_kind_is_left_out_of_the_update(self):
        """An update that doesn't change the kind doesn't send one."""
        integration = ApiIntegration.from_yaml_dict(
            {"name": "weather", "kind": "mcp"},
            resource_id="int-1",
            name="weather",
            known_kind="mcp",
        )
        self.assertFalse(integration.build_update_proto().HasField("kind"))

    def test_kind_change_replaces_every_operation(self):
        """Every old operation is deleted and every operation in the file is created anew."""
        old = _integration_with(_operation(method="POST", resource="get"))
        new = ApiIntegration(
            resource_id="int-1",
            name="api",
            kind="mcp",
            operations=[_operation(method="POST", resource="get")],
        )
        created, updated, deleted = new.get_new_updated_deleted_subresources(old)
        self.assertEqual([op.name for op in created], ["get"])
        self.assertNotEqual(created[0].resource_id, "op-1")
        self.assertEqual(updated, [])
        self.assertEqual([op.resource_id for op in deleted], ["op-1"])

    def test_kind_matching_the_pulled_one_is_valid(self):
        """The pulled kind written back unchanged passes."""
        integration = ApiIntegration.from_yaml_dict(
            {"name": "weather", "kind": "mcp"},
            resource_id="int-1",
            name="weather",
            known_kind="mcp",
        )
        integration.validate()


class VariableTest(unittest.TestCase):
    """Basic tests for the Variable resource."""

    def test_file_path(self):
        var = Variable(resource_id="VAR-123", name="customer_name")
        self.assertEqual(var.file_path, os.path.join("variables", "customer_name"))

    def test_raw(self):
        var = Variable(resource_id="VAR-123", name="order_id")
        self.assertEqual(var.raw, "vrbl:order_id")

    def test_get_resource_prefix(self):
        self.assertEqual(Variable.get_resource_prefix(), "vrbl")

    def test_read_local_resource(self):
        var = Variable.read_local_resource(
            file_path="variables/test_var",
            resource_id="VAR-abc",
            resource_name="test_var",
        )
        self.assertEqual(var.resource_id, "VAR-abc")
        self.assertEqual(var.name, "test_var")

    def test_read_from_file(self):
        content = Variable.read_from_file("/path/variables/customer_name")
        self.assertEqual(content, "vrbl:customer_name")

    def test_make_pretty_from_pretty_passthrough(self):
        content = "vrbl:customer_name"
        self.assertEqual(Variable.make_pretty(content, []), content)
        self.assertEqual(Variable.from_pretty(content, []), content)

    def test_discover_resources_from_functions(self):
        """Variables are discovered from conv.state.<name> in function code."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            os.makedirs(os.path.join(tmpdir, "functions"), exist_ok=True)
            os.makedirs(os.path.join(tmpdir, "flows"), exist_ok=True)
            func_file = os.path.join(tmpdir, "functions", "my_func.py")
            with open(func_file, "w") as f:
                f.write("def my_func(conv):\n    x = conv.state.customer_name\n")
            discovered = Variable.discover_resources(tmpdir)
            self.assertIn(os.path.join(tmpdir, "variables", "customer_name"), discovered)

    def test_discover_resources_empty_when_no_functions(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            os.makedirs(os.path.join(tmpdir, "flows"), exist_ok=True)
            discovered = Variable.discover_resources(tmpdir)
            self.assertEqual(discovered, [])

    def test_discover_resources_excludes_commented_conv_state(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            os.makedirs(os.path.join(tmpdir, "functions"), exist_ok=True)
            os.makedirs(os.path.join(tmpdir, "flows"), exist_ok=True)
            func_file = os.path.join(tmpdir, "functions", "my_func.py")
            with open(func_file, "w") as f:
                f.write("# conv.state.commented\nx = conv.state.actual_var\n")
            discovered = Variable.discover_resources(tmpdir)
            self.assertCountEqual(
                discovered,
                [
                    os.path.join(tmpdir, "variables", "actual_var"),
                    os.path.join(tmpdir, "variables", "commented"),
                ],
            )


class PhraseFilterTests(unittest.TestCase):
    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_init_to_yaml_dict_from_yaml_dict_roundtrip(self):
        """Init from kwargs, to_yaml_dict, from_yaml_dict roundtrip preserves all fields."""
        pf = PhraseFilter(
            resource_id="sk-1",
            name="Block Profanity",
            description="Blocks profane words",
            regular_expressions=[r"\bbadword\b", r"\bother\b"],
            say_phrase=True,
            language_code="en-GB",
            function="handle_profanity",
        )
        d = pf.to_yaml_dict()
        self.assertEqual(d["name"], "Block Profanity")
        self.assertEqual(d["regular_expressions"], [r"\bbadword\b", r"\bother\b"])
        self.assertTrue(d["say_phrase"])
        self.assertEqual(d["function"], "handle_profanity")
        pf2 = PhraseFilter.from_yaml_dict(d, resource_id="sk-1", name="Block Profanity")
        self.assertEqual(pf2.name, pf.name)
        self.assertEqual(pf2.regular_expressions, pf.regular_expressions)
        self.assertEqual(pf2.say_phrase, pf.say_phrase)
        self.assertEqual(pf2.function, pf.function)

    def test_to_yaml_dict_omits_empty_strings(self):
        """Fields with empty string values are excluded from the YAML dict."""
        pf = PhraseFilter(
            resource_id="sk-2",
            name="Filter",
            regular_expressions=[r"test"],
            say_phrase=False,
        )
        d = pf.to_yaml_dict()
        self.assertNotIn("description", d)
        self.assertNotIn("language_code", d)
        self.assertNotIn("function", d)

    def test_make_pretty_replaces_function_id_with_name(self):
        """make_pretty should swap the function ID for its human-readable name."""
        resource_mappings = [
            ResourceMapping(
                resource_id="FUNCTION-handle_profanity",
                resource_name="handle_profanity",
                resource_type=Function,
                file_path="functions/handle_profanity.py",
                flow_name=None,
                resource_prefix=None,
            ),
        ]
        content = "name: Block Profanity\nfunction: FUNCTION-handle_profanity\n"
        result = PhraseFilter.make_pretty(content, resource_mappings=resource_mappings)
        self.assertIn("handle_profanity", result)
        self.assertNotIn("FUNCTION-handle_profanity", result)

    def test_from_pretty_replaces_function_name_with_id(self):
        """from_pretty should swap human-readable function name back to its ID."""
        resource_mappings = [
            ResourceMapping(
                resource_id="FUNCTION-handle_profanity",
                resource_name="handle_profanity",
                resource_type=Function,
                file_path="functions/handle_profanity.py",
                flow_name=None,
                resource_prefix=None,
            ),
        ]
        content = "name: Block Profanity\nfunction: handle_profanity\n"
        result = PhraseFilter.from_pretty(content, resource_mappings=resource_mappings)
        self.assertIn("FUNCTION-handle_profanity", result)

    def test_make_pretty_no_function_returns_unchanged(self):
        """make_pretty with no function field returns content unchanged (modulo YAML re-dump)."""
        content = "name: Simple Filter\nregular_expressions:\n- test\n"
        result = PhraseFilter.make_pretty(content, resource_mappings=[])
        self.assertIn("Simple Filter", result)

    def test_from_pretty_invalid_yaml_returns_original(self):
        """from_pretty with invalid YAML returns the original string."""
        bad_yaml = ": : invalid: [yaml"
        self.assertEqual(PhraseFilter.from_pretty(bad_yaml, resource_mappings=[]), bad_yaml)

    def test_validate_missing_name_raises(self):
        """validate raises ValueError when name is missing."""
        pf = PhraseFilter(resource_id="sk-1", name="", regular_expressions=[r"x"])
        with self.assertRaises(ValueError) as cm:
            pf.validate(resource_mappings=[])
        self.assertIn("Name is required", str(cm.exception))

    def test_validate_missing_regex_raises(self):
        """validate raises ValueError when regular_expressions is empty."""
        pf = PhraseFilter(resource_id="sk-1", name="Filter", regular_expressions=[])
        with self.assertRaises(ValueError) as cm:
            pf.validate(resource_mappings=[])
        self.assertIn("regular expression", str(cm.exception).lower())

    def test_validate_accepts_empty_or_valid_language_code(self):
        """An empty language code applies the filter to every language."""
        for language_code in ("", "en-GB"):
            with self.subTest(language_code=language_code):
                PhraseFilter(
                    resource_id="sk-1",
                    name="Filter",
                    regular_expressions=[r"x"],
                    language_code=language_code,
                ).validate(resource_mappings=[])

    def test_validate_invalid_language_code_raises(self):
        pf = PhraseFilter(
            resource_id="sk-1",
            name="Filter",
            regular_expressions=[r"x"],
            language_code="not a language",
        )
        with self.assertRaises(ValueError) as cm:
            pf.validate(resource_mappings=[])
        self.assertIn("Invalid language code: not a language", str(cm.exception))

    def test_build_protos(self):
        """build_create_proto, build_update_proto, build_delete_proto set fields correctly."""
        pf = PhraseFilter(
            resource_id="sk-id",
            name="Test Filter",
            description="Desc",
            regular_expressions=[r"\bword\b"],
            say_phrase=True,
            language_code="en-US",
            function="FUNCTION-fn1",
        )
        create = pf.build_create_proto()
        update = pf.build_update_proto()
        delete = pf.build_delete_proto()
        self.assertEqual(create.id, "sk-id")
        self.assertEqual(create.title, "Test Filter")
        self.assertEqual(create.description, "Desc")
        self.assertEqual(list(create.regular_expressions), [r"\bword\b"])
        self.assertTrue(create.say_phrase)
        self.assertEqual(update.id, "sk-id")
        self.assertEqual(update.language_code, "en-US")
        self.assertEqual(delete.id, "sk-id")

    def test_discover_resources_nonexistent_path(self):
        """discover_resources returns empty list when YAML file doesn't exist."""
        self.assertEqual(PhraseFilter.discover_resources("/nonexistent"), [])

    def test_discover_resources_with_file(self):
        """discover_resources returns paths for each phrase filter in the YAML."""
        yaml_content = """phrase_filtering:
- name: Block Profanity
  description: Blocks bad words
  regular_expressions:
  - \\bbad\\b
  say_phrase: false
- name: Block Spam
  description: Blocks spam
  regular_expressions:
  - spam
  say_phrase: true
"""
        base_path = "."
        yaml_path = os.path.join(base_path, "voice", "response_control", "phrase_filtering.yaml")

        def exists_pf(p):
            return yaml_path in str(p) or os.path.exists(p)

        def isfile_pf(p):
            return yaml_path in str(p) or os.path.isfile(p)

        def getmtime_pf(p):
            return 1.0 if yaml_path in str(p) else os.path.getmtime(p)

        with mock_read_from_file({yaml_path: yaml_content}):
            with (
                unittest.mock.patch(
                    "poly.resources.phrase_filter.os.path.exists", side_effect=exists_pf
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_pf
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_pf
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_pf
                ),
            ):
                discovered = PhraseFilter.discover_resources(base_path)
        self.assertEqual(len(discovered), 2)
        self.assertIn("Block_Profanity", discovered[0])
        self.assertIn("Block_Spam", discovered[1])


class PronunciationTests(unittest.TestCase):
    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_init_to_yaml_dict_from_yaml_dict_roundtrip(self):
        """Init from kwargs, to_yaml_dict, from_yaml_dict roundtrip preserves all fields."""
        p = Pronunciation(
            resource_id="pr-1",
            name="Dr replacement",
            regex=r"\bDr\.",
            replacement="Doctor",
            case_sensitive=True,
            language_code="en-GB",
            description="Replace Dr. with Doctor",
            position=0,
        )
        d = p.to_yaml_dict()
        self.assertNotIn("name", d)
        self.assertEqual(d["regex"], r"\bDr\.")
        self.assertEqual(d["replacement"], "Doctor")
        self.assertTrue(d["case_sensitive"])
        p2 = Pronunciation.from_yaml_dict(d, resource_id="pr-1", name="", position=0)
        self.assertEqual(p2.regex, p.regex)
        self.assertEqual(p2.replacement, p.replacement)
        self.assertEqual(p2.case_sensitive, p.case_sensitive)
        self.assertEqual(p2.description, p.description)

    def test_to_yaml_dict_omits_empty_strings(self):
        """Fields with empty string values are excluded from the YAML dict."""
        p = Pronunciation(
            resource_id="pr-2",
            regex=r"test",
            replacement="result",
            case_sensitive=True,
        )
        d = p.to_yaml_dict()
        self.assertNotIn("language_code", d)
        self.assertNotIn("name", d)
        self.assertNotIn("description", d)

    def test_validate_missing_regex_raises(self):
        """validate raises ValueError when regex is empty."""
        p = Pronunciation(resource_id="pr-1", regex="", replacement="x")
        with self.assertRaises(ValueError) as cm:
            p.validate()
        self.assertIn("Regex pattern is required", str(cm.exception))

    def test_validate_passes_with_regex(self):
        """validate succeeds when regex is provided."""
        p = Pronunciation(resource_id="pr-1", regex=r"\bword\b", replacement="x")
        p.validate()

    def test_validate_whitespace_only_regex_raises(self):
        """A regex of only whitespace counts as missing."""
        p = Pronunciation(resource_id="pr-1", regex="   ", replacement="x")
        with self.assertRaises(ValueError) as cm:
            p.validate()
        self.assertIn("Regex pattern is required", str(cm.exception))

    def test_validate_accepts_empty_or_valid_language_code(self):
        """An empty language code applies the rule to every language."""
        for language_code in ("", "en-GB"):
            with self.subTest(language_code=language_code):
                Pronunciation(
                    resource_id="pr-1", regex=r"x", replacement="y", language_code=language_code
                ).validate()

    def test_validate_invalid_language_code_raises(self):
        p = Pronunciation(
            resource_id="pr-1", regex=r"x", replacement="y", language_code="not a language"
        )
        with self.assertRaises(ValueError) as cm:
            p.validate()
        self.assertIn("Invalid language code: not a language", str(cm.exception))

    def test_build_protos(self):
        """build_create_proto, build_update_proto, build_delete_proto set fields correctly."""
        p = Pronunciation(
            resource_id="pr-id",
            name="Rule 1",
            regex=r"\bDr\.",
            replacement="Doctor",
            case_sensitive=True,
            language_code="en-US",
            description="Dr to Doctor",
            position=2,
        )
        create = p.build_create_proto()
        update = p.build_update_proto()
        delete = p.build_delete_proto()
        self.assertEqual(create.id, "pr-id")
        self.assertEqual(create.regex, r"\bDr\.")
        self.assertEqual(create.replacement, "Doctor")
        self.assertTrue(create.case_sensitive)
        self.assertEqual(create.position, 2)
        self.assertEqual(create.name, "Rule 1")
        self.assertEqual(update.id, "pr-id")
        self.assertEqual(update.description, "Dr to Doctor")
        self.assertEqual(delete.id, "pr-id")

    def test_discover_resources_nonexistent_path(self):
        """discover_resources returns empty list when YAML file doesn't exist."""
        self.assertEqual(Pronunciation.discover_resources("/nonexistent"), [])

    def test_discover_resources_with_file(self):
        """discover_resources returns index-based paths for each pronunciation."""
        yaml_content = """pronunciations:
- regex: \\bDr\\.
  replacement: Doctor
  case_sensitive: true
- regex: \\bMr\\.
  replacement: Mister
  case_sensitive: false
- regex: \\bSt\\.
  replacement: Street
  case_sensitive: false
"""
        base_path = "."
        yaml_path = os.path.join(base_path, "voice", "response_control", "pronunciations.yaml")

        def exists_pr(p):
            return yaml_path in str(p) or os.path.exists(p)

        def isfile_pr(p):
            return yaml_path in str(p) or os.path.isfile(p)

        def getmtime_pr(p):
            return 1.0 if yaml_path in str(p) else os.path.getmtime(p)

        with mock_read_from_file({yaml_path: yaml_content}):
            with (
                unittest.mock.patch(
                    "poly.resources.pronunciation.os.path.exists", side_effect=exists_pr
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_pr
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_pr
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_pr
                ),
            ):
                discovered = Pronunciation.discover_resources(base_path)
        self.assertEqual(len(discovered), 3)
        self.assertIn("0", discovered[0])
        self.assertIn("1", discovered[1])
        self.assertIn("2", discovered[2])

    def test_read_local_resource(self):
        """read_local_resource correctly parses a pronunciation from the multi-resource YAML."""
        yaml_content = """pronunciations:
- regex: \\bDr\\.
  replacement: Doctor
  case_sensitive: true
  language_code: en-GB
  description: Replace Dr. abbreviation
- regex: \\bMr\\.
  replacement: Mister
  case_sensitive: false
"""

        def exists_pr(path):
            return True if "pronunciations.yaml" in str(path) else os.path.exists(path)

        def isfile_pr(path):
            return True if "pronunciations.yaml" in str(path) else os.path.isfile(path)

        def getmtime_pr(path):
            return 1.0 if "pronunciations.yaml" in str(path) else os.path.getmtime(path)

        with mock_read_from_file(yaml_content):
            with (
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_pr
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_pr
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_pr
                ),
            ):
                result = Pronunciation.read_local_resource(
                    file_path="voice/response_control/pronunciations.yaml/pronunciations/0",
                    resource_id="pr-123",
                    resource_name="",
                )
        self.assertEqual(result.resource_id, "pr-123")
        self.assertEqual(result.regex, r"\bDr\.")
        self.assertEqual(result.replacement, "Doctor")
        self.assertTrue(result.case_sensitive)
        self.assertEqual(result.position, 0)

    def _save_to_temp_project(self, pronunciations: list[Pronunciation], batched: bool) -> str:
        """Save pronunciations into a new temp project and return the raw file contents."""
        base_path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base_path)
        for pronunciation in pronunciations:
            pronunciation.save(base_path, save_to_cache=batched)
        if batched:
            MultiResourceYamlResource.write_cache_to_file()
        MultiResourceYamlResource._file_cache.clear()
        file_path = os.path.join(base_path, "voice", "response_control", "pronunciations.yaml")
        with open(file_path, encoding="utf-8") as f:
            return f.read()

    def test_save_writes_expected_file(self):
        """Saving pronunciations writes the same file whether saved directly or via the cache."""
        pronunciations = [
            Pronunciation(
                resource_id="pr-0",
                regex=r"\bNHS\b",
                replacement="N H S",
                case_sensitive=True,
                language_code="en-GB",
                description="First line\nSecond line",
                position=0,
            ),
            Pronunciation(resource_id="pr-1", regex=r"\bmute\b", replacement="", position=1),
            Pronunciation(
                resource_id="pr-2",
                regex="ratio: #1",
                replacement="ratio number one",
                description="  key: value # not a comment  ",
                position=2,
            ),
            Pronunciation(
                resource_id="pr-3",
                regex="café",
                replacement="ca fay",
                language_code="fr-FR",
                description="naïve — ünïcödé ✓",
                position=3,
            ),
        ]
        expected = (
            "pronunciations:\n"
            "- regex: \\bNHS\\b\n"
            "  replacement: N H S\n"
            "  case_sensitive: true\n"
            "  language_code: en-GB\n"
            "  description: |-\n"
            "    First line\n"
            "    Second line\n"
            "- regex: \\bmute\\b\n"
            "  replacement: ''\n"
            "  case_sensitive: false\n"
            "- regex: 'ratio: #1'\n"
            "  replacement: ratio number one\n"
            "  case_sensitive: false\n"
            "  description: 'key: value # not a comment'\n"
            "- regex: café\n"
            "  replacement: ca fay\n"
            "  case_sensitive: false\n"
            "  language_code: fr-FR\n"
            "  description: naïve — ünïcödé ✓\n"
        )
        for batched in (False, True):
            with self.subTest(batched=batched):
                self.assertEqual(self._save_to_temp_project(pronunciations, batched), expected)

    def test_save_keeps_cr_in_single_line_field(self):
        """A CR in a single-line field is quoted, not treated as a line break."""
        pronunciation = Pronunciation(resource_id="pr-0", regex="x", replacement="a\rb", position=0)

        contents = self._save_to_temp_project([pronunciation], batched=False)

        self.assertEqual(
            resource_utils.load_yaml(contents)["pronunciations"][0]["replacement"], "a\rb"
        )


class AsrSettingsTests(unittest.TestCase):
    """Tests for AsrSettings resource."""

    FULL_YAML = {
        "speech_end_delay_ms": 800,
        "barge_in": {"enabled": True, "allow_on_first_turn": False, "max_per_call": 5},
    }

    def _from_yaml(self, yaml_dict: dict) -> AsrSettings:
        return AsrSettings.from_yaml_dict(
            yaml_dict, resource_id="asr_settings", name="asr_settings"
        )

    def _changes(self, new: dict, old: Optional[dict]):
        old_resource = self._from_yaml(old) if old is not None else None
        return self._from_yaml(new).get_new_updated_deleted_subresources(old_resource=old_resource)

    def test_yaml_roundtrip(self):
        """Every section survives from_yaml_dict -> to_yaml_dict unchanged."""
        self.assertEqual(self._from_yaml(self.FULL_YAML).to_yaml_dict(), self.FULL_YAML)

    def test_omitted_sections_stay_omitted(self):
        """A file with no sections writes back with no sections."""
        self.assertEqual(self._from_yaml({}).to_yaml_dict(), {})

    def test_asr_model_round_trips_by_name_and_by_ids(self):
        """asr_model is written back as it was read, whether by name or by IDs."""
        for asr_model in ({"name": "Deepgram Nova 3"}, {"provider": "deepgram", "model": "nova-3"}):
            with self.subTest(asr_model=asr_model):
                yaml_dict = {**self.FULL_YAML, "asr_model": asr_model}

                self.assertEqual(self._from_yaml(yaml_dict).to_yaml_dict(), yaml_dict)

    def test_adding_asr_model_pushes_an_update(self):
        """A new asr_model is sent with the voice channel's ASR config command."""
        new = {**self.FULL_YAML, "asr_model": {"provider": "deepgram", "model": "nova-3"}}

        _, updated, deleted = self._changes(new, self.FULL_YAML)

        asr = [sub for sub in updated if isinstance(sub, ASRModelConfig)]
        self.assertEqual(len(asr), 1)
        proto = asr[0].build_update_proto()
        self.assertEqual(
            (proto.asr_config.provider_id, proto.asr_config.model_id), ("deepgram", "nova-3")
        )
        self.assertEqual(deleted, [])

    def test_removing_asr_model_pushes_a_reset(self):
        """Removing asr_model resets the voice channel to Auto."""
        old = {**self.FULL_YAML, "asr_model": {"provider": "deepgram", "model": "nova-3"}}

        _, updated, deleted = self._changes(self.FULL_YAML, old)

        asr = [sub for sub in deleted if isinstance(sub, ASRModelConfig)]
        self.assertEqual(len(asr), 1)
        self.assertEqual(asr[0].delete_command_type, "voice_channel_reset_asr_config")
        asr[0].build_delete_proto()
        self.assertFalse(any(isinstance(sub, ASRModelConfig) for sub in updated))

    def test_unchanged_asr_model_pushes_nothing(self):
        """An asr_model that hasn't changed sends no ASR command."""
        yaml_dict = {**self.FULL_YAML, "asr_model": {"provider": "deepgram", "model": "nova-3"}}

        _, updated, deleted = self._changes(yaml_dict, yaml_dict)

        self.assertFalse(any(isinstance(sub, ASRModelConfig) for sub in updated + deleted))

    def test_unresolved_asr_model_name_cannot_be_pushed(self):
        """A name that never resolved to a provider and model can't become a command."""
        config = ASRModelConfig(
            resource_id="asr_settings", name="asr_model", asr_model=VoiceASRModel(name="Typo")
        )

        with self.assertRaisesRegex(ValueError, "Unknown ASR model 'Typo'"):
            config.build_update_proto()

    def test_status_dict_roundtrip(self):
        """The status file form rebuilds an equal resource."""
        asr = self._from_yaml(self.FULL_YAML)
        self.assertEqual(AsrSettings(**resource_utils.resource_to_dict(asr)), asr)

    def test_bool_barge_in_is_an_error(self):
        """The old bool shape is rewritten by a migration, so reading one is an error."""
        with self.assertRaises(ValueError) as cm:
            self._from_yaml({"barge_in": True})
        self.assertIn("barge_in", str(cm.exception))

    def test_unknown_section_key_raises(self):
        """A misspelt key inside a section is an error, not silently dropped."""
        with self.assertRaises(ValueError) as cm:
            self._from_yaml({"barge_in": {"enabled": True, "max_barge_ins": 3}})
        self.assertIn("max_barge_ins", str(cm.exception))

    def test_section_that_is_not_a_mapping_raises(self):
        """A section given as a scalar is an error."""
        with self.assertRaises(ValueError) as cm:
            self._from_yaml({"barge_in": "on"})
        self.assertIn("barge_in", str(cm.exception))

    def test_validate_passes_with_full_settings(self):
        """The full example validates."""
        self._from_yaml(self.FULL_YAML).validate()

    def test_validate_rejects_out_of_range_values(self):
        """Values outside Dialog Studio's limits are rejected."""
        cases = {
            "speech_end_delay_ms": {"speech_end_delay_ms": 150},
            "max_per_call": {"barge_in": {"enabled": True, "max_per_call": -1}},
        }
        for expected, yaml_dict in cases.items():
            with self.subTest(expected):
                with self.assertRaises(ValueError) as cm:
                    self._from_yaml(yaml_dict).validate()
                self.assertIn(expected, str(cm.exception))

    def test_wrong_field_type_raises_on_read(self):
        """Field types inside sections are checked when the file is read."""
        yaml_content = "speech_end_delay_ms: 800\nbarge_in:\n  max_per_call: lots\n"
        with mock_read_from_file(yaml_content):
            with (
                unittest.mock.patch("poly.resources.resource.os.path.exists", return_value=True),
                unittest.mock.patch("poly.resources.resource.os.path.isfile", return_value=True),
            ):
                with self.assertRaises(ValueError) as cm:
                    AsrSettings.read_local_resource(
                        file_path="voice/speech_recognition/asr_settings.yaml",
                        resource_id="asr_settings",
                        resource_name="asr_settings",
                    )
        self.assertIn("barge_in.max_per_call", str(cm.exception))

    def test_unchanged_settings_send_nothing(self):
        """No commands when nothing changed."""
        self.assertEqual(self._changes(self.FULL_YAML, self.FULL_YAML), ([], [], []))

    def test_each_changed_section_is_updated(self):
        """A new resource sends one update per section, each through its own command."""
        new, updated, deleted = self._changes(self.FULL_YAML, None)

        self.assertEqual(new, [])
        self.assertEqual(deleted, [])
        self.assertEqual(
            sorted(sub_resource.update_command_type for sub_resource in updated),
            ["voice_channel_update_barge_in_config", "voice_channel_update_vad_config"],
        )

    def test_removed_speech_end_delay_is_reset(self):
        """Removing speech_end_delay_ms resets it on the platform."""
        without_delay = {k: v for k, v in self.FULL_YAML.items() if k != "speech_end_delay_ms"}
        _, updated, deleted = self._changes(without_delay, self.FULL_YAML)

        self.assertEqual(updated, [])
        self.assertEqual(
            [sub_resource.delete_command_type for sub_resource in deleted],
            ["voice_channel_reset_vad_config"],
        )
        self.assertEqual(deleted[0].build_delete_proto().ListFields(), [])

    def test_removing_barge_in_cannot_be_pushed(self):
        """A reset would hand barge-in back to the hidden legacy flag, so building it raises."""
        without_barge_in = {k: v for k, v in self.FULL_YAML.items() if k != "barge_in"}
        _, _, deleted = self._changes(without_barge_in, self.FULL_YAML)

        self.assertEqual(len(deleted), 1)
        with self.assertRaises(NotImplementedError) as cm:
            deleted[0].build_delete_proto()
        self.assertIn("enabled: false", str(cm.exception))

    def test_speech_end_delay_is_sent_in_seconds(self):
        """speech_end_delay_ms is stored as speechEndWindowSeconds."""
        _, updated, _ = self._changes({"speech_end_delay_ms": 640}, {})
        proto = updated[0].build_update_proto()
        self.assertAlmostEqual(proto.vad_config.speech_end_window_seconds, 0.64)

    def test_disabling_barge_in_sends_enabled_false(self):
        """enabled=False must reach the wire, not be dropped as a proto default."""
        _, updated, _ = self._changes(
            {"barge_in": {"enabled": False}}, {"barge_in": {"enabled": True}}
        )

        self.assertEqual(len(updated), 1)
        self.assertIsInstance(updated[0], VoiceBargeInConfig)
        proto = updated[0].build_update_proto()
        self.assertTrue(proto.HasField("enabled"))
        self.assertFalse(proto.enabled)
        self.assertFalse(proto.HasField("max_per_call"))

    def test_removing_max_per_call_resets_before_updating(self):
        """Barge-in updates merge, so clearing max_per_call takes a reset and an update."""
        _, updated, deleted = self._changes(
            {"barge_in": {"enabled": True}}, {"barge_in": {"enabled": True, "max_per_call": 3}}
        )

        self.assertEqual(
            [sub_resource.delete_command_type for sub_resource in deleted],
            ["voice_channel_reset_barge_in_config"],
        )
        self.assertEqual(deleted[0].build_delete_proto().ListFields(), [])
        self.assertEqual(
            [sub_resource.update_command_type for sub_resource in updated],
            ["voice_channel_update_barge_in_config"],
        )


class VoiceFillerPhrasesTests(unittest.TestCase):
    """Tests for the filler_phrases section of voice/configuration.yaml."""

    YAML = {
        "enabled": True,
        "phrases": ["One moment..."],
        "randomize": True,
        "initial_interval_seconds": 2.5,
        "interval_seconds": 5,
    }

    def _from_yaml(self, yaml_dict: dict) -> VoiceFillerPhrases:
        return VoiceFillerPhrases.from_yaml_dict(
            yaml_dict, resource_id="voice_filler_phrases", name="voice_filler_phrases"
        )

    def test_yaml_roundtrip(self):
        """Every field survives from_yaml_dict -> to_yaml_dict unchanged."""
        self.assertEqual(self._from_yaml(self.YAML).to_yaml_dict(), self.YAML)

    def test_file_path(self):
        """The section lives in the voice channel's configuration file."""
        self.assertEqual(
            self._from_yaml(self.YAML).file_path,
            os.path.join("voice", "configuration.yaml", "filler_phrases"),
        )

    def test_unknown_key_raises(self):
        """A misspelt key is an error, not silently dropped."""
        with self.assertRaises(ValueError) as cm:
            self._from_yaml({"enabled": True, "phrase": ["Hi"]})
        self.assertIn("phrase", str(cm.exception))

    def test_validate_rejects_out_of_range_values(self):
        """Values outside Dialog Studio's limits are rejected."""
        cases = {
            "initial_interval_seconds": {"initial_interval_seconds": 0.2},
            "interval_seconds": {"interval_seconds": 0.5},
            "at least one phrase": {"enabled": True, "phrases": [" "]},
        }
        for expected, yaml_dict in cases.items():
            with self.subTest(expected):
                with self.assertRaises(ValueError) as cm:
                    self._from_yaml(yaml_dict).validate()
                self.assertIn(expected, str(cm.exception))

    def test_new_section_is_pushed_as_an_update(self):
        """The platform has no create command, so a new section is sent as an update."""
        filler = self._from_yaml(self.YAML)
        self.assertEqual(
            filler.create_command_type, "voice_channel_update_silence_filler_utterances"
        )
        proto = filler.build_create_proto().silence_filler_utterances
        self.assertTrue(proto.enabled)
        self.assertEqual([utterance.message for utterance in proto.utterances], ["One moment..."])
        self.assertEqual(proto.initial_interval_seconds, 2.5)
        self.assertEqual(proto.interval_seconds, 5)

    def test_removed_section_is_reset(self):
        """Removing the section resets the platform's filler phrases."""
        filler = self._from_yaml(self.YAML)
        self.assertEqual(
            filler.delete_command_type, "voice_channel_reset_silence_filler_utterances"
        )
        self.assertEqual(filler.build_delete_proto().ListFields(), [])

    def test_from_projection(self):
        """silenceFillerUtterances maps to the filler_phrases section."""
        projection = {
            "channels": {
                "voice": {
                    "silenceFillerUtterances": {
                        "enabled": True,
                        "utterances": [{"message": "One moment..."}],
                        "randomize": True,
                        "initialIntervalSeconds": 2.5,
                        "intervalSeconds": 5,
                    }
                }
            }
        }
        result = VoiceFillerPhrases.from_projection(projection)
        self.assertEqual(result["voice_filler_phrases"].to_yaml_dict(), self.YAML)

    def test_unset_in_projection_yields_nothing(self):
        """No silenceFillerUtterances, or no channel access, pulls no section."""
        self.assertEqual(VoiceFillerPhrases.from_projection({"channels": {"voice": {}}}), {})
        self.assertEqual(VoiceFillerPhrases.from_projection({}), {})


class VoiceBackgroundAmbienceTests(unittest.TestCase):
    """Tests for the background_ambience section of voice/configuration.yaml."""

    YAML = {"enabled": True, "preset": "office-ambiance", "loudness": -40}

    def _from_yaml(self, yaml_dict: dict) -> VoiceBackgroundAmbience:
        return VoiceBackgroundAmbience.from_yaml_dict(
            yaml_dict, resource_id="voice_background_ambience", name="voice_background_ambience"
        )

    def test_yaml_roundtrip(self):
        """Every field survives from_yaml_dict -> to_yaml_dict unchanged."""
        self.assertEqual(self._from_yaml(self.YAML).to_yaml_dict(), self.YAML)

    def test_file_path(self):
        """The section lives in the voice channel's configuration file."""
        self.assertEqual(
            self._from_yaml(self.YAML).file_path,
            os.path.join("voice", "configuration.yaml", "background_ambience"),
        )

    def test_unknown_key_raises(self):
        """A misspelt key is an error, not silently dropped."""
        with self.assertRaises(ValueError) as cm:
            self._from_yaml({"preset": "office-ambiance", "volume": -40})
        self.assertIn("volume", str(cm.exception))

    def test_validate_rejects_loudness_out_of_range(self):
        """Loudness outside Dialog Studio's limits is rejected."""
        with self.assertRaises(ValueError) as cm:
            self._from_yaml({"preset": "office-ambiance", "loudness": -10}).validate()
        self.assertIn("loudness", str(cm.exception))

    def test_validate_requires_preset(self):
        """A section without a preset is rejected."""
        with self.assertRaises(ValueError) as cm:
            self._from_yaml({"enabled": True}).validate()
        self.assertIn("preset", str(cm.exception))

    def test_validate_warns_on_unknown_preset(self):
        """An unknown preset warns rather than fails, so newer platform presets still push."""
        ambience = self._from_yaml({"preset": "rainforest"})
        with self.assertLogs("poly.resources.channel_settings", level="WARNING"):
            ambience.validate()

    def test_new_section_is_pushed_as_an_update(self):
        """The platform has no create command, so a new section is sent as an update."""
        ambience = self._from_yaml(self.YAML)
        self.assertEqual(ambience.create_command_type, "voice_channel_update_ambience")
        proto = ambience.build_create_proto().ambience
        self.assertTrue(proto.enabled)
        self.assertEqual(proto.preset, "office-ambiance")
        self.assertEqual(proto.loudness, -40)

    def test_removing_the_section_cannot_be_pushed(self):
        """Dialog Studio can't clear ambience, so building its delete command raises."""
        with self.assertRaises(NotImplementedError) as cm:
            self._from_yaml(self.YAML).build_delete_proto()
        self.assertIn("enabled: false", str(cm.exception))

    def test_ambience_that_is_off_is_pulled_with_enabled_false(self):
        """Ambience that exists but is off keeps its preset and loudness in the file."""
        off = {**self.YAML, "enabled": False}
        projection = {"channels": {"voice": {"ambience": dict(off)}}}
        result = VoiceBackgroundAmbience.from_projection(projection)
        self.assertEqual(result["voice_background_ambience"].to_yaml_dict(), off)

    def test_from_projection(self):
        """ambience maps to the background_ambience section."""
        projection = {"channels": {"voice": {"ambience": dict(self.YAML)}}}
        result = VoiceBackgroundAmbience.from_projection(projection)
        self.assertEqual(result["voice_background_ambience"].to_yaml_dict(), self.YAML)

    def test_unset_in_projection_yields_nothing(self):
        """No ambience, or no channel access, pulls no section."""
        self.assertEqual(VoiceBackgroundAmbience.from_projection({"channels": {"voice": {}}}), {})
        self.assertEqual(VoiceBackgroundAmbience.from_projection({}), {})


class PronunciationMatchPulledTests(unittest.TestCase):
    """Matching local rules to pulled rules by content, not by index."""

    @staticmethod
    def _rules(*regexes: str, ids: bool = True) -> list[Pronunciation]:
        return [
            Pronunciation(
                resource_id=f"P-{regex}" if ids else None,
                regex=regex,
                replacement=regex.lower(),
                position=index,
            )
            for index, regex in enumerate(regexes)
        ]

    def test_insert_keeps_every_other_rule_matched(self):
        """Inserting a rule only adds a new one; later rules keep their ids."""
        pulled = self._rules("A", "B", "C")
        local = self._rules("A", "X", "B", "C", ids=False)
        self.assertEqual(Pronunciation.match_pulled(pulled, local), ["P-A", None, "P-B", "P-C"])

    def test_delete_leaves_later_rules_matched(self):
        pulled = self._rules("A", "B", "C")
        local = self._rules("A", "C", ids=False)
        self.assertEqual(Pronunciation.match_pulled(pulled, local), ["P-A", "P-C"])

    def test_moved_rule_keeps_its_id(self):
        pulled = self._rules("A", "B", "C")
        local = self._rules("B", "C", "A", ids=False)
        self.assertEqual(Pronunciation.match_pulled(pulled, local), ["P-B", "P-C", "P-A"])

    def test_edited_rule_keeps_its_id_when_apart_from_an_insert(self):
        pulled = self._rules("A", "B", "C", "D")
        local = self._rules("A", "X", "B", "C", "D2", ids=False)
        self.assertEqual(
            Pronunciation.match_pulled(pulled, local), ["P-A", None, "P-B", "P-C", "P-D"]
        )

    def test_identical_rules_each_match_one_pulled_rule(self):
        pulled = self._rules("A", "A", "B")
        local = self._rules("A", "X", "A", "B", ids=False)
        matches = Pronunciation.match_pulled(pulled, local)
        self.assertIsNone(matches[1])
        self.assertCountEqual([matches[0], matches[2]], ["P-A", "P-A"])
        self.assertEqual(matches[3], "P-B")

    def test_from_projection_follows_ids_order(self):
        """Rules are pulled in `ids` (position) order, not the order `entities` holds them."""

        def entity(regex: str) -> dict:
            return {"regex": regex, "replacement": regex.lower(), "caseSensitive": False}

        projection = {
            "pronunciations": {
                "pronunciations": {
                    "ids": ["P-2", "P-1"],
                    "entities": {"P-1": entity("A"), "P-2": entity("B")},
                }
            }
        }
        rules = Pronunciation.from_projection(projection)
        self.assertEqual([rules["P-2"].position, rules["P-1"].position], [0, 1])


class PronunciationReadByIndexTests(unittest.TestCase):
    """Reading a pronunciation rule by its index, against a real file on disk."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()
        self.addCleanup(MultiResourceYamlResource._file_cache.clear)
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.file_path = os.path.join(
            tmpdir.name, "voice", "response_control", "pronunciations.yaml"
        )
        os.makedirs(os.path.dirname(self.file_path))
        with open(self.file_path, "w", encoding="utf-8") as f:
            f.write(
                "pronunciations:\n"
                "  - regex: first\n"
                "    replacement: one\n"
                "  - regex: second\n"
                "    replacement: two\n"
                "  - regex: third\n"
                "    replacement: three\n"
            )

    def _path(self, index: str) -> str:
        return os.path.join(self.file_path, "pronunciations", index)

    def test_read_from_file_returns_the_rule_at_the_index(self):
        """read_from_file dumps the rule at the path's index."""
        contents = Pronunciation.read_from_file(self._path("1"))
        self.assertEqual(yaml.safe_load(contents), {"regex": "second", "replacement": "two"})

    def test_read_local_resource_returns_the_rule_and_its_position(self):
        """read_local_resource builds the rule at the index and records that position."""
        rule = Pronunciation.read_local_resource(
            file_path=self._path("2"), resource_id="pr-3", resource_name=""
        )
        self.assertEqual(rule.regex, "third")
        self.assertEqual(rule.replacement, "three")
        self.assertEqual(rule.position, 2)

    def test_out_of_range_index_is_not_found(self):
        """An index past either end of the list raises FileNotFoundError."""
        for index in ("3", "-1"):
            with self.subTest(index=index):
                with self.assertRaises(FileNotFoundError):
                    Pronunciation.read_from_file(self._path(index))
                with self.assertRaises(FileNotFoundError):
                    Pronunciation.read_local_resource(
                        file_path=self._path(index), resource_id="pr", resource_name=""
                    )


class KeyphraseBoostingTests(unittest.TestCase):
    """Tests for KeyphraseBoosting resource."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_init_to_yaml_dict_from_yaml_dict_roundtrip(self):
        """Init from kwargs, to_yaml_dict, from_yaml_dict roundtrip preserves fields."""
        k = KeyphraseBoosting(
            resource_id="kp-1",
            name="PolyAI",
            keyphrase="PolyAI",
            level="maximum",
        )
        d = k.to_yaml_dict()
        self.assertEqual(d["keyphrase"], "PolyAI")
        self.assertEqual(d["level"], "maximum")
        k2 = KeyphraseBoosting.from_yaml_dict(d, resource_id="kp-1", name="PolyAI")
        self.assertEqual(k2.keyphrase, k.keyphrase)
        self.assertEqual(k2.level, k.level)

    def test_from_yaml_dict_normalizes_level_to_lowercase(self):
        """level is normalized to lowercase."""
        k = KeyphraseBoosting.from_yaml_dict(
            {"keyphrase": "test", "level": "BOOSTED"},
            resource_id="kp-1",
            name="test",
        )
        self.assertEqual(k.level, "boosted")

    def test_validate_missing_keyphrase_raises(self):
        """validate raises ValueError when keyphrase is empty."""
        k = KeyphraseBoosting(resource_id="kp-1", name="", keyphrase="", level="default")
        with self.assertRaises(ValueError) as cm:
            k.validate()
        self.assertIn("Keyphrase is required", str(cm.exception))

    def test_validate_invalid_level_raises(self):
        """validate raises ValueError for invalid level."""
        k = KeyphraseBoosting(
            resource_id="kp-1",
            name="test",
            keyphrase="test",
            level="invalid",
        )
        with self.assertRaises(ValueError) as cm:
            k.validate()
        self.assertIn("Invalid level", str(cm.exception))

    def test_validate_passes_with_valid_data(self):
        """validate succeeds with valid keyphrase and level."""
        k = KeyphraseBoosting(
            resource_id="kp-1",
            name="test",
            keyphrase="reservation",
            level="boosted",
        )
        k.validate()

    @staticmethod
    def _collection(*keyphrases: str) -> dict[str, KeyphraseBoosting]:
        return {
            f"kp-{i}": KeyphraseBoosting(
                resource_id=f"kp-{i}",
                name=keyphrase,
                keyphrase=keyphrase,
                level="default",
            )
            for i, keyphrase in enumerate(keyphrases)
        }

    def test_validate_collection_passes_for_distinct_keyphrases(self):
        """Phrases that only share a prefix or a stem are not duplicates."""
        KeyphraseBoosting.validate_collection(
            self._collection("sensor", "sensors", "Pap", "C Pap", "Acme Health")
        )

    def test_validate_collection_rejects_case_only_duplicates(self):
        """Dialog Studio matches case-insensitively, so these collide."""
        with self.assertRaises(ValueError) as cm:
            KeyphraseBoosting.validate_collection(
                self._collection("Infusion Sets", "infusion sets")
            )
        message = str(cm.exception)
        self.assertIn("Duplicate keyphrases", message)
        self.assertIn("'Infusion Sets'", message)
        self.assertIn("'infusion sets'", message)

    def test_validate_collection_rejects_whitespace_only_duplicates(self):
        """Dialog Studio trims before comparing, so surrounding space is not a difference."""
        with self.assertRaises(ValueError) as cm:
            KeyphraseBoosting.validate_collection(self._collection("Acme", " Acme "))
        self.assertIn("Duplicate keyphrases", str(cm.exception))

    def test_validate_collection_reports_every_colliding_group(self):
        """All colliding groups are named, not just the first."""
        with self.assertRaises(ValueError) as cm:
            KeyphraseBoosting.validate_collection(
                self._collection("Acme", "acme", "Infusion Sets", "infusion sets")
            )
        message = str(cm.exception)
        self.assertIn("'Acme'", message)
        self.assertIn("'Infusion Sets'", message)

    def test_from_projection_warns_on_pre_existing_duplicates(self):
        """Pulling a project that predates the uniqueness rule warns instead of failing."""
        projection = {
            "keyphraseBoosting": {
                "keyphraseBoosting": {
                    "entities": {
                        "KEYPHRASE-1": {"keyphrase": "Acme", "level": "default"},
                        "KEYPHRASE-2": {"keyphrase": "acme", "level": "default"},
                    }
                }
            }
        }
        with self.assertLogs("poly.resources.keyphrase_boosting", level="WARNING") as logs:
            keyphrases = KeyphraseBoosting.from_projection(projection)
        self.assertEqual(len(keyphrases), 2)
        self.assertIn("differ only by case", "".join(logs.output))

    def test_yaml_resolved_scalars_are_read_as_text(self):
        """A bare `true` or `2024` in YAML resolves to a bool/int, not a string."""
        for raw, expected in ((True, "true"), (False, "false"), (2024, "2024"), (None, "")):
            with self.subTest(raw=raw):
                k = KeyphraseBoosting.from_yaml_dict(
                    {"keyphrase": raw, "level": "boosted"}, "kp-1", "kp-1"
                )
                self.assertEqual(k.keyphrase, expected)
                self.assertEqual(k.name, expected)

    def test_validate_collection_handles_resolved_scalars(self):
        """A bare `true` and a quoted 'true' are the same phrase to Dialog Studio."""
        collection = {
            "kp-0": KeyphraseBoosting(resource_id="kp-0", name="x", keyphrase=True),
            "kp-1": KeyphraseBoosting(resource_id="kp-1", name="y", keyphrase="True"),
        }
        with self.assertRaises(ValueError) as cm:
            KeyphraseBoosting.validate_collection(collection)
        self.assertIn("Duplicate keyphrases", str(cm.exception))

    def test_numeric_keyphrase_validates(self):
        """Boosting a bare number is legitimate and must not fail validation."""
        k = KeyphraseBoosting.from_yaml_dict(
            {"keyphrase": 2024, "level": "maximum"}, "kp-1", "kp-1"
        )
        k.validate()
        self.assertEqual(k.to_yaml_dict(), {"keyphrase": "2024", "level": "maximum"})

    def test_read_local_resource(self):
        """read_local_resource correctly parses a keyphrase from the multi-resource YAML."""
        yaml_content = """keyphrases:
  - keyphrase: PolyAI
    level: maximum
  - keyphrase: reservation
    level: boosted
"""

        def exists_kp(path):
            return True if "keyphrase_boosting.yaml" in str(path) else os.path.exists(path)

        def isfile_kp(path):
            return True if "keyphrase_boosting.yaml" in str(path) else os.path.isfile(path)

        def getmtime_kp(path):
            return 1.0 if "keyphrase_boosting.yaml" in str(path) else os.path.getmtime(path)

        with mock_read_from_file(yaml_content):
            with (
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_kp
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_kp
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_kp
                ),
            ):
                result = KeyphraseBoosting.read_local_resource(
                    file_path="voice/speech_recognition/keyphrase_boosting.yaml/keyphrases/PolyAI",
                    resource_id="kp-123",
                    resource_name="PolyAI",
                )
        self.assertEqual(result.resource_id, "kp-123")
        self.assertEqual(result.keyphrase, "PolyAI")
        self.assertEqual(result.level, "maximum")


class TranscriptCorrectionTests(unittest.TestCase):
    """Tests for TranscriptCorrection and RegularExpressionRule."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_regular_expression_rule_from_yaml_dict_substring_maps_to_partial(self):
        """replacement_type 'substring' in YAML is mapped to 'partial'."""
        rule = RegularExpressionRule.from_yaml_dict(
            {
                "regular_expression": r"\d+",
                "replacement": "X",
                "replacement_type": "substring",
            }
        )
        self.assertEqual(rule.replacement_type, "partial")

    def test_init_to_yaml_dict_from_yaml_dict_roundtrip(self):
        """Init from kwargs, to_yaml_dict, from_yaml_dict roundtrip preserves fields."""
        tc = TranscriptCorrection(
            resource_id="tc-1",
            name="Email domain fix",
            description="Correct email domain misrecognitions",
            regular_expressions=[
                RegularExpressionRule(
                    regular_expression="at gmail dot com",
                    replacement="@gmail.com",
                    replacement_type="full",
                ),
            ],
        )
        d = tc.to_yaml_dict()
        self.assertEqual(d["name"], "Email domain fix")
        self.assertEqual(d["description"], "Correct email domain misrecognitions")
        self.assertEqual(len(d["regular_expressions"]), 1)
        self.assertEqual(d["regular_expressions"][0]["regular_expression"], "at gmail dot com")
        tc2 = TranscriptCorrection.from_yaml_dict(d, resource_id="tc-1", name="Email domain fix")
        self.assertEqual(tc2.name, tc.name)
        self.assertEqual(tc2.description, tc.description)
        self.assertEqual(len(tc2.regular_expressions), 1)
        self.assertEqual(
            tc2.regular_expressions[0].regular_expression,
            tc.regular_expressions[0].regular_expression,
        )

    def test_validate_missing_name_raises(self):
        """validate raises ValueError when name is empty."""
        tc = TranscriptCorrection(
            resource_id="tc-1",
            name="",
            description="desc",
            regular_expressions=[
                RegularExpressionRule(
                    regular_expression="x",
                    replacement="y",
                    replacement_type="full",
                ),
            ],
        )
        with self.assertRaises(ValueError) as cm:
            tc.validate()
        self.assertIn("Correction name is required", str(cm.exception))

    def test_validate_whitespace_only_name_raises(self):
        """A name of only whitespace counts as missing."""
        tc = TranscriptCorrection(
            resource_id="tc-1",
            name="   ",
            description="desc",
            regular_expressions=[
                RegularExpressionRule(
                    regular_expression="x",
                    replacement="y",
                    replacement_type="full",
                ),
            ],
        )
        with self.assertRaises(ValueError) as cm:
            tc.validate()
        self.assertIn("Correction name is required", str(cm.exception))

    def test_validate_empty_regular_expressions_raises(self):
        """validate raises ValueError when regular_expressions is empty."""
        tc = TranscriptCorrection(
            resource_id="tc-1",
            name="test",
            description="desc",
            regular_expressions=[],
        )
        with self.assertRaises(ValueError) as cm:
            tc.validate()
        self.assertIn("At least one regular expression rule is required", str(cm.exception))

    def test_validate_invalid_replacement_type_raises(self):
        """validate raises ValueError for invalid replacement_type in rule."""
        tc = TranscriptCorrection(
            resource_id="tc-1",
            name="test",
            description="desc",
            regular_expressions=[
                RegularExpressionRule(
                    regular_expression="x",
                    replacement="y",
                    replacement_type="invalid",
                ),
            ],
        )
        with self.assertRaises(ValueError) as cm:
            tc.validate()
        self.assertIn("Invalid replacement_type", str(cm.exception))

    def test_validate_passes_with_valid_data(self):
        """validate succeeds with valid name and rules."""
        tc = TranscriptCorrection(
            resource_id="tc-1",
            name="test",
            description="desc",
            regular_expressions=[
                RegularExpressionRule(
                    regular_expression=r"\b(\d)\b",
                    replacement=r"\1",
                    replacement_type="partial",
                ),
            ],
        )
        tc.validate()

    def test_read_local_resource(self):
        """read_local_resource correctly parses a transcript correction from the multi-resource YAML."""
        yaml_content = """corrections:
  - name: Email domain fix
    description: Correct email domain misrecognitions
    regular_expressions:
      - regular_expression: at gmail dot com
        replacement: "@gmail.com"
        replacement_type: full
"""

        def exists_tc(path):
            return True if "transcript_corrections.yaml" in str(path) else os.path.exists(path)

        def isfile_tc(path):
            return True if "transcript_corrections.yaml" in str(path) else os.path.isfile(path)

        def getmtime_tc(path):
            return 1.0 if "transcript_corrections.yaml" in str(path) else os.path.getmtime(path)

        with mock_read_from_file(yaml_content):
            with (
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_tc
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_tc
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_tc
                ),
            ):
                result = TranscriptCorrection.read_local_resource(
                    file_path="voice/speech_recognition/transcript_corrections.yaml/corrections/Email_domain_fix",
                    resource_id="tc-123",
                    resource_name="Email domain fix",
                )
        self.assertEqual(result.resource_id, "tc-123")
        self.assertEqual(result.name, "Email domain fix")
        self.assertEqual(len(result.regular_expressions), 1)
        self.assertEqual(
            result.regular_expressions[0].regular_expression,
            "at gmail dot com",
        )


class TestApiIntegrationValidate(unittest.TestCase):
    """Tests for ApiIntegration.validate()."""

    def _make_integration(self, **kwargs):
        """Helper to build an ApiIntegration with sensible defaults."""
        defaults = {
            "resource_id": "int-1",
            "name": "my_api",
            "description": "A valid description",
            "operations": [
                ApiIntegrationOperation(
                    resource_id="op-1", name="list_users", method="GET", resource="/users"
                ),
            ],
        }
        defaults.update(kwargs)
        return ApiIntegration(**defaults)

    def test_valid_integration_does_not_raise(self):
        """A fully valid integration passes validation without error."""
        integration = self._make_integration()
        integration.validate()

    def test_empty_environments_defaults_to_none_auth_type(self):
        """An integration with no environments set defaults without raising."""
        integration = self._make_integration(environments=None)
        integration.validate()  # should not raise; defaults fill in auth_type="none"

    def test_environment_with_missing_auth_type_defaults_to_none(self):
        """auth_type missing from YAML is coerced to 'none' by from_dict."""
        env = ApiIntegrationEnvironments.from_dict(
            {"sandbox": {"base_url": "https://sb.example.com"}}
        )
        self.assertEqual(env.sandbox.auth_type, "none")

    def test_environment_with_empty_auth_type_defaults_to_none(self):
        """auth_type set to empty string in YAML is coerced to 'none' by from_dict."""
        env = ApiIntegrationEnvironments.from_dict(
            {"sandbox": {"base_url": "https://sb.example.com", "auth_type": ""}}
        )
        self.assertEqual(env.sandbox.auth_type, "none")

    def test_environment_with_invalid_auth_type_raises_value_error(self):
        """Validation rejects an environment whose auth_type is not in AVAILABLE_AUTH_TYPES."""
        integration = self._make_integration(
            environments=ApiIntegrationEnvironments.from_dict(
                {"sandbox": {"base_url": "https://sb.example.com", "auth_type": "bearer"}}
            )
        )
        with self.assertRaises(ValueError) as ctx:
            integration.validate()
        self.assertIn("bearer", str(ctx.exception))
        self.assertIn("must be one of", str(ctx.exception))
        for auth_type in AVAILABLE_AUTH_TYPES:
            self.assertIn(auth_type, str(ctx.exception))

    def test_environment_with_each_available_auth_type_is_valid(self):
        """Every auth type Dialog Studio can configure passes validation."""
        for auth_type in AVAILABLE_AUTH_TYPES:
            with self.subTest(auth_type=auth_type):
                integration = self._make_integration(
                    environments=ApiIntegrationEnvironments.from_dict(
                        {"sandbox": {"base_url": "https://sb.example.com", "auth_type": auth_type}}
                    )
                )
                integration.validate()

    def test_environment_with_invalid_base_url_raises_value_error(self):
        """Validation rejects an environment whose base_url is not a valid URL."""
        integration = self._make_integration(
            environments=ApiIntegrationEnvironments.from_dict(
                {"sandbox": {"base_url": "not-a-url", "auth_type": "none"}}
            )
        )
        with self.assertRaises(ValueError) as ctx:
            integration.validate()
        self.assertIn("not a valid URL path", str(ctx.exception))
        self.assertIn("sandbox", str(ctx.exception))

    def test_environment_with_empty_base_url_is_valid(self):
        """An empty base_url is allowed when auth_type is 'none'."""
        integration = self._make_integration(
            environments=ApiIntegrationEnvironments.from_dict(
                {"sandbox": {"base_url": "", "auth_type": "none"}}
            )
        )
        integration.validate()  # should not raise

    def test_environment_with_empty_base_url_and_non_none_auth_type_raises(self):
        """An empty base_url is invalid when auth_type is set to something other than 'none'."""
        integration = self._make_integration(
            environments=ApiIntegrationEnvironments.from_dict(
                {"sandbox": {"base_url": "", "auth_type": "oauth2"}}
            )
        )
        with self.assertRaises(ValueError) as ctx:
            integration.validate()
        self.assertIn("base_url cannot be empty", str(ctx.exception))
        self.assertIn("sandbox", str(ctx.exception))

    def test_url_pattern_accepts_http_and_https(self):
        """URL_PATTERN matches valid http and https base URLs."""
        self.assertTrue(URL_PATTERN.fullmatch("https://api.example.com"))
        self.assertTrue(URL_PATTERN.fullmatch("http://api.example.com/v1"))
        self.assertTrue(URL_PATTERN.fullmatch(""))
        self.assertFalse(URL_PATTERN.fullmatch("not-a-url"))
        self.assertFalse(URL_PATTERN.fullmatch("ftp://api.example.com"))

    def test_empty_name_raises_value_error(self):
        """Validation rejects an integration whose name is empty."""
        integration = self._make_integration(name="")
        with self.assertRaises(ValueError, msg="Name cannot be empty."):
            integration.validate()

    def test_operation_with_empty_name_raises_value_error(self):
        """Validation rejects an operation whose name is empty."""
        integration = self._make_integration(
            operations=[
                ApiIntegrationOperation(resource_id="op-1", name="", method="GET", resource="/x"),
            ]
        )
        with self.assertRaises(ValueError, msg="Operation name cannot be empty."):
            integration.validate()

    def test_operation_id_in_yaml_is_not_read(self):
        """Operation ids are not written to the file, so one written there is ignored."""
        integration = ApiIntegration.from_yaml_dict(
            {
                "description": "CRM",
                "operations": [
                    {"id": "op-1", "name": "list_users", "method": "GET", "resource": "/users"}
                ],
            },
            resource_id="API-INTEGRATION-12345678",
            name="crm",
        )

        self.assertEqual(integration.operations[0].resource_id, "")

    def test_two_character_name_is_valid(self):
        """An integration name of two characters is the shortest allowed."""
        self._make_integration(name="ab").validate()

    def test_one_character_name_raises_value_error(self):
        """Validation rejects an integration name shorter than two characters."""
        with self.assertRaises(ValueError) as ctx:
            self._make_integration(name="a").validate()
        self.assertIn("must be at least 2 characters", str(ctx.exception))

    def test_operation_name_as_lowercase_identifier_is_valid(self):
        """Operation names of lowercase letters, digits and underscores are valid."""
        for name in ("get_user_2", "_private", "g"):
            with self.subTest(name=name):
                self._make_integration(operations=[_operation(name=name)]).validate()

    def test_operation_name_that_is_not_a_lowercase_identifier_raises_value_error(self):
        """Validation rejects an operation name the platform would not accept."""
        for name in ("getUser", "get-user", "get user", "2nd_user", "get_user\n"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError) as ctx:
                    self._make_integration(operations=[_operation(name=name)]).validate()
                self.assertIn("must follow Python function naming convention", str(ctx.exception))

    def test_operation_method_is_normalised_to_uppercase(self):
        """Lowercase method in YAML is normalised to uppercase and accepted."""
        integration = self._make_integration(
            operations=[{"name": "list_users", "method": "get", "resource": "/users"}]
        )
        integration.validate()  # should not raise
        op = ApiIntegrationOperation.from_dict(
            {"name": "list_users", "method": "post", "resource": "/users"}
        )
        self.assertEqual(op.method, "POST")

    def test_operation_with_empty_method_raises_value_error(self):
        """Validation rejects an operation whose method is empty."""
        integration = self._make_integration(
            operations=[
                ApiIntegrationOperation(
                    resource_id="op-1", name="get_users", method="", resource="/users"
                ),
            ]
        )
        with self.assertRaises(ValueError) as ctx:
            integration.validate()
        self.assertIn("method cannot be empty", str(ctx.exception))
        self.assertIn("get_users", str(ctx.exception))

    def test_operation_with_invalid_method_raises_value_error(self):
        """Validation rejects an operation whose method is not in AVAILABLE_OPERATIONS."""
        integration = self._make_integration(
            operations=[
                ApiIntegrationOperation(
                    resource_id="op-1", name="get_users", method="INVALID", resource="/users"
                ),
            ]
        )
        with self.assertRaises(ValueError) as ctx:
            integration.validate()
        self.assertIn("INVALID", str(ctx.exception))
        self.assertIn("must be one of", str(ctx.exception))
        for method in AVAILABLE_OPERATIONS:
            self.assertIn(method, str(ctx.exception))

    def test_operation_with_empty_resource_raises_value_error(self):
        """Validation rejects an operation whose resource is empty."""
        integration = self._make_integration(
            operations=[
                ApiIntegrationOperation(
                    resource_id="op-1", name="get_users", method="GET", resource=""
                ),
            ]
        )
        with self.assertRaises(ValueError) as ctx:
            integration.validate()
        self.assertIn("resource cannot be empty", str(ctx.exception))
        self.assertIn("get_users", str(ctx.exception))

    def test_operation_with_invalid_resource_raises_value_error(self):
        """Validation rejects an operation whose resource is not a valid URL path."""
        integration = self._make_integration(
            operations=[
                ApiIntegrationOperation(
                    resource_id="op-1", name="get_users", method="GET", resource="users"
                ),
            ]
        )
        with self.assertRaises(ValueError) as ctx:
            integration.validate()
        self.assertIn("not a valid URL path", str(ctx.exception))
        self.assertIn("get_users", str(ctx.exception))

    def test_operation_resource_with_path_params_is_valid(self):
        """Validation accepts resources with {param} placeholders."""
        integration = self._make_integration(
            operations=[
                ApiIntegrationOperation(
                    resource_id="op-1", name="get_user", method="GET", resource="/users/{user_id}"
                ),
            ]
        )
        integration.validate()  # should not raise

    def test_operation_resource_with_query_string_is_valid(self):
        """Validation accepts resources with an optional ?query (e.g. fixed query params)."""
        integration = self._make_integration(
            operations=[
                ApiIntegrationOperation(
                    resource_id="op-1",
                    name="create_patient",
                    method="POST",
                    resource="/Patient/Create?locationId={location_id}",
                ),
            ]
        )
        integration.validate()  # should not raise

    def test_duplicate_operation_name_raises_value_error(self):
        """Validation rejects two operations that share a name."""
        integration = self._make_integration(
            operations=[
                ApiIntegrationOperation(
                    resource_id="op-1", name="get_users", method="GET", resource="/users"
                ),
                ApiIntegrationOperation(
                    resource_id="op-2", name="get_users", method="GET", resource="/users/list"
                ),
            ]
        )
        with self.assertRaises(ValueError) as ctx:
            integration.validate()
        self.assertEqual(
            str(ctx.exception),
            "Duplicate operation name 'get_users'. "
            "Operation names must be unique within an integration.",
        )

    def test_same_operation_name_with_different_methods_raises_value_error(self):
        """An operation name can be used once per integration, whatever the method."""
        integration = self._make_integration(
            operations=[
                ApiIntegrationOperation(
                    resource_id="op-1", name="get_users", method="GET", resource="/users"
                ),
                ApiIntegrationOperation(
                    resource_id="op-2", name="get_users", method="POST", resource="/users"
                ),
            ]
        )
        with self.assertRaises(ValueError) as ctx:
            integration.validate()
        self.assertIn("Duplicate operation name 'get_users'", str(ctx.exception))

    def test_multiple_valid_operations_pass(self):
        """An integration with multiple distinct, complete operations is valid."""
        integration = self._make_integration(
            operations=[
                ApiIntegrationOperation(
                    resource_id="op-1", name="list_users", method="GET", resource="/users"
                ),
                ApiIntegrationOperation(
                    resource_id="op-2", name="create_user", method="POST", resource="/users"
                ),
            ]
        )
        integration.validate()

    def test_no_operations_is_valid(self):
        """An integration with zero operations passes validation."""
        integration = self._make_integration(operations=[])
        integration.validate()

    def test_operation_as_dict_is_normalized(self):
        """Validation handles operations stored as raw dicts (via _normalize_op)."""
        integration = self._make_integration(
            operations=[{"name": "get_users", "method": "GET", "resource": "/users"}]
        )
        integration.validate()

    def test_operation_dict_with_empty_name_raises(self):
        """Validation catches empty name even when the operation is a raw dict."""
        integration = self._make_integration(
            operations=[{"name": "", "method": "GET", "resource": "/users"}]
        )
        with self.assertRaises(ValueError, msg="Operation name cannot be empty."):
            integration.validate()

    def _assert_invalid(self, op: ApiIntegrationOperation, *fragments: str) -> str:
        """Validation of an integration holding `op` fails, naming every fragment."""
        integration = self._make_integration(operations=[op])
        with self.assertRaises(ValueError) as ctx:
            integration.validate()
        for fragment in fragments:
            self.assertIn(fragment, str(ctx.exception))
        return str(ctx.exception)

    def test_operation_with_description_and_headers_passes(self):
        """A description at the limit and well-formed headers (tab allowed) are valid."""
        self._make_integration(
            operations=[
                _operation(
                    description="x" * OPERATION_DESCRIPTION_MAX,
                    headers={
                        "Accept": "application/json",
                        "X-Api-Version": "2024-01-01",
                        "X-Tab": "a\tb",
                    },
                )
            ]
        ).validate()

    def test_description_over_limit_raises_value_error(self):
        """A description longer than the platform's cap is rejected."""
        self._assert_invalid(
            _operation(description="x" * (OPERATION_DESCRIPTION_MAX + 1)),
            f"description is longer than {OPERATION_DESCRIPTION_MAX} characters",
        )

    def test_invalid_header_name_raises_value_error(self):
        """Header names with separators or no characters are rejected."""
        for name in ("Content Type", "X:Header", "Accept.Json", "X/Y", ""):
            with self.subTest(name=name):
                self._assert_invalid(
                    _operation(headers={name: "v"}),
                    f"header name '{name}' is not a valid HTTP header name",
                )

    def test_reserved_header_raises_value_error(self):
        """Authorization and Host, in any case, come from the environment config."""
        for name in ("Authorization", "host"):
            with self.subTest(name=name):
                self._assert_invalid(
                    _operation(headers={name: "v"}),
                    f"header '{name}' is set from the environment config",
                )

    def test_duplicate_header_ignoring_case_raises_value_error(self):
        """Two spellings of one header name are a duplicate."""
        self._assert_invalid(
            _operation(headers={"Accept": "a", "accept": "b"}), "duplicate header 'accept'"
        )

    def test_header_value_over_limit_raises_value_error(self):
        """A header value longer than the platform's cap is rejected."""
        self._assert_invalid(
            _operation(headers={"X-Long": "v" * (HEADER_VALUE_MAX + 1)}),
            f"header 'X-Long' value is longer than {HEADER_VALUE_MAX} characters",
        )

    def test_header_value_with_bad_characters_raises_value_error(self):
        """Line breaks, control characters, non-ASCII and edge spaces are rejected."""
        for value in ("line\nbreak", " padded", "padded ", "café", "bell\x07"):
            with self.subTest(value=value):
                self._assert_invalid(
                    _operation(headers={"X-Value": value}),
                    "header 'X-Value' value cannot contain",
                )

    def test_too_many_headers_raises_value_error(self):
        """More headers than the platform accepts are rejected."""
        headers = {f"X-H{i}": "v" for i in range(MAX_OPERATION_HEADERS + 1)}
        self._assert_invalid(
            _operation(headers=headers),
            f"has {MAX_OPERATION_HEADERS + 1} headers; the limit is {MAX_OPERATION_HEADERS}",
        )

    def test_headers_not_a_mapping_raises_value_error(self):
        """A list under `headers` is reported rather than crashing the read."""
        op = ApiIntegrationOperation.from_dict(
            {"name": "list_users", "method": "GET", "resource": "/users", "headers": ["Accept"]}
        )
        self.assertEqual(op.to_yaml_dict()["headers"], ["Accept"])
        resource_utils.compute_hash_from_dict(op.to_yaml_dict())  # used to raise here
        self._assert_invalid(op, "headers must be a mapping")

    def test_header_value_that_is_not_text_raises_value_error(self):
        """A value YAML typed for us would not be sent as written, so it has to be quoted."""
        for value in (1.1, 123, 1000.0, ["a", "b"], {"k": "v"}, None, datetime.date(2024, 1, 1)):
            with self.subTest(value=value):
                self._assert_invalid(
                    _operation(headers={"X-Version": value}),
                    "header 'X-Version' value must be text; quote it in YAML",
                )

    def test_unquoted_yaml_header_values_are_rejected_except_booleans(self):
        """`1.10` loads as 1.1 and `0123` as 123, so they fail; `true` is sent as written."""
        loaded = resource_utils.load_yaml(
            "name: get\nmethod: GET\nresource: /a\nheaders:\n  X-Flag: true\n  X-Version: 1.10\n"
        )
        op = ApiIntegrationOperation.from_dict(loaded)
        self.assertEqual(op.headers["X-Flag"], "true")
        self._assert_invalid(op, "header 'X-Version' value must be text")

    def test_operation_with_valid_schemas_passes(self):
        """Well-formed schemas, the 2020-12 dialect with a trailing #, and every key form are valid."""
        self._make_integration(
            operations=[
                _operation(
                    method="POST",
                    request_query_schema={"type": "object"},
                    request_body_schema={
                        "$schema": "https://json-schema.org/draft/2020-12/schema#",
                        "type": "object",
                    },
                    response_schemas={"200": {"type": "object"}, "4XX": {}, "default": {}},
                    schema_source="openapi",
                )
            ]
        ).validate()

    def test_request_body_schema_on_bodyless_method_raises_value_error(self):
        """GET and DELETE carry no body, so a body schema on them is refused."""
        for method in ("GET", "DELETE"):
            with self.subTest(method=method):
                self._assert_invalid(
                    _operation(method=method, request_body_schema={"type": "object"}),
                    f"{method} requests have no body",
                )

    def test_non_object_schema_raises_value_error(self):
        """A list, a non-JSON string or a number is not a schema."""
        for schema in (["type"], "not json", 3):
            with self.subTest(schema=schema):
                self._assert_invalid(
                    _operation(request_query_schema=schema),
                    "request_query_schema must be a JSON Schema object",
                )

    def test_schema_failing_the_meta_schema_raises_value_error(self):
        """A schema the 2020-12 meta-schema rejects is reported with its path."""
        self._assert_invalid(
            _operation(request_query_schema={"type": "nonsense"}),
            "request_query_schema is not a valid JSON Schema at type",
        )

    def test_schema_with_another_dialect_raises_value_error(self):
        """Only the 2020-12 dialect is stored."""
        self._assert_invalid(
            _operation(
                request_query_schema={
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "type": "object",
                }
            ),
            "$schema must be https://json-schema.org/draft/2020-12/schema",
        )

    def test_schema_over_size_limit_raises_value_error(self):
        """A schema over the platform's byte cap, measured as compact JSON, is refused."""
        big = {"type": "string", "enum": [f"value-{i:06d}" for i in range(MAX_SCHEMA_BYTES // 10)]}
        self._assert_invalid(
            _operation(request_query_schema=big), f"the limit is {MAX_SCHEMA_BYTES} bytes"
        )

    def test_schema_nested_too_deep_raises_value_error(self):
        """A schema deeper than the platform's nesting cap is refused before the meta-schema runs."""
        schema: dict = {"type": "string"}
        for _ in range(MAX_SCHEMA_DEPTH):
            schema = {"type": "object", "properties": {"child": schema}}
        self._assert_invalid(
            _operation(request_query_schema=schema), f"nests deeper than {MAX_SCHEMA_DEPTH} levels"
        )

    def test_schema_depth_counts_objects_and_arrays_only(self):
        """64 nested objects ending in a scalar are at the cap, as the platform counts them."""
        schema: dict = {"type": "string"}
        for _ in range(MAX_SCHEMA_DEPTH - 1):
            schema = {"not": schema}
        self._make_integration(operations=[_operation(request_query_schema=schema)]).validate()

        self._assert_invalid(
            _operation(request_query_schema={"not": schema}),
            f"nests deeper than {MAX_SCHEMA_DEPTH} levels",
        )

    def test_invalid_response_schema_key_raises_value_error(self):
        """Response keys are a status code, an uppercase status class or default."""
        for key in ("600", "2xx", "ok", "20"):
            with self.subTest(key=key):
                self._assert_invalid(
                    _operation(response_schemas={key: {"type": "object"}}),
                    f"response_schemas key '{key}' must be a status code",
                )

    def test_invalid_schema_source_raises_value_error(self):
        """An unknown schema_source is refused."""
        self._assert_invalid(
            _operation(request_query_schema={"type": "object"}, schema_source="guess"),
            "schema_source 'guess' invalid",
        )

    def test_schema_with_an_unquoted_date_raises_value_error(self):
        """An unquoted YAML date is not JSON and is reported as such."""
        self._assert_invalid(
            _operation(request_query_schema={"type": "string", "const": datetime.date(2024, 1, 1)}),
            "request_query_schema is not valid JSON",
        )

    def test_response_schemas_not_a_mapping_raises_value_error(self):
        """A list under `response_schemas` is reported rather than crashing the read."""
        op = ApiIntegrationOperation.from_dict(
            {
                "name": "list_users",
                "method": "GET",
                "resource": "/users",
                "response_schemas": [{"type": "object"}],
            }
        )
        self._assert_invalid(op, "response_schemas must be a mapping")

    def test_pattern_is_left_for_the_platform_to_compile(self):
        """`pattern` is a JavaScript regex on the platform, so Python's `re` doesn't judge it."""
        for pattern in (r"^\p{L}+$", r"^(?P<id>\d+)$"):
            with self.subTest(pattern=pattern):
                self._make_integration(
                    operations=[
                        _operation(request_query_schema={"type": "string", "pattern": pattern})
                    ]
                ).validate()

    def _mcp_tool(self, **kwargs) -> ApiIntegrationOperation:
        defaults = {"name": "get_forecast", "method": "POST", "resource": "get-forecast"}
        defaults.update(kwargs)
        return _operation(**defaults)

    def test_mcp_tool_passes_validation(self):
        """A tool name is not a URL path, and its input and output are the REST schema keys."""
        self._make_integration(
            kind="mcp",
            operations=[
                self._mcp_tool(
                    request_body_schema={"type": "object"},
                    response_schemas={"default": {"type": "object"}},
                    mcp_annotations={"title": "Forecast", "readOnlyHint": True, "custom": [1]},
                )
            ],
        ).validate()

    def test_mcp_rules_raise_value_error(self):
        """The platform's rules for an MCP integration's operations fail locally first."""
        cases = {
            "always POST": [self._mcp_tool(method="GET")],
            "no request_query_schema": [self._mcp_tool(request_query_schema={"type": "object"})],
            "under response_schemas 'default' only": [
                self._mcp_tool(response_schemas={"200": {"type": "object"}})
            ],
            "one operation per tool": [
                self._mcp_tool(),
                self._mcp_tool(resource_id="op-2", name="forecast_again"),
            ],
            "'readOnlyHint' must be true or false": [
                self._mcp_tool(mcp_annotations={"readOnlyHint": "yes"})
            ],
            "'title' must be text": [self._mcp_tool(mcp_annotations={"title": 3})],
            "mcp_annotations must be a mapping": [self._mcp_tool(mcp_annotations=["x"])],
            "longer than 4096": [self._mcp_tool(mcp_annotations={"title": "x" * 5000})],
        }
        for fragment, operations in cases.items():
            with self.subTest(fragment=fragment):
                integration = self._make_integration(kind="mcp", operations=operations)
                with self.assertRaisesRegex(ValueError, re.escape(fragment)):
                    integration.validate()

    def test_unknown_kind_raises_value_error(self):
        """kind is `rest` or `mcp`."""
        with self.assertRaisesRegex(ValueError, "kind 'graphql' invalid"):
            self._make_integration(kind="graphql").validate()

    def test_rest_operation_with_mcp_annotations_raises_value_error(self):
        """Annotations belong to MCP tools; a REST operation is refused with them."""
        self._assert_invalid(
            _operation(mcp_annotations={"readOnlyHint": True}),
            "only an MCP integration's operations have mcp_annotations",
        )

    def test_rest_resource_still_needs_a_url_path(self):
        """A tool name is only accepted as `resource` on an MCP integration."""
        self._assert_invalid(_operation(resource="get-forecast"), "is not a valid URL path")


class SafetyFiltersTests(unittest.TestCase):
    """Tests for SafetyFilters resources (General, Voice, Chat)."""

    def test_from_yaml_dict_roundtrip(self):
        """to_yaml_dict -> from_yaml_dict roundtrip preserves all fields.

        GeneralSafetyFilters does not expose enabled in YAML; it is derived
        from the category-level enabled flags.
        """
        sf = self._make_general_safety_filters()
        d = sf.to_yaml_dict()
        sf2 = GeneralSafetyFilters.from_yaml_dict(d, resource_id="sf-1", name="safety_filters")

        # enabled is not in the YAML but is derived from categories
        self.assertNotIn("enabled", d)
        # violence and self_harm are enabled → global enabled becomes True
        self.assertTrue(sf2.enabled)
        self.assertEqual(sf2.filter_type, sf.filter_type)
        for cat in ("violence", "hate", "sexual", "self_harm"):
            self.assertEqual(sf2.categories[cat].enabled, sf.categories[cat].enabled)
            self.assertEqual(sf2.categories[cat].precision, sf.categories[cat].precision)
        self.assertEqual(d["categories"]["sexual"]["level"], "lenient")
        self.assertNotIn("precision", d["categories"]["sexual"])

    def test_from_yaml_dict_roundtrip_voice(self):
        """VoiceSafetyFilters to_yaml_dict -> from_yaml_dict roundtrip preserves all fields."""
        vsf = self._make_voice_safety_filters()
        d = vsf.to_yaml_dict()
        vsf2 = VoiceSafetyFilters.from_yaml_dict(
            d, resource_id="vsf-1", name="voice_safety_filters"
        )

        self.assertEqual(vsf2.enabled, vsf.enabled)
        self.assertEqual(vsf2.filter_type, vsf.filter_type)
        for cat in ("violence", "hate", "sexual", "self_harm"):
            self.assertEqual(vsf2.categories[cat].enabled, vsf.categories[cat].enabled)
            self.assertEqual(vsf2.categories[cat].precision, vsf.categories[cat].precision)
        self.assertEqual(d["categories"]["sexual"]["level"], "lenient")
        self.assertNotIn("precision", d["categories"]["sexual"])

    def test_from_yaml_dict_missing_top_level_fields_deferred_to_validate(self):
        """Missing categories is caught by validate(), not from_yaml_dict.

        GeneralSafetyFilters no longer exposes enabled in YAML, so validate()
        raises about missing category keys rather than a missing enabled field.
        """
        sf = GeneralSafetyFilters.from_yaml_dict({}, resource_id="sf-1", name="safety_filters")
        with self.assertRaises(ValueError) as cm:
            sf.validate()
        self.assertIn("violence", str(cm.exception))

    def test_from_yaml_dict_missing_category_deferred_to_validate(self):
        """Missing a required category is caught by validate(), not from_yaml_dict."""
        yaml_dict = {
            "type": "azure",
            "categories": {
                "violence": {"enabled": True, "level": "strict"},
                "hate": {"enabled": False, "level": "medium"},
                "sexual": {"enabled": False, "level": "lenient"},
                # self_harm missing
            },
        }
        sf = GeneralSafetyFilters.from_yaml_dict(
            yaml_dict, resource_id="sf-1", name="safety_filters"
        )
        with self.assertRaises(ValueError) as cm:
            sf.validate()
        self.assertIn("self_harm", str(cm.exception))

    def test_from_yaml_dict_missing_category_field_deferred_to_validate(self):
        """Missing a required field inside a category is caught by validate()."""
        yaml_dict = {
            "type": "azure",
            "categories": {
                "violence": {"level": "strict"},  # enabled missing
                "hate": {"enabled": False, "level": "medium"},
                "sexual": {"enabled": False, "level": "lenient"},
                "self_harm": {"enabled": True, "level": "strict"},
            },
        }
        sf = GeneralSafetyFilters.from_yaml_dict(
            yaml_dict, resource_id="sf-1", name="safety_filters"
        )
        with self.assertRaises(ValueError) as cm:
            sf.validate()
        self.assertIn("enabled", str(cm.exception))

    def test_from_yaml_dict_non_dict_category_deferred_to_validate(self):
        """A non-dict category value (e.g. bare string) is caught by validate()."""
        yaml_dict = {
            "categories": {
                "violence": "strict",  # wrong type — should be a mapping
                "hate": {"enabled": False, "level": "medium"},
                "sexual": {"enabled": False, "level": "lenient"},
                "self_harm": {"enabled": True, "level": "strict"},
            },
        }
        sf = GeneralSafetyFilters.from_yaml_dict(
            yaml_dict, resource_id="sf-1", name="safety_filters"
        )
        with self.assertRaises(ValueError) as cm:
            sf.validate()
        self.assertIn("violence", str(cm.exception))

    def test_parse_safety_filter_config_missing_category_uses_defaults(self):
        """Missing an azure category gets default values (deferred to validate)."""
        azure = {
            "violence": {"isActive": True, "precision": "STRICT"},
            "hate": {"isActive": False, "precision": "MEDIUM"},
            "sexual": {"isActive": False, "precision": "LOOSE"},
            # selfHarm missing
        }
        result = parse_safety_filter_config(azure)
        self.assertIn("self_harm", result)
        self.assertFalse(result["self_harm"].enabled)
        self.assertEqual(result["self_harm"].precision, "MEDIUM")

    def test_parse_safety_filter_config_missing_field_uses_defaults(self):
        """Missing a field inside an azure category gets default value."""
        azure = {
            "violence": {"precision": "STRICT"},  # isActive missing
            "hate": {"isActive": False, "precision": "MEDIUM"},
            "sexual": {"isActive": False, "precision": "LOOSE"},
            "selfHarm": {"isActive": True, "precision": "STRICT"},
        }
        result = parse_safety_filter_config(azure)
        self.assertFalse(result["violence"].enabled)
        self.assertEqual(result["violence"].precision, "STRICT")

    def _make_yaml_categories(self) -> dict:
        """Return a YAML-shaped categories dict with all four keys populated."""
        return {
            "violence": {"enabled": True, "level": "strict"},
            "hate": {"enabled": False, "level": "medium"},
            "sexual": {"enabled": False, "level": "lenient"},
            "self_harm": {"enabled": True, "level": "strict"},
        }

    def _make_azure_categories(self) -> dict:
        """Return a categories dict with all four keys populated."""
        return {
            "violence": {"isActive": True, "precision": "STRICT"},
            "hate": {"isActive": False, "precision": "MEDIUM"},
            "sexual": {"isActive": False, "precision": "LOOSE"},
            "selfHarm": {"isActive": True, "precision": "STRICT"},
        }

    def _make_internal_categories(self) -> dict:
        """Return a categories dict (using internal vocab) as emitted by resource_to_dict."""
        return {
            "violence": {"enabled": True, "precision": "STRICT"},
            "hate": {"enabled": False, "precision": "MEDIUM"},
            "sexual": {"enabled": False, "precision": "LOOSE"},
            "self_harm": {"enabled": True, "precision": "STRICT"},
        }

    def _make_general_safety_filters(self, **kwargs) -> GeneralSafetyFilters:
        """Return a GeneralSafetyFilters with sensible defaults."""
        defaults = dict(
            resource_id="sf-1",
            name="safety_filters",
            enabled=True,
            filter_type="azure",
            categories={
                "violence": SafetyFilterCategory(enabled=True, precision="STRICT"),
                "hate": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
                "sexual": SafetyFilterCategory(enabled=False, precision="LOOSE"),
                "self_harm": SafetyFilterCategory(enabled=True, precision="STRICT"),
            },
        )
        defaults.update(kwargs)
        return GeneralSafetyFilters(**defaults)

    def _make_voice_safety_filters(self, **kwargs) -> VoiceSafetyFilters:
        """Return a VoiceSafetyFilters with sensible defaults."""
        defaults = dict(
            resource_id="vsf-1",
            name="voice_safety_filters",
            enabled=True,
            filter_type="azure",
            categories={
                "violence": SafetyFilterCategory(enabled=True, precision="STRICT"),
                "hate": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
                "sexual": SafetyFilterCategory(enabled=False, precision="LOOSE"),
                "self_harm": SafetyFilterCategory(enabled=True, precision="STRICT"),
            },
        )
        defaults.update(kwargs)
        return VoiceSafetyFilters(**defaults)

    def _make_chat_safety_filters(self, **kwargs) -> ChatSafetyFilters:
        """Return a ChatSafetyFilters with sensible defaults."""
        defaults = dict(
            resource_id="csf-1",
            name="chat_safety_filters",
            enabled=True,
            filter_type="azure",
            categories={
                "violence": SafetyFilterCategory(enabled=True, precision="STRICT"),
                "hate": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
                "sexual": SafetyFilterCategory(enabled=False, precision="LOOSE"),
                "self_harm": SafetyFilterCategory(enabled=True, precision="STRICT"),
            },
        )
        defaults.update(kwargs)
        return ChatSafetyFilters(**defaults)

    def test_from_yaml_dict_missing_any_category_key_deferred_to_validate(self):
        """Missing any single category key in YAML is caught by validate()."""
        for missing in ("violence", "hate", "sexual", "self_harm"):
            with self.subTest(missing=missing):
                categories = self._make_yaml_categories()
                del categories[missing]
                yaml_dict = {"categories": categories}
                sf = GeneralSafetyFilters.from_yaml_dict(
                    yaml_dict, resource_id="sf-1", name="safety_filters"
                )
                with self.assertRaises(ValueError) as cm:
                    sf.validate()
                self.assertIn(missing, str(cm.exception))

    def test_from_yaml_dict_empty_categories_deferred_to_validate(self):
        """An empty `categories` dict in YAML is caught by validate()."""
        yaml_dict = {"type": "azure", "categories": {}}
        sf = GeneralSafetyFilters.from_yaml_dict(
            yaml_dict, resource_id="sf-1", name="safety_filters"
        )
        with self.assertRaises(ValueError) as cm:
            sf.validate()
        self.assertIn("violence", str(cm.exception))

    def test_parse_safety_filter_config_missing_any_key_uses_defaults(self):
        """Missing any single Azure category key gets default values."""
        cat_to_internal = {
            "violence": "violence",
            "hate": "hate",
            "sexual": "sexual",
            "selfHarm": "self_harm",
        }
        for missing in ("violence", "hate", "sexual", "selfHarm"):
            with self.subTest(missing=missing):
                azure = self._make_azure_categories()
                del azure[missing]
                result = parse_safety_filter_config(azure)
                internal_key = cat_to_internal[missing]
                self.assertIn(internal_key, result)
                self.assertFalse(result[internal_key].enabled)
                self.assertEqual(result[internal_key].precision, "MEDIUM")

    def test_parse_safety_filter_config_empty_uses_defaults(self):
        """An empty Azure config populates all categories with defaults."""
        result = parse_safety_filter_config({})
        for cat in ("violence", "hate", "sexual", "self_harm"):
            self.assertIn(cat, result)
            self.assertFalse(result[cat].enabled)
            self.assertEqual(result[cat].precision, "MEDIUM")

    def test_constructor_missing_any_category_key_deferred_to_validate(self):
        """Constructing with an incomplete categories dict defers error to validate().

        This is the path exercised by the project status-file cache read-back
        (see project._load_resources_from_status_dict), which passes a raw
        internal-vocab dict straight into the dataclass constructor.
        """
        for missing in ("violence", "hate", "sexual", "self_harm"):
            with self.subTest(missing=missing):
                categories = self._make_internal_categories()
                del categories[missing]
                sf = GeneralSafetyFilters(
                    resource_id="sf-1",
                    name="safety_filters",
                    categories=categories,
                )
                with self.assertRaises(ValueError) as cm:
                    sf.validate()
                self.assertIn(missing, str(cm.exception))

    def test_constructor_empty_categories_deferred_to_validate(self):
        """Constructing with an empty categories dict defers error to validate()."""
        sf = GeneralSafetyFilters(
            resource_id="sf-1",
            name="safety_filters",
            categories={},
        )
        with self.assertRaises(ValueError) as cm:
            sf.validate()
        self.assertIn("violence", str(cm.exception))

    def test_safety_filter_category_yaml_dict_roundtrip_uses_ui_vocab(self):
        """SafetyFilterCategory.to_yaml_dict -> from_yaml_dict roundtrips using UI vocab."""
        cat = SafetyFilterCategory(enabled=True, precision="STRICT")
        d = cat.to_yaml_dict()

        self.assertEqual(d, {"enabled": True, "level": "strict"})
        self.assertNotIn("precision", d)

        cat2 = SafetyFilterCategory.from_yaml_dict(d)
        self.assertEqual(cat2.enabled, cat.enabled)
        self.assertEqual(cat2.precision, cat.precision)

    def test_safety_filter_category_to_yaml_dict_none_category_produces_empty_dict(self):
        """A None category entry in to_yaml_dict produces an empty dict.

        Covers the ``self.categories[cat] is not None`` guard in
        ``GeneralSafetyFilters.to_yaml_dict``.  enabled is not present in the
        GeneralSafetyFilters YAML output.
        """
        sf = GeneralSafetyFilters(
            resource_id="sf-1",
            name="safety_filters",
            enabled=True,
            categories={
                "violence": None,
                "hate": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
                "sexual": SafetyFilterCategory(enabled=False, precision="LOOSE"),
                "self_harm": SafetyFilterCategory(enabled=True, precision="STRICT"),
            },
        )
        d = sf.to_yaml_dict()
        self.assertEqual(d["categories"]["violence"], {})
        self.assertNotIn("enabled", d)

    def test_safety_filter_category_from_dict_missing_precision_stores_none(self):
        """SafetyFilterCategory.from_dict stores None when 'precision' is missing."""
        cat = SafetyFilterCategory.from_dict({"enabled": True})
        self.assertIsNone(cat.precision)

    def test_safety_filter_category_from_dict_invalid_precision_does_not_raise(self):
        """SafetyFilterCategory.from_dict accepts an invalid precision (deferred to validate)."""
        cat = SafetyFilterCategory.from_dict({"enabled": True, "precision": "medium"})
        self.assertEqual(cat.precision, "medium")

    def test_read_local_resource(self):
        """read_local_resource parses safety_filters from YAML correctly.

        GeneralSafetyFilters YAML no longer contains a top-level enabled field;
        the flag is derived from the category-level enabled booleans.
        """
        yaml_content = """categories:
  violence:
    enabled: true
    level: strict
  hate:
    enabled: false
    level: medium
  sexual:
    enabled: false
    level: lenient
  self_harm:
    enabled: true
    level: strict
"""

        def exists_sf(path):
            return "safety_filters.yaml" in str(path) or os.path.exists(path)

        def isfile_sf(path):
            return "safety_filters.yaml" in str(path) or os.path.isfile(path)

        def getmtime_sf(path):
            return 1.0 if "safety_filters.yaml" in str(path) else os.path.getmtime(path)

        with mock_read_from_file(yaml_content):
            with (
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_sf
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_sf
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_sf
                ),
            ):
                result = GeneralSafetyFilters.read_local_resource(
                    file_path="agent_settings/safety_filters.yaml",
                    resource_id="sf-1",
                    resource_name="safety_filters",
                )

        self.assertEqual(result.resource_id, "sf-1")
        self.assertTrue(result.enabled)
        self.assertEqual(result.filter_type, "azure")
        self.assertTrue(result.categories["violence"].enabled)
        self.assertEqual(result.categories["violence"].precision, "STRICT")
        self.assertFalse(result.categories["hate"].enabled)
        self.assertEqual(result.categories["sexual"].precision, "LOOSE")

    def test_build_update_proto_voice_channel(self):
        """VoiceSafetyFilters.build_update_proto wraps in Channel_UpdateSafetyFilters."""
        from poly.handlers.protobuf.channels_pb2 import VOICE

        vsf = VoiceSafetyFilters(
            resource_id="vsf-1",
            name="voice_safety_filters",
            enabled=True,
            filter_type="azure",
            categories={
                "violence": SafetyFilterCategory(enabled=True, precision="MEDIUM"),
                "hate": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
                "sexual": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
                "self_harm": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
            },
        )
        proto = vsf.build_update_proto()

        self.assertEqual(proto.channel_type, VOICE)
        self.assertFalse(proto.safety_filters.disabled)
        self.assertTrue(proto.safety_filters.azure_config.violence.is_active)
        self.assertEqual(proto.safety_filters.azure_config.violence.precision, "MEDIUM")

    def _make_content_filter_projection(self) -> dict:
        return {
            "disabled": False,
            "type": "azure",
            "azureConfig": {
                "violence": {"isActive": True, "precision": "STRICT"},
                "hate": {"isActive": False, "precision": "MEDIUM"},
                "sexual": {"isActive": False, "precision": "LOOSE"},
                "selfHarm": {"isActive": True, "precision": "STRICT"},
            },
        }

    def test_read_safety_filters_from_projection(self):
        """_read_safety_filters_from_projection parses a full projection correctly."""
        result = GeneralSafetyFilters.from_projection(
            {"contentFilterSettings": self._make_content_filter_projection()}
        )
        sf = result["safety_filters"]
        self.assertIsInstance(sf, GeneralSafetyFilters)
        self.assertTrue(sf.enabled)
        self.assertEqual(sf.filter_type, "azure")
        self.assertTrue(sf.categories["violence"].enabled)
        self.assertEqual(sf.categories["violence"].precision, "STRICT")
        self.assertFalse(sf.categories["hate"].enabled)

    def test_general_safety_filters_global_enabled_logic(self):
        """GeneralSafetyFilters global enabled: always accept what the proto says;
        only upgrade False to True when a category is active.
        - disabled=False (global on), all categories off; remains True
        - disabled=True (global off), one category on; upgraded to True
        - disabled=True (global off), all categories off; remains False
        """

        def from_projection(disabled, is_active):
            return GeneralSafetyFilters.from_projection(
                {
                    "contentFilterSettings": {
                        "disabled": disabled,
                        "type": "azure",
                        "azureConfig": {
                            "violence": {"isActive": is_active, "precision": "MEDIUM"},
                            "hate": {"isActive": False, "precision": "MEDIUM"},
                            "sexual": {"isActive": False, "precision": "MEDIUM"},
                            "selfHarm": {"isActive": False, "precision": "MEDIUM"},
                        },
                    }
                }
            )["safety_filters"]

        self.assertTrue(from_projection(disabled=False, is_active=False).enabled)
        self.assertTrue(from_projection(disabled=True, is_active=True).enabled)
        self.assertFalse(from_projection(disabled=True, is_active=False).enabled)

    def test_read_safety_filters_from_projection_empty(self):
        """_read_safety_filters_from_projection returns {} when key absent."""
        result = GeneralSafetyFilters.from_projection({})
        self.assertEqual(result, {})

    def test_read_voice_safety_filters_from_channel_settings_projection(self):
        """VoiceSafetyFilters.from_projection parses voice channel safety filters."""
        projection = {
            "channels": {
                "voice": {"config": {"safetyFilters": self._make_content_filter_projection()}}
            }
        }
        result = VoiceSafetyFilters.from_projection(projection)

        self.assertIn("voice_safety_filters", result)
        vsf = result["voice_safety_filters"]
        self.assertIsInstance(vsf, VoiceSafetyFilters)
        self.assertTrue(vsf.enabled)  # disabled=False in projection → enabled=True
        self.assertTrue(vsf.categories["self_harm"].enabled)
        self.assertEqual(vsf.categories["self_harm"].precision, "STRICT")

    def test_read_voice_safety_filters_from_channel_settings_projection_empty(self):
        """VoiceSafetyFilters.from_projection returns {} when channels are absent."""
        result = VoiceSafetyFilters.from_projection({})
        self.assertEqual(result, {})

    def test_projection_precision_is_converted_to_yaml_level(self):
        """Projection precision values  are converted to YAML level."""
        projection = {"contentFilterSettings": self._make_content_filter_projection()}
        sf = GeneralSafetyFilters.from_projection(projection)["safety_filters"]
        # Internal precision stays in backend format (UPPERCASE)
        self.assertEqual(sf.categories["violence"].precision, "STRICT")
        self.assertEqual(sf.categories["sexual"].precision, "LOOSE")
        # YAML output converts to lowercase level terminology
        self.assertEqual(sf.to_yaml_dict()["categories"]["violence"]["level"], "strict")
        self.assertEqual(sf.to_yaml_dict()["categories"]["sexual"]["level"], "lenient")

    def test_validate_invalid_precision_raises(self):
        """validate raises ValueError for an invalid precision value."""
        sf = GeneralSafetyFilters(
            resource_id="sf-1",
            name="safety_filters",
            categories={
                "violence": SafetyFilterCategory(enabled=True, precision="INVALID"),
                "hate": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
                "sexual": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
                "self_harm": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
            },
        )
        with self.assertRaises(ValueError) as cm:
            sf.validate()
        self.assertIn("Invalid level", str(cm.exception))
        self.assertIn("violence", str(cm.exception))

    def test_validate_passes_with_all_valid_precisions(self):
        """validate passes for each valid precision value (backend format)."""
        for precision in ("LOOSE", "MEDIUM", "STRICT"):
            sf = GeneralSafetyFilters(
                resource_id="sf-1",
                name="safety_filters",
                categories={
                    cat: SafetyFilterCategory(enabled=False, precision=precision)
                    for cat in ("violence", "hate", "sexual", "self_harm")
                },
            )
            sf.validate()  # should not raise

    def test_command_types(self):
        """command_type and update_command_type return expected strings."""
        sf = GeneralSafetyFilters(resource_id="sf-1", name="safety_filters")
        self.assertEqual(sf.command_type, "content_filter_settings")
        self.assertEqual(sf.update_command_type, "update_content_filter_settings")

        vsf = VoiceSafetyFilters(resource_id="vsf-1", name="voice_safety_filters")
        self.assertEqual(vsf.command_type, "voice_safety_filters")
        self.assertEqual(vsf.update_command_type, "channel_update_safety_filters")

        csf = ChatSafetyFilters(resource_id="csf-1", name="chat_safety_filters")
        self.assertEqual(csf.command_type, "chat_safety_filters")
        self.assertEqual(csf.update_command_type, "channel_update_safety_filters")

    def test_build_update_proto_chat_channel(self):
        """ChatSafetyFilters.build_update_proto wraps in Channel_UpdateSafetyFilters with WEB_CHAT."""
        from poly.handlers.protobuf.channels_pb2 import WEB_CHAT

        csf = ChatSafetyFilters(
            resource_id="csf-1",
            name="chat_safety_filters",
            enabled=True,
            filter_type="azure",
            categories={
                "violence": SafetyFilterCategory(enabled=True, precision="MEDIUM"),
                "hate": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
                "sexual": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
                "self_harm": SafetyFilterCategory(enabled=False, precision="MEDIUM"),
            },
        )
        proto = csf.build_update_proto()

        self.assertEqual(proto.channel_type, WEB_CHAT)
        self.assertFalse(proto.safety_filters.disabled)
        self.assertTrue(proto.safety_filters.azure_config.violence.is_active)
        self.assertEqual(proto.safety_filters.azure_config.violence.precision, "MEDIUM")

    def test_read_chat_safety_filters_from_channel_settings_projection(self):
        """ChatSafetyFilters.from_projection parses chat channel safety filters."""
        projection = {
            "channels": {
                "webChat": {
                    "status": True,
                    "config": {"safetyFilters": self._make_content_filter_projection()},
                }
            }
        }
        result = ChatSafetyFilters.from_projection(projection)

        self.assertIn("chat_safety_filters", result)
        csf = result["chat_safety_filters"]
        self.assertIsInstance(csf, ChatSafetyFilters)
        self.assertTrue(csf.enabled)
        self.assertTrue(csf.categories["self_harm"].enabled)
        self.assertEqual(csf.categories["self_harm"].precision, "STRICT")

    def test_read_chat_safety_filters_skipped_when_webchat_status_false(self):
        """ChatSafetyFilters.from_projection skips chat filters when webChat status is False."""
        projection = {
            "channels": {
                "webChat": {
                    "status": False,
                    "config": {"safetyFilters": self._make_content_filter_projection()},
                }
            }
        }
        result = ChatSafetyFilters.from_projection(projection)

        self.assertEqual(result, {})

    def test_chat_safety_filters_file_path(self):
        """ChatSafetyFilters.file_path returns the chat subdirectory path."""
        csf = ChatSafetyFilters(resource_id="csf", name="chat_safety_filters")
        self.assertEqual(csf.file_path, os.path.join("chat", "safety_filters.yaml"))

    def test_parse_safety_filter_config_chat(self):
        """ChatSafetyFilters built from a content-filter projection has correct fields."""
        data = self._make_content_filter_projection()
        csf = ChatSafetyFilters(
            resource_id="chat_safety_filters",
            name="chat_safety_filters",
            enabled=not data.get("disabled", False),
            filter_type=data.get("type", "azure"),
            categories=parse_safety_filter_config(data["azureConfig"]),
        )

        self.assertTrue(csf.enabled)
        self.assertEqual(csf.filter_type, "azure")
        self.assertTrue(csf.categories["violence"].enabled)
        self.assertEqual(csf.categories["violence"].precision, "STRICT")
        self.assertFalse(csf.categories["hate"].enabled)
        self.assertTrue(csf.categories["self_harm"].enabled)
        self.assertEqual(csf.categories["self_harm"].precision, "STRICT")

    def test_parse_safety_filter_config_disabled(self):
        """ChatSafetyFilters built from a projection with disabled=True sets enabled=False."""
        data = {
            "disabled": True,
            "type": "azure",
            "azureConfig": {
                "violence": {"isActive": False, "precision": "MEDIUM"},
                "hate": {"isActive": False, "precision": "MEDIUM"},
                "sexual": {"isActive": False, "precision": "MEDIUM"},
                "selfHarm": {"isActive": False, "precision": "MEDIUM"},
            },
        }
        csf = ChatSafetyFilters(
            resource_id="chat_safety_filters",
            name="chat_safety_filters",
            enabled=not data.get("disabled", False),
            filter_type=data.get("type", "azure"),
            categories=parse_safety_filter_config(data["azureConfig"]),
        )

        self.assertFalse(csf.enabled)
        self.assertEqual(csf.resource_id, "chat_safety_filters")

    def test_from_yaml_dict_roundtrip_chat(self):
        """ChatSafetyFilters to_yaml_dict -> from_yaml_dict roundtrip preserves all fields."""
        csf = self._make_chat_safety_filters()
        d = csf.to_yaml_dict()
        csf2 = ChatSafetyFilters.from_yaml_dict(d, resource_id="csf-1", name="chat_safety_filters")

        self.assertEqual(csf2.enabled, csf.enabled)
        self.assertEqual(csf2.filter_type, csf.filter_type)
        for cat in ("violence", "hate", "sexual", "self_harm"):
            self.assertEqual(csf2.categories[cat].enabled, csf.categories[cat].enabled)
            self.assertEqual(csf2.categories[cat].precision, csf.categories[cat].precision)
        self.assertEqual(d["categories"]["sexual"]["level"], "lenient")
        self.assertNotIn("precision", d["categories"]["sexual"])

    def test_misnamed_category_in_yaml_raises_unrecognised_error(self):
        """validate() reports unrecognised category names rather than silently dropping them."""
        for invalid_name in ("haet", "crime"):
            with self.subTest(invalid_name=invalid_name):
                yaml_dict = {
                    "categories": {
                        "violence": {"enabled": True, "level": "strict"},
                        invalid_name: {"enabled": False, "level": "medium"},
                        "sexual": {"enabled": False, "level": "lenient"},
                        "self_harm": {"enabled": True, "level": "strict"},
                    },
                }
                sf = GeneralSafetyFilters.from_yaml_dict(
                    yaml_dict, resource_id="sf-1", name="safety_filters"
                )
                with self.assertRaises(ValueError) as cm:
                    sf.validate()
                error = str(cm.exception)
                self.assertIn(f"'{invalid_name}'", error)
                self.assertIn("Unrecognised", error)
                self.assertIn("hate", error)  # accepted categories listed in error

    def test_missing_top_level_enabled_error_channel_filters(self):
        """validate() reports 'enabled' as missing when the key is absent from channel filter YAML.

        GeneralSafetyFilters no longer exposes enabled in YAML; this check applies
        to VoiceSafetyFilters and ChatSafetyFilters.
        """
        for cls in (VoiceSafetyFilters, ChatSafetyFilters):
            with self.subTest(cls=cls.__name__):
                yaml_dict = {
                    "categories": {
                        "violence": {"enabled": True, "level": "strict"},
                        "hate": {"enabled": False, "level": "medium"},
                        "sexual": {"enabled": False, "level": "lenient"},
                        "self_harm": {"enabled": True, "level": "strict"},
                    },
                }
                sf = cls.from_yaml_dict(yaml_dict, resource_id="sf-1", name="safety_filters")
                with self.assertRaises(ValueError) as cm:
                    sf.validate()
                error = str(cm.exception)
                self.assertIn("Missing", error)
                self.assertIn("enabled", error)

    def test_general_safety_filters_yaml_no_enabled_field_derived_from_categories(self):
        """GeneralSafetyFilters YAML omits enabled; it is derived from category flags.
        If any category is set to True, then so is global
        to_yaml_dict roundtrip confirms enabled never appears in the file.
        """
        base = {
            "hate": {"enabled": False, "level": "medium"},
            "sexual": {"enabled": False, "level": "lenient"},
            "self_harm": {"enabled": False, "level": "strict"},
        }

        sf_on = GeneralSafetyFilters.from_yaml_dict(
            {"categories": {"violence": {"enabled": True, "level": "strict"}, **base}},
            resource_id="sf-1",
            name="safety_filters",
        )
        sf_off = GeneralSafetyFilters.from_yaml_dict(
            {"categories": {"violence": {"enabled": False, "level": "strict"}, **base}},
            resource_id="sf-1",
            name="safety_filters",
        )

        self.assertTrue(sf_on.enabled)
        self.assertFalse(sf_off.enabled)
        self.assertNotIn("enabled", sf_on.to_yaml_dict())
        self.assertNotIn("enabled", sf_off.to_yaml_dict())

    def test_channel_safety_filters_yaml_enabled_ingested(self):
        """VoiceSafetyFilters/ChatSafetyFilters read enabled directly from YAML."""
        for cls in (VoiceSafetyFilters, ChatSafetyFilters):
            with self.subTest(cls=cls.__name__):
                for enabled_val in (True, False):
                    sf = cls.from_yaml_dict(
                        {
                            "enabled": enabled_val,
                            "categories": {
                                cat: {"enabled": True, "level": "strict"}
                                for cat in ("violence", "hate", "sexual", "self_harm")
                            },
                        },
                        resource_id="sf-1",
                        name="sf",
                    )
                    self.assertEqual(sf.enabled, enabled_val)
                    self.assertIn("enabled", sf.to_yaml_dict())

    def test_invalid_top_level_enabled_raises_clear_error_for_channel_filters(self):
        """validate() catches non-bool values for the top-level enabled field in channel filters.

        GeneralSafetyFilters skips this validation (enabled is internal-only);
        VoiceSafetyFilters and ChatSafetyFilters still enforce it.
        """
        for cls in (VoiceSafetyFilters, ChatSafetyFilters):
            for bad_value in ("ture", "yes", 1):
                with self.subTest(cls=cls.__name__, bad_value=bad_value):
                    sf = cls(
                        resource_id="sf-1",
                        name="safety_filters",
                        enabled=bad_value,
                        categories={
                            cat: SafetyFilterCategory(enabled=True, precision="STRICT")
                            for cat in ("violence", "hate", "sexual", "self_harm")
                        },
                    )
                    with self.assertRaises(ValueError) as cm:
                        sf.validate()
                    error = str(cm.exception)
                    self.assertIn(str(bad_value), error)
                    self.assertIn("enabled", error)

    def test_string_none_in_enabled_raises_clear_error(self):
        """validate() catches non-bool values for category 'enabled' before protobuf raises TypeError.

        YAML parses unquoted None as a Python None (caught elsewhere), but the
        string 'None' is truthy and passes the 'is None' guard, reaching protobuf
        which raises an unhelpful TypeError.  The top-level enabled key is
        ignored for GeneralSafetyFilters and omitted from the YAML.
        """
        for bad_value in ("None", "true", 1):
            with self.subTest(bad_value=bad_value):
                yaml_dict = {
                    "categories": {
                        "violence": {"enabled": True, "level": "strict"},
                        "hate": {"enabled": bad_value, "level": "medium"},
                        "sexual": {"enabled": False, "level": "lenient"},
                        "self_harm": {"enabled": True, "level": "strict"},
                    },
                }
                sf = GeneralSafetyFilters.from_yaml_dict(
                    yaml_dict, resource_id="sf-1", name="safety_filters"
                )
                with self.assertRaises(ValueError) as cm:
                    sf.validate()
                error = str(cm.exception)
                self.assertIn("hate", error)
                self.assertIn("enabled", error)
                self.assertIn(str(bad_value), error)

    def test_missing_category_in_yaml_compute_hash_does_not_raise(self):
        """compute_hash must not raise when a required category is absent from the YAML.

        _parse_categories stores None for missing categories, and to_yaml_dict
        iterates all four keys unconditionally, so a None entry previously caused
        an AttributeError pre-validation.
        """
        yaml_dict = {
            "categories": {
                "violence": {"enabled": True, "level": "strict"},
                # hate is missing
                "sexual": {"enabled": False, "level": "lenient"},
                "self_harm": {"enabled": True, "level": "strict"},
            },
        }
        sf = GeneralSafetyFilters.from_yaml_dict(
            yaml_dict, resource_id="sf-1", name="safety_filters"
        )
        sf.compute_hash()

    def test_invalid_level_in_yaml_compute_hash_does_not_raise(self):
        """compute_hash must not raise when a category has an unrecognised level.

        The push flow calls compute_hash (via is_modified) before validate(), so
        serialisation must tolerate invalid values rather than crashing with a
        KeyError.  The unrecognised level is passed through as-is so that
        validate() can surface the proper error message.
        """
        yaml_dict = {
            "categories": {
                "violence": {"enabled": True, "level": "strict"},
                "hate": {"enabled": False, "level": "full"},
                "sexual": {"enabled": False, "level": "lenient"},
                "self_harm": {"enabled": True, "level": "strict"},
            },
        }
        sf = GeneralSafetyFilters.from_yaml_dict(
            yaml_dict, resource_id="sf-1", name="safety_filters"
        )
        # Must not raise — compute_hash is called pre-validation during push.
        sf.compute_hash()

    def test_invalid_level_in_yaml_validate_raises_correct_error(self):
        """validate() raises 'Invalid level set' for unrecognised YAML level."""
        yaml_dict = {
            "categories": {
                "violence": {"enabled": True, "level": "strict"},
                "hate": {"enabled": False, "level": "full"},
                "sexual": {"enabled": False, "level": "lenient"},
                "self_harm": {"enabled": True, "level": "strict"},
            },
        }
        sf = GeneralSafetyFilters.from_yaml_dict(
            yaml_dict, resource_id="sf-1", name="safety_filters"
        )
        with self.assertRaises(ValueError) as cm:
            sf.validate()
        error = str(cm.exception)
        self.assertIn("Invalid level", error)
        self.assertIn("full", error)
        self.assertIn("hate", error)


class TestCaseTests(unittest.TestCase):
    """Tests for TestCase and related assertion resources."""

    def _sample_test_case(self) -> TestCase:
        resource_id = "TEST-greeting_flow"
        return TestCase(
            resource_id=resource_id,
            name="Greeting flow test",
            scenario="Ask for help with booking.",
            channel="chat.polyai",
            assertions=TestCaseAssertion(
                resource_id=resource_id,
                name="assertions",
                prompts=["The agent offers to help with booking"],
                function_calls=[
                    FunctionCallAssertion(
                        name="test_function",
                        arguments=[
                            FunctionCallArgumentAssertion(
                                parameter_name="param1",
                                expected_value="hello",
                                value_type="string",
                            )
                        ],
                    )
                ],
            ),
            tags=TestCaseTags(
                resource_id=resource_id,
                name="tags",
                tags=["booking", "smoke"],
            ),
            language="en-GB",
        )

    def test_assertions_keep_order_and_arguments_sorted(self):
        """Function call assertions keep their order; their arguments serialize sorted."""
        assertions = TestCaseAssertion(
            resource_id="TEST-ordering",
            name="assertions",
            prompts=[],
            function_calls=[
                FunctionCallAssertion(
                    name=name,
                    arguments=[
                        FunctionCallArgumentAssertion(
                            parameter_name=parameter_name,
                            expected_value="value",
                            value_type="string",
                        )
                        for parameter_name in ["zebra", "apple", "monkey"]
                    ],
                )
                for name in ["transfer_call", "book_appointment", "lookup_order"]
            ],
        )

        function_calls = assertions.to_yaml_dict()["function_call_assertions"]

        self.assertEqual(
            [call["name"] for call in function_calls],
            ["transfer_call", "book_appointment", "lookup_order"],
        )
        self.assertEqual(
            [arg["parameter_name"] for arg in function_calls[0]["arguments"]],
            ["apple", "monkey", "zebra"],
        )

    def test_reordering_function_call_assertions_is_pushed(self):
        """Reordering the assertions changes the hash and pushes the new order."""

        def test_case(order: list[str]) -> TestCase:
            return TestCase.from_yaml_dict(
                {
                    "name": "Booking",
                    "scenario": "Book a table.",
                    "channel": "voice",
                    "language": "en-GB",
                    "function_call_assertions": [{"name": name} for name in order],
                },
                resource_id="TEST-booking",
                name="Booking",
            )

        original = test_case(["start_booking", "confirm_booking"])
        reordered = test_case(["confirm_booking", "start_booking"])

        self.assertNotEqual(original.compute_hash(), reordered.compute_hash())
        _, updated, _ = reordered.get_new_updated_deleted_subresources(old_resource=original)
        self.assertEqual(
            [
                assertion.function_call.name
                for assertion in updated[0].build_update_proto().assertions
            ],
            ["confirm_booking", "start_booking"],
        )

    def test_to_yaml_dict_from_yaml_dict_roundtrip(self):
        test_case = self._sample_test_case()
        yaml_dict = test_case.to_yaml_dict()
        self.assertEqual(yaml_dict["name"], "Greeting flow test")
        self.assertEqual(yaml_dict["channel"], "voice")
        self.assertEqual(yaml_dict["language"], "en-GB")
        self.assertEqual(yaml_dict["tags"], ["booking", "smoke"])
        self.assertEqual(
            yaml_dict["function_call_assertions"][0]["arguments"][0]["parameter_name"],
            "param1",
        )

        restored = TestCase.from_yaml_dict(
            yaml_dict, resource_id="TEST-greeting_flow", name="Greeting flow test"
        )
        self.assertEqual(restored.name, test_case.name)
        self.assertEqual(restored.channel, test_case.channel)
        self.assertEqual(restored.language, test_case.language)
        self.assertEqual(restored.assertions.prompts, test_case.assertions.prompts)
        self.assertEqual(
            restored.assertions.function_calls[0].arguments[0].expected_value,
            "hello",
        )

    def test_file_path_and_command_type(self):
        test_case = self._sample_test_case()
        self.assertEqual(test_case.file_path, os.path.join("test_suite", "greeting_flow_test.yaml"))
        self.assertEqual(test_case.command_type, "test_case")
        self.assertEqual(test_case.assertions.update_command_type, "set_test_case_assertions")
        self.assertEqual(test_case.tags.update_command_type, "set_test_case_tags")

    def test_build_protos(self):
        test_case = self._sample_test_case()
        create = test_case.build_create_proto()
        update = test_case.build_update_proto()
        delete = test_case.build_delete_proto()
        self.assertEqual(create.id, "TEST-greeting_flow")
        self.assertEqual(create.channel, "chat.polyai")
        self.assertEqual(create.language, "en-GB")
        self.assertEqual(update.scenario, "Ask for help with booking.")
        self.assertEqual(delete.id, "TEST-greeting_flow")

        assertions_proto = test_case.assertions.build_update_proto()
        self.assertEqual(assertions_proto.id, "TEST-greeting_flow")
        self.assertEqual(len(assertions_proto.assertions), 2)
        prompt_assertion = assertions_proto.assertions[0].prompt
        self.assertEqual(prompt_assertion.value, "The agent offers to help with booking")
        function_call = assertions_proto.assertions[1].function_call
        self.assertEqual(function_call.name, "test_function")
        arg = function_call.arguments["param1"]
        self.assertEqual(arg.value_type, "string")
        self.assertEqual(arg.assertion_type, "equals")
        self.assertEqual(arg.expected_value, "hello")

        tags_proto = test_case.tags.build_update_proto()
        self.assertEqual(tags_proto.tags, ["booking", "smoke"])

    def test_read_local_resource(self):
        file_path = os.path.join(
            os.path.dirname(__file__),
            "test_projects",
            "test_project",
            "test_suite",
            "greeting_flow_test.yaml",
        )
        test_case = TestCase.read_local_resource(
            file_path=file_path,
            resource_id="TEST-greeting_flow",
            resource_name="Greeting flow test",
        )
        self.assertEqual(test_case.name, "Greeting flow test")
        self.assertEqual(test_case.channel, "chat.polyai")
        self.assertEqual(test_case.language, "en-GB")
        self.assertEqual(test_case.tags.tags, ["booking", "smoke"])
        calls = {call.name: call for call in test_case.assertions.function_calls}
        self.assertTrue(calls["test_function"].is_asserted)
        self.assertFalse(calls["test_function_with_parameters"].is_asserted)

    def test_function_call_assertion_is_asserted_by_default(self):
        call = self._sample_test_case().assertions.function_calls[0]
        proto = call.to_proto()
        self.assertTrue(proto.is_asserted)
        self.assertTrue(MessageToDict(proto).get("isAsserted"))
        self.assertNotIn("is_asserted", call.to_yaml_dict())

    def test_unasserted_function_call_round_trips(self):
        call = FunctionCallAssertion(
            name="test_function",
            arguments=[
                FunctionCallArgumentAssertion(
                    parameter_name="param1", expected_value="hello", value_type="string"
                )
            ],
            is_asserted=False,
        )
        self.assertIs(call.to_yaml_dict()["is_asserted"], False)
        self.assertFalse(call.to_proto().is_asserted)

    def test_non_string_expected_value_from_projection_round_trips(self):
        projection = {
            "testing": {
                "testCases": {
                    "entities": {
                        "TEST-typed": {
                            "name": "Typed values test",
                            "scenario": "Book a table.",
                            "channel": "chat.polyai",
                            "language": "en-GB",
                            "assertions": [
                                {
                                    "payload": {
                                        "$case": "functionCall",
                                        "value": {
                                            "name": "test_function",
                                            "arguments": {
                                                "confirmed": {
                                                    "expectedValue": False,
                                                    "valueType": "boolean",
                                                },
                                                "party_size": {
                                                    "expectedValue": 4,
                                                    "valueType": "integer",
                                                },
                                            },
                                            "isAsserted": True,
                                        },
                                    }
                                }
                            ],
                        }
                    }
                }
            }
        }
        test_case = TestCase.from_projection(projection)["TEST-typed"]
        call = test_case.assertions.function_calls[0]
        arguments = {arg.parameter_name: arg.expected_value for arg in call.arguments}
        self.assertEqual(arguments, {"confirmed": "false", "party_size": "4"})

        proto_arguments = call.to_proto().arguments
        self.assertEqual(proto_arguments["confirmed"].expected_value, "false")
        self.assertEqual(proto_arguments["party_size"].expected_value, "4")

        written = test_case.to_pretty()
        self.assertIn("expected_value: 'false'", written)
        self.assertIn("expected_value: '4'", written)

    def test_unquoted_expected_value_in_yaml_pushes(self):
        file_path = os.path.join("test_suite", "typed_values_test.yaml")
        contents = (
            "name: Typed values test\n"
            "scenario: Book a table.\n"
            "channel: chat.polyai\n"
            "language: en-GB\n"
            "function_call_assertions:\n"
            "  - name: test_function\n"
            "    arguments:\n"
            "      - parameter_name: confirmed\n"
            "        expected_value: true\n"
            "        value_type: boolean\n"
        )
        with mock_read_from_file({file_path: contents}):
            test_case = TestCase.read_local_resource(
                file_path=file_path,
                resource_id="TEST-typed_values",
                resource_name="Typed values test",
            )
        call = test_case.assertions.function_calls[0]
        self.assertEqual(call.arguments[0].expected_value, "true")
        self.assertEqual(call.to_proto().arguments["confirmed"].expected_value, "true")

    def test_read_local_resource_filename_mismatch_raises(self):
        file_path = os.path.join("test_suite", "greeting_flow_test.yaml")
        with mock_read_from_file(
            {file_path: "name: Wrong name\nscenario: Test\nchannel: voice\nlanguage: en-GB\n"}
        ):
            with self.assertRaises(ValueError) as cm:
                TestCase.read_local_resource(
                    file_path=file_path,
                    resource_id="TEST-greeting_flow",
                    resource_name="Wrong name",
                )
        self.assertIn("does not match expected filename", str(cm.exception))

    def test_validate(self):
        test_case = self._sample_test_case()
        test_case.validate()

        with self.assertRaises(ValueError) as cm:
            TestCase(
                resource_id="TEST-invalid",
                name="Invalid channel",
                scenario="Test scenario",
                channel="invalid",
                language="en-GB",
                assertions=TestCaseAssertion(
                    resource_id="TEST-invalid",
                    name="assertions",
                    prompts=[],
                    function_calls=[],
                ),
                tags=TestCaseTags(resource_id="TEST-invalid", name="tags", tags=[]),
            ).validate()
        self.assertIn("Invalid channel", str(cm.exception))

        with self.assertRaises(ValueError) as cm:
            TestCase(
                resource_id="TEST-missing-scenario",
                name="Missing scenario",
                scenario="",
                channel="chat.polyai",
                language="en-GB",
                assertions=TestCaseAssertion(
                    resource_id="TEST-missing-scenario",
                    name="assertions",
                    prompts=[],
                    function_calls=[],
                ),
                tags=TestCaseTags(resource_id="TEST-missing-scenario", name="tags", tags=[]),
            ).validate()
        self.assertIn("Scenario is required", str(cm.exception))

        with self.assertRaises(ValueError) as cm:
            TestCase(
                resource_id="TEST-missing-language",
                name="Missing language",
                scenario="Test scenario",
                channel="chat.polyai",
                language="",
                assertions=TestCaseAssertion(
                    resource_id="TEST-missing-language",
                    name="assertions",
                    prompts=[],
                    function_calls=[],
                ),
                tags=TestCaseTags(resource_id="TEST-missing-language", name="tags", tags=[]),
            ).validate()
        self.assertIn("Language is required", str(cm.exception))

        fn_mapping = ResourceMapping(
            resource_id="fn-test",
            resource_name="test_function",
            resource_type=Function,
            resource_prefix="fn",
            file_path=None,
            flow_name=None,
        )

        with self.assertRaises(ValueError) as cm:
            self._sample_test_case().validate(
                resource_mappings=[
                    fn_mapping,
                    ResourceMapping(
                        resource_id="lang-en",
                        resource_name="en-US",
                        resource_type=DefaultLanguage,
                        resource_prefix=None,
                        file_path=None,
                        flow_name=None,
                    ),
                ]
            )
        self.assertIn("not configured", str(cm.exception))

        self._sample_test_case().validate(
            resource_mappings=[
                fn_mapping,
                ResourceMapping(
                    resource_id="lang-en",
                    resource_name="en-GB",
                    resource_type=DefaultLanguage,
                    resource_prefix=None,
                    file_path=None,
                    flow_name=None,
                ),
            ]
        )

    def _test_case_asserting_function(self, function_name: str) -> TestCase:
        resource_id = "TEST-function_assertion"
        return TestCase(
            resource_id=resource_id,
            name="Function assertion",
            scenario="Give a phone number.",
            channel="chat.polyai",
            language="en-GB",
            assertions=TestCaseAssertion(
                resource_id=resource_id,
                name="assertions",
                prompts=[],
                function_calls=[
                    FunctionCallAssertion(
                        name=function_name,
                        arguments=[
                            FunctionCallArgumentAssertion(
                                parameter_name="phone_number",
                                expected_value="123123",
                                value_type="string",
                            )
                        ],
                    )
                ],
            ),
            tags=TestCaseTags(resource_id=resource_id, name="tags", tags=[]),
        )

    def _function_mappings(self) -> list[ResourceMapping]:
        return [
            ResourceMapping(
                resource_id="fn-transfer",
                resource_name="transfer_call",
                resource_type=Function,
                resource_prefix="fn",
                file_path="functions/transfer_call.py",
                flow_name=None,
            ),
            ResourceMapping(
                resource_id="ft-register",
                resource_name="register_phone_number",
                resource_type=Function,
                resource_prefix="ft",
                file_path="flows/idnv/functions/register_phone_number.py",
                flow_name="idnv",
            ),
        ]

    def test_validate_accepts_global_function_assertion(self):
        self._test_case_asserting_function("transfer_call").validate(
            resource_mappings=self._function_mappings()
        )

    def test_validate_accepts_flow_function_assertion(self):
        """A flow function is assertable: the platform accepts it, so the ADK must too."""
        self._test_case_asserting_function("register_phone_number").validate(
            resource_mappings=self._function_mappings()
        )

    def test_validate_accepts_builtin_handoff_assertion(self):
        """With handoff reasons the agent hands off through this platform tool."""
        self._test_case_asserting_function("builtin_handoff").validate(
            resource_mappings=self._function_mappings()
        )

    def test_builtin_handoff_assertion_round_trips_by_name(self):
        """The platform tool's name is not swapped for an id on pull or push."""
        test_case = self._test_case_asserting_function("builtin_handoff")
        mappings = self._function_mappings()
        pretty = TestCase.to_pretty_dict(test_case.to_yaml_dict(), resource_mappings=mappings)
        again = TestCase.from_yaml_dict(
            TestCase.from_pretty_dict(pretty, resource_mappings=mappings),
            resource_id=test_case.resource_id,
            name=test_case.name,
        )
        self.assertEqual(again.assertions.function_calls[0].name, "builtin_handoff")
        self.assertEqual(
            again.assertions.build_update_proto(), test_case.assertions.build_update_proto()
        )

    def test_validate_rejects_unknown_function_assertion(self):
        with self.assertRaises(ValueError) as cm:
            self._test_case_asserting_function("register_phone_numbr").validate(
                resource_mappings=self._function_mappings()
            )
        self.assertIn("Unknown function in assertion: register_phone_numbr", str(cm.exception))

    def _test_case_with_argument(self, **argument) -> TestCase:
        """A test case asserting one function call argument, read from its YAML shape."""
        return TestCase.from_yaml_dict(
            {
                "name": "Argument assertion",
                "scenario": "Book a table.",
                "channel": "voice",
                "language": "en-GB",
                "function_call_assertions": [
                    {
                        "name": "test_function",
                        "arguments": [{"parameter_name": "amount", **argument}],
                    }
                ],
            },
            resource_id="TEST-argument_assertion",
            name="Argument assertion",
        )

    def test_validate_accepts_float_value_type(self):
        """`float` is the decimal value type Dialog Studio stores."""
        self._test_case_with_argument(expected_value="1.5", value_type="float").validate()

    def test_number_value_type_is_read_as_float(self):
        """`number` in a file is sent to Dialog Studio, and written back, as `float`."""
        test_case = self._test_case_with_argument(expected_value="1.5", value_type="number")
        test_case.validate()

        call = test_case.assertions.function_calls[0]
        self.assertEqual(call.arguments[0].value_type, "float")
        self.assertEqual(call.to_proto().arguments["amount"].value_type, "float")
        written = test_case.to_yaml_dict()["function_call_assertions"][0]["arguments"][0]
        self.assertEqual(written["value_type"], "float")

    def test_validate_rejects_unknown_value_type(self):
        with self.assertRaises(ValueError) as cm:
            self._test_case_with_argument(expected_value="1.5", value_type="decimal").validate()
        self.assertIn(
            "Invalid value type for function call assertion argument: decimal", str(cm.exception)
        )

    def test_float_assertion_round_trips(self):
        """A `float` assertion read from YAML is written back unchanged."""
        test_case = self._test_case_with_argument(expected_value="1.5", value_type="float")
        yaml_dict = test_case.to_yaml_dict()
        self.assertEqual(
            yaml_dict["function_call_assertions"][0]["arguments"],
            [{"parameter_name": "amount", "expected_value": "1.5", "value_type": "float"}],
        )

        restored = TestCase.from_yaml_dict(
            yaml_dict, resource_id="TEST-argument_assertion", name="Argument assertion"
        )
        self.assertEqual(restored.to_yaml_dict(), yaml_dict)
        self.assertEqual(restored.assertions, test_case.assertions)

    def test_validate_accepts_equals_and_any_assertion_types(self):
        for assertion_type in ("equals", "any"):
            with self.subTest(assertion_type=assertion_type):
                self._test_case_with_argument(
                    expected_value="hello", value_type="string", assertion_type=assertion_type
                ).validate()

    def test_validate_rejects_unknown_assertion_type(self):
        with self.assertRaises(ValueError) as cm:
            self._test_case_with_argument(
                expected_value="hello", value_type="string", assertion_type="contains"
            ).validate()
        self.assertIn(
            "Invalid assertion type for function call assertion argument: contains",
            str(cm.exception),
        )

    def test_validate_accepts_unset_expected_value(self):
        self._test_case_with_argument(value_type="integer", expected_value=None).validate()

    def test_validate_rejects_blank_expected_value(self):
        for argument in (
            {"value_type": "string", "expected_value": ""},
            {"value_type": "string", "expected_value": "   "},
            {"value_type": "integer", "expected_value": "  "},
        ):
            with self.subTest(argument=argument):
                with self.assertRaises(ValueError) as cm:
                    self._test_case_with_argument(**argument).validate()
                self.assertIn(
                    "Expected value cannot be blank for function call assertion argument: amount",
                    str(cm.exception),
                )

    def test_validate_accepts_expected_values_that_read_as_their_type(self):
        """Unquoted YAML values count too: they are sent as the text they print as."""
        cases = {
            "string": ["hello", "12abc", "true"],
            "integer": ["4", "-4", " 4 ", "007", 4],
            "float": ["1.5", "-1.5", "+1.5", ".5", "5.", "4", "1e3", 1.5],
            "boolean": ["true", "false", " true ", True, False],
        }
        for value_type, values in cases.items():
            for expected_value in values:
                with self.subTest(value_type=value_type, expected_value=expected_value):
                    self._test_case_with_argument(
                        expected_value=expected_value, value_type=value_type
                    ).validate()

    def test_validate_rejects_expected_values_that_do_not_read_as_their_type(self):
        cases = {
            "integer": ["4.0", "12abc", "+4", "1e3", "four", "1_000", "٤"],
            "float": ["1.5abc", "1,5", "nan", "inf", "Infinity", "1e999", "."],
            "boolean": ["True", "FALSE", "yes", "1", "0"],
        }
        for value_type, values in cases.items():
            for expected_value in values:
                with self.subTest(value_type=value_type, expected_value=expected_value):
                    with self.assertRaises(ValueError) as cm:
                        self._test_case_with_argument(
                            expected_value=expected_value, value_type=value_type
                        ).validate()
                    self.assertIn(
                        f"Expected value '{expected_value}' for function call assertion "
                        f"argument 'amount' is not a valid {value_type}",
                        str(cm.exception),
                    )

    def test_validate_rejects_duplicate_tags(self):
        test_case = self._sample_test_case()
        test_case.validate()

        test_case.tags.tags = ["booking", "smoke", "booking"]
        with self.assertRaises(ValueError) as cm:
            test_case.validate()
        self.assertIn("Duplicate tags: ['booking']", str(cm.exception))

    def test_validate_rejects_whitespace_only_scenario(self):
        test_case = self._sample_test_case()
        test_case.scenario = "   "
        with self.assertRaises(ValueError) as cm:
            test_case.validate()
        self.assertIn("Scenario is required", str(cm.exception))

    def test_get_new_updated_deleted_subresources(self):
        test_case = self._sample_test_case()
        new, updated, deleted = test_case.get_new_updated_deleted_subresources()
        self.assertEqual(new, [])
        self.assertEqual(deleted, [])
        self.assertEqual(len(updated), 2)

        unchanged, updated_after_edit, deleted_after_edit = (
            test_case.get_new_updated_deleted_subresources(old_resource=test_case)
        )
        self.assertEqual(unchanged, [])
        self.assertEqual(updated_after_edit, [])
        self.assertEqual(deleted_after_edit, [])

    def _test_case_with_simulated_at(self, simulated_at) -> TestCase:
        resource_id = "TEST-clock"
        return TestCase(
            resource_id=resource_id,
            name="Clock test",
            scenario="Ask about opening hours.",
            channel="chat.polyai",
            language="en-GB",
            assertions=TestCaseAssertion(
                resource_id=resource_id, name="assertions", prompts=[], function_calls=[]
            ),
            tags=TestCaseTags(resource_id=resource_id, name="tags", tags=[]),
            simulated_at=simulated_at,
        )

    def test_simulated_at_is_normalized_to_utc(self):
        cases = {
            "2026-01-15T09:30:00Z": "2026-01-15T09:30:00Z",
            "2026-01-15T09:30:00+00:00": "2026-01-15T09:30:00Z",
            # Offsets are converted to UTC, naive values are assumed to be UTC.
            "2026-01-15T11:30:00+02:00": "2026-01-15T09:30:00Z",
            "2026-01-15T09:30:00": "2026-01-15T09:30:00Z",
            # ruamel parses an unquoted YAML timestamp into a datetime.
            datetime.datetime(2026, 1, 15, 9, 30): "2026-01-15T09:30:00Z",
            datetime.datetime(
                2026, 1, 15, 9, 30, tzinfo=datetime.timezone.utc
            ): "2026-01-15T09:30:00Z",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(self._test_case_with_simulated_at(value).simulated_at, expected)

    def test_simulated_at_yaml_roundtrip(self):
        test_case = self._test_case_with_simulated_at("2026-01-15T09:30:00Z")
        yaml_dict = test_case.to_yaml_dict()
        self.assertEqual(yaml_dict["simulated_at"], "2026-01-15T09:30:00Z")

        restored = TestCase.from_yaml_dict(yaml_dict, resource_id="TEST-clock", name="Clock test")
        self.assertEqual(restored.simulated_at, test_case.simulated_at)

    def test_simulated_at_omitted_when_unset(self):
        test_case = self._test_case_with_simulated_at(None)
        self.assertIsNone(test_case.simulated_at)
        self.assertNotIn("simulated_at", test_case.to_yaml_dict())

    def test_unset_simulated_at_sends_empty_string_to_clear(self):
        # An omitted optional field reads as "no update" platform-side, so clearing a
        # test clock has to send an explicit empty value — as caller_number does.
        test_case = self._test_case_with_simulated_at(None)
        for proto in (test_case.build_create_proto(), test_case.build_update_proto()):
            self.assertTrue(proto.HasField("simulated_at"))
            self.assertEqual(proto.simulated_at, "")

    def test_simulated_at_invalid_value_raises(self):
        with self.assertRaises(ValueError) as cm:
            self._test_case_with_simulated_at("not-a-date")
        self.assertIn("Invalid simulated_at value", str(cm.exception))

    def test_simulated_at_in_protos(self):
        test_case = self._test_case_with_simulated_at("2026-01-15T09:30:00Z")
        for proto in (test_case.build_create_proto(), test_case.build_update_proto()):
            self.assertTrue(proto.HasField("simulated_at"))
            self.assertEqual(proto.simulated_at, "2026-01-15T09:30:00.000Z")

    def test_simulated_at_in_protos_is_utc_with_milliseconds(self):
        cases = {
            "2026-01-15T09:30:00+01:00": "2026-01-15T08:30:00.000Z",
            "2026-01-15T09:30:00.5Z": "2026-01-15T09:30:00.500Z",
            "2026-01-15 09:30": "2026-01-15T09:30:00.000Z",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                proto = self._test_case_with_simulated_at(value).build_create_proto()
                self.assertEqual(proto.simulated_at, expected)

    def test_simulated_at_in_yaml_keeps_its_form(self):
        test_case = self._test_case_with_simulated_at("2026-01-15T09:30:00.000Z")
        self.assertEqual(test_case.to_yaml_dict()["simulated_at"], "2026-01-15T09:30:00Z")

    def test_read_simulated_at_from_projection(self):
        projection = {
            "testing": {
                "testCases": {
                    "entities": {
                        "TEST-clock": {
                            "name": "Clock test",
                            "scenario": "Ask about opening hours.",
                            "channel": "chat.polyai",
                            "language": "en-GB",
                            "simulatedAt": "2026-01-15T09:30:00Z",
                        },
                        "TEST-no-clock": {
                            "name": "No clock test",
                            "scenario": "Say hello.",
                            "channel": "webchat.polyai",
                            "language": "en-GB",
                        },
                    }
                }
            }
        }
        test_cases = TestCase.from_projection(projection)
        self.assertEqual(test_cases["TEST-clock"].simulated_at, "2026-01-15T09:30:00Z")
        self.assertIsNone(test_cases["TEST-no-clock"].simulated_at)

    def test_discover_resources(self):
        base_path = os.path.join(os.path.dirname(__file__), "test_projects", "test_project")
        discovered = TestCase.discover_resources(base_path)
        self.assertCountEqual(
            discovered,
            [
                os.path.join(base_path, "test_suite", "greeting_flow_test.yaml"),
                os.path.join(base_path, "test_suite", "webchat_smoke_test.yaml"),
            ],
        )


class TestCaseMockContextTests(unittest.TestCase):
    """Caller number, SIP headers and integration attributes on a test case."""

    RESOURCE_ID = "TEST-mock_context"

    def _test_case(self, **overrides) -> TestCase:
        defaults = {
            "resource_id": self.RESOURCE_ID,
            "name": "Mock context test",
            "scenario": "Caller asks about their account.",
            "channel": "chat.polyai",
            "language": "en-GB",
            "assertions": TestCaseAssertion(
                resource_id=self.RESOURCE_ID, name="assertions", prompts=[], function_calls=[]
            ),
            "tags": TestCaseTags(resource_id=self.RESOURCE_ID, name="tags", tags=[]),
        }
        defaults.update(overrides)
        return TestCase(**defaults)

    def test_yaml_roundtrip_preserves_values_and_types(self):
        test_case = self._test_case(
            caller_number="+447700900000",
            sip_headers=TestCaseSipHeaders(
                resource_id=self.RESOURCE_ID, name="sip_headers", headers={"x-dnis": "441234"}
            ),
            integration_attributes=TestCaseIntegrationAttributes(
                resource_id=self.RESOURCE_ID,
                name="integration_attributes",
                attributes={"tier": "gold", "retry_count": 2, "vip": True},
            ),
        )

        yaml_dict = test_case.to_yaml_dict()
        self.assertEqual(yaml_dict["caller_number"], "+447700900000")
        self.assertEqual(yaml_dict["sip_headers"], {"x-dnis": "441234"})
        self.assertEqual(
            yaml_dict["integration_attributes"], {"tier": "gold", "retry_count": 2, "vip": True}
        )

        restored = TestCase.from_yaml_dict(
            yaml_dict, resource_id=self.RESOURCE_ID, name="Mock context test"
        )
        self.assertEqual(restored.caller_number, "+447700900000")
        self.assertEqual(restored.sip_headers.headers, {"x-dnis": "441234"})
        self.assertEqual(
            restored.integration_attributes.attributes,
            {"tier": "gold", "retry_count": 2, "vip": True},
        )
        # A number must not come back as a string, or a flow branching on
        # `retry_count > 2` breaks.
        self.assertIsInstance(restored.integration_attributes.attributes["retry_count"], int)
        self.assertIsInstance(restored.integration_attributes.attributes["vip"], bool)

    def test_omits_empty_values_from_yaml(self):
        yaml_dict = self._test_case().to_yaml_dict()

        self.assertNotIn("caller_number", yaml_dict)
        self.assertNotIn("sip_headers", yaml_dict)
        self.assertNotIn("integration_attributes", yaml_dict)

    def test_caller_number_on_create_and_update_protos(self):
        test_case = self._test_case(caller_number="+447700900000")

        self.assertEqual(test_case.build_create_proto().caller_number, "+447700900000")
        self.assertEqual(test_case.build_update_proto().caller_number, "+447700900000")

    def test_caller_number_absent_sends_empty_string(self):
        # Proto3 has no null; the field must still be sent so clearing it sticks.
        self.assertEqual(self._test_case().build_update_proto().caller_number, "")

    def test_subresource_command_types(self):
        test_case = self._test_case()

        self.assertEqual(test_case.sip_headers.update_command_type, "set_test_case_sip_headers")
        self.assertEqual(
            test_case.integration_attributes.update_command_type,
            "set_test_case_integration_attributes",
        )

    def test_sip_headers_proto(self):
        headers = TestCaseSipHeaders(
            resource_id=self.RESOURCE_ID, name="sip_headers", headers={"x-dnis": "441234"}
        )

        proto = headers.build_update_proto()

        self.assertEqual(proto.id, self.RESOURCE_ID)
        self.assertEqual(dict(proto.sip_headers), {"x-dnis": "441234"})

    def test_integration_attributes_proto_keeps_json_types(self):
        attributes = TestCaseIntegrationAttributes(
            resource_id=self.RESOURCE_ID,
            name="integration_attributes",
            attributes={"tier": "gold", "retry_count": 2, "vip": True, "meta": {"a": 1}},
        )

        proto = attributes.build_update_proto()
        struct = dict(proto.integration_attributes)

        self.assertEqual(struct["tier"], "gold")
        self.assertEqual(struct["retry_count"], 2)
        self.assertIs(struct["vip"], True)
        self.assertEqual(dict(struct["meta"]), {"a": 1})

    def test_struct_doubles_are_written_back_as_ints(self):
        """Struct stores every number as a double, so 2 returns as 2.0.

        Left alone that produces a spurious `2 -> 2.0` diff on every pull
        following a push.
        """
        attributes = TestCaseIntegrationAttributes(
            resource_id=self.RESOURCE_ID,
            name="integration_attributes",
            attributes={"retry_count": 2.0, "ratio": 1.5, "nested": {"count": 3.0}},
        )

        rendered = attributes.to_yaml_dict()

        self.assertEqual(rendered["retry_count"], 2)
        self.assertIsInstance(rendered["retry_count"], int)
        self.assertEqual(rendered["ratio"], 1.5)
        self.assertEqual(rendered["nested"]["count"], 3)

    def test_subresources_pushed_when_changed(self):
        old = self._test_case()
        new = self._test_case(
            sip_headers=TestCaseSipHeaders(
                resource_id=self.RESOURCE_ID, name="sip_headers", headers={"x-dnis": "441234"}
            ),
            integration_attributes=TestCaseIntegrationAttributes(
                resource_id=self.RESOURCE_ID, name="integration_attributes", attributes={"a": 1}
            ),
        )

        _, updated, _ = new.get_new_updated_deleted_subresources(old)

        self.assertIn(new.sip_headers, updated)
        self.assertIn(new.integration_attributes, updated)

    def test_clearing_subresources_still_pushes(self):
        # The command has to be sent, or the cleared values survive on the server.
        old = self._test_case(
            sip_headers=TestCaseSipHeaders(
                resource_id=self.RESOURCE_ID, name="sip_headers", headers={"x-dnis": "441234"}
            ),
        )
        new = self._test_case()

        _, updated, _ = new.get_new_updated_deleted_subresources(old)

        self.assertIn(new.sip_headers, updated)

    def test_unchanged_subresources_are_not_pushed(self):
        old = self._test_case()
        new = self._test_case()

        _, updated, _ = new.get_new_updated_deleted_subresources(old)

        self.assertNotIn(new.sip_headers, updated)
        self.assertNotIn(new.integration_attributes, updated)

    def test_from_projection_reads_camel_case_keys(self):
        projection = {
            "testing": {
                "testCases": {
                    "entities": {
                        self.RESOURCE_ID: {
                            "name": "Mock context test",
                            "scenario": "Caller asks about their account.",
                            "channel": "chat.polyai",
                            "language": "en-GB",
                            "callerNumber": "+447700900000",
                            "sipHeaders": {"x-dnis": "441234"},
                            "integrationAttributes": {"tier": "gold", "retry_count": 2},
                        }
                    }
                }
            }
        }

        test_case = TestCase.from_projection(projection)[self.RESOURCE_ID]

        self.assertEqual(test_case.caller_number, "+447700900000")
        self.assertEqual(test_case.sip_headers.headers, {"x-dnis": "441234"})
        self.assertEqual(
            test_case.integration_attributes.attributes, {"tier": "gold", "retry_count": 2}
        )

    def test_caller_number_is_trimmed(self):
        """A trailing space is invisible in YAML but changes the identifier the
        number resolves to in agent memory."""
        test_case = self._test_case(caller_number="  +447700900000  ")

        self.assertEqual(test_case.caller_number, "+447700900000")
        self.assertEqual(test_case.build_update_proto().caller_number, "+447700900000")

    def test_validate_rejects_an_unquoted_caller_number(self):
        """YAML reads `+447700900000` as the int 447700900000, dropping the `+`.

        Coercing it back to text would send a different number, so this has to
        fail loudly rather than guess.
        """
        test_case = self._test_case(caller_number=447700900000)

        with self.assertRaises(ValueError) as ctx:
            test_case.validate()

        self.assertIn("caller_number must be text", str(ctx.exception))
        self.assertIn("quote it", str(ctx.exception))

    def test_sip_header_bools_use_wire_casing(self):
        """YAML types `x-flag: true` as a bool; str() would send Python's "True"."""
        headers = TestCaseSipHeaders(
            resource_id=self.RESOURCE_ID,
            name="sip_headers",
            headers={"x-flag": True, "x-off": False, "x-count": 2, "x-none": None},
        )

        sent = dict(headers.build_update_proto().sip_headers)

        self.assertEqual(sent["x-flag"], "true")
        self.assertEqual(sent["x-off"], "false")
        self.assertEqual(sent["x-count"], "2")
        self.assertEqual(sent["x-none"], "")

    def test_sip_header_dates_are_sent_as_iso_text(self):
        headers = TestCaseSipHeaders(
            resource_id=self.RESOURCE_ID,
            name="sip_headers",
            headers={"x-date": datetime.date(2026, 8, 12)},
        )

        self.assertEqual(dict(headers.build_update_proto().sip_headers)["x-date"], "2026-08-12")

    def test_validate_rejects_dates_with_an_actionable_message(self):
        """An unquoted YAML date would otherwise reach Struct.update and raise
        `ValueError: Unexpected type`, naming neither the key nor the file."""
        test_case = self._test_case(
            integration_attributes=TestCaseIntegrationAttributes(
                resource_id=self.RESOURCE_ID,
                name="integration_attributes",
                attributes={"expiry": datetime.date(2026, 8, 12)},
            )
        )

        with self.assertRaises(ValueError) as ctx:
            test_case.validate()

        message = str(ctx.exception)
        self.assertIn("integration_attributes.expiry", message)
        self.assertIn("2026-08-12", message)

    def test_validate_rejects_non_text_keys(self):
        test_case = self._test_case(
            integration_attributes=TestCaseIntegrationAttributes(
                resource_id=self.RESOURCE_ID,
                name="integration_attributes",
                attributes={2: "x"},
            )
        )

        with self.assertRaises(ValueError) as ctx:
            test_case.validate()

        self.assertIn("must be text", str(ctx.exception))

    def test_validate_reports_the_path_of_a_nested_bad_value(self):
        test_case = self._test_case(
            integration_attributes=TestCaseIntegrationAttributes(
                resource_id=self.RESOURCE_ID,
                name="integration_attributes",
                attributes={"booking": {"slots": [{"at": datetime.date(2026, 8, 12)}]}},
            )
        )

        with self.assertRaises(ValueError) as ctx:
            test_case.validate()

        self.assertIn("integration_attributes.booking.slots[0].at", str(ctx.exception))

    def test_validate_accepts_every_supported_json_type(self):
        test_case = self._test_case(
            integration_attributes=TestCaseIntegrationAttributes(
                resource_id=self.RESOURCE_ID,
                name="integration_attributes",
                attributes={
                    "s": "gold",
                    "n": 2,
                    "f": 1.5,
                    "b": True,
                    "nil": None,
                    "list": [1, "two", False],
                    "nested": {"a": {"b": 1}},
                },
            )
        )

        test_case.validate()

    def test_from_projection_without_mock_context(self):
        projection = {
            "testing": {
                "testCases": {
                    "entities": {
                        self.RESOURCE_ID: {
                            "name": "Mock context test",
                            "scenario": "Caller asks about their account.",
                            "channel": "chat.polyai",
                            "language": "en-GB",
                        }
                    }
                }
            }
        }

        test_case = TestCase.from_projection(projection)[self.RESOURCE_ID]

        self.assertEqual(test_case.caller_number, "")
        self.assertEqual(test_case.sip_headers.headers, {})
        self.assertEqual(test_case.integration_attributes.attributes, {})
        self.assertNotIn("sip_headers", test_case.to_yaml_dict())


class TestCaseAgentMemoryTests(unittest.TestCase):
    """agent_memory: absent is "not mocked" and `{}` a first-time caller, in both directions."""

    RESOURCE_ID = "TEST-agent_memory"
    NESTED = {"first_name": "Sam", "visits": 3, "last_booking": {"reference": "40017"}}

    def _yaml(self, extra: str = "") -> dict:
        return resource_utils.load_yaml(
            "name: Memory test\nscenario: Caller asks about their booking.\n"
            f"channel: voice\nlanguage: en-GB\n{extra}"
        )

    def _from_yaml(self, extra: str = "") -> TestCase:
        return TestCase.from_yaml_dict(
            self._yaml(extra), resource_id=self.RESOURCE_ID, name="Memory test"
        )

    def _from_projection(self, **fields) -> TestCase:
        entity = {
            "name": "Memory test",
            "scenario": "Caller asks about their booking.",
            "channel": "chat.polyai",
            "language": "en-GB",
            **fields,
        }
        projection = {"testing": {"testCases": {"entities": {self.RESOURCE_ID: entity}}}}
        return TestCase.from_projection(projection)[self.RESOURCE_ID]

    def test_yaml_round_trips_unchanged(self):
        for label, extra, expected in (
            ("absent", "", None),
            ("first-time caller", "agent_memory: {}\n", {}),
            (
                "nested map",
                "agent_memory:\n  first_name: Sam\n  visits: 3\n"
                "  last_booking:\n    reference: '40017'\n",
                self.NESTED,
            ),
        ):
            with self.subTest(label):
                test_case = self._from_yaml(extra)
                self.assertEqual(test_case.agent_memory.memory, expected)
                reread = TestCase.from_yaml_dict(
                    resource_utils.load_yaml(test_case.raw),
                    resource_id=self.RESOURCE_ID,
                    name="Memory test",
                )
                self.assertEqual(reread.agent_memory.memory, expected)
                self.assertEqual(reread.raw, test_case.raw)
                if expected is None:
                    self.assertNotIn("agent_memory", test_case.to_yaml_dict())
                else:
                    self.assertEqual(test_case.to_yaml_dict()["agent_memory"], expected)

    def test_projection_keeps_null_and_empty_distinct(self):
        self.assertIsNone(self._from_projection().agent_memory.memory)
        self.assertIsNone(self._from_projection(agentMemory=None).agent_memory.memory)
        self.assertEqual(self._from_projection(agentMemory={}).agent_memory.memory, {})
        self.assertNotIn("agent_memory", self._from_projection(agentMemory=None).to_yaml_dict())
        self.assertEqual(self._from_projection(agentMemory={}).to_yaml_dict()["agent_memory"], {})

    def test_struct_doubles_are_written_back_as_ints(self):
        pulled = self._from_projection(agentMemory={"visits": 3.0, "ratio": 1.5})
        self.assertEqual(pulled.to_yaml_dict()["agent_memory"], {"visits": 3, "ratio": 1.5})
        self.assertIsInstance(pulled.to_yaml_dict()["agent_memory"]["visits"], int)

    def test_pull_then_push_is_a_no_op(self):
        for memory in (None, {}, self.NESTED):
            with self.subTest(memory=memory):
                pulled = self._from_projection(agentMemory=memory)
                local = TestCase.from_yaml_dict(
                    resource_utils.load_yaml(pulled.raw),
                    resource_id=self.RESOURCE_ID,
                    name="Memory test",
                )
                _, updated, _ = local.get_new_updated_deleted_subresources(pulled)
                self.assertNotIn(local.agent_memory, updated)

    def test_status_file_round_trip(self):
        for memory in (None, {}, self.NESTED):
            with self.subTest(memory=memory):
                test_case = self._from_projection(agentMemory=memory)
                restored = TestCase(**resource_utils.resource_to_dict(test_case))
                self.assertEqual(restored.agent_memory.memory, memory)

    def test_create_pushes_a_first_time_caller(self):
        # createTestCase starts with agentMemory null, so `{}` must still be sent.
        _, updated, _ = self._from_yaml("agent_memory: {}\n").get_new_updated_deleted_subresources()
        memories = [s for s in updated if isinstance(s, TestCaseAgentMemory)]
        self.assertEqual(len(memories), 1)
        proto = memories[0].build_update_proto()
        self.assertEqual(proto.id, self.RESOURCE_ID)
        self.assertTrue(proto.HasField("agent_memory"))
        self.assertEqual(dict(proto.agent_memory), {})

    def test_create_without_a_mock_sends_nothing(self):
        _, updated, _ = self._from_yaml().get_new_updated_deleted_subresources()
        self.assertFalse(any(isinstance(s, TestCaseAgentMemory) for s in updated))

    def test_update_proto_carries_nested_values(self):
        memory = TestCaseAgentMemory(
            resource_id=self.RESOURCE_ID, name="agent_memory", memory=self.NESTED
        )
        proto = memory.build_update_proto()
        self.assertEqual(memory.update_command_type, "set_test_case_agent_memory")
        self.assertEqual(proto.agent_memory["first_name"], "Sam")
        self.assertEqual(proto.agent_memory["visits"], 3)
        self.assertEqual(dict(proto.agent_memory["last_booking"]), {"reference": "40017"})

    def test_removing_the_field_clears_the_mock(self):
        old = self._from_yaml("agent_memory: {}\n")
        new = self._from_yaml()

        _, updated, _ = new.get_new_updated_deleted_subresources(old)

        self.assertIn(new.agent_memory, updated)
        self.assertFalse(new.agent_memory.build_update_proto().HasField("agent_memory"))

    def test_switching_between_first_time_and_returning_pushes(self):
        old = self._from_yaml("agent_memory: {}\n")
        new = self._from_yaml("agent_memory:\n  first_name: Sam\n")

        _, updated, _ = new.get_new_updated_deleted_subresources(old)

        self.assertIn(new.agent_memory, updated)

    def test_validate_rejects_a_non_mapping(self):
        with self.assertRaises(ValueError) as ctx:
            self._from_yaml("agent_memory: returning\n").validate()
        self.assertIn("agent_memory must be a mapping", str(ctx.exception))

    def test_validate_rejects_an_unquoted_date(self):
        with self.assertRaises(ValueError) as ctx:
            # The fallback YAML loader types an unquoted date.
            test_case = self._from_yaml()
            test_case.agent_memory.memory = {"last_visit": datetime.date(2026, 8, 12)}
            test_case.validate()
        self.assertIn("Agent memory field 'agent_memory.last_visit'", str(ctx.exception))


class TestCaseApiMocksTests(unittest.TestCase):
    """Mocked API responses (api_mocks) on a test case, for AM-960."""

    RESOURCE_ID = "TEST-api_mocks"

    def _test_case(self, **overrides) -> TestCase:
        defaults = {
            "resource_id": self.RESOURCE_ID,
            "name": "Api mocks test",
            "scenario": "Caller asks about their order.",
            "channel": "chat.polyai",
            "language": "en-GB",
            "assertions": TestCaseAssertion(
                resource_id=self.RESOURCE_ID, name="assertions", prompts=[], function_calls=[]
            ),
            "tags": TestCaseTags(resource_id=self.RESOURCE_ID, name="tags", tags=[]),
        }
        defaults.update(overrides)
        return TestCase(**defaults)

    def _api_mocks(self, mocks: dict) -> TestCaseApiMocks:
        return TestCaseApiMocks(mocks=mocks)

    def _integration_mapping(self, name: str) -> ResourceMapping:
        return ResourceMapping(
            resource_id=f"API-{name}",
            resource_name=name,
            resource_type=ApiIntegration,
            resource_prefix=None,
            file_path=None,
            flow_name=None,
        )

    def test_yaml_roundtrip_preserves_values_and_types(self):
        api_mocks = self._api_mocks(
            {
                "crm": {
                    "get_customer": [
                        ApiResponseRule(
                            respond=ApiResponse(
                                status=200,
                                body={"id": 1, "name": "Ada", "vip": True},
                                headers={"x-trace-id": "abc-123"},
                            )
                        ),
                        # No body, repeat set: the second rule in the sequence.
                        ApiResponseRule(respond=ApiResponse(status=500), repeat=3),
                    ]
                },
                "payments": {
                    "charge": [
                        # repeat unset: respond once, then advance to the next rule.
                        ApiResponseRule(respond=ApiResponse(status=201, body={"ok": True})),
                    ]
                },
            }
        )
        test_case = self._test_case(api_mocks=api_mocks)

        yaml_dict = test_case.to_yaml_dict()
        mocks_yaml = yaml_dict["api_mocks"]
        self.assertEqual(
            mocks_yaml["crm"]["get_customer"][0],
            {
                "respond": {
                    "status": 200,
                    "body": {"id": 1, "name": "Ada", "vip": True},
                    "headers": {"x-trace-id": "abc-123"},
                }
            },
        )
        self.assertNotIn("repeat", mocks_yaml["crm"]["get_customer"][0])
        self.assertEqual(
            mocks_yaml["crm"]["get_customer"][1], {"respond": {"status": 500}, "repeat": 3}
        )
        self.assertNotIn("repeat", mocks_yaml["payments"]["charge"][0])

        restored = TestCase.from_yaml_dict(
            yaml_dict, resource_id=self.RESOURCE_ID, name="Api mocks test"
        )
        restored_mocks = restored.api_mocks.mocks
        first_rule = restored_mocks["crm"]["get_customer"][0]
        self.assertEqual(first_rule.respond.status, 200)
        self.assertEqual(first_rule.respond.body, {"id": 1, "name": "Ada", "vip": True})
        self.assertEqual(first_rule.respond.headers, {"x-trace-id": "abc-123"})
        self.assertIsNone(first_rule.repeat)

        second_rule = restored_mocks["crm"]["get_customer"][1]
        self.assertIsNone(second_rule.respond.body)
        self.assertEqual(second_rule.repeat, 3)

        third_rule = restored_mocks["payments"]["charge"][0]
        self.assertEqual(third_rule.respond.body, {"ok": True})
        self.assertIsNone(third_rule.repeat)

    def test_omits_empty_values_from_yaml(self):
        yaml_dict = self._test_case().to_yaml_dict()

        self.assertNotIn("api_mocks", yaml_dict)

    def test_yaml_sorts_integration_and_operation_names(self):
        """Integration/operation names serialize alphabetically; rule order is preserved."""
        api_mocks = self._api_mocks(
            {
                "payments": {
                    "refund": [ApiResponseRule(respond=ApiResponse(status=200))],
                    "charge": [
                        ApiResponseRule(respond=ApiResponse(status=500), repeat=2),
                        ApiResponseRule(respond=ApiResponse(status=201)),
                    ],
                },
                "crm": {"get_customer": [ApiResponseRule(respond=ApiResponse(status=200))]},
            }
        )

        mocks_yaml = self._test_case(api_mocks=api_mocks).to_yaml_dict()["api_mocks"]

        self.assertEqual(list(mocks_yaml), ["crm", "payments"])
        self.assertEqual(list(mocks_yaml["payments"]), ["charge", "refund"])
        self.assertEqual(
            mocks_yaml["payments"]["charge"],
            [{"respond": {"status": 500}, "repeat": 2}, {"respond": {"status": 201}}],
        )

    def _operation_mock(self, **overrides) -> TestCaseApiOperationMock:
        defaults = {
            "resource_id": f"{self.RESOURCE_ID}:crm:get_customer",
            "name": "api_mocks",
            "integration_name": "crm",
            "operation_name": "get_customer",
            "test_case_id": self.RESOURCE_ID,
        }
        defaults.update(overrides)
        return TestCaseApiOperationMock(**defaults)

    def test_update_command_type(self):
        self.assertEqual(
            self._operation_mock().update_command_type, "update_test_case_api_operation_mock"
        )

    def test_delete_command_type(self):
        self.assertEqual(
            self._operation_mock().delete_command_type, "delete_test_case_api_operation_mock"
        )

    def test_build_update_proto_targets_one_operation(self):
        operation_mock = self._operation_mock(
            rules=[
                ApiResponseRule(
                    respond=ApiResponse(
                        status=200,
                        body={"id": 1, "flag": True, "meta": {"a": 1}},
                        headers={"x-trace": "abc"},
                    )
                ),
                ApiResponseRule(respond=ApiResponse(status=404), repeat=5),
            ]
        )

        proto = operation_mock.build_update_proto()

        self.assertEqual(proto.id, self.RESOURCE_ID)
        self.assertEqual(proto.integration_name, "crm")
        self.assertEqual(proto.operation_name, "get_customer")
        self.assertEqual(len(proto.responses), 2)

        first = proto.responses[0]
        self.assertEqual(first.respond.status, 200)
        self.assertEqual(dict(first.respond.headers), {"x-trace": "abc"})
        self.assertEqual(
            first.respond.body.string_value, '{"id": 1, "flag": true, "meta": {"a": 1}}'
        )
        self.assertFalse(first.HasField("repeat"))

        second = proto.responses[1]
        self.assertEqual(second.respond.status, 404)
        self.assertFalse(second.respond.HasField("body"))
        self.assertTrue(second.HasField("repeat"))
        self.assertEqual(second.repeat, 5)

    def test_build_delete_proto_targets_one_operation(self):
        proto = self._operation_mock().build_delete_proto()

        self.assertEqual(proto.id, self.RESOURCE_ID)
        self.assertEqual(proto.integration_name, "crm")
        self.assertEqual(proto.operation_name, "get_customer")

    def test_build_create_proto_not_implemented(self):
        with self.assertRaises(NotImplementedError):
            self._operation_mock().build_create_proto()

    def test_from_projection_parses_flat_api_mocks(self):
        """The projection's apiMocks is flat — {integration: {operation: [rule,
        ...]}} — matching the redux entity slice (test-cases.ts), not the nested
        integrations/operations/responses shape used by the protobuf wire format
        internal to agent-stream."""
        projection = {
            "testing": {
                "testCases": {
                    "entities": {
                        self.RESOURCE_ID: {
                            "name": "Api mocks test",
                            "scenario": "Caller asks about their order.",
                            "channel": "chat.polyai",
                            "language": "en-GB",
                            "apiMocks": {
                                "crm": {
                                    "get_customer": [
                                        {
                                            "respond": {
                                                "status": 200,
                                                "body": {"id": 1},
                                                "headers": {"x-trace": "abc"},
                                            }
                                        },
                                        {"respond": {"status": 500}, "repeat": 3},
                                    ]
                                }
                            },
                        }
                    }
                }
            }
        }

        test_case = TestCase.from_projection(projection)[self.RESOURCE_ID]
        mocks = test_case.api_mocks.mocks

        self.assertCountEqual(mocks.keys(), ["crm"])
        rules = mocks["crm"]["get_customer"]
        self.assertEqual(rules[0].respond.status, 200)
        self.assertEqual(rules[0].respond.body, {"id": 1})
        self.assertEqual(rules[0].respond.headers, {"x-trace": "abc"})
        self.assertIsNone(rules[0].repeat)
        self.assertEqual(rules[1].respond.status, 500)
        self.assertEqual(rules[1].repeat, 3)

    def test_from_projection_without_api_mocks(self):
        projection = {
            "testing": {
                "testCases": {
                    "entities": {
                        self.RESOURCE_ID: {
                            "name": "Api mocks test",
                            "scenario": "Caller asks about their order.",
                            "channel": "chat.polyai",
                            "language": "en-GB",
                        }
                    }
                }
            }
        }

        test_case = TestCase.from_projection(projection)[self.RESOURCE_ID]

        self.assertEqual(test_case.api_mocks.mocks, {})
        self.assertNotIn("api_mocks", test_case.to_yaml_dict())

    def test_subresource_pushed_on_create_when_non_empty(self):
        test_case = self._test_case(
            api_mocks=self._api_mocks(
                {"crm": {"get_customer": [ApiResponseRule(respond=ApiResponse(status=200))]}}
            )
        )

        _, updated, deleted = test_case.get_new_updated_deleted_subresources()

        mock_updates = [u for u in updated if isinstance(u, TestCaseApiOperationMock)]
        self.assertEqual(len(mock_updates), 1)
        pushed = mock_updates[0]
        self.assertEqual(pushed.integration_name, "crm")
        self.assertEqual(pushed.operation_name, "get_customer")
        self.assertEqual(pushed.rules, [ApiResponseRule(respond=ApiResponse(status=200))])
        self.assertEqual(deleted, [])

    def test_subresource_omitted_on_create_when_empty(self):
        test_case = self._test_case()

        _, updated, deleted = test_case.get_new_updated_deleted_subresources()

        self.assertFalse(any(isinstance(u, TestCaseApiOperationMock) for u in updated))
        self.assertEqual(deleted, [])

    def test_subresource_pushed_on_update_when_changed(self):
        old = self._test_case()
        new = self._test_case(
            api_mocks=self._api_mocks(
                {"crm": {"get_customer": [ApiResponseRule(respond=ApiResponse(status=200))]}}
            )
        )

        _, updated, deleted = new.get_new_updated_deleted_subresources(old)

        mock_updates = [u for u in updated if isinstance(u, TestCaseApiOperationMock)]
        self.assertEqual(len(mock_updates), 1)
        self.assertEqual(mock_updates[0].integration_name, "crm")
        self.assertEqual(mock_updates[0].operation_name, "get_customer")
        self.assertEqual(deleted, [])

    def test_subresource_omitted_on_update_when_unchanged(self):
        mocks = {"crm": {"get_customer": [ApiResponseRule(respond=ApiResponse(status=200))]}}
        old = self._test_case(api_mocks=self._api_mocks(mocks))
        new = self._test_case(
            api_mocks=self._api_mocks(
                {"crm": {"get_customer": [ApiResponseRule(respond=ApiResponse(status=200))]}}
            )
        )

        _, updated, deleted = new.get_new_updated_deleted_subresources(old)

        self.assertFalse(any(isinstance(u, TestCaseApiOperationMock) for u in updated))
        self.assertEqual(deleted, [])

    def test_subresource_updates_only_the_changed_operation(self):
        """Changing one operation must not re-push a sibling operation that's untouched."""
        old = self._test_case(
            api_mocks=self._api_mocks(
                {
                    "crm": {
                        "get_customer": [ApiResponseRule(respond=ApiResponse(status=200))],
                        "list_customers": [ApiResponseRule(respond=ApiResponse(status=200))],
                    }
                }
            )
        )
        new = self._test_case(
            api_mocks=self._api_mocks(
                {
                    "crm": {
                        "get_customer": [ApiResponseRule(respond=ApiResponse(status=503))],
                        "list_customers": [ApiResponseRule(respond=ApiResponse(status=200))],
                    }
                }
            )
        )

        _, updated, deleted = new.get_new_updated_deleted_subresources(old)

        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0].operation_name, "get_customer")
        self.assertEqual(deleted, [])

    def test_subresource_deleted_when_operation_removed(self):
        old = self._test_case(
            api_mocks=self._api_mocks(
                {"crm": {"get_customer": [ApiResponseRule(respond=ApiResponse(status=200))]}}
            )
        )
        new = self._test_case()

        _, updated, deleted = new.get_new_updated_deleted_subresources(old)

        self.assertEqual(updated, [])
        self.assertEqual(len(deleted), 1)
        deleted_mock = deleted[0]
        self.assertIsInstance(deleted_mock, TestCaseApiOperationMock)
        self.assertEqual(deleted_mock.integration_name, "crm")
        self.assertEqual(deleted_mock.operation_name, "get_customer")

    def test_validate_accepts_a_well_formed_mock(self):
        test_case = self._test_case(
            api_mocks=self._api_mocks(
                {
                    "crm": {
                        "get_customer": [
                            ApiResponseRule(
                                respond=ApiResponse(status=100, body={"a": 1}, headers={"x": "y"})
                            ),
                            ApiResponseRule(respond=ApiResponse(status=599), repeat=1),
                        ]
                    }
                }
            )
        )

        test_case.validate(resource_mappings=[self._integration_mapping("crm")])
        # Also valid with no resource_mappings at all (integrations unknown).
        test_case.validate()

    def test_validate_accepts_an_mcp_tool_result_mock(self):
        """An MCP tool's mock is status 200, no headers, and the tool's result as the body."""
        result = {
            "content": [{"type": "text", "text": "Pages"}],
            "structuredContent": {"pages": 2},
            "isError": False,
        }
        test_case = self._test_case(
            api_mocks=self._api_mocks(
                {"wiki": {"read": [ApiResponseRule(respond=ApiResponse(status=200, body=result))]}}
            )
        )

        test_case.validate(
            resource_mappings=[self._integration_mapping("wiki")], mcp_integrations={"wiki"}
        )

    def test_validate_rejects_an_mcp_mock_that_is_not_a_tool_result(self):
        cases = {
            "always 200": ApiResponse(status=201, body={}),
            "has no headers": ApiResponse(status=200, body={}, headers={"x": "y"}),
            "the body must be the tool's result": ApiResponse(status=200, body="plain text"),
            "has only content": ApiResponse(status=200, body={"pages": []}),
            "list of text blocks": ApiResponse(
                status=200, body={"content": [{"type": "image", "data": "x"}]}
            ),
            "true or false": ApiResponse(status=200, body={"isError": "no"}),
        }
        for message, respond in cases.items():
            with self.subTest(message=message):
                test_case = self._test_case(
                    api_mocks=self._api_mocks(
                        {"wiki": {"read": [ApiResponseRule(respond=respond)]}}
                    )
                )
                with self.assertRaises(ValueError) as ctx:
                    test_case.validate(mcp_integrations={"wiki"})
                self.assertIn(message, str(ctx.exception))

    def test_validate_holds_only_mcp_integrations_to_the_tool_result_shape(self):
        test_case = self._test_case(
            api_mocks=self._api_mocks(
                {
                    "crm": {
                        "get_customer": [
                            ApiResponseRule(
                                respond=ApiResponse(
                                    status=404, body={"error": "missing"}, headers={"x": "y"}
                                )
                            )
                        ]
                    }
                }
            )
        )

        test_case.validate(mcp_integrations={"wiki"})

    def test_validate_rejects_bad_status(self):
        for bad_status in (0, 999, "200", True, False):
            with self.subTest(status=bad_status):
                test_case = self._test_case(
                    api_mocks=self._api_mocks(
                        {
                            "crm": {
                                "get_customer": [
                                    ApiResponseRule(respond=ApiResponse(status=bad_status))
                                ]
                            }
                        }
                    )
                )

                with self.assertRaises(ValueError) as ctx:
                    test_case.validate()
                self.assertIn("must be an HTTP status code", str(ctx.exception))

    def test_validate_rejects_unknown_integration(self):
        test_case = self._test_case(
            api_mocks=self._api_mocks(
                {"unknown_integration": {"get_customer": [ApiResponseRule(respond=ApiResponse())]}}
            )
        )

        with self.assertRaises(ValueError) as ctx:
            test_case.validate(resource_mappings=[self._integration_mapping("crm")])
        self.assertIn("Unknown API integration", str(ctx.exception))
        self.assertIn("unknown_integration", str(ctx.exception))

    def test_validate_rejects_empty_integration_name(self):
        test_case = self._test_case(
            api_mocks=self._api_mocks(
                {"": {"get_customer": [ApiResponseRule(respond=ApiResponse())]}}
            )
        )

        with self.assertRaises(ValueError) as ctx:
            test_case.validate()
        self.assertIn("integration name cannot be empty", str(ctx.exception))

    def test_validate_rejects_empty_operation_name(self):
        test_case = self._test_case(
            api_mocks=self._api_mocks({"crm": {"": [ApiResponseRule(respond=ApiResponse())]}})
        )

        with self.assertRaises(ValueError) as ctx:
            test_case.validate()
        self.assertIn("empty operation name", str(ctx.exception))

    def test_validate_rejects_whitespace_only_integration_and_operation_names(self):
        cases = {
            "integration name cannot be empty": {"  ": {"get_customer": [ApiResponseRule()]}},
            "empty operation name": {"crm": {"  ": [ApiResponseRule()]}},
        }
        for message, mocks in cases.items():
            with self.subTest(message=message):
                with self.assertRaises(ValueError) as ctx:
                    self._test_case(api_mocks=self._api_mocks(mocks)).validate()
                self.assertIn(message, str(ctx.exception))

    def test_validate_rejects_an_operation_with_no_response_rules(self):
        test_case = self._test_case(api_mocks=self._api_mocks({"crm": {"get_customer": []}}))

        with self.assertRaises(ValueError) as ctx:
            test_case.validate()
        self.assertIn("must have at least one response rule", str(ctx.exception))

    def test_validate_rejects_bad_header_keys(self):
        for headers in ({"": "v"}, {2: "v"}):
            with self.subTest(headers=headers):
                test_case = self._test_case(
                    api_mocks=self._api_mocks(
                        {
                            "crm": {
                                "get_customer": [
                                    ApiResponseRule(
                                        respond=ApiResponse(status=200, headers=headers)
                                    )
                                ]
                            }
                        }
                    )
                )

                with self.assertRaises(ValueError) as ctx:
                    test_case.validate()
                self.assertIn("header keys must be non-empty text", str(ctx.exception))

    def test_validate_rejects_bad_repeat(self):
        for bad_repeat in (0, -2, 1.5, True):
            with self.subTest(repeat=bad_repeat):
                test_case = self._test_case(
                    api_mocks=self._api_mocks(
                        {
                            "crm": {
                                "get_customer": [
                                    ApiResponseRule(
                                        respond=ApiResponse(status=200), repeat=bad_repeat
                                    )
                                ]
                            }
                        }
                    )
                )

                with self.assertRaises(ValueError) as ctx:
                    test_case.validate()
                self.assertIn("must be a positive integer", str(ctx.exception))

    def test_validate_accepts_repeat_negative_one_on_last_rule(self):
        test_case = self._test_case(
            api_mocks=self._api_mocks(
                {
                    "crm": {
                        "get_customer": [
                            ApiResponseRule(respond=ApiResponse(status=503), repeat=1),
                            ApiResponseRule(respond=ApiResponse(status=200), repeat=-1),
                        ]
                    }
                }
            )
        )

        test_case.validate()

    def test_validate_rejects_repeat_negative_one_not_on_last_rule(self):
        test_case = self._test_case(
            api_mocks=self._api_mocks(
                {
                    "crm": {
                        "get_customer": [
                            ApiResponseRule(respond=ApiResponse(status=503), repeat=-1),
                            ApiResponseRule(respond=ApiResponse(status=200)),
                        ]
                    }
                }
            )
        )

        with self.assertRaises(ValueError) as ctx:
            test_case.validate()
        self.assertIn("only valid on the last response rule", str(ctx.exception))

    def test_validate_rejects_a_date_in_the_body(self):
        """Reuses _validate_attribute_value, same as integration_attributes."""
        test_case = self._test_case(
            api_mocks=self._api_mocks(
                {
                    "crm": {
                        "get_customer": [
                            ApiResponseRule(
                                respond=ApiResponse(
                                    status=200, body={"expiry": datetime.date(2026, 8, 12)}
                                )
                            )
                        ]
                    }
                }
            )
        )

        with self.assertRaises(ValueError) as ctx:
            test_case.validate()

        message = str(ctx.exception)
        self.assertIn("body.expiry", message)
        self.assertIn("2026-08-12", message)

    def test_api_response_from_dict_defaults(self):
        response = ApiResponse.from_dict(None)

        self.assertEqual(response.status, 200)
        self.assertIsNone(response.body)
        self.assertEqual(response.headers, {})

    def test_api_response_body_is_sent_as_text_keeping_int_and_float(self):
        response = ApiResponse(status=200, body={"party_size": 2, "price": 2.0})

        self.assertEqual(response.to_proto().body.string_value, '{"party_size": 2, "price": 2.0}')

    def test_api_response_text_body_from_projection_keeps_int_and_float(self):
        response = ApiResponse.from_dict(
            {"status": 200, "body": '{"party_size": 2, "price": 2.0}'}, from_projection=True
        )

        self.assertEqual(response.body, {"party_size": 2, "price": 2.0})
        self.assertIs(type(response.body["party_size"]), int)
        self.assertIs(type(response.body["price"]), float)
        self.assertFalse(response.legacy_body)

    def test_api_response_from_dict_keeps_a_float_body_value_a_float(self):
        response = ApiResponse.from_dict({"status": 200, "body": {"price": 2.0}})

        self.assertIs(type(response.body["price"]), float)

    def test_api_response_plain_text_body_stays_text(self):
        for text in ("OK", '"OK"', "null"):
            with self.subTest(text=text):
                response = ApiResponse.from_dict({"body": text}, from_projection=True)

                self.assertEqual(response.body, text)
                self.assertEqual(response.to_proto().body.string_value, text)

    def test_api_response_equality_tells_int_from_float(self):
        self.assertNotEqual(ApiResponse(body={"n": 2}), ApiResponse(body={"n": 2.0}))
        self.assertNotEqual(ApiResponse(body={"n": 1}), ApiResponse(body={"n": True}))
        self.assertEqual(ApiResponse(body={"a": 1, "b": 2}), ApiResponse(body={"b": 2, "a": 1}))

    def test_subresource_pushed_when_body_changes_from_int_to_float(self):
        def mocks(body):
            return self._api_mocks(
                {"crm": {"get_customer": [ApiResponseRule(respond=ApiResponse(body=body))]}}
            )

        old = self._test_case(api_mocks=mocks({"n": 2}))
        new = self._test_case(api_mocks=mocks({"n": 2.0}))

        _, updated, _ = new.get_new_updated_deleted_subresources(old)

        self.assertEqual(len([u for u in updated if isinstance(u, TestCaseApiOperationMock)]), 1)

    def test_legacy_object_body_is_pushed_again_as_text(self):
        """A body the platform holds as an object lost int vs float; push it again as text."""
        projection_rule = {"respond": {"status": 200, "body": {"n": 2}}}
        old_mocks = TestCaseApiMocks.from_dict(
            {"crm": {"get_customer": [projection_rule]}}, from_projection=True
        )
        old = self._test_case(api_mocks=old_mocks)
        new = self._test_case(
            api_mocks=self._api_mocks(
                {"crm": {"get_customer": [ApiResponseRule(respond=ApiResponse(body={"n": 2}))]}}
            )
        )

        self.assertTrue(old_mocks.mocks["crm"]["get_customer"][0].respond.legacy_body)
        _, updated, _ = new.get_new_updated_deleted_subresources(old)

        self.assertEqual(len([u for u in updated if isinstance(u, TestCaseApiOperationMock)]), 1)

    def test_legacy_body_marker_survives_the_status_file(self):
        old_mocks = TestCaseApiMocks.from_dict(
            {"crm": {"get_customer": [{"respond": {"body": {"n": 2}}}]}}, from_projection=True
        )
        test_case = self._test_case(api_mocks=old_mocks)

        reloaded = TestCase(**json.loads(json.dumps(resource_utils.resource_to_dict(test_case))))

        self.assertTrue(reloaded.api_mocks.mocks["crm"]["get_customer"][0].respond.legacy_body)

    def test_api_mocks_round_trips_through_resource_to_dict(self):
        """TestCaseApiMocks isn't a SubResource, so resource_to_dict wraps its
        one field as {"mocks": {...}} rather than matching __init__ directly
        (unlike sip_headers/integration_attributes). Reloading that dict through
        TestCase(**d) — as project status-file loading does — must not treat
        "mocks" itself as a fake integration name."""
        mocks = {"crm": {"get_customer": [ApiResponseRule(respond=ApiResponse(status=200))]}}
        test_case = self._test_case(api_mocks=self._api_mocks(mocks))

        reloaded = TestCase(**resource_utils.resource_to_dict(test_case))

        self.assertEqual(reloaded.api_mocks.mocks, mocks)

    def test_api_response_from_dict_rejects_non_mapping(self):
        """A scalar where the 'respond' mapping belongs is a clear error, not an AttributeError."""
        with self.assertRaises(ValueError) as ctx:
            ApiResponse.from_dict("not a dict")

        message = str(ctx.exception)
        self.assertIn("'respond' must be a mapping", message)
        self.assertIn("str", message)

    def test_api_response_rule_from_dict_rejects_non_mapping(self):
        """A scalar where a response rule mapping belongs is a clear error."""
        with self.assertRaises(ValueError) as ctx:
            ApiResponseRule.from_dict("not a dict")

        message = str(ctx.exception)
        self.assertIn("Response rule must be a mapping", message)
        self.assertIn("str", message)

    def test_from_dict_rejects_non_mapping_api_mocks(self):
        with self.assertRaises(ValueError) as ctx:
            TestCaseApiMocks.from_dict("not a dict at all")

        message = str(ctx.exception)
        self.assertIn("api_mocks must be a mapping", message)
        self.assertIn("str", message)

    def test_from_dict_rejects_non_mapping_integration(self):
        with self.assertRaises(ValueError) as ctx:
            TestCaseApiMocks.from_dict({"crm": "not a dict"})

        message = str(ctx.exception)
        self.assertIn("api_mocks.crm", message)
        self.assertIn("must be a mapping of operation name", message)
        self.assertIn("str", message)

    def test_from_dict_rejects_non_list_operation(self):
        with self.assertRaises(ValueError) as ctx:
            TestCaseApiMocks.from_dict({"crm": {"get_customer": "not a list"}})

        message = str(ctx.exception)
        self.assertIn("api_mocks.crm.get_customer", message)
        self.assertIn("must be a list", message)
        self.assertIn("str", message)

    def test_from_dict_rejects_non_mapping_rule_with_index_in_path(self):
        with self.assertRaises(ValueError) as ctx:
            TestCaseApiMocks.from_dict({"crm": {"get_customer": ["not a dict"]}})

        message = str(ctx.exception)
        self.assertIn("api_mocks.crm.get_customer[0]", message)
        self.assertIn("Response rule must be a mapping", message)

    def test_from_dict_rejects_non_mapping_respond_with_index_in_path(self):
        """The nested 'respond' error is re-raised with the full location prepended."""
        with self.assertRaises(ValueError) as ctx:
            TestCaseApiMocks.from_dict({"crm": {"get_customer": [{"respond": "not a dict"}]}})

        message = str(ctx.exception)
        self.assertIn("api_mocks.crm.get_customer[0]", message)
        self.assertIn("'respond' must be a mapping", message)

    def test_from_dict_rejects_non_mapping_headers_with_index_in_path(self):
        with self.assertRaises(ValueError) as ctx:
            TestCaseApiMocks.from_dict(
                {"crm": {"get_customer": [{"respond": {"headers": "not a dict"}}]}}
            )

        message = str(ctx.exception)
        self.assertIn("api_mocks.crm.get_customer[0]", message)
        self.assertIn("respond.headers", message)
        self.assertIn("must be a mapping", message)


class SaveToFileTests(unittest.TestCase):
    """Tests for Resource.save_to_file."""

    def setUp(self):
        tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp_dir)
        self.path = os.path.join(tmp_dir, "topics", "a.yaml")

    def _set_old_mtime(self):
        os.utime(self.path, ns=(1_000_000_000, 1_000_000_000))

    def test_writes_a_new_file(self):
        Resource.save_to_file("name: a\n", self.path)

        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "name: a\n")

    def test_leaves_a_file_holding_the_same_content_untouched(self):
        Resource.save_to_file("name: a\ncontent: é\n", self.path)
        self._set_old_mtime()

        Resource.save_to_file("name: a\ncontent: é\n", self.path)

        self.assertEqual(os.stat(self.path).st_mtime_ns, 1_000_000_000)

    def test_compares_with_the_line_endings_a_write_would_use(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "wb") as f:
            f.write("name: a\n".replace("\n", os.linesep).encode("utf-8"))
        self._set_old_mtime()

        Resource.save_to_file("name: a\n", self.path)

        self.assertEqual(os.stat(self.path).st_mtime_ns, 1_000_000_000)

    def test_rewrites_a_file_whose_content_differs(self):
        Resource.save_to_file("name: a\n", self.path)
        self._set_old_mtime()

        Resource.save_to_file("name: b\n", self.path)

        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "name: b\n")
        self.assertNotEqual(os.stat(self.path).st_mtime_ns, 1_000_000_000)

    def test_rewrites_a_file_of_another_size_without_reading_it(self):
        Resource.save_to_file("name: a\n", self.path)

        with patch("builtins.open", wraps=open) as opened:
            Resource.save_to_file("name: longer\n", self.path)

        self.assertEqual([call.args[1] for call in opened.call_args_list], ["w"])
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "name: longer\n")


class ParseMultiResourcePathTests(unittest.TestCase):
    """Tests for _parse_multi_resource_path including Windows drive-letter handling."""

    def test_relative_path(self):
        yaml_path, segments = _parse_multi_resource_path("config/entities.yaml/entities/name")
        self.assertEqual(yaml_path, os.path.join("config", "entities.yaml"))
        self.assertEqual(segments, ["entities", "name"])

    def test_single_segment_after_yaml(self):
        yaml_path, segments = _parse_multi_resource_path("voice/configuration.yaml/greeting")
        self.assertEqual(yaml_path, os.path.join("voice", "configuration.yaml"))
        self.assertEqual(segments, ["greeting"])

    @unittest.skipIf(os.name == "nt", "Unix-specific path test")
    def test_absolute_unix_path(self):
        yaml_path, segments = _parse_multi_resource_path(
            "/home/user/project/voice/configuration.yaml/greeting"
        )
        self.assertEqual(yaml_path, "/home/user/project/voice/configuration.yaml")
        self.assertEqual(segments, ["greeting"])

    def test_no_yaml_extension_raises(self):
        with self.assertRaises(ValueError):
            _parse_multi_resource_path("config/entities/name")

    def test_no_segments_after_yaml_raises(self):
        with self.assertRaises(ValueError):
            _parse_multi_resource_path("config/entities.yaml")

    def test_windows_drive_letter_path(self):
        """Regression: os.path.join('C:', 'foo') produces 'C:foo' on Windows."""
        import ntpath
        from unittest.mock import patch

        win_path = "C:\\users\\bill\\project\\voice\\configuration.yaml\\greeting"
        with (
            patch("poly.resources.resource.os.sep", ntpath.sep),
            patch("poly.resources.resource.os.path", ntpath),
        ):
            yaml_path, segments = _parse_multi_resource_path(win_path)

        self.assertEqual(yaml_path, "C:\\users\\bill\\project\\voice\\configuration.yaml")
        self.assertEqual(segments, ["greeting"])

    def test_windows_drive_letter_multiple_segments(self):
        """Windows path with multiple segments after .yaml."""
        import ntpath
        from unittest.mock import patch

        win_path = "D:\\data\\entities.yaml\\entities\\customer_name"
        with (
            patch("poly.resources.resource.os.sep", ntpath.sep),
            patch("poly.resources.resource.os.path", ntpath),
        ):
            yaml_path, segments = _parse_multi_resource_path(win_path)

        self.assertEqual(yaml_path, "D:\\data\\entities.yaml")
        self.assertEqual(segments, ["entities", "customer_name"])


class TranslationTests(unittest.TestCase):
    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_init_defaults(self):
        """Translation initialises with sensible defaults."""
        t = Translation(resource_id="tn-1", name="greeting")
        self.assertEqual(t.resource_id, "tn-1")
        self.assertEqual(t.name, "greeting")
        self.assertEqual(t.translations, {})

    def test_to_yaml_dict_from_yaml_dict_roundtrip(self):
        """Init from kwargs, to_yaml_dict, from_yaml_dict roundtrip preserves all fields."""
        t = Translation(
            resource_id="tn-1",
            name="greeting",
            translations={"en-US": "Hello", "es": "Hola"},
        )
        d = t.to_yaml_dict()
        self.assertEqual(d["name"], "greeting")
        self.assertEqual(d["translations"], {"en-US": "Hello", "es": "Hola"})

        t2 = Translation.from_yaml_dict(d, resource_id="tn-1", name="greeting")
        self.assertEqual(t2.name, t.name)
        self.assertEqual(t2.translations, t.translations)

    def test_file_path(self):
        """file_path returns the expected multi-resource path."""
        t = Translation(resource_id="tn-1", name="greeting")
        self.assertEqual(
            t.file_path,
            os.path.join("config", "translations.yaml", "translations", "greeting"),
        )

    def test_get_resource_prefix(self):
        """get_resource_prefix returns 'tn'."""
        self.assertEqual(Translation.get_resource_prefix(), "tn")

    def test_command_type(self):
        """command_type returns 'translation'."""
        t = Translation(resource_id="tn-1", name="greeting")
        self.assertEqual(t.command_type, "translation")

    def test_build_create_proto(self):
        """build_create_proto sets fields correctly."""
        t = Translation(
            resource_id="tn-1",
            name="greeting",
            translations={"en-US": "Hello", "es": "Hola"},
        )
        proto = t.build_create_proto()
        self.assertEqual(proto.id, "tn-1")
        self.assertEqual(proto.translation_key, "greeting")
        self.assertEqual(len(proto.translations), 2)

    def test_build_update_proto(self):
        """build_update_proto sets fields correctly."""
        t = Translation(
            resource_id="tn-1",
            name="greeting",
            translations={"en-US": "Hello"},
        )
        proto = t.build_update_proto()
        self.assertEqual(proto.id, "tn-1")
        self.assertEqual(proto.translation_key, "greeting")
        self.assertEqual(len(proto.translations), 1)

    def test_build_delete_proto(self):
        """build_delete_proto sets the id."""
        t = Translation(resource_id="tn-1", name="greeting")
        proto = t.build_delete_proto()
        self.assertEqual(proto.id, "tn-1")

    def test_validate_empty_name_raises(self):
        """validate raises ValueError when name is empty."""
        t = Translation(resource_id="tn-1", name="", translations={"en-US": "Hello"})
        with self.assertRaises(ValueError) as cm:
            t.validate()
        self.assertIn("name cannot be empty", str(cm.exception))

    def test_validate_empty_translations_raises(self):
        """validate raises ValueError when translations dict is empty."""
        t = Translation(resource_id="tn-1", name="greeting", translations={})
        with self.assertRaises(ValueError) as cm:
            t.validate()
        self.assertIn("cannot be empty", str(cm.exception))

    def test_validate_passes_with_valid_data(self):
        """validate succeeds with valid name and translations."""
        t = Translation(
            resource_id="tn-1",
            name="greeting",
            translations={"en-US": "Hello", "fr": "Bonjour"},
        )
        t.validate()

    def test_discover_resources_nonexistent_path(self):
        """discover_resources returns empty list when YAML file doesn't exist."""
        self.assertEqual(Translation.discover_resources("/nonexistent"), [])

    def test_discover_resources_with_file(self):
        """discover_resources returns name-based paths for each translation."""
        yaml_content = """translations:
- name: greeting
  translations:
    en-US: Hello
    es: Hola
- name: farewell
  translations:
    en-US: Goodbye
    es: Adiós
"""
        base_path = "."
        yaml_path = os.path.join(base_path, "config", "translations.yaml")

        def exists_tn(p):
            return yaml_path in str(p) or os.path.exists(p)

        def isfile_tn(p):
            return yaml_path in str(p) or os.path.isfile(p)

        def getmtime_tn(p):
            return 1.0 if yaml_path in str(p) else os.path.getmtime(p)

        with mock_read_from_file({yaml_path: yaml_content}):
            with (
                unittest.mock.patch(
                    "poly.resources.translations.os.path.exists", side_effect=exists_tn
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_tn
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_tn
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_tn
                ),
            ):
                discovered = Translation.discover_resources(base_path)
        self.assertEqual(len(discovered), 2)
        self.assertIn("greeting", discovered[0])
        self.assertIn("farewell", discovered[1])

    def test_discover_resources_skips_nameless_entries(self):
        """discover_resources skips entries without a name."""
        yaml_content = """translations:
- name: greeting
  translations:
    en-US: Hello
- translations:
    en-US: Orphan
"""
        base_path = "."
        yaml_path = os.path.join(base_path, "config", "translations.yaml")

        def exists_tn(p):
            return yaml_path in str(p) or os.path.exists(p)

        def isfile_tn(p):
            return yaml_path in str(p) or os.path.isfile(p)

        def getmtime_tn(p):
            return 1.0 if yaml_path in str(p) else os.path.getmtime(p)

        with mock_read_from_file({yaml_path: yaml_content}):
            with (
                unittest.mock.patch(
                    "poly.resources.translations.os.path.exists", side_effect=exists_tn
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_tn
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_tn
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_tn
                ),
            ):
                discovered = Translation.discover_resources(base_path)
        self.assertEqual(len(discovered), 1)

    def test_validate_missing_configured_language_raises(self):
        """validate raises when a configured language has no translation."""
        t = Translation(
            resource_id="tn-1",
            name="greeting",
            translations={"en-GB": "hello"},
        )
        mappings = [
            ResourceMapping(
                resource_id="en-GB",
                resource_type=DefaultLanguage,
                resource_name="en-GB",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
            ResourceMapping(
                resource_id="fr-FR",
                resource_type=AdditionalLanguage,
                resource_name="fr-FR",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
        ]
        with self.assertRaises(ValueError) as cm:
            t.validate(resource_mappings=mappings)
        self.assertIn("Missing translations for configured languages", str(cm.exception))
        self.assertIn("fr-FR", str(cm.exception))

    def test_validate_all_configured_languages_present(self):
        """validate passes when all configured languages have translations."""
        t = Translation(
            resource_id="tn-1",
            name="greeting",
            translations={"en-GB": "hello", "fr-FR": "bonjour"},
        )
        mappings = [
            ResourceMapping(
                resource_id="en-GB",
                resource_type=DefaultLanguage,
                resource_name="en-GB",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
            ResourceMapping(
                resource_id="fr-FR",
                resource_type=AdditionalLanguage,
                resource_name="fr-FR",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
        ]
        t.validate(resource_mappings=mappings)

    @staticmethod
    def _projection(default_code, additional_codes, entries):
        return {
            "languages": {
                "defaultLanguageCode": default_code,
                "additionalLanguages": {
                    "ids": additional_codes,
                    "entities": {code: {"id": code, "code": code} for code in additional_codes},
                },
            },
            "translations": {
                "translations": {
                    "ids": ["tn-1"],
                    "entities": {
                        "tn-1": {
                            "id": "tn-1",
                            "translationKey": "goodbye",
                            "translations": [
                                {"languageCode": code, "text": text} for code, text in entries
                            ],
                        }
                    },
                }
            },
        }

    def test_from_projection_leaves_out_unconfigured_languages(self):
        """from_projection drops entries for a language the project no longer has."""
        projection = self._projection(
            "en-US", ["es-US"], [("en-US", "Goodbye"), ("es-ES", ""), ("es-US", "Adiós")]
        )

        pulled = Translation.from_projection(projection)

        self.assertEqual(pulled["tn-1"].translations, {"en-US": "Goodbye", "es-US": "Adiós"})

    def test_from_projection_keeps_every_language_when_none_configured(self):
        """from_projection keeps all entries when the projection configures no language."""
        projection = self._projection("", [], [("en-US", "Goodbye"), ("es-ES", "Adiós")])

        pulled = Translation.from_projection(projection)

        self.assertEqual(pulled["tn-1"].translations, {"en-US": "Goodbye", "es-ES": "Adiós"})

    def test_from_projection_keeps_every_language_without_read_access_to_languages(self):
        """from_projection keeps all entries when the languages slice is filtered out."""
        projection = self._projection("en-US", [], [("en-US", "Goodbye"), ("es-ES", "Adiós")])
        del projection["languages"]

        pulled = Translation.from_projection(projection)

        self.assertEqual(pulled["tn-1"].translations, {"en-US": "Goodbye", "es-ES": "Adiós"})

    def test_from_projection_pulls_translations_that_validate(self):
        """A translation pulled with a stray language passes validate."""
        projection = self._projection(
            "en-US", ["es-US"], [("en-US", "Goodbye"), ("es-ES", ""), ("es-US", "Adiós")]
        )
        mappings = [
            ResourceMapping(
                resource_id=language.resource_id,
                resource_type=type(language),
                resource_name=language.name,
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            )
            for language_cls in (DefaultLanguage, AdditionalLanguage)
            for language in language_cls.from_projection(projection).values()
        ]

        Translation.from_projection(projection)["tn-1"].validate(resource_mappings=mappings)

    def test_validate_extra_language_ok(self):
        """Validate raises when translation has languages beyond what's configured."""
        t = Translation(
            resource_id="tn-1",
            name="greeting",
            translations={"en-GB": "hello", "fr-FR": "bonjour", "de-DE": "hallo"},
        )
        mappings = [
            ResourceMapping(
                resource_id="en-GB",
                resource_type=DefaultLanguage,
                resource_name="en-GB",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
        ]
        with self.assertRaises(ValueError) as cm:
            t.validate(resource_mappings=mappings)
        self.assertIn("Translation for language not configured", str(cm.exception))
        self.assertIn("de-DE", str(cm.exception))
        self.assertIn("fr-FR", str(cm.exception))

    def test_validate_no_resource_mappings_skips_language_check(self):
        """validate without resource_mappings only does basic checks."""
        t = Translation(
            resource_id="tn-1",
            name="greeting",
            translations={"en-GB": "hello"},
        )
        t.validate()

    def test_validate_blank_language_raises_without_configured_languages(self):
        """A blank language key is rejected even when the project's languages aren't known."""
        for language in ("", "   "):
            with self.subTest(language=language):
                t = Translation(
                    resource_id="tn-1",
                    name="greeting",
                    translations={"en-GB": "hello", language: "hola"},
                )
                with self.assertRaises(ValueError) as cm:
                    t.validate()
                self.assertIn("Translation language code cannot be empty", str(cm.exception))


class DefaultLanguageTests(unittest.TestCase):
    """Tests for DefaultLanguage resource."""

    def test_to_yaml_dict(self):
        lang = DefaultLanguage(resource_id="en-GB", name="en-GB")
        self.assertEqual(lang.to_yaml_dict(), {"language_code": "en-GB"})

    def test_from_yaml_dict(self):
        lang = DefaultLanguage.from_yaml_dict(
            {"language_code": "en-US"}, resource_id="en-US", name="en-US"
        )
        self.assertEqual(lang.name, "en-US")

    def test_file_path(self):
        lang = DefaultLanguage(resource_id="en-GB", name="en-GB")
        self.assertEqual(
            lang.file_path,
            os.path.join("agent_settings", "languages.yaml", "default_language"),
        )

    def test_validate_empty_raises(self):
        lang = DefaultLanguage(resource_id="", name="")
        with self.assertRaises(ValueError):
            lang.validate()

    def test_validate_invalid_language_code_raises(self):
        lang = DefaultLanguage(resource_id="!!!", name="!!!")
        with self.assertRaises(ValueError) as cm:
            lang.validate()
        self.assertIn("Invalid language code", str(cm.exception))

    def test_discover_resources(self):
        base_path = os.path.join(os.path.dirname(__file__), "test_projects", "test_project")
        discovered = DefaultLanguage.discover_resources(base_path)
        self.assertEqual(len(discovered), 1)
        self.assertIn("default_language", discovered[0])

    def test_discover_resources_missing(self):
        self.assertEqual(DefaultLanguage.discover_resources("/nonexistent"), [])

    def test_build_update_proto(self):
        lang = DefaultLanguage(resource_id="en-GB", name="en-GB")
        proto = lang.build_update_proto()
        self.assertEqual(proto.language_code, "en-GB")

    def test_update_command_type_is_a_real_command_field(self):
        """update_command_type names a real Command field, not the double-prefixed one."""
        from poly.handlers.protobuf.commands_pb2 import Command

        lang = DefaultLanguage(resource_id="en-US", name="en-US")
        self.assertEqual(lang.update_command_type, "languages_update_default_language")
        Command(**{lang.update_command_type: lang.build_update_proto()})

    def test_validate_duplicate_with_additional_raises(self):
        """validate raises when default language code also appears in additional languages."""
        lang = DefaultLanguage(resource_id="en-GB", name="en-GB")
        mappings = [
            ResourceMapping(
                resource_id="en-GB",
                resource_type=DefaultLanguage,
                resource_name="en-GB",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
            ResourceMapping(
                resource_id="en-GB-additional",
                resource_type=AdditionalLanguage,
                resource_name="en-GB",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
        ]
        with self.assertRaises(ValueError) as cm:
            lang.validate(resource_mappings=mappings)
        self.assertIn("also appears in additional languages", str(cm.exception))

    def test_validate_no_duplicate_with_additional(self):
        """validate passes when default and additional language codes are different."""
        lang = DefaultLanguage(resource_id="en-GB", name="en-GB")
        mappings = [
            ResourceMapping(
                resource_id="en-GB",
                resource_type=DefaultLanguage,
                resource_name="en-GB",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
            ResourceMapping(
                resource_id="fr-FR",
                resource_type=AdditionalLanguage,
                resource_name="fr-FR",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
        ]
        lang.validate(resource_mappings=mappings)


class AdditionalLanguageTests(unittest.TestCase):
    """Tests for AdditionalLanguage resource."""

    def test_to_yaml_dict(self):
        lang = AdditionalLanguage(resource_id="fr-FR", name="fr-FR")
        self.assertEqual(lang.to_yaml_dict(), {"language_code": "fr-FR"})

    def test_from_yaml_dict(self):
        lang = AdditionalLanguage.from_yaml_dict(
            {"language_code": "de-DE"}, resource_id="de-DE", name="de-DE"
        )
        self.assertEqual(lang.name, "de-DE")

    def test_file_path(self):
        lang = AdditionalLanguage(resource_id="fr-FR", name="fr-FR")
        expected = os.path.join("agent_settings", "languages.yaml", "additional_languages", "fr-FR")
        self.assertEqual(lang.file_path, expected)

    def test_validate_empty_raises(self):
        lang = AdditionalLanguage(resource_id="", name="")
        with self.assertRaises(ValueError):
            lang.validate()

    def test_validate_invalid_language_code_raises(self):
        lang = AdditionalLanguage(resource_id="!!!", name="!!!")
        with self.assertRaises(ValueError) as cm:
            lang.validate()
        self.assertIn("Invalid language code", str(cm.exception))

    def test_discover_resources(self):
        base_path = os.path.join(os.path.dirname(__file__), "test_projects", "test_project")
        discovered = AdditionalLanguage.discover_resources(base_path)
        self.assertEqual(len(discovered), 1)
        self.assertIn("fr-FR", discovered[0])

    def test_discover_resources_missing(self):
        self.assertEqual(AdditionalLanguage.discover_resources("/nonexistent"), [])

    def test_build_create_proto(self):
        lang = AdditionalLanguage(resource_id="fr-FR", name="fr-FR")
        proto = lang.build_create_proto()
        self.assertEqual(proto.code, "fr-FR")

    def test_build_delete_proto(self):
        lang = AdditionalLanguage(resource_id="fr-FR", name="fr-FR")
        proto = lang.build_delete_proto()
        self.assertEqual(proto.code, "fr-FR")

    def test_validate_duplicate_code_raises(self):
        """validate raises when another additional language has the same code."""
        lang = AdditionalLanguage(resource_id="fr-FR-1", name="fr-FR")
        mappings = [
            ResourceMapping(
                resource_id="fr-FR-2",
                resource_type=AdditionalLanguage,
                resource_name="fr-FR",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
        ]
        with self.assertRaises(ValueError) as cm:
            lang.validate(resource_mappings=mappings)
        self.assertIn("Duplicate language code", str(cm.exception))

    def test_validate_no_duplicate_code(self):
        """validate passes when additional language codes are all unique."""
        lang = AdditionalLanguage(resource_id="fr-FR", name="fr-FR")
        mappings = [
            ResourceMapping(
                resource_id="fr-FR",
                resource_type=AdditionalLanguage,
                resource_name="fr-FR",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
            ResourceMapping(
                resource_id="de-DE",
                resource_type=AdditionalLanguage,
                resource_name="de-DE",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
        ]
        lang.validate(resource_mappings=mappings)

    def test_validate_duplicate_with_default_raises(self):
        """validate raises when additional language code matches the default language."""
        lang = AdditionalLanguage(resource_id="en-GB-additional", name="en-GB")
        mappings = [
            ResourceMapping(
                resource_id="en-GB",
                resource_type=DefaultLanguage,
                resource_name="en-GB",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            ),
        ]
        with self.assertRaises(ValueError) as cm:
            lang.validate(resource_mappings=mappings)
        self.assertIn("Duplicate language code", str(cm.exception))


class PlatformGuardrailTests(unittest.TestCase):
    """Tests for the PlatformGuardrail resource (toggles for platform-provided guardrails)."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_from_projection_reads_explicit_enabled_per_entry(self):
        """guardrails.guardrails is a map keyed by short suffix, each an explicit toggle."""
        projection = {
            "guardrails": {
                "guardrails": {
                    "JAILBREAK_DEFENCE": {"enabled": False},
                    "HALLUCINATION_CONTROL": {"enabled": True},
                }
            }
        }
        guardrails = PlatformGuardrail.from_projection(projection)
        self.assertFalse(guardrails["jailbreak_defence"].enabled)
        self.assertTrue(guardrails["hallucination_control"].enabled)

    def test_from_projection_matches_the_real_account_payload(self):
        """Regression test pinned to an actual observed projection payload."""
        projection = {
            "guardrails": {
                "guardrails": {
                    "JAILBREAK_DEFENCE": {"enabled": False},
                    "HALLUCINATION_CONTROL": {"enabled": True},
                    "AI_IDENTITY": {"enabled": False},
                    "EMERGENCY_ESCALATION": {"enabled": True},
                    "TOOL_CALL_INTEGRITY": {"enabled": True},
                }
            }
        }
        guardrails = PlatformGuardrail.from_projection(projection)
        self.assertEqual(
            {name: g.enabled for name, g in guardrails.items()},
            {
                "jailbreak_defence": False,
                "hallucination_control": True,
                "ai_identity": False,
                "emergency_escalation": True,
                "tool_call_integrity": True,
            },
        )

    def test_from_projection_emits_the_full_catalog(self):
        """Every known guardrail gets a resource, even if absent from the map."""
        projection = {"guardrails": {"guardrails": {"AI_IDENTITY": {"enabled": False}}}}
        guardrails = PlatformGuardrail.from_projection(projection)
        self.assertEqual(
            set(guardrails),
            {
                "jailbreak_defence",
                "hallucination_control",
                "ai_identity",
                "emergency_escalation",
                "tool_call_integrity",
            },
        )
        self.assertFalse(guardrails["ai_identity"].enabled)

    def test_from_projection_defaults_missing_entries_to_enabled(self):
        """A guardrail absent from the map defaults to enabled."""
        projection = {"guardrails": {"guardrails": {"AI_IDENTITY": {"enabled": False}}}}
        guardrails = PlatformGuardrail.from_projection(projection)
        self.assertTrue(guardrails["jailbreak_defence"].enabled)

    def test_from_projection_skips_non_object_entries_without_raising(self):
        """A malformed (non-dict) map value is logged and skipped, defaulting to enabled."""
        projection = {
            "guardrails": {
                "guardrails": {
                    "JAILBREAK_DEFENCE": "unexpected-bare-string",
                    "AI_IDENTITY": {"enabled": False},
                }
            }
        }
        with self.assertLogs("poly.resources.guardrails", level="WARNING"):
            guardrails = PlatformGuardrail.from_projection(projection)
        self.assertTrue(guardrails["jailbreak_defence"].enabled)
        self.assertFalse(guardrails["ai_identity"].enabled)

    def test_from_projection_no_guardrails_section_yields_nothing(self):
        """When the projection has no guardrails section at all, no resources are emitted."""
        self.assertEqual(PlatformGuardrail.from_projection({}), {})

    def test_from_projection_empty_map_yields_all_enabled(self):
        """An empty guardrails map still yields the full catalog, all enabled."""
        projection = {"guardrails": {"guardrails": {}}}
        guardrails = PlatformGuardrail.from_projection(projection)
        self.assertEqual(len(guardrails), 5)
        self.assertTrue(all(g.enabled for g in guardrails.values()))

    def test_to_yaml_dict_from_yaml_dict_roundtrip(self):
        """to_yaml_dict then from_yaml_dict preserves the name and toggle state."""
        guardrail = PlatformGuardrail(
            resource_id="hallucination_control", name="hallucination_control", enabled=False
        )
        yaml_dict = guardrail.to_yaml_dict()
        self.assertEqual(yaml_dict, {"name": "hallucination_control", "enabled": False})

        restored = PlatformGuardrail.from_yaml_dict(
            yaml_dict, resource_id="hallucination_control", name="hallucination_control"
        )
        self.assertEqual(restored.name, guardrail.name)
        self.assertEqual(restored.enabled, guardrail.enabled)

    def test_from_yaml_dict_falls_back_to_identity_name(self):
        """When the YAML has no name field, the identity name is used."""
        guardrail = PlatformGuardrail.from_yaml_dict(
            {"enabled": True}, resource_id="ai_identity", name="ai_identity"
        )
        self.assertEqual(guardrail.name, "ai_identity")

    def test_file_path(self):
        """All platform guardrails live in agent_settings/guardrails.yaml."""
        guardrail = PlatformGuardrail(resource_id="jailbreak_defence", name="jailbreak_defence")
        expected = os.path.join(
            "agent_settings", "guardrails.yaml", "platform_guardrails", "jailbreak_defence"
        )
        self.assertEqual(guardrail.file_path, expected)

    def test_command_type(self):
        guardrail = PlatformGuardrail(resource_id="jailbreak_defence", name="jailbreak_defence")
        self.assertEqual(guardrail.command_type, "guardrails")

    def test_validate_passes_for_a_known_guardrail_name(self):
        guardrail = PlatformGuardrail(
            resource_id="emergency_escalation", name="emergency_escalation", enabled=False
        )
        self.assertIsNone(guardrail.validate())

    def test_validate_unrecognised_name_raises_and_lists_valid_names(self):
        """An unknown guardrail name is rejected with the list of valid options."""
        guardrail = PlatformGuardrail(resource_id="made_up", name="made_up")
        with self.assertRaises(ValueError) as cm:
            guardrail.validate()
        self.assertIn("Unrecognised platform guardrail 'made_up'", str(cm.exception))
        self.assertIn("jailbreak_defence", str(cm.exception))

    def test_validate_unspecified_sentinel_name_raises(self):
        """The GUARDRAIL_NAME_UNSPECIFIED sentinel is not a real guardrail, so it is rejected."""
        guardrail = PlatformGuardrail(resource_id="unspecified", name="unspecified", enabled=True)
        with self.assertRaises(ValueError) as cm:
            guardrail.validate()
        self.assertIn("Unrecognised platform guardrail 'unspecified'", str(cm.exception))
        # The sentinel is also absent from the list of valid options offered to the user.
        valid_names = str(cm.exception).split("Must be one of: ")[1].split(", ")
        self.assertNotIn("unspecified", valid_names)

    def test_validate_empty_name_raises(self):
        guardrail = PlatformGuardrail(resource_id="", name="")
        with self.assertRaises(ValueError) as cm:
            guardrail.validate()
        self.assertIn("Name is required", str(cm.exception))

    def test_validate_non_string_name_raises(self):
        """An unquoted numeric name (e.g. `name: 123`) is rejected as a ValueError, not a crash."""
        guardrail = PlatformGuardrail(resource_id="123", name=123, enabled=True)
        with self.assertRaises(ValueError) as cm:
            guardrail.validate()
        self.assertIn("Invalid value 123 for 'name'", str(cm.exception))
        self.assertIn("Must be a string", str(cm.exception))

    def test_validate_quoted_enabled_raises(self):
        """A YAML-quoted boolean ('true') is rejected with an actionable message."""
        guardrail = PlatformGuardrail(resource_id="ai_identity", name="ai_identity", enabled="true")
        with self.assertRaises(ValueError) as cm:
            guardrail.validate()
        self.assertIn("Must be true or false (unquoted)", str(cm.exception))

    @staticmethod
    def _catalog_names() -> set[str]:
        """The fixed platform guardrail catalog, derived from the GuardrailName proto enum.

        e.g. GUARDRAIL_NAME_JAILBREAK_DEFENCE -> "jailbreak_defence".
        """
        from poly.handlers.protobuf.guardrails_pb2 import GuardrailName

        return {
            value.name.removeprefix("GUARDRAIL_NAME_").lower()
            for value in GuardrailName.DESCRIPTOR.values
            if value.name != "GUARDRAIL_NAME_UNSPECIFIED"
        }

    @classmethod
    def _full_collection(cls) -> dict:
        """A complete local collection: one PlatformGuardrail per catalog entry."""
        return {
            name: PlatformGuardrail(resource_id=name, name=name) for name in cls._catalog_names()
        }

    def test_validate_collection_passes_when_whole_catalog_is_present(self):
        """A collection covering every catalog guardrail is valid."""
        self.assertIsNone(PlatformGuardrail.validate_collection(self._full_collection()))

    def test_validate_collection_missing_one_guardrail_raises_naming_it(self):
        """Deleting a single guardrail from the file is reported by name, with a fix."""
        collection = self._full_collection()
        self.assertIn("ai_identity", collection)
        del collection["ai_identity"]

        with self.assertRaises(ValueError) as cm:
            PlatformGuardrail.validate_collection(collection)
        message = str(cm.exception)
        self.assertIn("Missing platform guardrail(s)", message)
        self.assertIn("ai_identity", message)
        self.assertIn("poly pull", message)

    def test_validate_collection_missing_several_guardrails_names_all_of_them(self):
        """Every missing guardrail is listed, not just the first one found."""
        collection = self._full_collection()
        for name in ("ai_identity", "jailbreak_defence"):
            self.assertIn(name, collection)
            del collection[name]

        with self.assertRaises(ValueError) as cm:
            PlatformGuardrail.validate_collection(collection)
        message = str(cm.exception)
        self.assertIn("ai_identity", message)
        self.assertIn("jailbreak_defence", message)

    def test_validate_collection_empty_raises_listing_the_full_catalog(self):
        """An empty collection means the whole catalog has drifted away locally."""
        with self.assertRaises(ValueError) as cm:
            PlatformGuardrail.validate_collection({})
        message = str(cm.exception)
        for name in self._catalog_names():
            self.assertIn(name, message)

    def test_build_update_proto_maps_short_name_back_to_enum(self):
        """The update proto carries a single Guardrail with the platform enum name."""
        from poly.handlers.protobuf.guardrails_pb2 import GuardrailName

        guardrail = PlatformGuardrail(
            resource_id="jailbreak_defence", name="jailbreak_defence", enabled=False
        )
        proto = guardrail.build_update_proto()
        self.assertEqual(len(proto.guardrails), 1)
        self.assertEqual(proto.guardrails[0].name, GuardrailName.GUARDRAIL_NAME_JAILBREAK_DEFENCE)
        self.assertFalse(proto.guardrails[0].enabled)

    def test_build_create_proto_not_supported(self):
        """Platform guardrails cannot be created — the catalog is fixed."""
        guardrail = PlatformGuardrail(resource_id="ai_identity", name="ai_identity")
        with self.assertRaises(NotImplementedError):
            guardrail.build_create_proto()

    def test_build_delete_proto_not_supported(self):
        """Platform guardrails cannot be deleted — the catalog is fixed."""
        guardrail = PlatformGuardrail(resource_id="ai_identity", name="ai_identity")
        with self.assertRaises(NotImplementedError):
            guardrail.build_delete_proto()

    def test_discover_resources(self):
        """discover_resources returns one path per entry in agent_settings/guardrails.yaml."""
        base_path = os.path.join(os.path.dirname(__file__), "test_projects", "test_project")
        discovered = PlatformGuardrail.discover_resources(base_path)
        self.assertCountEqual(
            discovered,
            [
                os.path.join(
                    base_path,
                    "agent_settings",
                    "guardrails.yaml",
                    "platform_guardrails",
                    name,
                )
                for name in (
                    "jailbreak_defence",
                    "hallucination_control",
                    "ai_identity",
                    "emergency_escalation",
                    "tool_call_integrity",
                )
            ],
        )

    def test_discover_resources_missing_file(self):
        self.assertEqual(PlatformGuardrail.discover_resources("/nonexistent"), [])

    def test_discover_resources_skips_nameless_entries(self):
        """Entries without a name are skipped rather than producing an unnamed path."""
        yaml_content = """platform_guardrails:
- name: jailbreak_defence
  enabled: true
- enabled: false
"""
        base_path = "."
        yaml_path = os.path.join(base_path, "agent_settings", "guardrails.yaml")

        def exists_gr(p):
            return yaml_path in str(p) or os.path.exists(p)

        def isfile_gr(p):
            return yaml_path in str(p) or os.path.isfile(p)

        def getmtime_gr(p):
            return 1.0 if yaml_path in str(p) else os.path.getmtime(p)

        with mock_read_from_file({yaml_path: yaml_content}):
            with (
                unittest.mock.patch(
                    "poly.resources.guardrails.os.path.exists", side_effect=exists_gr
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.exists", side_effect=exists_gr
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.isfile", side_effect=isfile_gr
                ),
                unittest.mock.patch(
                    "poly.resources.resource.os.path.getmtime", side_effect=getmtime_gr
                ),
            ):
                discovered = PlatformGuardrail.discover_resources(base_path)
        self.assertEqual(len(discovered), 1)
        self.assertIn("jailbreak_defence", discovered[0])


class CustomGuardrailTests(unittest.TestCase):
    """Tests for the CustomGuardrail resource.

    Custom guardrails share agent_settings/guardrails.yaml with platform guardrails,
    living under an optional ``custom_guardrails`` top-level list.
    """

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    @staticmethod
    def _sample_guardrail() -> CustomGuardrail:
        return CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-no_medical_advice",
            name="No medical advice",
            prompt="Never give medical advice. Offer to transfer the caller to a human instead.",
            action="warn",
        )

    @staticmethod
    def _discover_from_yaml(yaml_content: str) -> list[str]:
        """Run discover_resources against an in-memory agent_settings/guardrails.yaml."""
        yaml_path = os.path.join(".", "agent_settings", "guardrails.yaml")
        with mock_read_from_file({yaml_path: yaml_content}):
            with (
                unittest.mock.patch("poly.resources.guardrails.os.path.exists", return_value=True),
                unittest.mock.patch("poly.resources.resource.os.path.exists", return_value=True),
                unittest.mock.patch("poly.resources.resource.os.path.isfile", return_value=True),
                unittest.mock.patch("poly.resources.resource.os.path.getmtime", return_value=1.0),
            ):
                return CustomGuardrail.discover_resources(".")

    def test_from_projection_parses_all_fields(self):
        """Custom guardrails are keyed by their entity-map id, like topics/entities."""
        projection = {
            "guardrails": {
                "customGuardrails": {
                    "entities": {
                        "CUSTOM_GUARDRAILS-1": {
                            "name": "No medical advice",
                            "prompt": "Never give medical advice.",
                            "action": "warn",
                            "enabled": False,
                        }
                    }
                }
            }
        }
        guardrails = CustomGuardrail.from_projection(projection)
        guardrail = guardrails["CUSTOM_GUARDRAILS-1"]
        self.assertEqual(guardrail.resource_id, "CUSTOM_GUARDRAILS-1")
        self.assertEqual(guardrail.name, "No medical advice")
        self.assertEqual(guardrail.prompt, "Never give medical advice.")
        self.assertEqual(guardrail.action, "warn")
        self.assertFalse(guardrail.enabled)

    def test_from_projection_matches_the_real_account_payload(self):
        """Regression test pinned to an actual observed customGuardrails payload.

        Also includes the 'ids' sibling key the real payload carries alongside
        'entities' — it should be ignored, not treated as an entry.
        """
        projection = {
            "guardrails": {
                "customGuardrails": {
                    "ids": ["5ee46d81-99bc-4fc9-8046-e517948134a4"],
                    "entities": {
                        "5ee46d81-99bc-4fc9-8046-e517948134a4": {
                            "id": "5ee46d81-99bc-4fc9-8046-e517948134a4",
                            "name": "Customer Information",
                            "prompt": (
                                "Triggerswhenever you are about to repeat customer information"
                            ),
                            "action": "Call {{fn:default-function}}",
                            "enabled": True,
                            "references": {
                                "sms": {},
                                "handoff": {},
                                "attributes": {},
                                "globalFunctions": {"default-function": True},
                                "variables": {},
                                "translations": {},
                            },
                            "createdAt": "2026-08-18T14:54:52.431Z",
                            "createdBy": "",
                            "updatedAt": "2026-08-18T14:54:52.431Z",
                            "updatedBy": "",
                        }
                    },
                }
            }
        }
        guardrails = CustomGuardrail.from_projection(projection)
        self.assertEqual(list(guardrails), ["5ee46d81-99bc-4fc9-8046-e517948134a4"])
        guardrail = guardrails["5ee46d81-99bc-4fc9-8046-e517948134a4"]
        self.assertEqual(guardrail.name, "Customer Information")
        self.assertEqual(guardrail.action, "Call {{fn:default-function}}")
        self.assertTrue(guardrail.enabled)

    def test_from_projection_parses_multiple_entities(self):
        """Each key in the entities map becomes its own guardrail resource."""
        projection = {
            "guardrails": {
                "customGuardrails": {
                    "entities": {
                        "CUSTOM_GUARDRAILS-1": {"name": "First"},
                        "CUSTOM_GUARDRAILS-2": {"name": "Second"},
                    }
                }
            }
        }
        guardrails = CustomGuardrail.from_projection(projection)
        self.assertEqual(set(guardrails), {"CUSTOM_GUARDRAILS-1", "CUSTOM_GUARDRAILS-2"})

    def test_from_projection_defaults_missing_fields(self):
        """Fields absent from the projection fall back to empty strings and enabled=True."""
        projection = {"guardrails": {"customGuardrails": {"entities": {"CUSTOM_GUARDRAILS-1": {}}}}}
        guardrail = CustomGuardrail.from_projection(projection)["CUSTOM_GUARDRAILS-1"]
        self.assertEqual(guardrail.name, "")
        self.assertEqual(guardrail.prompt, "")
        self.assertEqual(guardrail.action, "")
        self.assertTrue(guardrail.enabled)

    def test_from_projection_skips_non_object_entries_without_raising(self):
        """A malformed (non-dict) entity value is logged and skipped, not a crash."""
        projection = {
            "guardrails": {
                "customGuardrails": {
                    "entities": {
                        "CUSTOM_GUARDRAILS-BAD": "unexpected-bare-string",
                        "CUSTOM_GUARDRAILS-1": {"name": "Kept"},
                    }
                }
            }
        }
        with self.assertLogs("poly.resources.guardrails", level="WARNING"):
            guardrails = CustomGuardrail.from_projection(projection)
        self.assertEqual(list(guardrails), ["CUSTOM_GUARDRAILS-1"])

    def test_from_projection_empty_projection_yields_no_guardrails(self):
        self.assertEqual(CustomGuardrail.from_projection({}), {})

    def test_to_yaml_dict_from_yaml_dict_roundtrip(self):
        """to_yaml_dict then from_yaml_dict preserves every field."""
        guardrail = self._sample_guardrail()
        yaml_dict = guardrail.to_yaml_dict()
        self.assertEqual(yaml_dict["name"], "No medical advice")
        self.assertEqual(yaml_dict["action"], "warn")
        self.assertTrue(yaml_dict["enabled"])

        restored = CustomGuardrail.from_yaml_dict(
            yaml_dict,
            resource_id="CUSTOM_GUARDRAILS-no_medical_advice",
            name="No medical advice",
        )
        self.assertEqual(restored.name, guardrail.name)
        self.assertEqual(restored.prompt, guardrail.prompt)
        self.assertEqual(restored.action, guardrail.action)
        self.assertEqual(restored.enabled, guardrail.enabled)

    def test_to_pretty_replaces_a_function_id_in_action_with_its_name(self):
        """On pull, the raw ID in 'action' is swapped for the human-readable name."""
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="Escalate",
            prompt="Trigger when the caller asks for a doctor.",
            action="Call {{fn:func-123}}",
        )
        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="escalate",
                resource_type=Function,
                file_path="functions/escalate.py",
                flow_name=None,
                resource_prefix="fn",
            )
        ]
        pretty_content = guardrail.to_pretty(resource_mappings=resource_mappings)
        self.assertIn("{{fn:escalate}}", pretty_content)
        self.assertNotIn("{{fn:func-123}}", pretty_content)

    def test_to_pretty_with_no_resource_mappings_leaves_ids_unchanged(self):
        """With nothing to map against, the action passes through verbatim."""
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="Escalate",
            prompt="Trigger when the caller asks for a doctor.",
            action="Call {{fn:func-123}}",
        )
        pretty_content = guardrail.to_pretty(resource_mappings=[])
        self.assertIn("{{fn:func-123}}", pretty_content)

    def test_to_pretty_leaves_the_prompt_field_untouched(self):
        """Only 'action' carries references, so a reference-shaped token in
        'prompt' keeps its raw ID even when that ID is mapped."""
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="Escalate",
            prompt="This mentions {{fn:func-123}} but it's just prose.",
            action="warn",
        )
        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="escalate",
                resource_type=Function,
                file_path="functions/escalate.py",
                flow_name=None,
                resource_prefix="fn",
            )
        ]
        pretty_content = guardrail.to_pretty(resource_mappings=resource_mappings)
        self.assertIn("{{fn:func-123}} but it's just prose.", pretty_content)

    def test_to_pretty_from_pretty_roundtrip_restores_the_raw_yaml(self):
        """Names written on pull are turned back into IDs on push."""
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="Escalate",
            prompt="Trigger when the caller asks for a doctor.",
            action="Call {{fn:func-123}}",
        )
        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="escalate",
                resource_type=Function,
                file_path="functions/escalate.py",
                flow_name=None,
                resource_prefix="fn",
            )
        ]
        pretty_content = guardrail.to_pretty(resource_mappings=resource_mappings)
        reverted = CustomGuardrail.from_pretty(pretty_content, resource_mappings=resource_mappings)
        self.assertEqual(reverted, guardrail.raw)

    def test_file_path_and_command_type(self):
        """Custom guardrails address a named entry inside the shared guardrails.yaml."""
        guardrail = self._sample_guardrail()
        expected = os.path.join(
            "agent_settings", "guardrails.yaml", "custom_guardrails", "No_medical_advice"
        )
        self.assertEqual(guardrail.file_path, expected)
        self.assertEqual(guardrail.command_type, "custom_guardrail")

    def test_validate_passes_with_no_references(self):
        self.assertIsNone(self._sample_guardrail().validate(resource_mappings=[]))

    def test_validate_missing_name_raises(self):
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1", name="", prompt="A prompt", action="warn"
        )
        with self.assertRaises(ValueError) as cm:
            guardrail.validate(resource_mappings=[])
        self.assertIn("Name is required", str(cm.exception))

    def test_validate_missing_prompt_raises(self):
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1", name="No medical advice", prompt="", action="warn"
        )
        with self.assertRaises(ValueError) as cm:
            guardrail.validate(resource_mappings=[])
        self.assertIn("Prompt is required", str(cm.exception))

    def test_validate_missing_action_raises(self):
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="No medical advice",
            prompt="A prompt",
            action="",
        )
        with self.assertRaises(ValueError) as cm:
            guardrail.validate(resource_mappings=[])
        self.assertIn("Action is required", str(cm.exception))

    def test_validate_passes_with_a_known_function_reference(self):
        """References only ever live in 'action', never 'prompt'."""
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="Escalate",
            prompt="Trigger when the caller asks for a doctor.",
            action="Call {{fn:func-123}}",
        )
        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="escalate",
                resource_type=Function,
                file_path="functions/escalate.py",
                flow_name=None,
                resource_prefix="fn",
            )
        ]
        self.assertIsNone(guardrail.validate(resource_mappings=resource_mappings))

    def test_validate_unknown_function_reference_raises(self):
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="Escalate",
            prompt="Trigger when the caller asks for a doctor.",
            action="Call {{fn:func-missing}}",
        )
        with self.assertRaises(ValueError) as cm:
            guardrail.validate(resource_mappings=[])
        self.assertIn("Invalid references: ['global_functions: func-missing']", str(cm.exception))

    def test_validate_transition_function_reference_type_raises(self):
        """Flow transition functions ({{ft:...}}) are not valid in a guardrail action."""
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="Escalate",
            prompt="Trigger when the caller asks for a doctor.",
            action="Go to {{ft:step-1}}",
        )
        with self.assertRaises(ValueError) as cm:
            guardrail.validate(resource_mappings=[])
        self.assertIn("Invalid reference type: transition_functions", str(cm.exception))

    def test_validate_ignores_reference_syntax_in_the_prompt_field(self):
        """A reference-shaped token in 'prompt' is never scanned — only 'action' is.

        The prompt below embeds a reference to a function that ISN'T in
        resource_mappings; if prompt were scanned this would raise. It doesn't,
        because only 'action' (whose own reference IS mapped) is scanned.
        """
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="Escalate",
            prompt="This mentions {{fn:not-a-real-function}} but it's just prose.",
            action="Call {{fn:func-123}}",
        )
        resource_mappings = [
            ResourceMapping(
                resource_id="func-123",
                resource_name="escalate",
                resource_type=Function,
                file_path="functions/escalate.py",
                flow_name=None,
                resource_prefix="fn",
            )
        ]
        self.assertIsNone(guardrail.validate(resource_mappings=resource_mappings))

    @staticmethod
    def _collection_of(count: int) -> dict[str, CustomGuardrail]:
        """Build a collection of ``count`` distinct, otherwise-valid custom guardrails."""
        return {
            f"guardrail_{i}": CustomGuardrail(
                resource_id=f"CUSTOM_GUARDRAILS-{i}",
                name=f"guardrail_{i}",
                prompt="Never give medical advice.",
                action="warn",
            )
            for i in range(count)
        }

    def test_validate_collection_passes_when_empty(self):
        """A project with no custom guardrails is valid."""
        self.assertIsNone(CustomGuardrail.validate_collection({}))

    def test_validate_collection_passes_with_a_few_guardrails(self):
        """A typical project with a handful of custom guardrails is valid."""
        self.assertIsNone(CustomGuardrail.validate_collection(self._collection_of(3)))

    def test_validate_collection_passes_at_exactly_the_limit(self):
        """Exactly MAX_CUSTOM_GUARDRAILS (20) is allowed — the limit is inclusive."""
        self.assertEqual(MAX_CUSTOM_GUARDRAILS, 20)
        collection = self._collection_of(MAX_CUSTOM_GUARDRAILS)
        self.assertIsNone(CustomGuardrail.validate_collection(collection))

    def test_validate_collection_one_over_the_limit_raises_with_count_and_limit(self):
        """21 custom guardrails is rejected locally, naming both the count and the limit."""
        collection = self._collection_of(MAX_CUSTOM_GUARDRAILS + 1)

        with self.assertRaises(ValueError) as cm:
            CustomGuardrail.validate_collection(collection)
        message = str(cm.exception)
        self.assertIn("Too many custom guardrails (21)", message)
        self.assertIn("Maximum of 20 custom guardrails per project", message)

    def test_build_create_proto_includes_fields_and_references(self):
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="No medical advice",
            prompt="Never give medical advice.",
            action="Call {{fn:func-123}} instead of giving advice.",
            enabled=False,
        )
        proto = guardrail.build_create_proto()
        self.assertEqual(proto.id, "CUSTOM_GUARDRAILS-1")
        self.assertEqual(proto.name, "No medical advice")
        self.assertEqual(proto.prompt, "Never give medical advice.")
        self.assertEqual(proto.action, "Call {{fn:func-123}} instead of giving advice.")
        self.assertFalse(proto.enabled)
        self.assertTrue(proto.references.global_functions["func-123"])

    def test_build_update_proto_includes_fields_and_references(self):
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="No medical advice",
            prompt="Apologise first.",
            action="Use {{tn:TN-greeting}} to apologise first.",
        )
        proto = guardrail.build_update_proto()
        self.assertEqual(proto.id, "CUSTOM_GUARDRAILS-1")
        self.assertEqual(proto.action, "Use {{tn:TN-greeting}} to apologise first.")
        self.assertTrue(proto.enabled)
        self.assertTrue(proto.references.translations["TN-greeting"])

    def test_build_create_proto_includes_a_reference_from_the_action_field(self):
        """Regression test: a reference living only in 'action' is still sent."""
        guardrail = CustomGuardrail(
            resource_id="CUSTOM_GUARDRAILS-1",
            name="Customer Information",
            prompt="Triggers whenever you are about to repeat customer information",
            action="Call {{fn:default-function}}",
        )
        proto = guardrail.build_create_proto()
        self.assertTrue(proto.references.global_functions["default-function"])

    def test_build_delete_proto_only_sets_the_id(self):
        proto = self._sample_guardrail().build_delete_proto()
        self.assertEqual(proto.id, "CUSTOM_GUARDRAILS-no_medical_advice")

    def test_read_local_resource_reads_the_named_entry_from_the_shared_file(self):
        """Reading picks the custom_guardrails entry whose name matches the path segment."""
        base_path = os.path.join(os.path.dirname(__file__), "test_projects", "test_project")
        file_path = os.path.join(
            base_path, "agent_settings", "guardrails.yaml", "custom_guardrails", "No_medical_advice"
        )
        guardrail = CustomGuardrail.read_local_resource(
            file_path=file_path,
            resource_id="CUSTOM_GUARDRAILS-no_medical_advice",
            resource_name="No medical advice",
        )
        self.assertEqual(guardrail.name, "No medical advice")
        self.assertEqual(guardrail.action, "warn")
        self.assertTrue(guardrail.enabled)
        self.assertIn("Never give medical advice", guardrail.prompt)

    def test_discover_resources(self):
        """discover_resources returns one path per custom_guardrails entry in the shared file."""
        base_path = os.path.join(os.path.dirname(__file__), "test_projects", "test_project")
        discovered = CustomGuardrail.discover_resources(base_path)
        self.assertEqual(
            discovered,
            [
                os.path.join(
                    base_path,
                    "agent_settings",
                    "guardrails.yaml",
                    "custom_guardrails",
                    "No_medical_advice",
                )
            ],
        )

    def test_discover_resources_missing_file(self):
        self.assertEqual(CustomGuardrail.discover_resources("/nonexistent"), [])

    def test_discover_resources_file_without_custom_guardrails_section(self):
        """A guardrails.yaml holding only platform guardrails yields no custom guardrails."""
        yaml_content = """platform_guardrails:
- name: jailbreak_defence
  enabled: true
"""
        self.assertEqual(self._discover_from_yaml(yaml_content), [])

    def test_discover_resources_skips_nameless_entries(self):
        """Entries without a name are skipped rather than producing an unnamed path."""
        yaml_content = """custom_guardrails:
- name: No medical advice
  enabled: true
  action: warn
  prompt: Never give medical advice.
- action: warn
  prompt: A guardrail someone forgot to name.
"""
        discovered = self._discover_from_yaml(yaml_content)
        self.assertEqual(len(discovered), 1)
        self.assertIn("No_medical_advice", discovered[0])


class ValidateWebchatSiblingsTests(unittest.TestCase):
    """Tests for validate_webchat_siblings in resource_utils."""

    def _make_mapping(self, resource_type: type) -> ResourceMapping:
        """Create a minimal ResourceMapping with the given resource_type."""
        return ResourceMapping(
            resource_id="fake-id",
            resource_type=resource_type,
            resource_name="fake",
            file_path=None,
            flow_name=None,
            resource_prefix=None,
        )

    def test_all_present_no_error(self):
        """No error when all webchat config types are present."""
        mappings = [
            self._make_mapping(ChatGreeting),
            self._make_mapping(ChatLLMSettings),
            self._make_mapping(ChatSafetyFilters),
            self._make_mapping(ChatStylePrompt),
        ]
        # Should not raise
        resource_utils.validate_webchat_siblings(ChatGreeting, mappings)

    def test_missing_chat_llm_settings_raises(self):
        """The chat language model is one of the webchat config resources that go together."""
        mappings = [
            self._make_mapping(ChatGreeting),
            self._make_mapping(ChatSafetyFilters),
            self._make_mapping(ChatStylePrompt),
        ]
        with self.assertRaisesRegex(ValueError, "ChatLLMSettings"):
            resource_utils.validate_webchat_siblings(ChatGreeting, mappings)

    def test_none_present_no_error(self):
        """No error when resource_mappings is empty."""
        resource_utils.validate_webchat_siblings(ChatGreeting, [])

    def test_resource_mappings_none_no_error(self):
        """No error when resource_mappings is None."""
        resource_utils.validate_webchat_siblings(ChatGreeting, None)

    def test_only_chat_greeting_raises(self):
        """ValueError when only ChatGreeting is present, missing the other two."""
        mappings = [self._make_mapping(ChatGreeting)]
        with self.assertRaises(ValueError) as cm:
            resource_utils.validate_webchat_siblings(ChatGreeting, mappings)
        self.assertIn("ChatSafetyFilters", str(cm.exception))
        self.assertIn("ChatStylePrompt", str(cm.exception))

    def test_only_chat_safety_filters_raises(self):
        """ValueError when only ChatSafetyFilters is present."""
        mappings = [self._make_mapping(ChatSafetyFilters)]
        with self.assertRaises(ValueError) as cm:
            resource_utils.validate_webchat_siblings(ChatSafetyFilters, mappings)
        self.assertIn("ChatGreeting", str(cm.exception))
        self.assertIn("ChatStylePrompt", str(cm.exception))

    def test_only_chat_style_prompt_raises(self):
        """ValueError when only ChatStylePrompt is present."""
        mappings = [self._make_mapping(ChatStylePrompt)]
        with self.assertRaises(ValueError) as cm:
            resource_utils.validate_webchat_siblings(ChatStylePrompt, mappings)
        self.assertIn("ChatGreeting", str(cm.exception))
        self.assertIn("ChatSafetyFilters", str(cm.exception))

    def test_two_of_three_raises_listing_missing_one(self):
        """ValueError listing only the single missing type when two are present."""
        mappings = [
            self._make_mapping(ChatGreeting),
            self._make_mapping(ChatSafetyFilters),
        ]
        with self.assertRaises(ValueError) as cm:
            resource_utils.validate_webchat_siblings(ChatGreeting, mappings)
        msg = str(cm.exception)
        self.assertIn("ChatStylePrompt", msg)
        # The two present types should not appear in the missing list
        self.assertNotIn("ChatGreeting", msg.split("Missing:")[1])
        self.assertNotIn("ChatSafetyFilters", msg.split("Missing:")[1])

    def test_unrelated_mappings_only_raises(self):
        """ValueError when only unrelated types are in mappings (siblings missing)."""
        mappings = [self._make_mapping(Entity)]
        with self.assertRaises(ValueError) as cm:
            resource_utils.validate_webchat_siblings(ChatGreeting, mappings)
        self.assertIn("ChatSafetyFilters", str(cm.exception))
        self.assertIn("ChatStylePrompt", str(cm.exception))


class CheckYamlFieldTypesTest(unittest.TestCase):
    """Tests for the check_yaml_field_types YAML colon-space footgun guard."""

    def test_str_field_with_dict_raises(self):
        """A str field that got a dict (colon-space misparse) should raise."""
        topic = Topic(
            resource_id="TOPIC-1",
            name="test",
            actions={"bad key": "value"},
            content="fine",
            example_queries=[],
        )
        with self.assertRaises(ValueError) as ctx:
            resource_utils.check_yaml_field_types(topic)
        self.assertIn("actions", str(ctx.exception))
        self.assertIn("should be str but got dict", str(ctx.exception))

    def test_list_str_field_with_dict_item_raises(self):
        """A list[str] field containing a dict item should raise."""
        topic = Topic(
            resource_id="TOPIC-1",
            name="test",
            actions="fine",
            content="fine",
            example_queries=["good", {"bad key": "value"}],
        )
        with self.assertRaises(ValueError) as ctx:
            resource_utils.check_yaml_field_types(topic)
        self.assertIn("example_queries[1]", str(ctx.exception))
        self.assertIn("should be str but got dict", str(ctx.exception))

    def test_nested_dataclass_field_checked(self):
        """Nested dataclass str fields should be recursively validated."""
        assertion = TestCaseAssertion(
            resource_id="TC-1",
            name="assertions",
            prompts=["fine", {"the outcome: either": "a specific time"}],
            function_calls=[],
        )
        test_case = TestCase(
            resource_id="TC-1",
            name="test",
            scenario="test scenario",
            channel="chat.polyai",
            language="en-GB",
            assertions=assertion,
            tags=TestCaseTags(resource_id="TC-1", name="tags", tags=[]),
        )
        with self.assertRaises(ValueError) as ctx:
            resource_utils.check_yaml_field_types(test_case)
        self.assertIn("assertions.prompts[1]", str(ctx.exception))

    def test_field_types_are_resolved_once_per_class(self):
        """Type hints are worked out once per class, while values are checked on every call."""
        resource_utils._field_type_hints.cache_clear()
        good = Topic(resource_id="T-1", name="a", actions="x", content="y", example_queries=[])
        bad = Topic(
            resource_id="T-2", name="b", actions={"k": "v"}, content="y", example_queries=[]
        )

        with unittest.mock.patch(
            "typing.get_type_hints", wraps=typing.get_type_hints
        ) as get_type_hints:
            resource_utils.check_yaml_field_types(good)
            with self.assertRaises(ValueError):
                resource_utils.check_yaml_field_types(bad)

        resolved = [c.args[0] for c in get_type_hints.call_args_list]
        self.assertEqual(resolved.count(Topic), 1)

    def test_valid_resource_passes(self):
        """A correctly typed resource should not raise."""
        topic = Topic(
            resource_id="TOPIC-1",
            name="test",
            actions="do something",
            content="some content",
            example_queries=["query 1", "query 2"],
        )
        resource_utils.check_yaml_field_types(topic)

    def test_optional_str_field_none_passes(self):
        """Optional[str] fields with None should not raise."""
        test_case = TestCase(
            resource_id="TC-1",
            name="test",
            scenario="test scenario",
            channel="chat.polyai",
            language="en-GB",
            assertions=TestCaseAssertion(
                resource_id="TC-1", name="assertions", prompts=[], function_calls=[]
            ),
            tags=TestCaseTags(resource_id="TC-1", name="tags", tags=[]),
            variant=None,
        )
        resource_utils.check_yaml_field_types(test_case)

    def test_list_str_field_with_dict_value_raises(self):
        """A list[str] field that got a dict instead of a list should raise."""
        assertion = TestCaseAssertion(
            resource_id="TC-1",
            name="assertions",
            prompts={"assertions": ["It responds with a nice message"]},
            function_calls=[],
        )
        test_case = TestCase(
            resource_id="TC-1",
            name="test",
            scenario="test scenario",
            channel="chat.polyai",
            language="en-GB",
            assertions=assertion,
            tags=TestCaseTags(resource_id="TC-1", name="tags", tags=[]),
        )
        with self.assertRaises(ValueError) as ctx:
            resource_utils.check_yaml_field_types(test_case)
        self.assertIn("assertions.prompts", str(ctx.exception))
        self.assertIn("list of str", str(ctx.exception))

    def test_str_field_with_bool_raises(self):
        """A str field that got a bool (yes/no auto-cast) should raise."""
        topic = Topic(
            resource_id="TOPIC-1",
            name="test",
            actions=True,
            content="fine",
            example_queries=[],
        )
        with self.assertRaises(ValueError) as ctx:
            resource_utils.check_yaml_field_types(topic)
        self.assertIn("actions", str(ctx.exception))
        self.assertIn("bool", str(ctx.exception))

    def test_str_field_with_int_raises(self):
        """A str field that got an int (bare number) should raise."""
        topic = Topic(
            resource_id="TOPIC-1",
            name="test",
            actions=42,
            content="fine",
            example_queries=[],
        )
        with self.assertRaises(ValueError) as ctx:
            resource_utils.check_yaml_field_types(topic)
        self.assertIn("actions", str(ctx.exception))
        self.assertIn("int", str(ctx.exception))

    def test_list_str_field_with_bool_item_raises(self):
        """A list[str] field containing a bool item should raise."""
        topic = Topic(
            resource_id="TOPIC-1",
            name="test",
            actions="fine",
            content="fine",
            example_queries=["good", True],
        )
        with self.assertRaises(ValueError) as ctx:
            resource_utils.check_yaml_field_types(topic)
        self.assertIn("example_queries[1]", str(ctx.exception))
        self.assertIn("bool", str(ctx.exception))

    def test_dict_value_wrong_type_raises(self):
        """A dict[str, str] field with an int value instead of str should raise."""
        translation = Translation(
            resource_id="TN-1",
            name="greeting",
            translations={"en-GB": 1},
        )
        with self.assertRaises(ValueError) as ctx:
            resource_utils.check_yaml_field_types(translation)
        self.assertIn("translations", str(ctx.exception))
        self.assertIn("should be str but got int", str(ctx.exception))

    def test_dict_valid_types_passes(self):
        """A dict[str, str] field with correct types should not raise."""
        translation = Translation(
            resource_id="TN-1",
            name="greeting",
            translations={"en-GB": "Hello", "fr-FR": "Bonjour"},
        )
        resource_utils.check_yaml_field_types(translation)

    def test_int_accepted_for_float_field(self):
        """int values should be accepted where float is expected (YAML parses 500 as int)."""
        self.assertTrue(resource_utils._matches_scalar(42, float))
        self.assertTrue(resource_utils._matches_scalar(3.14, float))

    def test_bool_rejected_for_int_field(self):
        """bool should not pass as int even though bool is a subclass of int in Python."""
        self.assertFalse(resource_utils._matches_scalar(True, int))
        self.assertFalse(resource_utils._matches_scalar(False, int))

    def test_bool_rejected_for_float_field(self):
        """bool should not pass as float either."""
        self.assertFalse(resource_utils._matches_scalar(True, float))
        self.assertFalse(resource_utils._matches_scalar(False, float))

    def test_none_on_optional_field_passes(self):
        """None in an Optional[str] field should not raise."""
        test_case = TestCase(
            resource_id="TC-1",
            name="test",
            scenario="test scenario",
            channel="chat.polyai",
            language="en-GB",
            assertions=TestCaseAssertion(
                resource_id="TC-1", name="assertions", prompts=[], function_calls=[]
            ),
            tags=TestCaseTags(resource_id="TC-1", name="tags", tags=[]),
            variant=None,
        )
        resource_utils.check_yaml_field_types(test_case)


class DocumentTests(unittest.TestCase):
    """Tests for the Document resource."""

    def test_file_path(self):
        doc = Document(resource_id="test.md", name="test", path="test.md", contents="hello")
        self.assertEqual(doc.file_path, os.path.join("context", "test.md"))

    def test_raw(self):
        doc = Document(resource_id="test.md", name="test", path="test.md", contents="some content")
        self.assertEqual(doc.raw, "some content")

    def test_make_pretty_from_pretty_passthrough(self):
        content = "# Title\nSome markdown content"
        self.assertEqual(Document.make_pretty(content), content)
        self.assertEqual(Document.from_pretty(content), content)

    def _document(self, path: str = "notes.md", contents: str = "hello") -> Document:
        return Document(resource_id=path, name="notes", path=path, contents=contents)

    def test_validate_accepts_allowed_file_names(self):
        for path in ("notes.md", "CONTEXT.MD", "_draft-2.v1.md", ".hidden.md", "flows/FLOW_1.MD"):
            with self.subTest(path=path):
                self._document(path=path).validate()

    def test_validate_rejects_file_names_agent_studio_does_not_allow(self):
        cases = {
            "my notes.md": "contains invalid characters",
            "café.md": "contains invalid characters",
            "/notes.md": "contains invalid characters",
            "notes..md": "must not contain '..'",
        }
        for path, message in cases.items():
            with self.subTest(path=path):
                with self.assertRaises(ValueError) as cm:
                    self._document(path=path).validate()
                self.assertIn(message, str(cm.exception))

    def test_validate_accepts_content_at_the_size_limit(self):
        self._document(contents="a" * 262_144).validate()

    def test_validate_rejects_content_over_the_size_limit(self):
        """The limit is on UTF-8 bytes, so fewer characters can still be too many bytes."""
        for contents in ("a" * 262_145, "é" * 131_073):
            with self.subTest(characters=len(contents)):
                with self.assertRaises(ValueError) as cm:
                    self._document(contents=contents).validate()
                self.assertIn("over the limit of 262144 bytes", str(cm.exception))

    def _documents(self, count: int) -> dict[str, Document]:
        return {f"doc_{i}.md": self._document(path=f"doc_{i}.md") for i in range(count)}

    def test_validate_collection_accepts_fifty_documents(self):
        Document.validate_collection(self._documents(50))

    def test_validate_collection_rejects_more_than_fifty_documents(self):
        with self.assertRaises(ValueError) as cm:
            Document.validate_collection(self._documents(51))
        self.assertIn("at most 50 context documents, found 51", str(cm.exception))

    def test_read_local_resource(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            context_dir = os.path.join(tmpdir, "context")
            os.makedirs(context_dir)
            file_path = os.path.join(context_dir, "doc.md")
            with open(file_path, "w") as f:
                f.write("file contents\n")

            doc = Document.read_local_resource(
                file_path=file_path,
                resource_id="doc.md",
                resource_name="doc",
            )
            self.assertEqual(doc.resource_id, "doc.md")
            self.assertEqual(doc.name, "doc")
            self.assertEqual(doc.path, "doc.md")
            self.assertEqual(doc.contents, "file contents\n")

    def test_save_and_read_round_trip(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            doc = Document(
                resource_id="round_trip.md",
                name="round_trip",
                path="round_trip.md",
                contents="round trip content\n",
            )
            doc.save(tmpdir)

            file_path = os.path.join(tmpdir, "context", "round_trip.md")
            self.assertTrue(os.path.exists(file_path))

            restored = Document.read_local_resource(
                file_path=file_path,
                resource_id="round_trip.md",
                resource_name="round_trip",
            )
            self.assertEqual(restored.contents, doc.contents)
            self.assertEqual(restored.path, doc.path)

    def test_discover_resources(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            context_dir = os.path.join(tmpdir, "context")
            os.makedirs(context_dir)
            with open(os.path.join(context_dir, "doc1.md"), "w") as f:
                f.write("doc1")
            with open(os.path.join(context_dir, "doc2.md"), "w") as f:
                f.write("doc2")
            with open(os.path.join(context_dir, "not_markdown.txt"), "w") as f:
                f.write("skip me")

            discovered = Document.discover_resources(tmpdir)
            self.assertCountEqual(
                discovered,
                [
                    os.path.join(context_dir, "doc1.md"),
                    os.path.join(context_dir, "doc2.md"),
                ],
            )

    def test_discover_resources_no_context_dir(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            discovered = Document.discover_resources(tmpdir)
            self.assertEqual(discovered, [])

    def test_path_case_preserved(self):
        """Document paths are stored as given, not forced to a fixed case."""
        doc_lower = Document(resource_id="ctx.md", name="ctx", path="context.md", contents="hello")
        doc_mixed = Document(resource_id="ctx.md", name="ctx", path="Context.Md", contents="hello")
        self.assertEqual(doc_lower.path, "context.md")
        self.assertEqual(doc_mixed.path, "Context.Md")

    def test_validate_allows_non_context_paths_in_any_case(self):
        doc = Document(resource_id="notes.md", name="notes", path="Notes.Md", contents="hello")
        doc.validate()

    def test_validate_allows_exact_case_platform_context_file(self):
        doc = Document(resource_id="ctx.md", name="ctx", path="CONTEXT.MD", contents="hello")
        doc.validate()

    def test_validate_rejects_wrong_case_platform_context_file(self):
        doc = Document(resource_id="ctx.md", name="ctx", path="context.md", contents="hello")
        with self.assertRaises(ValueError):
            doc.validate()


class DocumentFromProjection(unittest.TestCase):
    """Tests for Document.from_projection."""

    def test_parses_document_fields(self):
        """Verify document name, path, and contents are parsed correctly."""
        projection = {
            "documents": {
                "documents": {
                    "entities": {
                        "DOC-1": {
                            "path": "faq.md",
                            "content": "Frequently asked questions",
                        }
                    }
                }
            }
        }
        documents = Document.from_projection(projection)
        self.assertEqual(list(documents), ["DOC-1"])
        document = documents["DOC-1"]
        self.assertIsInstance(document, Document)
        self.assertEqual(document.name, "faq")
        self.assertEqual(document.contents, "Frequently asked questions")

    def test_skips_all_documents_when_any_is_unreadable(self):
        """A document missing 'content' means the user lacks read permission.

        Auth filtering is per-slice, so one unreadable document means the whole
        slice was filtered and none of it is represented locally - a partially
        populated context/ directory would be worse than an absent one.
        """
        projection = {
            "documents": {
                "documents": {
                    "entities": {
                        "DOC-1": {"path": "unreadable.md"},
                        "DOC-2": {"path": "readable.md", "content": "visible"},
                    }
                }
            }
        }
        self.assertEqual(Document.from_projection(projection), {})

    def test_keeps_document_with_empty_content(self):
        """An empty 'content' is a readable but empty document, not a permission failure."""
        projection = {
            "documents": {"documents": {"entities": {"DOC-1": {"path": "empty.md", "content": ""}}}}
        }
        documents = Document.from_projection(projection)
        self.assertEqual(list(documents), ["DOC-1"])
        self.assertEqual(documents["DOC-1"].contents, "")

    def test_empty_projection_yields_no_documents(self):
        """An empty projection should return an empty dict."""
        self.assertEqual(Document.from_projection({}), {})


class TopicFromProjection(unittest.TestCase):
    """Tests for Topic.from_projection."""

    def test_parses_topic_fields_and_example_queries(self):
        """Verify topic name, content, and example queries are parsed correctly."""
        projection = {
            "knowledgeBase": {
                "topics": {
                    "entities": {
                        "TOPIC-1": {
                            "name": "Opening Hours",
                            "actions": "Answer politely",
                            "content": "We open at 9am",
                            "exampleQueries": [
                                {"query": "when do you open"},
                                {"noquery": "x"},
                            ],
                            "isActive": True,
                        }
                    }
                }
            }
        }
        topics = Topic.from_projection(projection)
        self.assertEqual(list(topics), ["TOPIC-1"])
        topic = topics["TOPIC-1"]
        self.assertIsInstance(topic, Topic)
        self.assertEqual(topic.name, "Opening Hours")
        self.assertEqual(topic.content, "We open at 9am")
        self.assertEqual(topic.example_queries, ["when do you open"])

    def test_empty_projection_yields_no_topics(self):
        """An empty projection should return an empty dict."""
        self.assertEqual(Topic.from_projection({}), {})

    def test_parses_tags(self):
        """Tags on the projection are read onto the topic, and a topic without them has none."""
        projection = {
            "knowledgeBase": {
                "topics": {
                    "entities": {
                        "TOPIC-1": {
                            "name": "Tagged",
                            "actions": "",
                            "content": "Tagged content",
                            "tags": ["billing", "refunds"],
                        },
                        "TOPIC-2": {"name": "Untagged", "actions": "", "content": "Untagged"},
                    }
                }
            }
        }

        topics = Topic.from_projection(projection)

        self.assertEqual(topics["TOPIC-1"].tags, ["billing", "refunds"])
        self.assertEqual(topics["TOPIC-2"].tags, [])


def _topic(tags: list[str] = None) -> Topic:
    """Return a topic with no references, so only its tags can fail validation."""
    return Topic(
        resource_id="TOPIC-1",
        name="Opening Hours",
        actions="Tell the user the opening hours.",
        content="We open at 9am.",
        example_queries=["When do you open?"],
        tags=tags,
    )


class TopicTagsTests(unittest.TestCase):
    """Tests for reading, writing and pushing topic tags."""

    TOPIC_FILE = """name: Opening Hours
enabled: true
{tags}actions: Tell the user the opening hours.
content: We open at 9am.
example_queries:
- When do you open?
"""

    def _read(self, tags_yaml: str = "") -> Topic:
        with mock_read_from_file(self.TOPIC_FILE.format(tags=tags_yaml)):
            return Topic.read_local_resource(
                file_path="topics/opening_hours.yaml",
                resource_id="TOPIC-1",
                resource_name="Opening Hours",
                resource_mappings=[],
            )

    def test_tags_are_written_after_enabled(self):
        """Tags sit near the top of the file, above the long actions and content."""
        raw = _topic(tags=["billing", "refunds"]).raw

        self.assertEqual(raw, self.TOPIC_FILE.format(tags="tags:\n- billing\n- refunds\n"))

    def test_untagged_topic_has_no_tags_key(self):
        """Untagged topic files are unchanged, so pulling adds no tags: [] anywhere."""
        raw = _topic().raw

        self.assertEqual(raw, self.TOPIC_FILE.format(tags=""))

    def test_reads_tags_from_file(self):
        topic = self._read("tags:\n- billing\n")

        self.assertEqual(topic.tags, ["billing"])

    def test_missing_tags_key_means_no_tags(self):
        topic = self._read()

        self.assertEqual(topic.tags, [])

    def test_empty_tags_value_means_no_tags(self):
        for tags_yaml in ("tags: []\n", "tags:\n"):
            with self.subTest(tags_yaml=tags_yaml):
                self.assertEqual(self._read(tags_yaml).tags, [])

    def test_tags_that_are_not_a_list_fail_to_read(self):
        """A malformed tags value is an error rather than being silently dropped."""
        with self.assertRaises(ValueError) as cm:
            self._read("tags: billing\n")

        self.assertIn("'tags' should be a list of str", str(cm.exception))

    def test_valid_tags_pass_validation(self):
        """Long tags pass: imported topics can have tags longer than the Dialog Studio input allows."""
        tags = ["billing", "can I send you the directions?"]

        self.assertIsNone(_topic(tags=tags).validate(resource_mappings=[]))

    def test_empty_tag_fails_validation(self):
        with self.assertRaises(ValueError) as cm:
            _topic(tags=["billing", " "]).validate(resource_mappings=[])

        self.assertIn("Tags must not be empty", str(cm.exception))

    def test_tags_are_stripped_when_read(self):
        topic = self._read("tags:\n- ' billing '\n- refunds\n")

        self.assertEqual(topic.tags, ["billing", "refunds"])

    def test_tags_equal_once_stripped_are_duplicates(self):
        topic = self._read("tags:\n- billing\n- ' billing '\n")

        with self.assertRaises(ValueError) as cm:
            topic.validate(resource_mappings=[])

        self.assertIn("Duplicate tags: ['billing']", str(cm.exception))

    def test_duplicate_tags_fail_validation(self):
        """Tags are case-sensitive in Dialog Studio, so only exact repeats are duplicates."""
        _topic(tags=["billing", "Billing"]).validate(resource_mappings=[])

        with self.assertRaises(ValueError) as cm:
            _topic(tags=["billing", "refunds", "billing"]).validate(resource_mappings=[])

        self.assertIn("Duplicate tags: ['billing']", str(cm.exception))

    def test_create_proto_carries_tags(self):
        proto = _topic(tags=["billing", "refunds"]).build_create_proto()

        self.assertEqual(list(proto.tags), ["billing", "refunds"])

    def test_new_topic_has_no_tags_subresource(self):
        """A new topic's tags go out on create_topic, not as a separate command."""
        self.assertEqual(
            _topic(tags=["billing"]).get_new_updated_deleted_subresources(old_resource=None),
            ([], [], []),
        )

    def test_unchanged_tags_have_no_subresource_change(self):
        topic = _topic(tags=["billing"])

        self.assertEqual(
            topic.get_new_updated_deleted_subresources(old_resource=_topic(tags=["billing"])),
            ([], [], []),
        )

    def test_changed_tags_are_set_with_set_topic_tags(self):
        topic = _topic(tags=["refunds", "billing"])

        new, updated, deleted = topic.get_new_updated_deleted_subresources(
            old_resource=_topic(tags=["billing"])
        )

        self.assertEqual((new, deleted), ([], []))
        self.assertEqual(updated, [TopicTags(resource_id="TOPIC-1", name="tags", tags=topic.tags)])
        self.assertEqual(updated[0].update_command_type, "set_topic_tags")
        proto = updated[0].build_update_proto()
        self.assertEqual(proto.id, "TOPIC-1")
        self.assertEqual(list(proto.tags), ["refunds", "billing"])

    def test_clearing_tags_sets_an_empty_list(self):
        _, updated, _ = _topic(tags=[]).get_new_updated_deleted_subresources(
            old_resource=_topic(tags=["billing"])
        )

        self.assertEqual(updated, [TopicTags(resource_id="TOPIC-1", name="tags", tags=[])])

    def test_topic_tags_are_only_ever_set(self):
        """Tags are created with their topic and cleared with an empty list."""
        tags = TopicTags(resource_id="TOPIC-1", name="tags", tags=["billing"])

        self.assertEqual(tags.command_type, "topic_tags")
        with self.assertRaises(NotImplementedError):
            tags.build_create_proto()
        with self.assertRaises(NotImplementedError):
            tags.build_delete_proto()

    def test_child_topic_file_with_tags_is_rejected(self):
        """Child topics can't have tags, so a tags key is an error rather than dropped."""
        yaml_dict = {"name": "Opening Hours", "content": "We open at 10am.", "tags": ["billing"]}

        with self.assertRaises(ValueError) as cm:
            ChildTopic.from_yaml_dict(yaml_dict, resource_id="TOPIC-child", name="Opening Hours")

        self.assertIn("Child topic 'Opening Hours' has tags", str(cm.exception))

    def test_child_topic_file_with_empty_tags_is_accepted(self):
        yaml_dict = {"name": "Opening Hours", "content": "We open at 10am.", "tags": []}

        child_topic = ChildTopic.from_yaml_dict(
            yaml_dict, resource_id="TOPIC-child", name="Opening Hours"
        )

        self.assertEqual(child_topic.tags, [])

    def test_child_topics_have_no_tags(self):
        """The platform cannot set tags on a child topic, so child topic files never get them."""
        child_topic = ChildTopic(
            resource_id="TOPIC-child",
            name="Opening Hours",
            variant_id="VARIANT-1",
            variant_name="Variant 1",
            actions="",
            content="We open at 10am.",
            example_queries=[],
        )

        self.assertEqual(child_topic.tags, [])
        self.assertNotIn("tags", child_topic.to_yaml_dict())
        self.assertEqual(list(child_topic.build_create_proto().tags), [])


class ChildTopicFromProjection(unittest.TestCase):
    """Tests for ChildTopic.from_projection."""

    def test_parses_child_topic_and_resolves_variant_name(self):
        """A child topic is keyed by its own topic ID and carries the variant's real name."""
        projection = {
            "variantManagement": {
                "variants": {"entities": {"VARIANT-es": {"name": "Spanish"}}},
            },
            "childOverwrites": {
                "knowledgeBase": {
                    "topics": {
                        "entities": {
                            "TOPIC-es-1": {
                                "name": "Opening Hours",
                                "variantId": "VARIANT-es",
                                "actions": "Responde en español",
                                "content": "Abrimos a las 9",
                                "exampleQueries": [
                                    {"query": "¿a qué hora abren?"},
                                    {"noquery": "ignored"},
                                ],
                                "isActive": True,
                            }
                        }
                    }
                }
            },
        }

        child_topics = ChildTopic.from_projection(projection)

        self.assertEqual(list(child_topics), ["TOPIC-es-1"])
        child_topic = child_topics["TOPIC-es-1"]
        self.assertEqual(child_topic.resource_id, "TOPIC-es-1")
        self.assertEqual(child_topic.name, "Opening Hours")
        self.assertEqual(child_topic.variant_id, "VARIANT-es")
        self.assertEqual(child_topic.variant_name, "Spanish")
        self.assertEqual(child_topic.content, "Abrimos a las 9")
        self.assertEqual(child_topic.example_queries, ["¿a qué hora abren?"])
        self.assertTrue(child_topic.enabled)

    def test_skips_child_topic_with_unknown_variant(self):
        """A child topic pointing at a variant that no longer exists is skipped."""
        projection = {
            "variantManagement": {
                "variants": {"entities": {"VARIANT-es": {"name": "Spanish"}}},
            },
            "childOverwrites": {
                "knowledgeBase": {
                    "topics": {
                        "entities": {
                            "TOPIC-es-1": {
                                "name": "Opening Hours",
                                "variantId": "VARIANT-deleted",
                                "actions": "",
                                "content": "",
                            }
                        }
                    }
                }
            },
        }

        self.assertEqual(ChildTopic.from_projection(projection), {})

    def test_skips_child_topic_with_missing_variant_id(self):
        """A child topic with no variantId cannot be placed in a variant folder, so is skipped."""
        projection = {
            "variantManagement": {
                "variants": {"entities": {"VARIANT-es": {"name": "Spanish"}}},
            },
            "childOverwrites": {
                "knowledgeBase": {
                    "topics": {
                        "entities": {
                            "TOPIC-es-1": {"name": "Opening Hours", "actions": "", "content": ""}
                        }
                    }
                }
            },
        }

        self.assertEqual(ChildTopic.from_projection(projection), {})

    def test_empty_projection_yields_no_child_topics(self):
        """An empty projection should return an empty dict."""
        self.assertEqual(ChildTopic.from_projection({}), {})


class FunctionFromProjection(unittest.TestCase):
    """Tests for Function.from_projection."""

    def test_reads_special_flow_and_regular_functions(self):
        """Verify special, transition, and global functions are all parsed."""
        projection = {
            "specialFunctions": {
                "startFunction": {
                    "id": "FN-START",
                    "name": "start",
                    "description": "greeting",
                    "code": "pass",
                },
                "archivedFunction": {
                    "id": "FN-OLD",
                    "name": "old",
                    "description": "",
                    "code": "",
                    "archived": True,
                },
            },
            "flows": {
                "flows": {
                    "entities": {
                        "FLOW-1": {
                            "name": "Booking",
                            "transitionFunctions": {
                                "entities": {
                                    "FN-T": {
                                        "name": "transition",
                                        "description": "moves on",
                                        "code": "pass",
                                    }
                                }
                            },
                        }
                    }
                }
            },
            "functions": {
                "functions": {
                    "entities": {
                        "FN-G": {
                            "name": "lookup",
                            "description": "global fn",
                            "code": "pass",
                            "parameters": {
                                "entities": {
                                    "p1": {
                                        "id": "p1",
                                        "name": "arg",
                                        "type": "string",
                                    }
                                }
                            },
                        }
                    }
                }
            },
        }
        functions = Function.from_projection(projection)
        self.assertEqual(set(functions), {"FN-START", "FN-T", "FN-G"})
        self.assertEqual(functions["FN-START"].function_type, FunctionType.START)
        self.assertEqual(functions["FN-T"].function_type, FunctionType.TRANSITION)
        self.assertEqual(functions["FN-T"].flow_id, "FLOW-1")
        self.assertEqual(functions["FN-G"].function_type, FunctionType.GLOBAL)
        self.assertEqual(functions["FN-G"].parameters[0].name, "arg")
        self.assertIsInstance(functions["FN-G"], Function)


class EntityFromProjection(unittest.TestCase):
    """Tests for Entity.from_projection."""

    def test_parses_entity_fields(self):
        """Verify entity name, description, type, and config are parsed."""
        projection = {
            "entities": {
                "entities": {
                    "entities": {
                        "ENT-1": {
                            "name": "colour",
                            "description": "a colour",
                            "type": "enum",
                            "config": {"value": {"values": ["red", "blue"]}},
                        }
                    }
                }
            }
        }
        entities = Entity.from_projection(projection)
        self.assertEqual(list(entities), ["ENT-1"])
        self.assertIsInstance(entities["ENT-1"], Entity)
        self.assertEqual(entities["ENT-1"].name, "colour")

    def test_empty_projection_yields_no_entities(self):
        """An empty projection should return an empty dict."""
        self.assertEqual(Entity.from_projection({}), {})


class FlowConfigFromProjection(unittest.TestCase):
    """Tests for FlowConfig.from_projection."""

    def test_parses_flow_config_fields(self):
        """Verify flow name, description, and start_step are parsed."""
        projection = {
            "flows": {
                "flows": {
                    "entities": {
                        "FLOW-1": {
                            "name": "Booking",
                            "description": "Handles bookings",
                            "startStepId": "STEP-A",
                            "steps": {"entities": {}},
                        }
                    }
                }
            }
        }
        configs = FlowConfig.from_projection(projection)
        self.assertEqual(list(configs), ["FLOW-1"])
        self.assertIsInstance(configs["FLOW-1"], FlowConfig)
        self.assertEqual(configs["FLOW-1"].name, "Booking")
        self.assertEqual(configs["FLOW-1"].description, "Handles bookings")
        self.assertEqual(configs["FLOW-1"].start_step, "STEP-A")

    def test_empty_projection_yields_no_flow_configs(self):
        """An empty projection should return an empty dict."""
        self.assertEqual(FlowConfig.from_projection({}), {})


class FlowStepFromProjection(unittest.TestCase):
    """Tests for FlowStep.from_projection."""

    def test_parses_non_function_step(self):
        """Verify a default_step is parsed with the correct key format."""
        projection = {
            "flows": {
                "flows": {
                    "entities": {
                        "FLOW-1": {
                            "name": "Booking",
                            "steps": {
                                "entities": {
                                    "STEP-A": {
                                        "name": "greet",
                                        "type": "default_step",
                                        "prompt": "Hello!",
                                        "conditions": [],
                                    }
                                }
                            },
                        }
                    }
                }
            }
        }
        steps = FlowStep.from_projection(projection)
        # Key format is {flow_id}_{step_id}
        expected_key = "FLOW-1_STEP-A"
        self.assertEqual(list(steps), [expected_key])
        step = steps[expected_key]
        self.assertIsInstance(step, FlowStep)
        self.assertEqual(step.name, "greet")
        self.assertEqual(step.flow_id, "FLOW-1")
        self.assertEqual(step.flow_name, "Booking")
        self.assertEqual(step.prompt, "Hello!")

    def test_prompt_whitespace_is_stripped_on_every_path(self):
        """Surrounding prompt whitespace must not affect equality — YAML reads
        strip, so projection reads must too."""
        projection = {
            "flows": {
                "flows": {
                    "entities": {
                        "FLOW-1": {
                            "name": "Booking",
                            "steps": {
                                "entities": {
                                    "STEP-A": {
                                        "name": "greet",
                                        "type": "default_step",
                                        "prompt": "  Hello!\n",
                                        "conditions": [],
                                    }
                                }
                            },
                        }
                    }
                }
            }
        }
        step = FlowStep.from_projection(projection)["FLOW-1_STEP-A"]
        self.assertEqual(step.prompt, "Hello!")

    def test_skips_function_steps(self):
        """function_step type entries should be excluded from FlowStep parsing."""
        projection = {
            "flows": {
                "flows": {
                    "entities": {
                        "FLOW-1": {
                            "name": "Booking",
                            "steps": {
                                "entities": {
                                    "STEP-F": {
                                        "name": "fn_step",
                                        "type": "function_step",
                                        "function": {"code": "pass"},
                                    }
                                }
                            },
                        }
                    }
                }
            }
        }
        steps = FlowStep.from_projection(projection)
        self.assertEqual(steps, {})

    def test_empty_projection_yields_no_flow_steps(self):
        """An empty projection should return an empty dict."""
        self.assertEqual(FlowStep.from_projection({}), {})


class FlowSettingsFromProjectionTest(unittest.TestCase):
    """Tests for FlowSettings.from_projection.

    Projections are camelCase and the nested settings block is authoritative.
    """

    STEP_ID = "STEP-A"
    FLOW_ID = "FLOW-1"

    def _parse(self, step: dict) -> FlowSettings:
        return FlowSettings.from_projection(step, step_id=self.STEP_ID, flow_id=self.FLOW_ID)

    def test_parses_camel_case_sections(self):
        settings = self._parse(
            {
                "settings": {
                    "asrBiasing": {
                        "isEnabled": True,
                        "nameSpelling": True,
                        "partySize": True,
                        "customKeywords": ["acme"],
                    },
                    "dtmf": {"isEnabled": True, "maxDigits": 4, "endKey": "#"},
                    "bargeIn": {"isEnabled": True},
                }
            }
        )

        self.assertTrue(settings.asr_biasing.is_enabled)
        self.assertTrue(settings.asr_biasing.name_spelling)
        self.assertTrue(settings.asr_biasing.party_size)
        self.assertEqual(settings.asr_biasing.custom_keywords, ["acme"])
        self.assertEqual(settings.dtmf.max_digits, 4)
        self.assertTrue(settings.barge_in.is_enabled)

    def test_parses_asr_vad_and_llm_sections(self):
        settings = self._parse(
            {
                "settings": {
                    "asr": {"provider": "prov", "model": "mod"},
                    "vad": {
                        "provider": "prov",
                        "vadStart": 1.5,
                        "vadEnd": 2.5,
                        "speechThreshold": 0.3,
                        "silenceThreshold": 0.7,
                    },
                    "llm": {"providerModelId": "polywhirl-3-5", "reasoningEffort": 3},
                }
            }
        )

        self.assertEqual(settings.asr.model, "mod")
        self.assertEqual(settings.vad.vad_start, 1.5)
        self.assertEqual(settings.vad.silence_threshold, 0.7)
        self.assertEqual(settings.llm.provider_model_id, "polywhirl-3-5")

    def test_reasoning_effort_int_maps_to_enum(self):
        """The projection sends the proto enum's ordinal, not its string value."""
        for ordinal, expected in [
            (0, ReasoningEffort.UNSPECIFIED),
            (1, ReasoningEffort.MINIMAL),
            (2, ReasoningEffort.LOW),
            (3, ReasoningEffort.MEDIUM),
            (4, ReasoningEffort.HIGH),
            (5, ReasoningEffort.AUTO),
        ]:
            with self.subTest(ordinal):
                settings = self._parse(
                    {"settings": {"llm": {"providerModelId": "m", "reasoningEffort": ordinal}}}
                )
                self.assertEqual(settings.llm.reasoning_effort, expected)

    def test_legacy_top_level_config_is_ignored(self):
        """The backend keeps emitting asrBiasing/dtmfConfig even once settings are cleared.

        Reading them back would resurrect config the user removed, so a cleared
        section must stay cleared.
        """
        settings = self._parse(
            {
                "asrBiasing": {"isEnabled": True, "alphanumeric": True},
                "dtmfConfig": {"isEnabled": True, "maxDigits": 9},
                "settings": {"llm": {"providerModelId": "m", "reasoningEffort": 1}},
            }
        )

        self.assertFalse(settings.asr_biasing.is_enabled)
        self.assertFalse(settings.dtmf.is_enabled)
        self.assertEqual(settings.llm.provider_model_id, "m")

    def test_legacy_top_level_config_is_read_when_there_is_no_settings_block(self):
        """A step untouched since before per-step settings shipped has config only
        at the top level, and must still be migrated."""
        settings = self._parse(
            {
                "asrBiasing": {"isEnabled": True, "alphanumeric": True},
                "dtmfConfig": {"isEnabled": True, "maxDigits": 9},
            }
        )

        self.assertTrue(settings.asr_biasing.is_enabled)
        self.assertTrue(settings.asr_biasing.alphanumeric)
        self.assertEqual(settings.dtmf.max_digits, 9)

    def test_missing_settings_yields_empty_settings_not_none(self):
        """FlowStep.settings is never None, so diffing never has to special-case it."""
        settings = self._parse({})

        self.assertIsInstance(settings, FlowSettings)
        self.assertEqual(settings.to_yaml_dict(), {})
        self.assertEqual(settings.step_id, self.STEP_ID)
        self.assertEqual(settings.flow_id, self.FLOW_ID)


class FlowSettingsEqualityTest(unittest.TestCase):
    """Disabled asr_biasing/dtmf residuals must not affect equality.

    YAML drops disabled sections entirely, so their residual values can never
    round-trip through disk — a projection read carrying residuals must still
    compare equal to a disk read of identical content.
    """

    STEP_ID = "step-1"
    FLOW_ID = "FLOW-abc"

    def _settings(self, **kwargs) -> FlowSettings:
        return FlowSettings(step_id=self.STEP_ID, flow_id=self.FLOW_ID, **kwargs)

    def test_disabled_dtmf_residuals_are_normalised(self):
        with_residuals = self._settings(
            dtmf=DTMFConfig(
                is_enabled=False,
                inter_digit_timeout=3,
                end_key="",
                collect_while_agent_speaking=True,
                is_pii=True,
                max_digits=1,
            )
        )
        self.assertEqual(with_residuals, self._settings())
        self.assertEqual(with_residuals.dtmf, DTMFConfig())

    def test_disabled_asr_biasing_residuals_are_normalised(self):
        with_residuals = self._settings(
            asr_biasing=ASRBiasing(is_enabled=False, precise_date=True, custom_keywords=["acme"])
        )
        self.assertEqual(with_residuals, self._settings())
        self.assertEqual(with_residuals.asr_biasing, ASRBiasing())

    def test_enabled_sections_still_compare_by_value(self):
        enabled = self._settings(dtmf=DTMFConfig(is_enabled=True, inter_digit_timeout=3))
        self.assertNotEqual(enabled, self._settings())
        self.assertNotEqual(
            enabled, self._settings(dtmf=DTMFConfig(is_enabled=True, inter_digit_timeout=5))
        )
        self.assertEqual(
            enabled, self._settings(dtmf=DTMFConfig(is_enabled=True, inter_digit_timeout=3))
        )

    def test_enabling_or_disabling_is_still_a_change(self):
        self.assertNotEqual(
            self._settings(dtmf=DTMFConfig(is_enabled=True)),
            self._settings(dtmf=DTMFConfig(is_enabled=False)),
        )
        self.assertNotEqual(
            self._settings(asr_biasing=ASRBiasing(is_enabled=True)),
            self._settings(),
        )


class FlowSettingsSerializationTest(unittest.TestCase):
    """Tests for FlowSettings YAML round-tripping and proto building."""

    STEP_ID = "step-1"
    FLOW_ID = "FLOW-abc"

    def _settings(self, **kwargs) -> FlowSettings:
        return FlowSettings(step_id=self.STEP_ID, flow_id=self.FLOW_ID, **kwargs)

    def test_round_trips_every_section(self):
        settings = self._settings(
            asr_biasing=ASRBiasing(is_enabled=True, custom_keywords=["acme"], numeric=True),
            dtmf=DTMFConfig(is_enabled=True, max_digits=4),
            asr=ASRConfig(provider="prov", model="mod"),
            vad=VADConfig(
                provider="prov",
                vad_start=1.5,
                vad_end=2.5,
                speech_threshold=0.3,
                silence_threshold=0.7,
            ),
            barge_in=BargeInConfig(is_enabled=True),
            llm=LLMConfig(provider_model_id="mod-1", reasoning_effort=ReasoningEffort.HIGH),
        )

        restored = FlowSettings.from_yaml_dict(
            settings.to_yaml_dict(), step_id=self.STEP_ID, flow_id=self.FLOW_ID
        )

        self.assertEqual(restored.to_yaml_dict(), settings.to_yaml_dict())
        self.assertEqual(restored.asr_biasing.custom_keywords, ["acme"])
        self.assertEqual(restored.dtmf.max_digits, 4)
        self.assertEqual(restored.asr.model, "mod")
        self.assertEqual(restored.vad.vad_end, 2.5)
        self.assertTrue(restored.barge_in.is_enabled)
        self.assertEqual(restored.llm.reasoning_effort, ReasoningEffort.HIGH)

    def test_dtmf_uses_legacy_yaml_key(self):
        """The YAML key stays dtmf_config so existing step files keep working."""
        settings = self._settings(dtmf=DTMFConfig(is_enabled=True, max_digits=2))

        yaml_dict = settings.to_yaml_dict()
        self.assertIn("dtmf_config", yaml_dict)
        self.assertNotIn("dtmf", yaml_dict)
        self.assertEqual(
            FlowSettings.from_yaml_dict(
                yaml_dict, step_id=self.STEP_ID, flow_id=self.FLOW_ID
            ).dtmf.max_digits,
            2,
        )

    def test_disabled_asr_biasing_and_dtmf_are_omitted(self):
        """Disabled is represented as absent for the sections that deep-merge."""
        settings = self._settings(
            asr_biasing=ASRBiasing(is_enabled=False, custom_keywords=["acme"]),
            dtmf=DTMFConfig(is_enabled=False),
        )

        self.assertEqual(settings.to_yaml_dict(), {})

    def test_disabled_barge_in_is_kept(self):
        """barge_in is clearable, so an explicit disable must be distinguishable
        from no override at all."""
        settings = self._settings(barge_in=BargeInConfig(is_enabled=False))

        self.assertEqual(settings.to_yaml_dict(), {"barge_in": {"is_enabled": False}})

    def test_build_update_proto_only_sets_present_sections(self):
        settings = self._settings(
            barge_in=BargeInConfig(is_enabled=True),
            llm=LLMConfig(provider_model_id="mod-1", reasoning_effort=ReasoningEffort.LOW),
        )

        proto = settings.build_update_proto()

        self.assertEqual(proto.flow_id, self.FLOW_ID)
        self.assertEqual(proto.step_id, self.STEP_ID)
        self.assertTrue(proto.settings.HasField("barge_in"))
        self.assertTrue(proto.settings.HasField("llm"))
        self.assertEqual(proto.settings.llm.provider_model_id, "mod-1")
        # asr and vad are clearable, so absence means "no override" and they must
        # stay unset. asr_biasing and dtmf can't be cleared on the backend — absence
        # means disabled, and the disable only lands if the section is sent.
        for absent in ("asr", "vad"):
            self.assertFalse(proto.settings.HasField(absent), absent)
        for disabled in ("asr_biasing", "dtmf"):
            self.assertTrue(proto.settings.HasField(disabled), disabled)
            self.assertFalse(proto.settings.asr_biasing.is_enabled)
            self.assertFalse(proto.settings.dtmf.is_enabled)

    def test_absent_asr_biasing_and_dtmf_read_as_disabled(self):
        """Absence and disabled are the same state for the unclearable sections,
        regardless of how the settings were constructed."""
        from_yaml = FlowSettings.from_yaml_dict({}, step_id=self.STEP_ID, flow_id=self.FLOW_ID)
        from_projection = FlowSettings.from_projection(
            {"settings": {}}, step_id=self.STEP_ID, flow_id=self.FLOW_ID
        )
        bare = self._settings()

        for name, settings in [
            ("from_yaml_dict", from_yaml),
            ("from_projection", from_projection),
            ("defaults", bare),
        ]:
            with self.subTest(name):
                self.assertFalse(settings.asr_biasing.is_enabled)
                self.assertFalse(settings.dtmf.is_enabled)
        # All construction paths must compare equal, or unchanged steps would queue
        # spurious settings updates on push.
        self.assertEqual(from_yaml, from_projection)
        self.assertEqual(from_yaml, bare)

    def test_deleting_asr_biasing_pushes_it_as_disabled(self):
        """asr_biasing/dtmf can't go through clear_step_settings, so deleting the
        YAML block must push the section explicitly disabled — omitting it would be
        read by the backend as "not updated" and the deletion would silently no-op."""
        original = self._settings(
            asr_biasing=ASRBiasing(is_enabled=True, name_spelling=True, yes_no=True),
            dtmf=DTMFConfig(is_enabled=True, max_digits=4),
        )
        # Deleting both blocks from the step YAML reads back as disabled sections.
        updated = FlowSettings.from_yaml_dict({}, step_id=self.STEP_ID, flow_id=self.FLOW_ID)

        self.assertNotEqual(updated, original)

        proto = updated.build_update_proto()
        self.assertTrue(proto.settings.HasField("asr_biasing"))
        self.assertFalse(proto.settings.asr_biasing.is_enabled)
        self.assertTrue(proto.settings.HasField("dtmf"))
        self.assertFalse(proto.settings.dtmf.is_enabled)

    def test_command_type_is_the_combined_settings_command(self):
        settings = self._settings(barge_in=BargeInConfig(is_enabled=True))

        self.assertEqual(settings.command_type, "flow_settings")
        self.assertEqual(settings.update_command_type, "update_step_settings")

    def test_partially_specified_sections_are_accepted(self):
        """Every field in the asr/vad/llm sections is an optional override, so a
        step may set only some of them."""
        for block, expected in [
            ({"asr": {"provider": "p"}}, {"asr": {"provider": "p"}}),
            ({"vad": {"provider": "p"}}, {"vad": {"provider": "p"}}),
            ({"vad": {"vadStart": 1.5}}, {"vad": {"vad_start": 1.5}}),
            (
                {"llm": {"reasoningEffort": 3}},
                {"llm": {"reasoning_effort": "medium"}},
            ),
        ]:
            with self.subTest(block):
                settings = FlowSettings.from_projection(
                    {"settings": block}, step_id=self.STEP_ID, flow_id=self.FLOW_ID
                )
                self.assertEqual(settings.to_yaml_dict(), expected)

    def test_unset_overrides_are_not_written_as_nulls(self):
        settings = self._settings(asr=ASRConfig(provider="p"))

        self.assertEqual(settings.to_yaml_dict(), {"asr": {"provider": "p"}})
        self.assertFalse(settings.build_update_proto().settings.asr.model)


class ReasoningEffortParsingTest(unittest.TestCase):
    """Tests for parse_reasoning_effort."""

    def test_parses_ordinals_strings_and_enum_members(self):
        self.assertEqual(parse_reasoning_effort(3), ReasoningEffort.MEDIUM)
        self.assertEqual(parse_reasoning_effort("medium"), ReasoningEffort.MEDIUM)
        self.assertEqual(parse_reasoning_effort(ReasoningEffort.MEDIUM), ReasoningEffort.MEDIUM)

    def test_unknown_ordinal_suggests_upgrading(self):
        """A newer backend enum value must not crash the pull with a raw KeyError."""
        with self.assertRaises(ValueError) as ctx:
            parse_reasoning_effort(6)

        self.assertIn("Unknown reasoning effort '6'", str(ctx.exception))
        self.assertIn("upgrading", str(ctx.exception))

    def test_invalid_string_lists_the_valid_values(self):
        with self.assertRaises(ValueError) as ctx:
            parse_reasoning_effort("turbo")

        self.assertIn("turbo", str(ctx.exception))
        self.assertIn("unspecified, minimal, low, medium, high, auto", str(ctx.exception))


class FlowSettingsValidationTest(unittest.TestCase):
    """Tests for the value ranges the backend enforces on settings."""

    def _step(self, **settings_kwargs) -> FlowStep:
        return FlowStep(
            resource_id="flow-123_step-1",
            step_id="step-1",
            name="Test Step",
            flow_id="flow-123",
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            prompt="Hello",
            settings=FlowSettings(step_id="step-1", flow_id="flow-123", **settings_kwargs),
        )

    def _mappings(self) -> list[ResourceMapping]:
        return [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow",
                resource_type=FlowConfig,
                file_path="flows/test_flow/flow_config.yaml",
                resource_prefix=None,
                flow_name="Test Flow",
                flow_id="flow-123",
            )
        ]

    def test_negative_dtmf_values_are_rejected(self):
        # Enabled: a disabled section is normalised away before validation.
        for kwargs, expected in [
            ({"max_digits": -1}, "max_digits"),
            ({"inter_digit_timeout": -1}, "inter_digit_timeout"),
        ]:
            with self.subTest(expected):
                settings = FlowSettings(
                    step_id="step-1",
                    flow_id="flow-123",
                    dtmf=DTMFConfig(is_enabled=True, **kwargs),
                )
                with self.assertRaises(ValueError) as ctx:
                    settings.validate()
                self.assertIn(expected, str(ctx.exception))

    def test_negative_and_non_finite_vad_values_are_rejected(self):
        for kwargs, expected in [
            ({"vad_start": -1.0}, "cannot be negative"),
            ({"vad_end": -1.0}, "cannot be negative"),
            ({"vad_start": float("inf")}, "must be a finite number"),
            ({"vad_end": float("nan")}, "must be a finite number"),
        ]:
            with self.subTest(kwargs):
                settings = FlowSettings(
                    step_id="step-1", flow_id="flow-123", vad=VADConfig(**kwargs)
                )
                with self.assertRaises(ValueError) as ctx:
                    settings.validate()
                self.assertIn(expected, str(ctx.exception))

    def test_thresholds_are_unbounded(self):
        """The backend puts no bounds on these, so neither do we."""
        settings = FlowSettings(
            step_id="step-1",
            flow_id="flow-123",
            vad=VADConfig(speech_threshold=-5.0, silence_threshold=99.0),
        )

        self.assertIsNone(settings.validate())

    def test_flow_step_validate_checks_its_settings(self):
        """Settings are a sub-resource, so nothing else validates them."""
        # Enabled: a disabled section is normalised away before validation.
        step = self._step(dtmf=DTMFConfig(is_enabled=True, max_digits=-1))

        with self.assertRaises(ValueError) as ctx:
            step.validate(resource_mappings=self._mappings())

        self.assertIn("max_digits", str(ctx.exception))

    def test_valid_settings_pass_flow_step_validation(self):
        step = self._step(
            dtmf=DTMFConfig(max_digits=4, inter_digit_timeout=0),
            vad=VADConfig(vad_start=0.0, vad_end=2.5),
        )

        self.assertIsNone(step.validate(resource_mappings=self._mappings()))


class FunctionStepFromProjection(unittest.TestCase):
    """Tests for FunctionStep.from_projection."""

    def test_parses_function_step(self):
        """Verify function_step entries are parsed correctly."""
        projection = {
            "flows": {
                "flows": {
                    "entities": {
                        "FLOW-1": {
                            "name": "Booking",
                            "steps": {
                                "entities": {
                                    "STEP-F": {
                                        "name": "check_availability",
                                        "type": "function_step",
                                        "function": {
                                            "id": "FN-123",
                                            "code": "return True",
                                        },
                                    }
                                }
                            },
                        }
                    }
                }
            }
        }
        func_steps = FunctionStep.from_projection(projection)
        expected_key = "FLOW-1_STEP-F"
        self.assertEqual(list(func_steps), [expected_key])
        fs = func_steps[expected_key]
        self.assertIsInstance(fs, FunctionStep)
        self.assertEqual(fs.name, "check_availability")
        self.assertEqual(fs.flow_id, "FLOW-1")
        self.assertEqual(fs.flow_name, "Booking")
        self.assertEqual(fs.code, "return True")
        self.assertEqual(fs.function_id, "FN-123")

    def test_skips_non_function_steps(self):
        """Non-function_step entries should be excluded."""
        projection = {
            "flows": {
                "flows": {
                    "entities": {
                        "FLOW-1": {
                            "name": "Booking",
                            "steps": {
                                "entities": {
                                    "STEP-A": {
                                        "name": "greet",
                                        "type": "default_step",
                                        "prompt": "Hello!",
                                        "conditions": [],
                                    }
                                }
                            },
                        }
                    }
                }
            }
        }
        func_steps = FunctionStep.from_projection(projection)
        self.assertEqual(func_steps, {})

    def test_empty_projection_yields_no_function_steps(self):
        """An empty projection should return an empty dict."""
        self.assertEqual(FunctionStep.from_projection({}), {})


class AgentSettingsFromProjection(unittest.TestCase):
    """Tests for SettingsRules from_projection."""

    def test_rules_from_projection(self):
        """Verify rules behaviour is parsed."""
        projection = {
            "agentSettings": {
                "rules": {
                    "behaviour": "Be polite and helpful",
                }
            }
        }
        result = SettingsRules.from_projection(projection)
        self.assertEqual(list(result), ["rules"])
        rules = result["rules"]
        self.assertIsInstance(rules, SettingsRules)
        self.assertEqual(rules.behaviour, "Be polite and helpful")

    def test_rules_empty_projection(self):
        """An empty projection should return an empty dict."""
        self.assertEqual(SettingsRules.from_projection({}), {})


class ChannelSettingsFromProjection(unittest.TestCase):
    """Tests for VoiceGreeting, ChatGreeting, VoiceStylePrompt, ChatStylePrompt from_projection."""

    def test_voice_greeting_from_projection(self):
        """Verify voice greeting welcome_message and language_code are parsed."""
        projection = {
            "channels": {
                "voice": {
                    "config": {
                        "greeting": {
                            "welcomeMessage": "Hello, how can I help?",
                            "languageCode": "en-US",
                        }
                    }
                }
            }
        }
        result = VoiceGreeting.from_projection(projection)
        self.assertEqual(list(result), ["voice_greeting"])
        greeting = result["voice_greeting"]
        self.assertIsInstance(greeting, VoiceGreeting)
        self.assertEqual(greeting.welcome_message, "Hello, how can I help?")
        self.assertEqual(greeting.language_code, "en-US")

    def test_voice_greeting_empty_projection(self):
        """An empty projection should return an empty dict."""
        self.assertEqual(VoiceGreeting.from_projection({}), {})

    def test_chat_greeting_from_projection(self):
        """Verify chat greeting is parsed when webChat status is True."""
        projection = {
            "channels": {
                "webChat": {
                    "status": True,
                    "config": {
                        "greeting": {
                            "welcomeMessage": "Welcome to chat!",
                            "languageCode": "en-GB",
                        }
                    },
                }
            }
        }
        result = ChatGreeting.from_projection(projection)
        self.assertEqual(list(result), ["chat_greeting"])
        greeting = result["chat_greeting"]
        self.assertIsInstance(greeting, ChatGreeting)
        self.assertEqual(greeting.welcome_message, "Welcome to chat!")

    def test_chat_greeting_skipped_when_status_false(self):
        """Chat greeting should be empty when webChat status is False."""
        projection = {
            "channels": {
                "webChat": {
                    "status": False,
                    "config": {
                        "greeting": {
                            "welcomeMessage": "Welcome!",
                        }
                    },
                }
            }
        }
        self.assertEqual(ChatGreeting.from_projection(projection), {})

    def test_voice_style_prompt_from_projection(self):
        """Verify voice style prompt is parsed."""
        projection = {
            "channels": {
                "voice": {
                    "config": {
                        "stylePrompt": {
                            "prompt": "Speak slowly and clearly",
                        }
                    }
                }
            }
        }
        result = VoiceStylePrompt.from_projection(projection)
        self.assertEqual(list(result), ["voice_style_prompt"])
        self.assertIsInstance(result["voice_style_prompt"], VoiceStylePrompt)
        self.assertEqual(result["voice_style_prompt"].prompt, "Speak slowly and clearly")

    def test_voice_style_prompt_empty_projection(self):
        """An empty projection should return an empty dict."""
        self.assertEqual(VoiceStylePrompt.from_projection({}), {})

    def test_voice_disclaimer_from_projection(self):
        """Verify voice disclaimer message is parsed."""
        projection = {
            "channels": {
                "voice": {
                    "disclaimer": {
                        "message": "This call may be recorded",
                        "isEnabled": True,
                        "languageCode": "en-US",
                    }
                }
            }
        }
        result = VoiceDisclaimerMessage.from_projection(projection)
        self.assertEqual(list(result), ["voice_disclaimer"])
        disclaimer = result["voice_disclaimer"]
        self.assertIsInstance(disclaimer, VoiceDisclaimerMessage)
        self.assertEqual(disclaimer.message, "This call may be recorded")
        self.assertTrue(disclaimer.enabled)


class AsrSettingsFromProjection(unittest.TestCase):
    """Tests for AsrSettings.from_projection."""

    def test_parses_every_section(self):
        """Each turn-taking field maps to its YAML section; filler and ambience are left out."""
        projection = {
            "channels": {
                "voice": {
                    "vadConfig": {"speechEndWindowSeconds": 0.8},
                    "bargeInConfig": {"enabled": True, "maxPerCall": 5},
                    "silenceFillerUtterances": {
                        "enabled": False,
                        "utterances": [{"message": "One moment..."}],
                        "randomize": True,
                        "initialIntervalSeconds": 2.5,
                        "intervalSeconds": 5,
                    },
                    "ambience": {"enabled": True, "preset": "office-ambiance", "loudness": -50},
                }
            }
        }
        asr = AsrSettings.from_projection(projection)["asr_settings"]
        self.assertEqual(
            asr.to_yaml_dict(),
            {
                "speech_end_delay_ms": 800,
                "barge_in": {"enabled": True, "allow_on_first_turn": False, "max_per_call": 5},
            },
        )

    def test_asr_config_is_pulled_as_asr_model(self):
        """The voice channel's ASR config becomes asr_model, by provider and model."""
        projection = {
            "channels": {"voice": {"asrConfig": {"providerId": "deepgram", "modelId": "nova-3"}}}
        }

        asr = AsrSettings.from_projection(projection)["asr_settings"]

        self.assertEqual(asr.asr_model, VoiceASRModel(provider="deepgram", model="nova-3"))

    def test_no_asr_config_pulls_no_asr_model(self):
        """A voice channel on Auto has no asrConfig, and pulls no asr_model."""
        asr = AsrSettings.from_projection({"channels": {"voice": {}}})["asr_settings"]

        self.assertIsNone(asr.asr_model)

    def test_unset_fields_pull_only_the_legacy_barge_in(self):
        """A voice channel with nothing set pulls barge-in off, from the unset legacy flag."""
        asr = AsrSettings.from_projection({"channels": {"voice": {}}})["asr_settings"]
        self.assertEqual(
            asr.to_yaml_dict(), {"barge_in": {"enabled": False, "allow_on_first_turn": False}}
        )

    def test_speech_end_delay_rounds_to_whole_milliseconds(self):
        """Float seconds don't leak into speech_end_delay_ms."""
        projection = {"channels": {"voice": {"vadConfig": {"speechEndWindowSeconds": 0.58}}}}
        asr = AsrSettings.from_projection(projection)["asr_settings"]
        self.assertEqual(asr.speech_end_delay_ms, 580)

    def test_no_channel_access_yields_no_asr_settings(self):
        """An empty projection should return an empty dict."""
        self.assertEqual(AsrSettings.from_projection({}), {})

    def test_no_voice_channel_yields_no_asr_settings(self):
        """Without a voice channel there is nothing to pull."""
        self.assertEqual(AsrSettings.from_projection({"channels": {}}), {})

    def test_barge_in_config_overrides_legacy_barge_in(self):
        """bargeInConfig is what runs, so it wins over asrSettings.bargeIn."""
        projection = {
            "channels": {
                "voice": {
                    "asrSettings": {"bargeIn": True},
                    "bargeInConfig": {"enabled": False, "allowedFirstTurn": True},
                }
            }
        }
        asr = AsrSettings.from_projection(projection)["asr_settings"]
        self.assertEqual(asr.barge_in, BargeIn(enabled=False, allow_on_first_turn=True))

    def test_barge_in_config_without_enabled_is_disabled(self):
        """The projection omits enabled when it is false, even if bargeIn is true."""
        projection = {
            "channels": {
                "voice": {
                    "asrSettings": {"bargeIn": True},
                    "bargeInConfig": {"allowedFirstTurn": True},
                }
            }
        }
        asr = AsrSettings.from_projection(projection)["asr_settings"]
        self.assertFalse(asr.barge_in.enabled)

    def test_no_barge_in_config_pulls_the_legacy_flag(self):
        """Without bargeInConfig the runtime uses asrSettings.bargeIn, so that is pulled."""
        projection = {"channels": {"voice": {"asrSettings": {"bargeIn": True}}}}
        asr = AsrSettings.from_projection(projection)["asr_settings"]
        self.assertEqual(asr.barge_in, BargeIn(enabled=True))

    def test_legacy_barge_in_round_trips(self):
        """A barge_in pulled from the legacy flag, read back unchanged, sends no commands."""
        projection = {"channels": {"voice": {"asrSettings": {"bargeIn": True}}}}
        pulled = AsrSettings.from_projection(projection)["asr_settings"]
        read_back = AsrSettings.from_yaml_dict(
            resource_utils.load_yaml(pulled.raw), resource_id="asr_settings", name="asr_settings"
        )
        self.assertEqual(read_back.get_new_updated_deleted_subresources(pulled), ([], [], []))

    def test_editing_legacy_barge_in_stores_a_barge_in_config(self):
        """The first edit sends an update, which stores the section as a barge-in config."""
        projection = {"channels": {"voice": {"asrSettings": {"bargeIn": True}}}}
        pulled = AsrSettings.from_projection(projection)["asr_settings"]
        edited = AsrSettings(
            resource_id="asr_settings",
            name="asr_settings",
            barge_in={"enabled": True, "allow_on_first_turn": True},
        )
        _, updated, deleted = edited.get_new_updated_deleted_subresources(pulled)

        self.assertEqual(deleted, [])
        self.assertEqual(
            [sub_resource.update_command_type for sub_resource in updated],
            ["voice_channel_update_barge_in_config"],
        )

    def test_pull_then_push_round_trips(self):
        """A pulled file, read back unchanged, sends no commands."""
        projection = {
            "channels": {
                "voice": {
                    "vadConfig": {"speechEndWindowSeconds": 0.8},
                    "bargeInConfig": {"enabled": True},
                    "ambience": {"enabled": False, "preset": "office-ambiance", "loudness": -50},
                }
            }
        }
        pulled = AsrSettings.from_projection(projection)["asr_settings"]
        read_back = AsrSettings.from_yaml_dict(
            resource_utils.load_yaml(pulled.raw), resource_id="asr_settings", name="asr_settings"
        )
        self.assertEqual(read_back.compute_hash(), pulled.compute_hash())
        self.assertEqual(read_back.get_new_updated_deleted_subresources(pulled), ([], [], []))


class DeterministicConditionIdTests(unittest.TestCase):
    """Tests for condition ids being derived from the condition's scoped name.

    A condition in a step file carries no id of its own, so reading a step used to mint a
    random one. Two reads of an unchanged file then disagreed about the id, which showed
    up as a spurious change to push and as one condition owning two ids across branches.
    """

    def _read_condition(
        self,
        flow_name: str = "Booking Flow",
        step_name: str = "Greeting",
        condition_name: str = "Go to menu",
        known_conditions: list[Condition] = None,
    ) -> Condition:
        """Read a step file holding a single condition, and return that condition."""
        step_file_name = resource_utils.clean_name(step_name)
        flow_folder = resource_utils.clean_name(flow_name)
        file_path = f"flows/{flow_folder}/steps/{step_file_name}.yaml"
        step_yaml = (
            "step_type: default_step\n"
            f"name: {step_name}\n"
            "conditions:\n"
            f"  - name: {condition_name}\n"
            "    condition_type: exit_flow_condition\n"
            "    description: Leave the flow\n"
            "    required_entities: []\n"
            "prompt: Say hello\n"
        )
        flow_mapping = ResourceMapping(
            resource_id="FLOW-1",
            resource_name=flow_name,
            resource_type=FlowConfig,
            file_path=f"flows/{flow_folder}/flow_config.yaml",
            flow_name=flow_name,
            resource_prefix=None,
        )

        with mock_read_from_file({file_path: step_yaml}):
            step = FlowStep.read_local_resource(
                file_path=file_path,
                resource_id="FLOW-1_step-1",
                resource_name=step_file_name,
                resource_mappings=[flow_mapping],
                known_conditions=known_conditions,
            )

        self.assertEqual(len(step.conditions), 1)
        return step.conditions[0]

    def test_reading_the_same_step_twice_gives_the_condition_the_same_id(self):
        """An unchanged step file reads back the same condition id every time."""
        first_read = self._read_condition()
        second_read = self._read_condition()

        self.assertEqual(first_read.resource_id, second_read.resource_id)
        self.assertRegex(first_read.resource_id, r"^CONDITION-[a-f0-9]{8}$")

    def test_same_condition_name_in_another_flow_gets_a_different_id(self):
        """Two flows may each have a "Go to menu" condition, and they are not the same one."""
        booking_flow_condition = self._read_condition(flow_name="Booking Flow")
        support_flow_condition = self._read_condition(flow_name="Support Flow")

        self.assertNotEqual(booking_flow_condition.resource_id, support_flow_condition.resource_id)

    def test_same_condition_name_in_another_step_gets_a_different_id(self):
        """Steps within one flow may repeat a condition name, so the step is part of the scope."""
        greeting_condition = self._read_condition(step_name="Greeting")
        farewell_condition = self._read_condition(step_name="Farewell")

        self.assertNotEqual(greeting_condition.resource_id, farewell_condition.resource_id)

    def test_known_condition_with_a_matching_name_keeps_its_existing_id(self):
        """An id the platform already assigned wins over the derived one."""
        known_condition = Condition(
            resource_id="cond-assigned-by-the-platform",
            name="Go to menu",
            description="Leave the flow",
            condition_type=ConditionType.EXIT_FLOW,
            child_step="",
            step_id="step-1",
            flow_id="FLOW-1",
            required_entities=[],
        )

        condition = self._read_condition(known_conditions=[known_condition])

        self.assertEqual(condition.resource_id, "cond-assigned-by-the-platform")


class DeterministicParameterIdTests(unittest.TestCase):
    """Tests for function parameter ids being derived from the parameter's scoped name.

    A @func_parameter decorator carries no id, so reading a function used to mint a random
    one and two reads of unchanged code disagreed about the parameter's id.
    """

    def _code(self, function_name: str = "look_up_booking") -> str:
        """Function source declaring one decorated parameter."""
        return (
            "from _gen import *  # <AUTO GENERATED>\n"
            "\n"
            "@func_description('Look up a booking')\n"
            "@func_parameter('booking_ref', 'the booking reference')\n"
            f"def {function_name}(conv: Conversation, booking_ref: str):\n"
            "    return booking_ref\n"
        )

    def test_reading_the_same_code_twice_gives_the_parameter_the_same_id(self):
        """Unchanged function code reads back the same parameter id every time."""
        _, first_read, _, _ = Function._extract_decorators(
            self._code(), "look_up_booking", known_parameters=[]
        )
        _, second_read, _, _ = Function._extract_decorators(
            self._code(), "look_up_booking", known_parameters=[]
        )

        self.assertEqual(first_read[0].id, second_read[0].id)
        self.assertRegex(first_read[0].id, r"^PARAMETER-[a-f0-9]{8}$")

    def test_same_parameter_name_in_another_function_gets_a_different_id(self):
        """Functions may share a parameter name, so the function is part of the scope."""
        _, look_up_params, _, _ = Function._extract_decorators(
            self._code("look_up_booking"), "look_up_booking", known_parameters=[]
        )
        _, cancel_params, _, _ = Function._extract_decorators(
            self._code("cancel_booking"), "cancel_booking", known_parameters=[]
        )

        self.assertNotEqual(look_up_params[0].id, cancel_params[0].id)

    def test_known_parameter_with_a_matching_name_keeps_its_existing_id(self):
        """An id the platform already assigned wins over the derived one."""
        known_parameter = FunctionParameters(
            id="param-assigned-by-the-platform",
            name="booking_ref",
            description="the booking reference",
            type="string",
        )

        _, parameters, _, _ = Function._extract_decorators(
            self._code(), "look_up_booking", known_parameters=[known_parameter]
        )

        self.assertEqual(parameters[0].id, "param-assigned-by-the-platform")


MCP_PROJECTION = {
    "mcpConfig": {
        "servers": {
            "ids": ["srv_header", "srv_oauth"],
            "entities": {
                "srv_header": {
                    "id": "srv_header",
                    "providerId": "ticketing",
                    "url": "https://mcp.ticketing.example.com/v1",
                    "auth": {
                        "header": "Authorization",
                        "queryParam": "",
                        "secretName": "ticketing_mcp_token",
                    },
                    "timeout": 15,
                    "enabledFunctions": ["search_tickets", "create_ticket"],
                    "lastDiscoveredAt": "2026-08-01T12:00:00Z",
                    "lastDiscoveredToolCount": 12,
                },
                "srv_oauth": {
                    "id": "srv_oauth",
                    "providerId": "internal-tools",
                    "url": "https://internal.example.com/mcp",
                    "auth": {
                        "header": "",
                        "queryParam": "",
                        "secretName": "",
                        "oauth": {
                            "clientId": "client",
                            "clientSecretName": "oauth_secret",
                            "tokenUrl": "https://internal.example.com/oauth/token",
                            "audience": "",
                            "scope": "",
                        },
                    },
                },
            },
        },
        "savedProfiles": {
            "ids": ["ticketing"],
            "entities": {
                "ticketing": {
                    "providerId": "ticketing",
                    "url": "https://mcp.ticketing.example.com/v1",
                    "auth": {
                        "header": "",
                        "queryParam": "api_key",
                        "secretName": "ticketing_mcp_token",
                    },
                    "timeout": 15,
                }
            },
        },
    }
}

MCP_TEST_PROJECT_DIR = os.path.join(os.path.dirname(__file__), "test_projects", "test_project")


def _mcp_server(**overrides) -> MCPServer:
    fields = {
        "resource_id": "srv_1",
        "name": "ticketing",
        "url": "https://mcp.ticketing.example.com/v1",
        "auth": MCPAuth(header="Authorization", secret_name="ticketing_mcp_token"),
    }
    fields.update(overrides)
    return MCPServer(**fields)


class MCPServerTests(unittest.TestCase):
    """Tests for MCPServer."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_from_projection_reads_every_field(self):
        """Servers are keyed by platform id and keep the discovery fields."""
        servers = MCPServer.from_projection(MCP_PROJECTION)

        self.assertEqual(set(servers), {"srv_header", "srv_oauth"})
        server = servers["srv_header"]
        self.assertEqual(server.name, "ticketing")
        self.assertEqual(
            server.auth, MCPAuth(header="Authorization", secret_name="ticketing_mcp_token")
        )
        self.assertEqual(server.timeout, 15)
        self.assertEqual(server.enabled_functions, ["search_tickets", "create_ticket"])
        self.assertEqual(server.last_discovered_at, "2026-08-01T12:00:00Z")
        self.assertEqual(server.last_discovered_tool_count, 12)

    def test_from_projection_without_mcp_config_returns_nothing(self):
        """A user without read access gets no mcpConfig slice at all."""
        with self.assertLogs("poly.resources.mcp", level="DEBUG"):
            self.assertEqual(MCPServer.from_projection({}), {})

    def test_to_yaml_dict_omits_id_discovery_fields_and_empty_auth(self):
        """Only user config is written, so the id and discovery state stay off disk."""
        server = MCPServer.from_projection(MCP_PROJECTION)["srv_oauth"]

        self.assertEqual(
            server.to_yaml_dict(),
            {
                "provider_id": "internal-tools",
                "url": "https://internal.example.com/mcp",
                "auth": {
                    "oauth": {
                        "client_id": "client",
                        "client_secret_name": "oauth_secret",
                        "token_url": "https://internal.example.com/oauth/token",
                    }
                },
            },
        )

    def test_yaml_round_trip_preserves_config(self):
        """to_yaml_dict then from_yaml_dict gives back the same YAML."""
        server = MCPServer.from_projection(MCP_PROJECTION)["srv_header"]

        reread = MCPServer.from_yaml_dict(server.to_yaml_dict(), resource_id="srv_header")

        self.assertEqual(reread.to_yaml_dict(), server.to_yaml_dict())
        self.assertEqual(reread.compute_hash(), server.compute_hash())

    def test_empty_enabled_functions_round_trips_as_an_empty_list(self):
        """[] disables every tool, unlike an absent key, which enables them all."""
        none_enabled = _mcp_server(enabled_functions=[])
        all_enabled = _mcp_server()

        self.assertEqual(none_enabled.to_yaml_dict()["enabled_functions"], [])
        self.assertNotIn("enabled_functions", all_enabled.to_yaml_dict())
        self.assertTrue(none_enabled.build_update_proto().server.HasField("enabled_functions"))
        self.assertFalse(all_enabled.build_update_proto().server.HasField("enabled_functions"))

    def test_from_yaml_dict_takes_discovery_fields_from_known_values(self):
        """Discovery state comes from the remote resource, not the YAML."""
        server = MCPServer.from_yaml_dict(
            {"provider_id": "ticketing", "url": "https://mcp.ticketing.example.com/v1"},
            resource_id="srv_1",
            known_last_discovered_at="2026-08-01T12:00:00Z",
            known_last_discovered_tool_count=12,
        )

        upsert = server.build_update_proto().server
        self.assertEqual(upsert.last_discovered_at, "2026-08-01T12:00:00Z")
        self.assertEqual(upsert.last_discovered_tool_count, 12)

    def test_upsert_proto_carries_id_and_config(self):
        """Create and update both send MCPServer_Upsert under upsert_mcp_server."""
        server = _mcp_server(timeout=15, enabled_functions=["search_tickets"])

        upsert = server.build_create_proto().server
        self.assertEqual(server.create_command_type, "upsert_mcp_server")
        self.assertEqual(server.update_command_type, "upsert_mcp_server")
        self.assertEqual(upsert.id, "srv_1")
        self.assertEqual(upsert.provider_id, "ticketing")
        self.assertEqual(upsert.auth.header, "Authorization")
        self.assertEqual(upsert.auth.secret_name, "ticketing_mcp_token")
        self.assertEqual(upsert.timeout, 15)
        self.assertEqual(list(upsert.enabled_functions.names), ["search_tickets"])
        self.assertFalse(upsert.HasField("last_discovered_at"))

    def test_delete_proto_uses_platform_id(self):
        server = _mcp_server()

        self.assertEqual(server.delete_command_type, "delete_mcp_server")
        self.assertEqual(server.build_delete_proto().id, "srv_1")

    def test_file_path_uses_cleaned_provider_id(self):
        server = _mcp_server(name="internal-tools")

        self.assertEqual(
            server.file_path,
            os.path.join("config", "mcp.yaml", "mcp_servers", "internal_tools"),
        )

    def test_validate_accepts_each_auth_method(self):
        for auth in (
            None,
            MCPAuth(header="Authorization", secret_name="token"),
            MCPAuth(query_param="api_key", secret_name="token"),
            MCPAuth(
                oauth=MCPOAuth(
                    client_id="c", client_secret_name="s", token_url="https://example.com/token"
                )
            ),
        ):
            with self.subTest(auth=auth):
                _mcp_server(auth=auth).validate()

    def test_validate_accepts_text_enabled_functions(self):
        _mcp_server(enabled_functions=["search_tickets", "create_ticket"]).validate()

    def test_validate_rejects_invalid_config(self):
        cases = {
            "provider_id is required": {"name": ""},
            "url is required": {"url": ""},
            "must be an http(s) URL": {"url": "ftp://example.com"},
            "timeout must be between 1 and 30": {"timeout": 31},
            "Duplicate enabled_functions": {"enabled_functions": ["a", "a"]},
            "enabled_functions entries cannot be empty": {"enabled_functions": [""]},
            "enabled_functions entries must be text": {"enabled_functions": ["a", 1]},
            "only one of header, query_param or oauth": {
                "auth": MCPAuth(
                    header="Authorization",
                    secret_name="token",
                    oauth=MCPOAuth(
                        client_id="c", client_secret_name="s", token_url="https://example.com/token"
                    ),
                )
            },
            "secret_name is required when auth.header": {"auth": MCPAuth(header="Authorization")},
            "needs auth.header or auth.query_param": {"auth": MCPAuth(secret_name="token")},
            "client_id is required": {
                "auth": MCPAuth(
                    oauth=MCPOAuth(client_secret_name="s", token_url="https://example.com/token")
                )
            },
            "client_secret_name is required": {
                "auth": MCPAuth(
                    oauth=MCPOAuth(client_id="c", token_url="https://example.com/token")
                )
            },
            "token_url is required": {
                "auth": MCPAuth(oauth=MCPOAuth(client_id="c", client_secret_name="s"))
            },
            "token_url 'not-a-url' must be": {
                "auth": MCPAuth(
                    oauth=MCPOAuth(client_id="c", client_secret_name="s", token_url="not-a-url")
                )
            },
        }
        for message, overrides in cases.items():
            with self.subTest(message=message):
                with self.assertRaises(ValueError) as cm:
                    _mcp_server(**overrides).validate()
                self.assertIn(message, str(cm.exception))

    def test_auth_that_is_not_a_mapping_raises(self):
        with self.assertRaises(ValueError):
            MCPServer.from_yaml_dict(
                {"provider_id": "ticketing", "url": "https://a.example.com", "auth": "token"},
                resource_id="srv_1",
            )

    def test_validate_collection_rejects_duplicate_provider_ids(self):
        servers = {
            "srv_1": _mcp_server(resource_id="srv_1"),
            "srv_2": _mcp_server(resource_id="srv_2"),
        }

        with self.assertRaises(ValueError) as cm:
            MCPServer.validate_collection(servers)
        self.assertIn("ticketing", str(cm.exception))

    def test_discover_and_read_local_resource_from_fixture(self):
        """Each server in config/mcp.yaml is discovered and read by provider_id."""
        paths = MCPServer.discover_resources(MCP_TEST_PROJECT_DIR)

        self.assertEqual(
            [os.path.relpath(p, MCP_TEST_PROJECT_DIR) for p in paths],
            [
                os.path.join("config", "mcp.yaml", "mcp_servers", "ticketing"),
                os.path.join("config", "mcp.yaml", "mcp_servers", "internal_tools"),
                os.path.join("config", "mcp.yaml", "mcp_servers", "custom_1791899588123"),
            ],
        )
        server = MCPServer.read_local_resource(
            file_path=paths[1], resource_id="srv_oauth", resource_name="internal_tools"
        )
        self.assertEqual(server.name, "internal-tools")
        self.assertEqual(server.auth.oauth.client_id, "adk-test-client")
        self.assertIsNone(server.enabled_functions)

    def test_discover_without_mcp_file_returns_nothing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertEqual(MCPServer.discover_resources(tmpdir), [])

    def test_server_without_provider_id_is_keyed_like_agent_studio(self):
        """A server with no providerId gets custom:<id>, the key Dialog Studio shows.

        Without it the server would have no name, discovery would skip it, and
        the next push would delete it.
        """
        projection = {
            "mcpConfig": {
                "servers": {
                    "entities": {
                        "mcp-123": {
                            "id": "mcp-123",
                            "providerId": "",
                            "url": "https://a.example.com",
                        }
                    }
                }
            }
        }

        server = MCPServer.from_projection(projection)["mcp-123"]

        self.assertEqual(server.name, "custom:mcp-123")
        self.assertEqual(server.to_yaml_dict()["provider_id"], "custom:mcp-123")
        self.assertEqual(
            server.file_path, os.path.join("config", "mcp.yaml", "mcp_servers", "custom_mcp_123")
        )

    def test_saved_profiles_are_not_pulled(self):
        """Profiles duplicate server settings, so only servers come out of a projection."""
        resources, slim = load_resources_from_projection(MCP_PROJECTION)

        self.assertEqual(
            {type(r) for by_id in resources.values() for r in by_id.values()}, {MCPServer}
        )
        self.assertEqual(slim, [])


def _run_in_thread(func):
    """Run func in a new thread and return its result."""
    result = {}

    def target():
        result["value"] = func()

    thread = threading.Thread(target=target)
    thread.start()
    thread.join()
    return result.get("value")


class MultiResourceFileCacheTests(unittest.TestCase):
    """Concurrent ADK calls in threads (e.g. a service worker pool) must not share one cache."""

    def setUp(self):
        MultiResourceYamlResource._file_cache.clear()

    def tearDown(self):
        MultiResourceYamlResource._file_cache.clear()

    def test_subclasses_share_the_calling_threads_cache(self):
        """Projects clear via the base class while subclasses write via cls."""
        self.assertIs(Entity._file_cache, MultiResourceYamlResource._file_cache)

    def test_another_thread_starts_with_an_empty_cache(self):
        MultiResourceYamlResource._file_cache["/a/entities.yaml"] = (0.0, {"entities": []})

        seen = _run_in_thread(lambda: dict(MultiResourceYamlResource._file_cache))

        self.assertEqual(seen, {})

    def test_clearing_in_another_thread_keeps_this_threads_entries(self):
        MultiResourceYamlResource._file_cache["/a/entities.yaml"] = (0.0, {"entities": []})

        _run_in_thread(lambda: MultiResourceYamlResource._file_cache.clear())

        self.assertIn("/a/entities.yaml", MultiResourceYamlResource._file_cache)

    def test_flushing_in_another_thread_does_not_write_this_threads_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "entities.yaml")
            MultiResourceYamlResource._file_cache[path] = (0.0, {"entities": []})

            _run_in_thread(lambda: MultiResourceYamlResource.write_cache_to_file())
            self.assertFalse(os.path.exists(path))

            MultiResourceYamlResource.write_cache_to_file()
            self.assertTrue(os.path.exists(path))


_campaign_entity = functools.partial(
    campaign_entity,
    trigger_label=None,
    end_label=None,
    trigger_code="def map_contacts():\n    pass",
    function_descriptions=True,
)


def _campaign(**fields) -> OutboundCampaign:
    return OutboundCampaign.from_projection(campaigns_projection(_campaign_entity(**fields)))[
        fields.get("campaign_id", "CMPGN-ONE")
    ]


def _campaign_nodes(**fields) -> dict[str, OutboundCampaignNode]:
    return OutboundCampaignNode.from_projection(campaigns_projection(_campaign_entity(**fields)))


def _node_mappings(nodes: dict[str, OutboundCampaignNode], root: str = "") -> list[ResourceMapping]:
    return [
        ResourceMapping(
            resource_id=node.resource_id,
            resource_type=OutboundCampaignNode,
            resource_name=node.name,
            file_path=os.path.join(root, node.file_path),
            flow_name=None,
            resource_prefix=None,
        )
        for node in nodes.values()
    ]


def _write_campaign(root: str, campaign: OutboundCampaign, nodes, mappings) -> None:
    nodes = list(nodes)
    functions = [
        OutboundCampaignFunction(
            resource_id=node.resource_id,
            name=function_file_stem(node.name),
            campaign_folder=node.campaign_folder,
            code=node.code,
        )
        for node in nodes
        if node.code
    ]
    for resource in (campaign, *nodes, *functions):
        resource.save(root, resource_mappings=mappings)


class OutboundCampaignTests(unittest.TestCase):
    """OutboundCampaign and OutboundCampaignNode parsing, files, validation and protos."""

    def test_from_projection_reads_the_campaign_without_its_nodes(self):
        campaign = _campaign()

        self.assertEqual(campaign.resource_id, "CMPGN-ONE")
        self.assertEqual(campaign.folder, "reminders")
        self.assertEqual(list(campaign.to_yaml_dict()), ["name", "description", "settings"])

    def test_nodes_from_projection_keep_their_order_ids_and_positions(self):
        nodes = _campaign_nodes()

        self.assertEqual(
            list(nodes), ["CMPGN-ONE:trigger-1", "CMPGN-ONE:call-1", "CMPGN-ONE:end-1"]
        )
        self.assertEqual([node.name for node in nodes.values()], ["Trigger", "First call", "End"])
        self.assertEqual(nodes["CMPGN-ONE:call-1"].position, {"x": 0.0, "y": 200.0})
        self.assertEqual(nodes["CMPGN-ONE:trigger-1"].code, "def map_contacts():\n    pass")

    def test_from_projection_never_reads_published_nodes(self):
        entity = _campaign_entity(nodes=[])
        entity["publishedNodes"] = _campaign_entity()["nodes"]

        self.assertEqual(OutboundCampaignNode.from_projection(campaigns_projection(entity)), {})

    def test_from_projection_skips_archived_campaigns(self):
        projection = campaigns_projection(
            _campaign_entity(),
            _campaign_entity(campaign_id="CMPGN-OLD", name="Old", archived=True),
        )

        self.assertEqual(list(OutboundCampaign.from_projection(projection)), ["CMPGN-ONE"])
        self.assertTrue(
            all(
                node.campaign_id == "CMPGN-ONE"
                for node in OutboundCampaignNode.from_projection(projection).values()
            )
        )

    def test_from_projection_without_campaigns_pulls_nothing(self):
        for resource_type in (OutboundCampaign, OutboundCampaignNode):
            with self.subTest(resource_type=resource_type.__name__):
                self.assertEqual(resource_type.from_projection({}), {})

    def test_unnamed_and_clashing_nodes_get_numbered_default_names(self):
        """A pulled node always has a name, so files and routes can refer to it."""
        nodes = [
            {
                "id": "end-a",
                "position": {},
                "data": {"type": "end", "exitReason": "a", "writebackEnabled": False},
            },
            {
                "id": "end-b",
                "label": "End",
                "position": {},
                "data": {"type": "end", "exitReason": "b", "writebackEnabled": False},
            },
            {"id": "sms-a", "label": "Text", "position": {}, "data": {"type": "sms"}},
            {"id": "sms-b", "label": "text", "position": {}, "data": {"type": "sms"}},
        ]

        self.assertEqual(
            node_names(nodes),
            {"end-a": "End 2", "end-b": "End", "sms-a": "Text", "sms-b": "text 2"},
        )

    def test_labels_with_nothing_to_name_a_file_by_get_default_names(self):
        """Such a label would leave the node nameless in its file and stop every push."""
        nodes = [
            {"id": "call-a", "label": "📞", "position": {}, "data": {"type": "call"}},
            {"id": "wait-a", "label": "→", "position": {}, "data": {"type": "wait"}},
            {"id": "end-a", "label": "?", "position": {}, "data": {"type": "end"}},
            {"id": "end-b", "label": "End", "position": {}, "data": {"type": "end"}},
        ]

        self.assertEqual(
            node_names(nodes),
            {"call-a": "Voice call", "wait-a": "Wait", "end-a": "End 2", "end-b": "End"},
        )

    def test_nodes_from_projection_remember_a_label_pull_did_not_keep(self):
        """The saved hash then differs from the file, so the next push sends the name."""
        nodes = _campaign_nodes()

        self.assertEqual(nodes["CMPGN-ONE:end-1"].platform_label, "")
        self.assertIsNone(nodes["CMPGN-ONE:call-1"].platform_label)
        end = nodes["CMPGN-ONE:end-1"]
        named = dataclasses.replace(end, platform_label=None)
        self.assertNotEqual(end.compute_hash(), named.compute_hash())

    def test_a_campaign_whose_name_is_already_unique_keeps_it(self):
        names = campaign_names(
            [
                {"id": "A", "name": "Foo", "createdAt": "2026-01-02"},
                {"id": "B", "name": "Foo (1)", "createdAt": "2026-01-03"},
                {"id": "C", "name": "Foo", "createdAt": "2026-01-01"},
            ]
        )

        self.assertEqual(names, {"C": "Foo", "B": "Foo (1)", "A": "Foo (2)"})

    def test_call_and_sms_routes_from_the_platform_are_dropped(self):
        """Calls and texts route only by defaultRoute; the platform still sends empty routes."""
        call = _campaign_nodes()["CMPGN-ONE:call-1"]

        self.assertNotIn("routes", call.data)
        self.assertEqual(call.data["defaultRoute"], "end-1")

    def test_campaigns_with_the_same_cleaned_name_are_renamed_from_the_second_oldest(self):
        """Dialog Studio allows duplicate names, so a clash must not stop the whole pull."""
        projection = campaigns_projection(
            _campaign_entity(createdAt="2026-02-01T00:00:00Z"),
            _campaign_entity(campaign_id="CMPGN-TWO", name="Reminders!", createdAt="2026-01-01"),
            _campaign_entity(campaign_id="CMPGN-THREE", createdAt="2026-03-01T00:00:00Z"),
            _campaign_entity(campaign_id="CMPGN-FOUR", name="📞"),
        )

        with self.assertLogs("poly.resources.outbound_campaign", "WARNING") as logs:
            campaigns = OutboundCampaign.from_projection(projection)
        nodes = OutboundCampaignNode.from_projection(projection)

        self.assertEqual(
            {campaign_id: campaign.name for campaign_id, campaign in campaigns.items()},
            {
                "CMPGN-ONE": "Reminders (1)",
                "CMPGN-TWO": "Reminders!",
                "CMPGN-THREE": "Reminders (2)",
                "CMPGN-FOUR": "Campaign",
            },
        )
        self.assertEqual(campaigns["CMPGN-ONE"].folder, "reminders_1")
        self.assertEqual(campaigns["CMPGN-ONE"].platform_label, "Reminders")
        self.assertIsNone(campaigns["CMPGN-TWO"].platform_label)
        self.assertEqual(campaigns["CMPGN-ONE"].identity, ("Reminders", None))
        self.assertEqual(nodes["CMPGN-ONE:end-1"].campaign_folder, "reminders_1")
        self.assertIn(
            "Renamed 'Reminders' to 'Reminders (1)': campaign names must be unique.",
            logs.output[0],
        )
        self.assertEqual(len(logs.output), 3)

    def test_file_paths(self):
        campaign = _campaign(name="Appointment Reminders!")
        node = _campaign_nodes(name="Appointment Reminders!")["CMPGN-ONE:call-1"]
        folder = os.path.join("outbound_campaigns", "appointment_reminders")

        self.assertEqual(campaign.file_path, os.path.join(folder, "campaign.yaml", "campaign"))
        self.assertEqual(
            node.file_path, os.path.join(folder, "campaign.yaml", "nodes", "First_call")
        )
        self.assertEqual(node.function_file, os.path.join(folder, "functions", "first_call.py"))

    def test_node_yaml_names_its_routes_and_hides_ids_and_positions(self):
        nodes = _campaign_nodes()
        mappings = _node_mappings(nodes)
        trigger, call = nodes["CMPGN-ONE:trigger-1"], nodes["CMPGN-ONE:call-1"]

        pretty = trigger.to_pretty_dict(trigger.to_yaml_dict(), mappings, trigger.file_path)

        self.assertEqual(pretty["routes"], [{"next": "First call"}])
        self.assertEqual(
            call.to_pretty_dict(call.to_yaml_dict(), mappings, call.file_path)["default_route"],
            "End",
        )
        self.assertNotIn("id", pretty)
        self.assertNotIn("position", pretty)
        self.assertEqual(
            pretty["function"], {"name": "map_contacts", "description": "map_contacts description"}
        )

    def test_node_routes_read_back_as_ids(self):
        nodes = _campaign_nodes()
        mappings = _node_mappings(nodes)
        file_path = nodes["CMPGN-ONE:trigger-1"].file_path

        data = OutboundCampaignNode.from_pretty_dict(
            {
                "name": "Branch",
                "type": "conditional",
                "branches": [{"variable": "v", "next": "First call"}],
                "default_next": "End",
            },
            resource_mappings=mappings,
            file_path=file_path,
        )

        self.assertEqual(data["branches"][0]["targetNodeId"], "call-1")
        self.assertEqual(data["defaultTargetNodeId"], "end-1")

    def test_writeback_keeps_its_target_apart_from_the_next_node(self):
        nodes = _campaign_nodes()
        mappings = _node_mappings(nodes)
        file_path = nodes["CMPGN-ONE:end-1"].file_path
        pretty = {"name": "Save", "type": "writeback", "target": "csv", "next": "End"}

        data = OutboundCampaignNode.from_pretty_dict(
            dict(pretty), resource_mappings=mappings, file_path=file_path
        )

        self.assertEqual(data["target"], "csv")
        self.assertEqual(data["targetNodeId"], "end-1")
        self.assertEqual(OutboundCampaignNode.to_pretty_dict(data, mappings, file_path), pretty)

    def test_node_yaml_fills_in_schema_defaults(self):
        node = OutboundCampaignNode.from_yaml_dict(
            {"name": "Start", "type": "trigger", "function": {"name": "f", "description": ""}},
            resource_id="CMPGN-ONE:t",
        )

        self.assertEqual(node.name, "Start")
        self.assertEqual(
            node.data,
            {
                "type": "trigger",
                "function": {"name": "f", "description": ""},
                "routes": [],
                "sourceType": "csv",
                "ingestInterval": "daily",
            },
        )
        self.assertIsNone(node.position)

    def test_campaign_and_nodes_share_campaign_yaml_in_the_local_order(self):
        """Each resource writes only its own part, and a node keeps its place in the list."""
        campaign, nodes = _campaign(), _campaign_nodes()
        mappings = _node_mappings(nodes)
        with tempfile.TemporaryDirectory() as root:
            _write_campaign(root, campaign, nodes.values(), mappings)
            path = os.path.join(root, "outbound_campaigns", "reminders", "campaign.yaml")
            with open(path, encoding="utf-8") as file:
                data = resource_utils.load_yaml(file.read())
            data["nodes"].reverse()
            with open(path, "w", encoding="utf-8") as file:
                file.write(resource_utils.dump_yaml(data))
            MultiResourceYamlResource._file_cache.clear()

            nodes["CMPGN-ONE:call-1"].data["greeting"] = "Hello"
            campaign.description = "Monthly"
            nodes["CMPGN-ONE:call-1"].save(root, resource_mappings=mappings)
            campaign.save(root, resource_mappings=mappings)
            with open(path, encoding="utf-8") as file:
                saved = resource_utils.load_yaml(file.read())
            MultiResourceYamlResource._file_cache.clear()

        self.assertEqual(list(saved), ["name", "description", "settings", "nodes"])
        self.assertEqual(saved["description"], "Monthly")
        self.assertEqual(
            [node["name"] for node in saved["nodes"]], ["End", "First call", "Trigger"]
        )
        self.assertEqual(saved["nodes"][1]["greeting"], "Hello")

    def test_read_local_node_takes_its_code_and_last_known_position(self):
        campaign, nodes = _campaign(), _campaign_nodes()
        mappings = _node_mappings(nodes)
        trigger = nodes["CMPGN-ONE:trigger-1"]
        with tempfile.TemporaryDirectory() as root:
            _write_campaign(root, campaign, nodes.values(), mappings)
            code_path = os.path.join(root, trigger.function_file)
            os.makedirs(os.path.dirname(code_path), exist_ok=True)
            with open(code_path, "w", encoding="utf-8") as file:
                file.write("def map_contacts(contacts, outbound_campaign):\n    pass\n")

            read = OutboundCampaignNode.read_local_resource(
                os.path.join(root, trigger.file_path),
                resource_id=trigger.resource_id,
                resource_name=trigger.name,
                resource_mappings=_node_mappings(nodes, root),
                known_position={"x": 5.0, "y": 6.0},
            )
            MultiResourceYamlResource._file_cache.clear()

        self.assertEqual(read.code, "def map_contacts(contacts, outbound_campaign):\n    pass\n")
        self.assertEqual(read.position, {"x": 5.0, "y": 6.0})
        self.assertEqual(read.data, trigger.data)

    def test_read_local_resource_checks_the_folder_against_the_name(self):
        campaign = _campaign()
        with tempfile.TemporaryDirectory() as root:
            for folder, accepted in (("reminders", True), ("reminders-two", False)):
                with self.subTest(folder=folder):
                    campaign.folder_name = folder
                    campaign.save(root)
                    path = os.path.join(root, campaign.file_path)

                    def read(path=path):
                        return OutboundCampaign.read_local_resource(path, "CMPGN-ONE", "x")

                    if accepted:
                        self.assertEqual(read().folder, folder)
                    else:
                        with self.assertRaisesRegex(ValueError, "does not match campaign name"):
                            read()
            MultiResourceYamlResource._file_cache.clear()

    def test_deleting_the_campaign_and_its_nodes_removes_the_file(self):
        campaign, nodes = _campaign(), _campaign_nodes()
        with tempfile.TemporaryDirectory() as root:
            _write_campaign(root, campaign, nodes.values(), _node_mappings(nodes))
            path = os.path.join(root, "outbound_campaigns", "reminders", "campaign.yaml")
            for node in nodes.values():
                OutboundCampaignNode.delete_resource(os.path.join(root, node.file_path))
            OutboundCampaign.delete_resource(os.path.join(root, campaign.file_path))
            MultiResourceYamlResource._file_cache.clear()

            self.assertFalse(os.path.exists(path))

    def test_remove_empty_files_deletes_only_files_left_empty(self):
        with tempfile.TemporaryDirectory() as root:
            for folder, contents in (("empty", "nodes: []\n"), ("kept", "name: Kept\n")):
                os.makedirs(os.path.join(root, "outbound_campaigns", folder))
                with open(
                    os.path.join(root, "outbound_campaigns", folder, "campaign.yaml"), "w"
                ) as f:
                    f.write(contents)

            OutboundCampaign.remove_empty_files(root)

            self.assertEqual(
                sorted(
                    folder
                    for folder in os.listdir(os.path.join(root, "outbound_campaigns"))
                    if os.listdir(os.path.join(root, "outbound_campaigns", folder))
                ),
                ["kept"],
            )

    def test_validate_accepts_a_pulled_campaign_and_its_nodes(self):
        nodes = _campaign_nodes()
        mappings = _node_mappings(nodes)
        campaign = _campaign()
        campaign.node_entries = [node.to_yaml_dict() for node in nodes.values()]

        campaign.validate(resource_mappings=mappings)
        for node in nodes.values():
            node.code = node.code and "def map_contacts(contacts, outbound_campaign):\n    pass\n"
            node.validate(resource_mappings=mappings)

    def test_validate_reports_problems_with_the_node_list(self):
        campaign = _campaign()
        cases = {
            "Nodes must be a list.": {"Trigger": {}},
            "Node 1 must be a mapping.": ["Trigger"],
            "Node 1 needs a name.": [{"type": "end"}],
            "Node 2 needs a name.": [{"name": "Start"}, {"name": 5}],
            "Node name 'first call' is used more than once.": [
                {"name": "First call"},
                {"name": "first call"},
            ],
            "A campaign can have only one trigger node.": [
                {"name": "A", "type": "trigger"},
                {"name": "B", "type": "trigger"},
            ],
        }
        for message, entries in cases.items():
            with self.subTest(message=message):
                campaign.node_entries = entries
                with self.assertRaisesRegex(ValueError, re.escape(message)):
                    campaign.validate(resource_mappings=[])

    def test_validate_requires_a_trigger_only_in_a_campaign_that_had_one(self):
        campaign = _campaign()
        campaign.node_entries = [{"name": "End", "type": "end"}]

        campaign.validate(resource_mappings=[])
        campaign.had_trigger = True
        with self.assertRaisesRegex(ValueError, "rename or replace the trigger rather than"):
            campaign.validate(resource_mappings=[])

    def test_node_validate_refuses_a_trigger_changing_type(self):
        end = _campaign_nodes()["CMPGN-ONE:end-1"]
        end.saved_type = "trigger"

        with self.assertRaisesRegex(ValueError, "The trigger can't change type."):
            end.validate(resource_mappings=None)
        end.campaign_has_trigger = True
        end.validate(resource_mappings=None)

    def test_validate_reports_unknown_top_level_fields(self):
        campaign = _campaign()
        campaign.unknown_keys = ["note"]

        with self.assertRaisesRegex(ValueError, "Unknown fields: note."):
            campaign.validate(resource_mappings=[])

    def test_validate_rejects_settings_the_platform_refuses(self):
        window = {"daysOfWeek": ["monday"], "startTime": "09:00", "endTime": "17:00"}
        cases = {
            "can't be before 'start_date'": {"startDate": "2026-02-01", "endDate": "2026-01-31"},
            "must be an ISO 3166-1": {"country": "XX"},
            "in capitals": {"country": "gb"},
            "needs at least one day": {"contactWindow": {**window, "daysOfWeek": []}},
            'as "HH:mm"': {"contactWindow": {**window, "startTime": "9am"}},
            "must end after it starts": {"contactWindow": {**window, "endTime": "08:00"}},
            "'use_case' must be one of": {"useCase": "spam"},
            "'sip_trunk_id' must be text or null": {"sipTrunkId": 5},
        }
        for message, settings in cases.items():
            with self.subTest(message=message):
                campaign = _campaign()
                campaign.settings = {**campaign.settings, **settings}
                with self.assertRaisesRegex(ValueError, re.escape(message)):
                    campaign.validate(resource_mappings=[])

    @unittest.skipUnless(timezones(), "no IANA time zone database on this system")
    def test_validate_rejects_an_unknown_time_zone(self):
        campaign = _campaign()
        campaign.settings = {**campaign.settings, "defaultTimezone": "Mars/Olympus_Mons"}
        with self.assertRaisesRegex(ValueError, "must be an IANA time zone"):
            campaign.validate(resource_mappings=[])

    def test_blank_text_settings_are_read_as_unset(self):
        """Dialog Studio returns a blank setting as null, so a blank must not count as a change."""
        campaign = OutboundCampaign.from_yaml_dict(
            {"name": "Reminders", "settings": {"fromNumber": "", "country": "US"}}, "CMPGN-ONE"
        )

        self.assertIsNone(campaign.settings["fromNumber"])
        settings = MessageToDict(campaign.settings_change().build_update_proto())["settings"]
        self.assertNotIn("fromNumber", settings)

    def test_dates_read_as_yaml_dates_are_read_as_iso_text(self):
        campaign = OutboundCampaign.from_yaml_dict(
            {
                "name": "Reminders",
                "settings": {
                    "startDate": datetime.date(2026, 1, 1),
                    "endDate": datetime.date(2026, 2, 1),
                    "country": "US",
                },
            },
            "CMPGN-ONE",
        )

        self.assertEqual(campaign.settings["startDate"], "2026-01-01")
        self.assertEqual(campaign.settings["endDate"], "2026-02-01")
        campaign.validate(resource_mappings=[])

    def test_validate_accepts_settings_the_platform_accepts(self):
        campaign = _campaign()
        campaign.settings = {
            **campaign.settings,
            "startDate": "2026-01-01",
            "endDate": "2026-01-01",
            "country": "GB",
            "contactWindow": {"daysOfWeek": ["friday"], "startTime": "08:30", "endTime": "20:00"},
        }

        campaign.validate(resource_mappings=[])

    def test_node_validate_rejects_shapes_the_platform_refuses(self):
        cases = {
            "unknown fields for a call node: routes": {"routes": []},
            "a call node needs 'greeting'": {"greeting": None},
            "'max_attempts' must be a whole number from 1 to 5": {"maxAttempts": 9},
            "'backoff_unit' must be one of": {"backoffUnit": "weeks"},
            "'voicemail_script' is required when voicemail_enabled is true": {
                "voicemailEnabled": True
            },
            "'function.name' must be a valid Python name": {
                "function": {"name": "1x", "description": ""}
            },
        }
        for message, change in cases.items():
            with self.subTest(message=message):
                call = _campaign_nodes()["CMPGN-ONE:call-1"]
                call.data = {**call.data, **change}
                with self.assertRaisesRegex(ValueError, re.escape(message)):
                    call.validate(resource_mappings=None)

    def test_branch_values_must_be_unique_within_a_node(self):
        def errors(*variables: str) -> list[str]:
            data = {
                "type": "conditional",
                "function": {"name": "pick", "description": ""},
                "branches": [{"variable": value, "targetNodeId": "end-1"} for value in variables],
                "defaultTargetNodeId": None,
            }
            return node_data_errors(data, "functions/branch.py")

        self.assertEqual(errors("yes", "no"), [])
        self.assertEqual(
            errors("yes", "no", "yes"), ["Branch value 'yes' is used by more than one branch."]
        )

    def test_node_validate_rejects_a_route_to_a_node_not_in_the_campaign(self):
        nodes = _campaign_nodes()
        call = nodes["CMPGN-ONE:call-1"]
        call.data["defaultRoute"] = "Goodbye"

        with self.assertRaisesRegex(ValueError, "'Goodbye' is not a node in this campaign."):
            call.validate(resource_mappings=_node_mappings(nodes))

    def test_node_validate_rejects_code_for_a_node_without_a_function(self):
        end = _campaign_nodes()["CMPGN-ONE:end-1"]
        end.code = "def finish(outbound_contact, outbound_campaign):\n    pass\n"

        with self.assertRaisesRegex(ValueError, "has code, but the node has no function"):
            end.validate(resource_mappings=None)

    def test_def_line_must_take_exactly_the_node_parameters(self):
        contact = ("outbound_contact: OutboundContact", "outbound_campaign: OutboundCampaign")
        cases = {
            "def f(outbound_contact, outbound_campaign):\n    pass": None,
            "def f(outbound_campaign: OutboundCampaign, outbound_contact=None):  # ok\n    pass": None,
            "def f(outbound_contact, outbound_campaign): return {}": None,
            "import os\n\ndef f(x):\n    pass\n\ndef f(outbound_contact, outbound_campaign):\n    pass": None,
            "def f(outbound_contact):\n    pass": "f must take exactly (outbound_contact, outbound_campaign), not (outbound_contact)",
            "def f(\n    outbound_contact, outbound_campaign\n):\n    pass": "with its whole def line",
            "def g(outbound_contact, outbound_campaign):\n    pass": "with its whole def line",
            "   ": None,
        }
        for code, error in cases.items():
            with self.subTest(code=code):
                found = def_line_error("f", code, contact)
                if error is None:
                    self.assertIsNone(found)
                else:
                    self.assertIn(error, found)

    def test_restore_def_line_restores_the_displayed_def_line(self):
        contact = ("outbound_contact: OutboundContact", "outbound_campaign: OutboundCampaign")
        typed = "def f(outbound_contact: OutboundContact, outbound_campaign: OutboundCampaign):"
        cases = {
            # An untyped, reordered or defaulted def line becomes the line the editor displays.
            "def f(outbound_contact, outbound_campaign):\n    return {}\n": (
                f"{typed}\n    return {{}}\n"
            ),
            "def f(outbound_campaign, outbound_contact):\n    pass": f"{typed}\n    pass",
            "def f(outbound_contact, outbound_campaign=None): return {}": f"{typed} return {{}}",
            # Only the last top-level def is the function; earlier helpers stay as written.
            "def f(x):\n    pass\n\ndef f(outbound_contact, outbound_campaign):\n    pass\n": (
                f"def f(x):\n    pass\n\n{typed}\n    pass\n"
            ),
            # Code that fails def_line_error is left as stored, for validate to report.
            "def f(outbound_contact):\n    pass": None,
            "def f(\n    outbound_contact, outbound_campaign\n):\n    pass": None,
            "   ": None,
        }
        for code, restored in cases.items():
            with self.subTest(code=code):
                self.assertEqual(
                    restore_def_line("f", code, contact),
                    code if restored is None else restored,
                )

    def test_restore_def_line_without_a_contract_keeps_the_code(self):
        code = "def f(outbound_contact, outbound_campaign):\n    pass"

        self.assertEqual(restore_def_line("f", code, None), code)
        self.assertEqual(restore_def_line("", code, ("outbound_contact",)), code)

    def test_pull_restores_the_def_line_agent_studio_displays(self):
        nodes = _campaign_nodes(
            trigger_code="def map_contacts(contacts, outbound_campaign):\n    return contacts\n"
        )

        self.assertEqual(
            nodes["CMPGN-ONE:trigger-1"].code,
            "def map_contacts(contacts: list[dict], outbound_campaign: OutboundCampaign):\n"
            "    return contacts\n",
        )

    def test_function_parameters_follow_the_node_type(self):
        cases = [
            ({"type": "trigger", "sourceType": "csv"}, ("contacts", "outbound_campaign")),
            ({"type": "trigger", "sourceType": "api"}, ("outbound_campaign", "sync")),
            ({"type": "trigger", "sourceType": "webhook"}, None),
            ({"type": "writeback", "target": "csv"}, ("outbound_contacts", "outbound_campaign")),
            ({"type": "writeback", "target": "api"}, ("outbound_contact", "outbound_campaign")),
            ({"type": "wait"}, None),
            ({"type": "end"}, ("outbound_contact", "outbound_campaign")),
        ]
        for data, names in cases:
            with self.subTest(data=data):
                parameters = function_parameters(data)
                self.assertEqual(
                    tuple(p.split(":")[0] for p in parameters) if parameters else None, names
                )

    def test_node_validate_reports_a_wrong_def_line_with_its_file(self):
        trigger = _campaign_nodes()["CMPGN-ONE:trigger-1"]

        with self.assertRaisesRegex(ValueError, r"trigger\.py: map_contacts must take exactly"):
            trigger.validate(resource_mappings=None)

    def test_function_file_needs_its_node(self):
        campaign, nodes = _campaign(), _campaign_nodes()
        mappings = _node_mappings(nodes)
        with tempfile.TemporaryDirectory() as root:
            _write_campaign(root, campaign, nodes.values(), mappings)
            path = os.path.join(root, "outbound_campaigns", "reminders", "functions", "gone.py")
            with open(path, "w", encoding="utf-8") as file:
                file.write("x = 1\n")
            read = OutboundCampaignFunction.read_local_resource(path, "FUNCTION-1", "gone")

        self.assertEqual(
            (read.campaign_folder, read.name, read.code), ("reminders", "gone", "x = 1\n")
        )
        with self.assertRaisesRegex(ValueError, "functions/gone.py has no node of that name"):
            read.validate(resource_mappings=mappings)

    def test_function_files_come_from_nodes_with_code_under_their_ids(self):
        functions = OutboundCampaignFunction.from_projection(
            campaigns_projection(_campaign_entity())
        )

        self.assertEqual(list(functions), ["CMPGN-ONE:trigger-1"])
        self.assertEqual(
            functions["CMPGN-ONE:trigger-1"].file_path,
            os.path.join("outbound_campaigns", "reminders", "functions", "trigger.py"),
        )

    def test_node_reads_its_code_but_keeps_it_out_of_its_hash(self):
        campaign, nodes = _campaign(), _campaign_nodes()
        trigger = nodes["CMPGN-ONE:trigger-1"]
        mappings = _node_mappings(nodes)
        with tempfile.TemporaryDirectory() as root:
            _write_campaign(root, campaign, nodes.values(), mappings)
            read = OutboundCampaignNode.read_local_resource(
                os.path.join(root, trigger.file_path),
                trigger.resource_id,
                trigger.name,
                resource_mappings=mappings,
            )
            MultiResourceYamlResource._file_cache.clear()
        before = read.compute_hash()
        read.code = "changed"

        self.assertEqual(read.compute_hash(), before)
        self.assertEqual(trigger.code, "def map_contacts():\n    pass")

    def test_campaign_yaml_keys_are_snake_case_and_read_back_as_agent_studio_keys(self):
        campaign = _campaign()
        campaign.settings = normalise_settings(
            {
                "fromNumber": "+15550100",
                "country": "US",
                "voiceDispatchLimits": {"maxConcurrent": 5},
                "contactWindow": {
                    "daysOfWeek": ["monday"],
                    "startTime": "09:00",
                    "endTime": "17:00",
                },
            }
        )

        pretty = OutboundCampaign.to_pretty_dict(campaign.to_yaml_dict())

        self.assertEqual(
            pretty["settings"],
            {
                "from_number": "+15550100",
                "country": "US",
                "daily_contact_limit": 3,
                "voice_dispatch_limits": {"max_concurrent": 5},
                "contact_window": {
                    "days_of_week": ["monday"],
                    "start_time": "09:00",
                    "end_time": "17:00",
                },
            },
        )
        read_back = OutboundCampaign.from_yaml_dict(
            OutboundCampaign.from_pretty_dict(pretty), resource_id=campaign.resource_id
        )
        self.assertEqual(read_back.settings, campaign.settings)

    def test_node_yaml_keys_are_snake_case_and_read_back_as_agent_studio_keys(self):
        nodes = _campaign_nodes()
        mappings = _node_mappings(nodes)
        call = nodes["CMPGN-ONE:call-1"]

        pretty = call.to_pretty_dict(call.to_yaml_dict(), mappings, call.file_path)

        self.assertEqual(
            [key for key in pretty if key != key.lower()],
            [],
        )
        self.assertEqual(pretty["flow_name"], "Booking")
        self.assertEqual(pretty["max_attempts"], 2)
        data = OutboundCampaignNode.from_pretty_dict(
            pretty, resource_mappings=mappings, file_path=call.file_path
        )
        self.assertEqual(
            OutboundCampaignNode.from_yaml_dict(data, resource_id=call.resource_id).data,
            call.data,
        )

    def test_branch_ids_stay_out_of_the_file_and_are_kept_by_variable(self):
        saved = [
            {"id": "b-1", "variable": "confirmed", "targetNodeId": "end-1"},
            {"id": "b-2", "variable": "declined", "targetNodeId": "end-1"},
        ]
        node = OutboundCampaignNode(
            resource_id="CMPGN-ONE:condition-1",
            name="Check reply",
            data=normalise_node_data(
                {"type": "conditional", "branches": saved, "defaultTargetNodeId": None}
            ),
        )

        pretty = OutboundCampaignNode.to_pretty_dict(node.to_yaml_dict())

        self.assertEqual(
            pretty["branches"],
            [{"variable": "confirmed", "next": "end-1"}, {"variable": "declined", "next": "end-1"}],
        )
        pretty["branches"] = [
            {"variable": "declined", "next": "end-1"},
            {"variable": "maybe", "next": "end-1"},
        ]
        read = OutboundCampaignNode.from_yaml_dict(
            OutboundCampaignNode.from_pretty_dict(pretty),
            resource_id=node.resource_id,
            known_data={"type": "conditional", "branches": saved},
        )
        declined, maybe = read.data["branches"]
        self.assertEqual(declined["id"], "b-2")
        self.assertRegex(maybe["id"], r"^b-[0-9a-f-]{36}$")

    def test_unset_settings_stay_out_of_the_file(self):
        campaign = _campaign()

        pretty = OutboundCampaign.to_pretty_dict(campaign.to_yaml_dict())

        self.assertNotIn("start_date", pretty["settings"])
        self.assertNotIn("sms_dispatch_limits", pretty["settings"])
        self.assertEqual(
            normalise_settings(OutboundCampaign.from_pretty_dict(pretty)["settings"]),
            campaign.settings,
        )

    def test_dispatch_limits_with_nothing_set_stay_out_of_the_file(self):
        campaign = _campaign()
        unset = {"maxConcurrent": None, "perHour": None, "perDay": None}
        campaign.settings = normalise_settings(
            {**campaign.settings, "voiceDispatchLimits": unset, "smsDispatchLimits": {}}
        )

        pretty = OutboundCampaign.to_pretty_dict(campaign.to_yaml_dict())

        self.assertNotIn("voice_dispatch_limits", pretty["settings"])
        self.assertNotIn("sms_dispatch_limits", pretty["settings"])
        read_back = OutboundCampaign.from_yaml_dict(
            OutboundCampaign.from_pretty_dict(pretty), resource_id=campaign.resource_id
        )
        self.assertEqual(read_back.compute_hash(), campaign.compute_hash())

    def test_sip_trunk_is_written_when_set_and_left_out_when_not(self):
        campaign = _campaign()
        self.assertNotIn(
            "sip_trunk_id", OutboundCampaign.to_pretty_dict(campaign.to_yaml_dict())["settings"]
        )

        campaign.settings = normalise_settings({**campaign.settings, "sipTrunkId": "TRUNK-1"})
        pretty = OutboundCampaign.to_pretty_dict(campaign.to_yaml_dict())

        self.assertEqual(pretty["settings"]["sip_trunk_id"], "TRUNK-1")
        self.assertEqual(
            OutboundCampaign.from_pretty_dict(pretty)["settings"]["sipTrunkId"], "TRUNK-1"
        )

    def test_empty_description_stays_out_of_the_file(self):
        for description in (None, ""):
            with self.subTest(description=description):
                campaign = _campaign()
                campaign.description = description

                pretty = OutboundCampaign.to_pretty_dict(campaign.to_yaml_dict())

                self.assertNotIn("description", pretty)
                read_back = OutboundCampaign.from_yaml_dict(
                    OutboundCampaign.from_pretty_dict(pretty), resource_id=campaign.resource_id
                )
                self.assertEqual(read_back.compute_hash(), campaign.compute_hash())

    def test_saved_settings_from_before_the_sip_trunk_hash_the_same(self):
        campaign = _campaign()
        older = _campaign()
        older.settings = {
            key: value for key, value in campaign.settings.items() if key != "sipTrunkId"
        }

        self.assertEqual(older.compute_hash(), campaign.compute_hash())

    def test_an_unset_setting_with_a_default_stays_in_the_file(self):
        campaign = _campaign()
        campaign.settings = {**campaign.settings, "dailyContactLimit": None}

        pretty = OutboundCampaign.to_pretty_dict(campaign.to_yaml_dict())

        self.assertIsNone(pretty["settings"]["daily_contact_limit"])
        self.assertEqual(
            normalise_settings(OutboundCampaign.from_pretty_dict(pretty)["settings"]),
            campaign.settings,
        )

    def test_default_variant_is_shown_by_name_and_read_back_as_its_id(self):
        campaign = _campaign()
        campaign.settings["defaultVariantId"] = "VARIANT-1"
        mappings = [
            ResourceMapping(
                resource_id="VARIANT-1",
                resource_type=Variant,
                resource_name="spanish",
                file_path=None,
                flow_name=None,
                resource_prefix=None,
            )
        ]

        pretty = OutboundCampaign.to_pretty_dict(
            campaign.to_yaml_dict(), resource_mappings=mappings
        )
        read_back = OutboundCampaign.from_pretty_dict(pretty, resource_mappings=mappings)

        self.assertEqual(pretty["settings"]["default_variant"], "spanish")
        self.assertNotIn("default_variant_id", pretty["settings"])
        self.assertEqual(read_back["settings"]["defaultVariantId"], "VARIANT-1")

    def test_validate_rejects_a_default_variant_that_does_not_exist(self):
        campaign = _campaign()
        campaign.settings = {**campaign.settings, "defaultVariantId": "Klingon"}

        with self.assertRaisesRegex(ValueError, "Variant 'Klingon' not found"):
            campaign.validate(resource_mappings=[])

    def test_settings_go_out_for_a_new_campaign_and_only_when_changed(self):
        campaign, saved = _campaign(), _campaign()

        self.assertEqual(
            [type(change) for change in campaign.get_new_updated_deleted_subresources(None)[0]],
            [OutboundCampaignSettings],
        )
        self.assertEqual(campaign.get_new_updated_deleted_subresources(saved), ([], [], []))
        campaign.settings = {**campaign.settings, "dailyContactLimit": 5}
        self.assertEqual(len(campaign.get_new_updated_deleted_subresources(saved)[1]), 1)

    def test_settings_proto_sends_the_sip_trunk_when_set(self):
        campaign = _campaign()
        self.assertFalse(settings_proto(campaign.settings).HasField("sip_trunk_id"))

        campaign.settings = {**campaign.settings, "sipTrunkId": "TRUNK-1"}

        self.assertEqual(settings_proto(campaign.settings).sip_trunk_id, "TRUNK-1")

    def test_node_protos_carry_the_name_as_label_and_ids_split_from_the_resource_id(self):
        call = _campaign_nodes()["CMPGN-ONE:call-1"]

        create = MessageToDict(call.build_create_proto())
        update = MessageToDict(call.build_update_proto())
        delete = MessageToDict(call.build_delete_proto())

        self.assertEqual(create["outboundCampaignId"], "CMPGN-ONE")
        self.assertEqual(create["node"]["id"], "call-1")
        self.assertEqual(create["node"]["label"], "First call")
        self.assertEqual(create["node"]["position"], {"y": 200.0})
        self.assertEqual(create["node"]["call"]["defaultRoute"], "end-1")
        self.assertNotIn("routes", create["node"]["call"])
        self.assertEqual(set(update), {"outboundCampaignId", "nodeId", "data", "position", "label"})
        self.assertEqual(delete, {"outboundCampaignId": "CMPGN-ONE", "nodeId": "call-1"})

    def test_new_nodes_are_laid_out_around_the_placed_ones(self):
        nodes = _campaign_nodes()
        for node in nodes.values():
            node.position = None
        nodes["CMPGN-ONE:trigger-1"].position = {"x": 10.0, "y": 20.0}
        nodes["CMPGN-ONE:trigger-1"].data["routes"].append({"targetNodeId": "end-1"})

        resource_utils.assign_campaign_positions(
            list(nodes.values()), lambda node: route_targets(node.data)
        )

        self.assertEqual(nodes["CMPGN-ONE:trigger-1"].position, {"x": 10.0, "y": 20.0})
        self.assertEqual(nodes["CMPGN-ONE:call-1"].position, {"x": 410.0, "y": 20.0})
        self.assertEqual(nodes["CMPGN-ONE:end-1"].position, {"x": 410.0, "y": 220.0})

    def test_a_node_nothing_routes_to_goes_right_of_everything(self):
        nodes = list(_campaign_nodes().values())
        nodes[2].position = None
        nodes[1].data["defaultRoute"] = None

        resource_utils.assign_campaign_positions(nodes, lambda node: route_targets(node.data))

        self.assertEqual(nodes[2].position, {"x": 400.0, "y": 0.0})

    def test_node_data_maps_onto_the_wire_field_names(self):
        """Every node type's camelCase fields map onto the proto fields."""
        call = {
            "type": "call",
            "flowName": "Booking",
            "amdFlowName": "Voicemail",
            "function": {"name": "call_args", "description": "d"},
            "greeting": "Hi",
            "voicemailEnabled": True,
            "voicemailScript": "Call back",
            "voicemailWhen": "final_retry",
            "maxAttempts": 3,
            "backoff": 2,
            "backoffUnit": "days",
            "defaultRoute": "end-1",
        }
        sms = {
            "type": "sms",
            "function": {"name": "sms_args", "description": "d"},
            "messageTemplate": "Hi {{first_name}}",
            "replyFlowName": "Reply",
            "replyTimeoutValue": 0,
            "replyTimeoutUnit": "hours",
            "defaultRoute": None,
        }
        conditional = {
            "type": "conditional",
            "function": {"name": "pick", "description": "d"},
            "branches": [{"id": "b-1", "variable": "yes", "targetNodeId": "end-1"}],
            "defaultTargetNodeId": "wait-1",
        }
        writeback = {
            "type": "writeback",
            "target": "api",
            "function": {"name": "push_crm", "description": "d"},
            "targetNodeId": "end-1",
        }
        expected = {
            "call": (
                call,
                {
                    "flowName": "Booking",
                    "amdFlowName": "Voicemail",
                    "function": "call_args",
                    "greeting": "Hi",
                    "voicemailEnabled": True,
                    "voicemailScript": "Call back",
                    "voicemailWhen": "final_retry",
                    "maxAttempts": 3,
                    "backoff": 2,
                    "backoffUnit": "days",
                    "defaultRoute": "end-1",
                    "campaignFunction": {"name": "call_args", "description": "d", "code": "code"},
                },
            ),
            "sms": (
                sms,
                {
                    "function": "sms_args",
                    "messageTemplate": "Hi {{first_name}}",
                    "replyFlowName": "Reply",
                    "replyTimeoutValue": 0,
                    "replyTimeoutUnit": "hours",
                    "campaignFunction": {"name": "sms_args", "description": "d", "code": "code"},
                },
            ),
            "conditional": (
                conditional,
                {
                    "function": "pick",
                    "branches": [{"id": "b-1", "variable": "yes", "targetNodeId": "end-1"}],
                    "defaultTargetNodeId": "wait-1",
                    "campaignFunction": {"name": "pick", "description": "d", "code": "code"},
                },
            ),
            "writeback": (
                writeback,
                {
                    "target": "api",
                    "function": "push_crm",
                    "targetNodeId": "end-1",
                    "campaignFunction": {"name": "push_crm", "description": "d", "code": "code"},
                },
            ),
        }
        for node_type, (data, wire) in expected.items():
            with self.subTest(node_type=node_type):
                field_name, message = node_data_proto(data, "code")
                self.assertEqual(field_name, node_type)
                self.assertEqual(MessageToDict(message), wire)

    def test_end_node_without_function_sends_none(self):
        _, message = node_data_proto(
            {"type": "end", "exitReason": "done", "writebackEnabled": False}, ""
        )

        self.assertEqual(MessageToDict(message), {"exitReason": "done"})
        self.assertFalse(message.HasField("campaign_function"))

    def test_settings_are_sent_whole(self):
        campaign = _campaign()
        campaign.settings["voiceDispatchLimits"] = {
            "maxConcurrent": 5,
            "perHour": None,
            "perDay": None,
        }
        campaign.settings["contactWindow"] = {
            "daysOfWeek": ["monday"],
            "startTime": "09:00",
            "endTime": "17:00",
        }

        proto = campaign.settings_change().build_update_proto()

        self.assertEqual(proto.id, "CMPGN-ONE")
        self.assertEqual(
            MessageToDict(proto.settings),
            {
                "fromNumber": "+15550100",
                "country": "US",
                "dailyContactLimit": 3,
                "voiceDispatchLimits": {"maxConcurrent": 5},
                "contactWindow": {
                    "daysOfWeek": ["monday"],
                    "startTime": "09:00",
                    "endTime": "17:00",
                },
            },
        )
        self.assertEqual(
            campaign.settings_change().create_command_type, "outbound_campaign_update_settings"
        )

    def test_update_clears_a_removed_description(self):
        campaign = _campaign()

        proto = campaign.build_update_proto()

        self.assertTrue(proto.clear_description)
        self.assertFalse(proto.HasField("description"))
        campaign.description = "Monthly"
        self.assertEqual(campaign.build_update_proto().description, "Monthly")


if __name__ == "__main__":
    unittest.main()
