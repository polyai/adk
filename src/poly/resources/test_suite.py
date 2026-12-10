"""Handling and managing Dialog Studio Tests

Copyright PolyAI Limited
"""

import json
import logging
import math
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING, Any, Optional

import poly.resources.resource_utils as utils

# import uuid
from poly.resources.api_integration import ApiIntegration
from poly.resources.languages import AdditionalLanguage, DefaultLanguage
from poly.resources.resource import ResourceMapping, SubResource, YamlResource, register_resource
from poly.resources.variant_attributes import Variant

if TYPE_CHECKING:
    from poly.handlers.protobuf.testing_pb2 import ApiResponse as ApiResponseProto
    from poly.handlers.protobuf.testing_pb2 import ApiResponseRule as ApiResponseRuleProto
    from poly.handlers.protobuf.testing_pb2 import (
        Create_TestCase,
        Delete_TestCase,
        DeleteTestCaseApiOperationMock,
        SetTestCaseAgentMemory,
        SetTestCaseAssertions,
        SetTestCaseIntegrationAttributes,
        SetTestCaseSipHeaders,
        SetTestCaseTags,
        Update_TestCase,
        UpdateTestCaseApiOperationMock,
    )
    from poly.handlers.protobuf.testing_pb2 import (
        FunctionCallAssertion as FunctionCallAssertionProto,
    )
    from poly.handlers.protobuf.testing_pb2 import (
        FunctionCallAssertionArgument as FunctionCallAssertionArgumentProto,
    )
    from poly.handlers.protobuf.testing_pb2 import TestCaseAssertion as TestCaseAssertionProto

logger = logging.getLogger(__name__)

INTERNAL_TO_CHANNEL = {
    "chat.polyai": "voice",
    "webchat.polyai": "webchat",
}

CHANNEL_TO_INTERNAL = {v: k for k, v in INTERNAL_TO_CHANNEL.items()}


ALLOWED_TYPES = ["string", "integer", "float", "boolean"]

# Value types accepted in YAML under another name than the one Dialog Studio stores.
VALUE_TYPE_ALIASES = {"number": "float"}

ALLOWED_ASSERTION_TYPES = ["equals", "any"]

# Tools the platform gives every agent, which a test can assert like a project function.
# `builtin_handoff` is how the agent hands off when the project has handoff reasons.
PLATFORM_TOOL_NAMES = frozenset({"builtin_handoff"})

_INTEGER_PATTERN = re.compile(r"-?[0-9]+")


def _reads_as_value_type(expected_value: str, value_type: str) -> bool:
    """Whether an expected value reads as its value type."""
    text = expected_value.strip()
    if value_type == "integer":
        return bool(_INTEGER_PATTERN.fullmatch(text))
    if value_type == "float":
        try:
            return math.isfinite(float(text))
        except ValueError:
            return False
    if value_type == "boolean":
        return text in ("true", "false")
    return True


SIMULATED_AT_HINT = "an ISO 8601 datetime, e.g. 2026-01-15T09:30:00Z"


def parse_simulated_at(value: str | datetime | None) -> Optional[datetime]:
    """Parse a test clock value into a UTC datetime, or None when unset.

    Accepts an ISO 8601 string (the platform projection format) or a datetime
    (the fallback YAML loader reads unquoted timestamps as one). Naive datetimes
    are assumed to be UTC.
    """
    if value is None or value == "":
        return None

    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(
                f"Invalid simulated_at value '{value}'. Expected {SIMULATED_AT_HINT}"
            ) from exc

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_simulated_at(value: Optional[datetime]) -> Optional[str]:
    """Render a test clock datetime as a canonical UTC ISO 8601 string."""
    if value is None:
        return None
    return value.isoformat().replace("+00:00", "Z")


def format_simulated_at_for_api(value: Optional[str]) -> str:
    """Render a test clock value as Dialog Studio stores it: UTC, with milliseconds.

    Dialog Studio reads the value back from its snapshots in this form
    (2026-01-15T09:30:00.000Z), so sending it the same way keeps a branch's
    state identical whether it is rebuilt from history or loaded from a
    snapshot. An empty string is the explicit "clear" signal.
    """
    parsed = parse_simulated_at(value)
    if parsed is None:
        return ""
    return parsed.isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class FunctionCallArgumentAssertion:
    parameter_name: str
    expected_value: str
    value_type: str
    assertion_type: str = "equals"

    def __post_init__(self):
        # The projection and YAML can hold a bool or number here; the proto field is a string.
        if self.expected_value is not None and not isinstance(self.expected_value, str):
            self.expected_value = json.dumps(self.expected_value)
        if isinstance(self.value_type, str):
            self.value_type = VALUE_TYPE_ALIASES.get(self.value_type, self.value_type)

    def to_yaml_dict(self) -> dict:
        return {
            "parameter_name": self.parameter_name,
            "expected_value": self.expected_value,
            "value_type": self.value_type,
        }

    def to_proto(self) -> FunctionCallAssertionArgumentProto:
        from poly.handlers.protobuf.testing_pb2 import (
            FunctionCallAssertionArgument as FunctionCallAssertionArgumentProto,
        )

        return FunctionCallAssertionArgumentProto(
            value_type=self.value_type,
            assertion_type=self.assertion_type,
            expected_value=self.expected_value,
        )


@dataclass
class FunctionCallAssertion:
    name: str
    arguments: list[FunctionCallArgumentAssertion]
    is_asserted: bool = True

    def __init__(
        self,
        name: str,
        arguments: list[FunctionCallArgumentAssertion | dict],
        is_asserted: bool = True,
    ):
        self.name = name
        self.arguments = [
            FunctionCallArgumentAssertion(**argument) if isinstance(argument, dict) else argument
            for argument in arguments
        ]
        self.is_asserted = is_asserted

    def to_yaml_dict(self) -> dict:
        output = {
            "name": self.name,
            "arguments": [
                arg.to_yaml_dict()
                for arg in sorted(self.arguments, key=lambda arg: arg.parameter_name)
            ],
        }
        if not self.is_asserted:
            output["is_asserted"] = False
        return output

    def to_proto(self) -> FunctionCallAssertionProto:
        from poly.handlers.protobuf.testing_pb2 import (
            FunctionCallAssertion as FunctionCallAssertionProto,
        )

        return FunctionCallAssertionProto(
            name=self.name,
            arguments={arg.parameter_name: arg.to_proto() for arg in self.arguments},
            is_asserted=self.is_asserted,
        )


@dataclass
class TestCaseAssertion(SubResource):
    """Dataclass representing a Prompt Assertion"""

    __test__ = False

    prompts: list[str] = field(default_factory=list)
    function_calls: list[FunctionCallAssertion] = field(default_factory=list)

    def __init__(
        self,
        *,
        resource_id: str,
        name: str,
        prompts: list[str],
        function_calls: list[FunctionCallAssertion | dict],
    ):
        self.resource_id = resource_id
        self.name = name
        self.prompts = prompts
        self.function_calls = [
            FunctionCallAssertion(**function_call)
            if isinstance(function_call, dict)
            else function_call
            for function_call in function_calls
        ]

    def to_yaml_dict(self) -> dict:
        response = {}
        if self.prompts:
            response["prompt_assertions"] = self.prompts
        if self.function_calls:
            # Kept in list order: the test runner expects the calls in this order.
            response["function_call_assertions"] = [
                function_call.to_yaml_dict() for function_call in self.function_calls
            ]
        return response

    @property
    def command_type(self) -> str:
        return "test_case_assertion"

    @property
    def update_command_type(self) -> str:
        return "set_test_case_assertions"

    def _build_assertions_proto(self) -> list[TestCaseAssertionProto]:
        from poly.handlers.protobuf.testing_pb2 import PromptAssertion
        from poly.handlers.protobuf.testing_pb2 import TestCaseAssertion as TestCaseAssertionProto

        assertions = []
        for prompt in self.prompts:
            assertions.append(TestCaseAssertionProto(prompt=PromptAssertion(value=prompt)))
        for function_call in self.function_calls:
            assertions.append(TestCaseAssertionProto(function_call=function_call.to_proto()))
        return assertions

    def build_update_proto(self) -> SetTestCaseAssertions:
        from poly.handlers.protobuf.testing_pb2 import SetTestCaseAssertions

        return SetTestCaseAssertions(
            id=self.resource_id,
            assertions=self._build_assertions_proto(),
        )

    def build_create_proto(self) -> None:
        raise NotImplementedError("Test Case Tags cannot be created")

    def build_delete_proto(self) -> None:
        raise NotImplementedError("Test Case Tags cannot be deleted")


@dataclass
class TestCaseTags(SubResource):
    """Dataclass representing a Test Case Tags"""

    __test__ = False

    tags: list[str] = field(default_factory=list)

    @property
    def command_type(self) -> str:
        return "test_case_tags"

    @property
    def update_command_type(self) -> str:
        return "set_test_case_tags"

    def build_update_proto(self) -> SetTestCaseTags:
        from poly.handlers.protobuf.testing_pb2 import SetTestCaseTags

        return SetTestCaseTags(
            id=self.resource_id,
            tags=self.tags,
        )

    def build_create_proto(self) -> None:
        raise NotImplementedError("Test Case Tags cannot be created")

    def build_delete_proto(self) -> None:
        raise NotImplementedError("Test Case Tags cannot be deleted")


def _header_value(value: Any) -> str:
    """Render a YAML value as the text a carrier would actually send.

    SIP headers are `map<string, string>`, but YAML types unquoted scalars, so
    `x-flag: true` arrives as a Python bool. Plain `str()` would send `"True"`
    — Python's capitalisation, which no carrier and no other client produces.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


@dataclass
class TestCaseSipHeaders(SubResource):
    """Dataclass representing the mock SIP headers on a test case"""

    __test__ = False

    headers: dict[str, str] = field(default_factory=dict)

    @property
    def command_type(self) -> str:
        return "test_case_sip_headers"

    @property
    def update_command_type(self) -> str:
        return "set_test_case_sip_headers"

    def build_update_proto(self) -> SetTestCaseSipHeaders:
        from poly.handlers.protobuf.testing_pb2 import SetTestCaseSipHeaders

        return SetTestCaseSipHeaders(
            id=self.resource_id,
            # map<string, string> on the wire: a header value is always text,
            # unlike an integration attribute.
            sip_headers={str(key): _header_value(value) for key, value in self.headers.items()},
        )

    def build_create_proto(self) -> None:
        raise NotImplementedError("Test Case SIP Headers cannot be created")

    def build_delete_proto(self) -> None:
        raise NotImplementedError("Test Case SIP Headers cannot be deleted")


def _normalise_attribute(value: Any) -> Any:
    """Render a value read back from a Struct the way it was written.

    `google.protobuf.Struct` holds every number as a double, so an attribute
    pushed as `2` returns as `2.0` and would be written back to YAML that way,
    producing a spurious diff on every pull after a push. Integral floats are
    folded back to int; genuine decimals are untouched.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _normalise_attribute(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalise_attribute(item) for item in value]
    return value


def _validate_attribute_value(value: Any, path: str, label: str = "Integration attribute") -> None:
    """Reject values a google.protobuf.Struct cannot carry.

    The fallback YAML loader types unquoted dates, so `expiry: 2026-08-12`
    becomes a `datetime.date` and `Struct.update` fails with a bare
    `ValueError: Unexpected type` naming neither the key nor the file. The
    wire format is JSON, exactly as in the UI, where the type picker offers
    string, number, boolean and JSON and nothing else.
    """
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(
                    f"{label} key {path}.{key!r} must be text — "
                    f"quote it to stop YAML reading it as {type(key).__name__}"
                )
            _validate_attribute_value(item, f"{path}.{key}", label)
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_attribute_value(item, f"{path}[{index}]", label)
        return
    if isinstance(value, (date, datetime)):
        raise ValueError(
            f"{label} '{path}' is a {type(value).__name__}, which the agent "
            f"cannot receive — quote it to send it as text: '{value.isoformat()}'"
        )
    if value is not None and not isinstance(value, (str, int, float, bool)):
        raise ValueError(
            f"{label} '{path}' is a {type(value).__name__}; "
            "only text, numbers, true/false, lists and nested maps are supported"
        )


@dataclass
class TestCaseIntegrationAttributes(SubResource):
    """Dataclass representing the mock integration attributes on a test case"""

    __test__ = False

    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def command_type(self) -> str:
        return "test_case_integration_attributes"

    @property
    def update_command_type(self) -> str:
        return "set_test_case_integration_attributes"

    def to_yaml_dict(self) -> dict:
        return _normalise_attribute(self.attributes)

    def build_update_proto(self) -> SetTestCaseIntegrationAttributes:
        # google.protobuf.Struct, not a string map: values keep their JSON type
        # through to conv.integration_attributes, so a flow branching on
        # `retry_count > 2` sees a number rather than "2".
        from google.protobuf.struct_pb2 import Struct

        from poly.handlers.protobuf.testing_pb2 import SetTestCaseIntegrationAttributes

        attributes = Struct()
        attributes.update(self.attributes)
        return SetTestCaseIntegrationAttributes(
            id=self.resource_id,
            integration_attributes=attributes,
        )

    def build_create_proto(self) -> None:
        raise NotImplementedError("Test Case Integration Attributes cannot be created")

    def build_delete_proto(self) -> None:
        raise NotImplementedError("Test Case Integration Attributes cannot be deleted")


@dataclass
class TestCaseAgentMemory(SubResource):
    """Dataclass representing the mock Agent Memory profile on a test case.

    `None` is not mocked, so the run reads whatever is stored for the caller. `{}` is a
    first-time caller with nothing on file. The two must stay distinct end to end.
    """

    __test__ = False

    memory: Optional[dict[str, Any]] = None

    @property
    def command_type(self) -> str:
        return "test_case_agent_memory"

    @property
    def update_command_type(self) -> str:
        return "set_test_case_agent_memory"

    def to_yaml_dict(self) -> Optional[dict]:
        return None if self.memory is None else _normalise_attribute(self.memory)

    def build_update_proto(self) -> SetTestCaseAgentMemory:
        from poly.handlers.protobuf.testing_pb2 import SetTestCaseAgentMemory

        proto = SetTestCaseAgentMemory(id=self.resource_id)
        if self.memory is not None:
            # SetInParent marks the field present even for `{}`; an unset field clears the mock.
            proto.agent_memory.SetInParent()
            proto.agent_memory.update(self.memory)
        return proto

    def build_create_proto(self) -> None:
        raise NotImplementedError("Test Case Agent Memory cannot be created")

    def build_delete_proto(self) -> None:
        raise NotImplementedError("Test Case Agent Memory cannot be deleted")


def _body_text(body: Any) -> str:
    """The response text a mock body is sent as.

    Sent as text, not as a google.protobuf.Value: a Value holds every number as a
    double, so `2` and `2.0` would arrive identical. Text bodies pass through to
    the function untouched, so its `r.json()` sees exactly what was written.
    """
    return body if isinstance(body, str) else json.dumps(body)


def _parse_body(body: Any) -> Any:
    """Read a body stored as text back into the structure it was written as.

    Text that isn't JSON, or is a JSON string or null, stays as written.
    """
    if not isinstance(body, str):
        return body
    try:
        parsed = json.loads(body)
    except ValueError:
        return body
    return body if parsed is None or isinstance(parsed, str) else parsed


MCP_RESULT_KEYS = {"content", "structuredContent", "isError"}


def _validate_mcp_response(respond: "ApiResponse", label: str) -> None:
    """Raise unless `respond` is an MCP tool's mock: status 200, no headers, a tool result body.

    The body is `content` (text blocks only), `structuredContent` (a mapping) and
    `isError` (a boolean), each optional, as the platform accepts it.
    """
    if respond.status != 200:
        raise ValueError(f"{label}: an MCP tool's mock response is always 200.")
    if respond.headers:
        raise ValueError(f"{label}: an MCP tool's mock response has no headers.")
    body = respond.body
    if not isinstance(body, dict):
        raise ValueError(
            f"{label}: the body must be the tool's result, a mapping with content, "
            "structuredContent and isError."
        )
    unknown = set(body) - MCP_RESULT_KEYS
    if unknown:
        raise ValueError(
            f"{label}: the body has {sorted(unknown)}; a tool's result has only content, "
            "structuredContent and isError."
        )
    content = body.get("content", [])
    if not isinstance(content, list) or not all(
        isinstance(block, dict)
        and set(block) == {"type", "text"}
        and block["type"] == "text"
        and isinstance(block["text"], str)
        for block in content
    ):
        raise ValueError(
            f"{label}: body.content must be a list of text blocks, each {{type: text, text: ...}}."
        )
    if "structuredContent" in body and not isinstance(body["structuredContent"], dict):
        raise ValueError(f"{label}: body.structuredContent must be a mapping.")
    if "isError" in body and not isinstance(body["isError"], bool):
        raise ValueError(f"{label}: body.isError must be true or false.")


def _same_json(left: Any, right: Any) -> bool:
    """Equality that tells `2` from `2.0`, and `1` from `true`, unlike `==`."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _same_json(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(map(_same_json, left, right))
    return left == right


@dataclass(eq=False)
class ApiResponse:
    """A single mocked API response: status, body, and headers.

    `legacy_body` marks a body the platform holds in its old non-text form, which
    lost int vs float, so the next push rewrites it as text.
    """

    status: int = 200
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)
    legacy_body: bool = False

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ApiResponse):
            return NotImplemented
        return (
            self.status == other.status
            and self.headers == other.headers
            and self.legacy_body == other.legacy_body
            and _same_json(self.body, other.body)
        )

    def to_yaml_dict(self) -> dict:
        response: dict[str, Any] = {"status": self.status}
        if self.body is not None:
            response["body"] = self.body
        if self.headers:
            response["headers"] = self.headers
        return response

    def to_proto(self) -> ApiResponseProto:
        from google.protobuf.struct_pb2 import Value

        from poly.handlers.protobuf.testing_pb2 import ApiResponse as ApiResponseProto

        kwargs: dict[str, Any] = {
            "status": self.status,
            "headers": {str(key): _header_value(value) for key, value in self.headers.items()},
        }
        if self.body is not None:
            kwargs["body"] = Value(string_value=_body_text(self.body))
        return ApiResponseProto(**kwargs)

    @classmethod
    def from_dict(cls, data: dict | None, from_projection: bool = False) -> "ApiResponse":
        data = data or {}
        if not isinstance(data, dict):
            raise ValueError(
                f"'respond' must be a mapping with 'status' (and optional 'body'/'headers'), "
                f"got {type(data).__name__}: {data!r}"
            )
        headers = data.get("headers") or {}
        if not isinstance(headers, dict):
            raise ValueError(
                f"'respond.headers' must be a mapping of header name to value, "
                f"got {type(headers).__name__}: {headers!r}"
            )
        body = data.get("body")
        legacy_body = bool(data.get("legacy_body")) or (
            from_projection and not isinstance(body, (str, type(None)))
        )
        return cls(
            status=data.get("status", 200),
            body=_parse_body(body),
            headers=dict(headers),
            legacy_body=legacy_body,
        )


@dataclass
class ApiResponseRule:
    """One rule in a mocked operation's response sequence.

    `repeat` mirrors the platform's semantics: unset means respond once, then
    advance to the next rule. `-1` means respond forever with this rule and is
    only valid on the last rule in the list. `0` and other negative values are
    rejected.
    """

    respond: ApiResponse = field(default_factory=ApiResponse)
    repeat: Optional[int] = None

    def to_yaml_dict(self) -> dict:
        response = {"respond": self.respond.to_yaml_dict()}
        if self.repeat is not None:
            response["repeat"] = self.repeat
        return response

    def to_proto(self) -> ApiResponseRuleProto:
        from poly.handlers.protobuf.testing_pb2 import ApiResponseRule as ApiResponseRuleProto

        kwargs: dict[str, Any] = {"respond": self.respond.to_proto()}
        if self.repeat is not None:
            kwargs["repeat"] = self.repeat
        return ApiResponseRuleProto(**kwargs)

    @classmethod
    def from_dict(cls, data: dict | None, from_projection: bool = False) -> "ApiResponseRule":
        data = data or {}
        if not isinstance(data, dict):
            raise ValueError(
                f"Response rule must be a mapping with 'respond' (and optional 'repeat'), "
                f"got {type(data).__name__}: {data!r}"
            )
        return cls(
            respond=ApiResponse.from_dict(data.get("respond"), from_projection),
            repeat=data.get("repeat"),
        )


@dataclass
class TestCaseApiMocks:
    """Container for the mocked API responses on a test case.

    Keyed by integration name, then operation name, matching how the platform
    references integrations/operations elsewhere and cascades renames/deletes
    from the api-integrations domain into existing mocks. Not itself pushed —
    each (integration, operation) pair is diffed and pushed independently as
    a `TestCaseApiOperationMock`, mirroring `ApiIntegrationEnvironments`.
    """

    __test__ = False

    mocks: dict[str, dict[str, list[ApiResponseRule]]] = field(default_factory=dict)

    def to_yaml_dict(self) -> dict:
        # Integration and operation names are sorted so pulls produce stable YAML; the
        # rules within an operation are a sequence (see `repeat`) and keep their order.
        return {
            integration_name: {
                operation_name: [
                    rule.to_yaml_dict() for rule in self.mocks[integration_name][operation_name]
                ]
                for operation_name in sorted(self.mocks[integration_name])
            }
            for integration_name in sorted(self.mocks)
        }

    @classmethod
    def from_dict(
        cls, data: dict[str, dict[str, list[dict]]] | None, from_projection: bool = False
    ) -> "TestCaseApiMocks":
        data = data or {}
        if not isinstance(data, dict):
            raise ValueError(
                f"api_mocks must be a mapping of integration name to operations, "
                f"got {type(data).__name__}: {data!r}"
            )
        mocks: dict[str, dict[str, list[ApiResponseRule]]] = {}
        for integration_name, operations in data.items():
            operations = operations or {}
            if not isinstance(operations, dict):
                raise ValueError(
                    f"api_mocks.{integration_name} must be a mapping of operation name to a "
                    f"list of response rules, got {type(operations).__name__}: {operations!r}"
                )
            mocks[integration_name] = {}
            for operation_name, rules in operations.items():
                rules = rules or []
                if not isinstance(rules, list):
                    raise ValueError(
                        f"api_mocks.{integration_name}.{operation_name} must be a list of "
                        f"response rules, got {type(rules).__name__}: {rules!r}"
                    )
                parsed_rules = []
                for index, rule in enumerate(rules):
                    try:
                        parsed_rules.append(ApiResponseRule.from_dict(rule, from_projection))
                    except ValueError as exc:
                        raise ValueError(
                            f"api_mocks.{integration_name}.{operation_name}[{index}]: {exc}"
                        ) from exc
                mocks[integration_name][operation_name] = parsed_rules
        return cls(mocks=mocks)

    def has_legacy_body(self) -> bool:
        """Whether any response body is still held in the platform's old non-text form."""
        return any(
            rule.respond.legacy_body
            for operations in self.mocks.values()
            for rules in operations.values()
            for rule in rules
        )

    def validate(
        self, known_integrations: set[str], mcp_integrations: frozenset[str] = frozenset()
    ) -> None:
        """Validate the mocked API responses.

        `known_integrations` is empty when the project's integrations aren't known
        (e.g. no resource_mappings passed in), in which case the integration-name
        check is skipped rather than rejecting everything. A rule for an integration in
        `mcp_integrations` must also be a tool result (see `_validate_mcp_response`).

        Operations aren't tracked as standalone resources, so operation names are
        trusted here the same way the platform trusts them when cascading renames.
        """
        for integration_name, operations in self.mocks.items():
            if utils.is_blank(integration_name):
                raise ValueError("API mock integration name cannot be empty.")
            if known_integrations and integration_name not in known_integrations:
                raise ValueError(f"Unknown API integration in mocks: '{integration_name}'.")
            for operation_name, rules in operations.items():
                if utils.is_blank(operation_name):
                    raise ValueError(
                        f"API mock for integration '{integration_name}' has an empty "
                        "operation name."
                    )
                if not rules:
                    raise ValueError(
                        f"API mock '{integration_name}.{operation_name}' must have at least "
                        "one response rule."
                    )
                for index, rule in enumerate(rules):
                    label = f"API mock '{integration_name}.{operation_name}'[{index}]"
                    status = rule.respond.status
                    if (
                        not isinstance(status, int)
                        or isinstance(status, bool)
                        or not (100 <= status <= 599)
                    ):
                        raise ValueError(
                            f"{label}: status '{status}' must be an HTTP status code (100-599)."
                        )
                    if integration_name in mcp_integrations:
                        _validate_mcp_response(rule.respond, label)
                    if rule.respond.body is not None:
                        _validate_attribute_value(rule.respond.body, f"{label}.body")
                    for header_key in rule.respond.headers:
                        if not isinstance(header_key, str) or not header_key:
                            raise ValueError(f"{label}: header keys must be non-empty text.")
                    if rule.repeat is not None:
                        if (
                            not isinstance(rule.repeat, int)
                            or isinstance(rule.repeat, bool)
                            or rule.repeat == 0
                            or rule.repeat < -1
                        ):
                            raise ValueError(
                                f"{label}: repeat '{rule.repeat}' must be a positive integer or -1."
                            )
                        if rule.repeat == -1 and index != len(rules) - 1:
                            raise ValueError(
                                f"{label}: repeat=-1 (respond forever) is only valid on the "
                                "last response rule for an operation."
                            )


@dataclass
class TestCaseApiOperationMock(SubResource):
    """One (integration, operation) pair's mocked response rules on a test case.

    The backend has no "set the whole api_mocks map" command — each operation's
    rule list is created/updated/deleted independently, so this is pushed as its
    own SubResource per pair, matching how `ApiIntegrationConfig` is pushed per
    environment rather than `ApiIntegration` pushing its environments in one shot.
    """

    __test__ = False

    resource_id: str = ""
    name: str = ""
    integration_name: str = ""
    operation_name: str = ""
    rules: list[ApiResponseRule] = field(default_factory=list)
    test_case_id: str = ""  # Set by parent when yielding from get_new_updated_deleted_subresources

    @property
    def command_type(self) -> str:
        return "test_case_api_operation_mock"

    def build_update_proto(self) -> UpdateTestCaseApiOperationMock:
        from poly.handlers.protobuf.testing_pb2 import UpdateTestCaseApiOperationMock

        return UpdateTestCaseApiOperationMock(
            id=self.test_case_id,
            integration_name=self.integration_name,
            operation_name=self.operation_name,
            responses=[rule.to_proto() for rule in self.rules],
        )

    def build_delete_proto(self) -> DeleteTestCaseApiOperationMock:
        from poly.handlers.protobuf.testing_pb2 import DeleteTestCaseApiOperationMock

        return DeleteTestCaseApiOperationMock(
            id=self.test_case_id,
            integration_name=self.integration_name,
            operation_name=self.operation_name,
        )

    def build_create_proto(self) -> None:
        raise NotImplementedError("Test Case API Operation Mock cannot be created independently.")


@register_resource("test_cases")
@dataclass
class TestCase(YamlResource):
    """Dataclass representing an Dialog Studio Test"""

    __test__ = False

    name: str
    scenario: str
    channel: str
    language: str
    assertions: TestCaseAssertion = None
    tags: TestCaseTags = None
    variant: Optional[str] = None
    caller_number: Optional[str] = None
    simulated_at: Optional[str] = None
    sip_headers: "TestCaseSipHeaders" = None
    integration_attributes: "TestCaseIntegrationAttributes" = None
    api_mocks: "TestCaseApiMocks" = None
    agent_memory: "TestCaseAgentMemory" = None

    @classmethod
    def from_projection(cls, projection: dict) -> dict[str, "TestCase"]:
        """Parse test cases from a projection dict."""
        test_cases = {}
        test_cases_projection = (
            projection.get("testing", {}).get("testCases", {}).get("entities", {})
        )
        if "testing" not in projection or any(
            "scenario" not in tc for tc in test_cases_projection.values()
        ):
            logger.debug("No read access to test cases - they will not be pulled.")
            return {}

        for test_case_id, test_case_data in test_cases_projection.items():
            prompt_assertions = []
            function_assertions = []
            for assertion in test_case_data.get("assertions", []):
                assertion_payload = assertion.get("payload", {})
                if assertion_payload.get("$case") == "prompt":
                    prompt_assertions.append(assertion_payload.get("value").get("value"))
                elif assertion_payload.get("$case") == "functionCall":
                    assertion_value = assertion_payload.get("value", {})
                    arguments = [
                        FunctionCallArgumentAssertion(
                            parameter_name=arg,
                            expected_value=arg_values.get("expectedValue"),
                            value_type=arg_values.get("valueType"),
                        )
                        for arg, arg_values in assertion_value.get("arguments").items()
                    ]
                    function_assertions.append(
                        FunctionCallAssertion(
                            name=assertion_value.get("name"),
                            arguments=arguments,
                            # proto3 drops a false bool from the projection.
                            is_asserted=bool(assertion_value.get("isAsserted", False)),
                        )
                    )
            assertions = TestCaseAssertion(
                resource_id=test_case_id,
                name="assertions",
                prompts=prompt_assertions,
                function_calls=function_assertions,
            )
            tags = TestCaseTags(
                resource_id=test_case_id, name="tags", tags=test_case_data.get("tags", [])
            )
            sip_headers = TestCaseSipHeaders(
                resource_id=test_case_id,
                name="sip_headers",
                headers=test_case_data.get("sipHeaders") or {},
            )
            integration_attributes = TestCaseIntegrationAttributes(
                resource_id=test_case_id,
                name="integration_attributes",
                attributes=test_case_data.get("integrationAttributes") or {},
            )
            # The projection's apiMocks is already flat — {integration: {operation:
            # [rule, ...]}} — matching TestCaseApiMocks.from_dict directly. The
            # integrations/operations/responses wrapper is only the protobuf wire
            # shape used internally between agent-stream's backend and its own
            # store; it never reaches the projection.
            api_mocks = TestCaseApiMocks.from_dict(
                test_case_data.get("apiMocks"), from_projection=True
            )
            # Not `or {}`: null is "not mocked" and {} is a first-time caller.
            agent_memory = TestCaseAgentMemory(
                resource_id=test_case_id,
                name="agent_memory",
                memory=test_case_data.get("agentMemory"),
            )
            test_cases[test_case_id] = cls(
                resource_id=test_case_id,
                name=test_case_data.get("name", ""),
                scenario=test_case_data.get("scenario", ""),
                variant=test_case_data.get("variantId", ""),
                language=test_case_data.get("language", ""),
                channel=test_case_data.get("channel", ""),
                assertions=assertions,
                tags=tags,
                caller_number=test_case_data.get("callerNumber", ""),
                simulated_at=test_case_data.get("simulatedAt"),
                sip_headers=sip_headers,
                integration_attributes=integration_attributes,
                api_mocks=api_mocks,
                agent_memory=agent_memory,
            )
        return test_cases

    def __init__(
        self,
        *,
        resource_id: str,
        name: str,
        scenario: str,
        channel: str,
        language: str,
        assertions: TestCaseAssertion | dict,
        tags: TestCaseTags | dict,
        variant: Optional[str] = None,
        caller_number: Optional[str] = None,
        simulated_at: str | datetime | None = None,
        sip_headers: "TestCaseSipHeaders | dict | None" = None,
        integration_attributes: "TestCaseIntegrationAttributes | dict | None" = None,
        api_mocks: "TestCaseApiMocks | dict | None" = None,
        agent_memory: "TestCaseAgentMemory | dict | None" = None,
    ):
        self.resource_id = resource_id
        self.name = name
        self.scenario = scenario
        self.channel = channel
        if isinstance(assertions, TestCaseAssertion):
            self.assertions = assertions
        else:
            self.assertions = TestCaseAssertion(**assertions)
        if isinstance(tags, TestCaseTags):
            self.tags = tags
        else:
            self.tags = TestCaseTags(**tags)
        self.variant = variant
        self.language = language
        # Trimmed on the way in, matching the platform entity: a stray trailing
        # space is invisible in a YAML file but changes the agent-memory
        # identifier the number resolves to.
        self.caller_number = (
            caller_number.strip() if isinstance(caller_number, str) else caller_number
        )
        self.simulated_at = format_simulated_at(parse_simulated_at(simulated_at))
        # Both are always constructed, even when empty. Clearing a value has to
        # produce a command, and get_new_updated_deleted_subresources works by
        # comparing subresources — an absent one cannot differ from anything.
        if isinstance(sip_headers, TestCaseSipHeaders):
            self.sip_headers = sip_headers
        elif sip_headers:
            self.sip_headers = TestCaseSipHeaders(**sip_headers)
        else:
            self.sip_headers = TestCaseSipHeaders(resource_id=resource_id, name="sip_headers")
        if isinstance(integration_attributes, TestCaseIntegrationAttributes):
            self.integration_attributes = integration_attributes
        elif integration_attributes:
            self.integration_attributes = TestCaseIntegrationAttributes(**integration_attributes)
        else:
            self.integration_attributes = TestCaseIntegrationAttributes(
                resource_id=resource_id, name="integration_attributes"
            )
        if isinstance(api_mocks, TestCaseApiMocks):
            self.api_mocks = api_mocks
        elif api_mocks:
            # resource_to_dict wraps a plain dataclass's field under its own name,
            # unlike a SubResource — so a status-file dict here is {"mocks": {...}}.
            self.api_mocks = TestCaseApiMocks.from_dict(api_mocks.get("mocks", api_mocks))
        else:
            self.api_mocks = TestCaseApiMocks()
        # A dict here is a status-file TestCaseAgentMemory, never the memory itself.
        if isinstance(agent_memory, TestCaseAgentMemory):
            self.agent_memory = agent_memory
        elif isinstance(agent_memory, dict):
            self.agent_memory = TestCaseAgentMemory(**agent_memory)
        else:
            self.agent_memory = TestCaseAgentMemory(resource_id=resource_id, name="agent_memory")

    @property
    def file_path(self) -> str:
        file_name = f"{utils.clean_name(self.name)}.yaml"
        return os.path.join("test_suite", file_name)

    def compute_hash(self) -> str:
        # Push only diffs files whose hash changed. A pulled case with an old-format
        # body hashes apart from its unchanged YAML, so the next push rewrites it as text.
        content_hash = super().compute_hash()
        return f"{content_hash}:legacy-body" if self.api_mocks.has_legacy_body() else content_hash

    def to_yaml_dict(self) -> dict:
        output = {
            "name": self.name,
            "scenario": self.scenario,
            "channel": INTERNAL_TO_CHANNEL.get(self.channel, self.channel),
        }
        output["language"] = self.language
        if self.variant:
            output["variant"] = self.variant

        if self.caller_number:
            output["caller_number"] = self.caller_number

        if self.simulated_at:
            output["simulated_at"] = self.simulated_at

        if tags_list := self.tags.tags:
            output["tags"] = tags_list

        if headers := self.sip_headers.headers:
            output["sip_headers"] = headers

        if attributes := self.integration_attributes.to_yaml_dict():
            output["integration_attributes"] = attributes

        if mocks := self.api_mocks.to_yaml_dict():
            output["api_mocks"] = mocks

        # Written whenever mocked, `{}` included: absent and `{}` mean different callers.
        if (memory := self.agent_memory.to_yaml_dict()) is not None:
            output["agent_memory"] = memory

        if assert_dict := self.assertions.to_yaml_dict():
            output.update(assert_dict)

        return output

    @classmethod
    def from_yaml_dict(
        cls,
        yaml_dict: dict,
        resource_id: str,
        name: str,
        **kwargs,
    ) -> "TestCase":
        resolved_name = yaml_dict.get("name")

        prompts = yaml_dict.get("prompt_assertions", [])
        function_calls = yaml_dict.get("function_call_assertions", [])
        function_assertions = [
            FunctionCallAssertion(
                name=function_call.get("name"),
                arguments=function_call.get("arguments", []),
                is_asserted=function_call.get("is_asserted", True) is not False,
            )
            for function_call in function_calls
        ]
        test_case_assertion = TestCaseAssertion(
            resource_id=resource_id,
            name="assertions",
            prompts=prompts,
            function_calls=function_assertions,
        )

        tags = yaml_dict.get("tags", [])
        test_case_tags = TestCaseTags(resource_id=resource_id, name="tags", tags=tags)

        test_case_sip_headers = TestCaseSipHeaders(
            resource_id=resource_id,
            name="sip_headers",
            headers=yaml_dict.get("sip_headers") or {},
        )
        test_case_integration_attributes = TestCaseIntegrationAttributes(
            resource_id=resource_id,
            name="integration_attributes",
            attributes=yaml_dict.get("integration_attributes") or {},
        )
        test_case_api_mocks = TestCaseApiMocks.from_dict(yaml_dict.get("api_mocks"))
        test_case_agent_memory = TestCaseAgentMemory(
            resource_id=resource_id,
            name="agent_memory",
            memory=yaml_dict.get("agent_memory"),
        )

        channel = yaml_dict.get("channel")
        return cls(
            resource_id=resource_id,
            name=resolved_name,
            scenario=yaml_dict.get("scenario"),
            channel=CHANNEL_TO_INTERNAL.get(channel, channel),
            language=yaml_dict.get("language", ""),
            assertions=test_case_assertion,
            tags=test_case_tags,
            variant=yaml_dict.get("variant"),
            caller_number=yaml_dict.get("caller_number"),
            simulated_at=yaml_dict.get("simulated_at"),
            sip_headers=test_case_sip_headers,
            integration_attributes=test_case_integration_attributes,
            api_mocks=test_case_api_mocks,
            agent_memory=test_case_agent_memory,
        )

    @classmethod
    def to_pretty_dict(
        cls, d: dict, resource_mappings: list[ResourceMapping] = None, **kwargs
    ) -> dict:
        """Return the pretty dictionary."""
        if variant_id := d.get("variant"):
            d["variant"] = (
                utils.resource_name_for_id(variant_id, Variant, resource_mappings) or variant_id
            )
        return d

    @classmethod
    def from_pretty_dict(
        cls,
        yaml_dict: dict,
        resource_mappings: list[ResourceMapping] = None,
        **kwargs,
    ) -> dict:
        """Replace resource names with IDs in a parsed YAML dict."""
        yaml_dict = super().from_pretty_dict(
            yaml_dict, resource_mappings=resource_mappings, **kwargs
        )
        if variant_name := yaml_dict.get("variant"):
            yaml_dict["variant"] = (
                utils.resource_id_for_name(variant_name, Variant, resource_mappings) or variant_name
            )
        return yaml_dict

    @classmethod
    def read_local_resource(
        cls, file_path: str, resource_id: str, resource_name: str, **kwargs
    ) -> "TestCase":
        """Read a local YAML resource, validating name against filename."""
        test_case: TestCase = super().read_local_resource(
            file_path, resource_id=resource_id, resource_name=resource_name, **kwargs
        )

        file_name = os.path.splitext(os.path.basename(file_path))[0]
        expected_file_name = utils.clean_name(test_case.name)

        if file_name != expected_file_name:
            raise ValueError(
                f"Test case name '{test_case.name}' in file {file_name}.yaml does not match "
                f"expected filename: {expected_file_name}.yaml"
            )
        return test_case

    @classmethod
    def discover_resources(cls, base_path: str) -> list[str]:
        """Discover resources of this type in the given base path."""
        tests_path = os.path.join(base_path, "test_suite")
        if not os.path.exists(tests_path):
            return []
        return [
            os.path.join(tests_path, file_name)
            for file_name in os.listdir(tests_path)
            if file_name.endswith(".yaml")
        ]

    def validate(self, resource_mappings: list[ResourceMapping] = None, **kwargs):
        """Validate the test case resource."""
        # Channel is Voice or Webchat
        if self.channel not in INTERNAL_TO_CHANNEL:
            raise ValueError(f"Invalid channel: {self.channel}")

        # Prompt exists
        if utils.is_blank(self.scenario):
            raise ValueError("Scenario is required")

        if not self.language:
            raise ValueError("Language is required")

        configured_languages = {
            m.resource_name
            for m in resource_mappings or []
            if m.resource_type in (DefaultLanguage, AdditionalLanguage)
        }
        if configured_languages and self.language not in configured_languages:
            raise ValueError(
                f"Language '{self.language}' is not configured. "
                f"Available languages: {sorted(configured_languages)}"
            )

        duplicate_tags = sorted({tag for tag in self.tags.tags if self.tags.tags.count(tag) > 1})
        if duplicate_tags:
            raise ValueError(f"Duplicate tags: {duplicate_tags}")

        # Variant is valid if exists
        if self.variant:
            if utils.resource_name_for_id(self.variant, Variant, resource_mappings) is None:
                raise ValueError(f"Variant {self.variant} not found")

        # An unquoted number is the easy mistake here, and a silent one: YAML
        # reads `+447700900000` as the int 447700900000, dropping the leading
        # `+`. Coercing it back to text would send a different number, so this
        # rejects rather than guesses.
        if self.caller_number is not None and not isinstance(self.caller_number, str):
            raise ValueError(
                f"caller_number must be text, got {type(self.caller_number).__name__} "
                f"({self.caller_number}) — quote it so YAML keeps it as written, "
                "including any leading '+' or zeros"
            )

        # Integration attributes carry JSON types through to the agent
        _validate_attribute_value(self.integration_attributes.attributes, "integration_attributes")

        memory = self.agent_memory.memory
        if memory is not None:
            if not isinstance(memory, dict):
                raise ValueError(
                    f"agent_memory must be a mapping of field name to value, got "
                    f"{type(memory).__name__} — use `agent_memory: {{}}` for a first-time caller"
                )
            _validate_attribute_value(memory, "agent_memory", "Agent memory field")

        # API mocks: integration must exist (when the project's integrations are known).
        known_integrations = {
            m.resource_name for m in resource_mappings or [] if m.resource_type is ApiIntegration
        }
        self.api_mocks.validate(known_integrations, kwargs.get("mcp_integrations", frozenset()))

        # `fn` is a global function, `ft` a flow function. Both are assertable.
        known_functions = {
            resource.resource_name
            for resource in resource_mappings or []
            if resource.resource_prefix in ("fn", "ft")
        }
        for function_call in self.assertions.function_calls:
            if not function_call.name:
                raise ValueError("Function call assertion must have a name")
            if (
                known_functions
                and function_call.name not in known_functions
                and function_call.name not in PLATFORM_TOOL_NAMES
            ):
                raise ValueError(f"Unknown function in assertion: {function_call.name}")
            for argument in function_call.arguments:
                if argument.value_type not in ALLOWED_TYPES:
                    raise ValueError(
                        f"Invalid value type for function call assertion argument: {argument.value_type}"
                    )
                if argument.assertion_type not in ALLOWED_ASSERTION_TYPES:
                    raise ValueError(
                        "Invalid assertion type for function call assertion argument: "
                        f"{argument.assertion_type}"
                    )
                # An unset expected value is allowed; Dialog Studio only rejects a blank one.
                if argument.expected_value is None:
                    continue
                if utils.is_blank(argument.expected_value):
                    raise ValueError(
                        "Expected value cannot be blank for function call assertion argument: "
                        f"{argument.parameter_name}"
                    )
                if not _reads_as_value_type(argument.expected_value, argument.value_type):
                    raise ValueError(
                        f"Expected value '{argument.expected_value}' for function call assertion "
                        f"argument '{argument.parameter_name}' is not a valid {argument.value_type}"
                    )

    def _diff_api_mocks(
        self, old_mocks: dict[str, dict[str, list[ApiResponseRule]]]
    ) -> tuple[list[SubResource], list[SubResource]]:
        """Diff api_mocks against `old_mocks`, one (integration, operation) pair at a time.

        There's no "set the whole map" command for api_mocks (unlike sip_headers/
        integration_attributes), so each changed or new pair becomes its own update,
        and each pair present in `old_mocks` but gone from `self.api_mocks.mocks`
        becomes its own delete.
        """
        mocks = self.api_operation_mocks()
        updated: list[SubResource] = [
            mock
            for mock in mocks
            if old_mocks.get(mock.integration_name, {}).get(mock.operation_name) != mock.rules
        ]
        seen_pairs = {(mock.integration_name, mock.operation_name) for mock in mocks}

        deleted: list[SubResource] = [
            TestCaseApiOperationMock(
                resource_id=f"{self.resource_id}:{integration_name}:{operation_name}",
                name="api_mocks",
                integration_name=integration_name,
                operation_name=operation_name,
                test_case_id=self.resource_id,
            )
            for integration_name, operations in old_mocks.items()
            for operation_name in operations
            if (integration_name, operation_name) not in seen_pairs
        ]

        return updated, deleted

    def api_operation_mocks(self) -> list[TestCaseApiOperationMock]:
        """Every (integration, operation) pair's mock on this test case."""
        return [
            TestCaseApiOperationMock(
                resource_id=f"{self.resource_id}:{integration_name}:{operation_name}",
                name="api_mocks",
                integration_name=integration_name,
                operation_name=operation_name,
                rules=rules,
                test_case_id=self.resource_id,
            )
            for integration_name, operations in self.api_mocks.mocks.items()
            for operation_name, rules in operations.items()
        ]

    def get_new_updated_deleted_subresources(
        self, old_resource: Optional["TestCase"] = None
    ) -> tuple[list[SubResource], list[SubResource], list[SubResource]]:
        """Get the new, updated, and deleted subresources within this resource.

        Returns:
            tuple[
                list[SubResource],
                list[SubResource],
                list[SubResource],
            ]: A tuple containing three lists of subresources:
                - New subresources
                - Updated subresources
                - Deleted subresources
        """
        updated = []
        deleted = []

        if not old_resource:
            updated.append(self.assertions)
            updated.append(self.tags)
            if self.sip_headers.headers:
                updated.append(self.sip_headers)
            if self.integration_attributes.attributes:
                updated.append(self.integration_attributes)
            # A new case starts with agentMemory null, so push `{}` too.
            if self.agent_memory.memory is not None:
                updated.append(self.agent_memory)
            mock_updates, mock_deletes = self._diff_api_mocks({})
        else:
            if old_resource.assertions != self.assertions:
                updated.append(self.assertions)
            if old_resource.tags != self.tags:
                updated.append(self.tags)
            # Compared even when now empty, so clearing them pushes a command.
            if old_resource.sip_headers != self.sip_headers:
                updated.append(self.sip_headers)
            if old_resource.integration_attributes != self.integration_attributes:
                updated.append(self.integration_attributes)
            if old_resource.agent_memory.memory != self.agent_memory.memory:
                updated.append(self.agent_memory)
            mock_updates, mock_deletes = self._diff_api_mocks(old_resource.api_mocks.mocks)

        updated.extend(mock_updates)
        deleted.extend(mock_deletes)

        return [], updated, deleted

    @property
    def command_type(self) -> str:
        return "test_case"

    def build_create_proto(self) -> Create_TestCase:
        from poly.handlers.protobuf.testing_pb2 import Create_TestCase

        return Create_TestCase(
            id=self.resource_id,
            name=self.name,
            scenario=self.scenario,
            variant_id=self.variant,
            language=self.language,
            channel=self.channel,
            caller_number=self.caller_number or "",
            # Empty string is the explicit "clear" signal, as for caller_number and
            # variant_id — an omitted optional field reads as "no update" platform-side.
            simulated_at=format_simulated_at_for_api(self.simulated_at),
        )

    def build_update_proto(self) -> Update_TestCase:
        from poly.handlers.protobuf.testing_pb2 import Update_TestCase

        return Update_TestCase(
            id=self.resource_id,
            name=self.name,
            scenario=self.scenario,
            variant_id=self.variant or "",
            language=self.language,
            channel=self.channel,
            caller_number=self.caller_number or "",
            # Empty string is the explicit "clear" signal, as for caller_number and
            # variant_id — an omitted optional field reads as "no update" platform-side.
            simulated_at=format_simulated_at_for_api(self.simulated_at),
        )

    def build_delete_proto(self) -> Delete_TestCase:
        from poly.handlers.protobuf.testing_pb2 import Delete_TestCase

        return Delete_TestCase(id=self.resource_id)
