"""Util functions for resources in ADK

Copyright PolyAI Limited
"""

import ast
import functools
import hashlib
import inspect
import json
import keyword
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import tomllib
import types
import typing
from dataclasses import fields, is_dataclass
from difflib import unified_diff
from enum import Enum
from typing import TYPE_CHECKING, Callable, Optional, TypeVar, Union

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.resolver import VersionedResolver

try:
    import ryaml
except ImportError:  # No ryaml wheel for this platform
    ryaml = None

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

if TYPE_CHECKING:
    from poly.resources.flows import BaseFlowStep
    from poly.resources.resource import ResourceMapping

_STR_TAG = "tag:yaml.org,2002:str"
# Long strings stay on one line, so a wrap never lands next to whitespace that a formatter such
# as prettier would then trim from the line end.
_NO_WRAP = 1_000_000_000
# ruamel's resolver is the strictest reader of these files we support (older ADK versions use
# it), so any string it would read as another type is written quoted.
_resolver = VersionedResolver()
_fallback_loader = YAML(typ="safe")


def _reads_as_other_type(value: str) -> bool:
    return _resolver.resolve(ScalarNode, value, (True, False)) != _STR_TAG


class _DumperMixin:
    def ignore_aliases(self, data) -> bool:
        """Write shared objects out in full rather than as anchors and aliases."""
        return True


class _Dumper(_DumperMixin, yaml.CSafeDumper if hasattr(yaml, "CSafeDumper") else yaml.SafeDumper):
    pass


# libyaml's emitter escapes the whole string when it holds characters beyond U+FFFF (emoji) or a
# tab, so data holding either goes through PyYAML's pure-Python emitter instead.
class _PureDumper(_DumperMixin, yaml.SafeDumper):
    def analyze_scalar(self, scalar):
        """Allow tabs inside block scalars, as YAML does, unless a line starts with one."""
        lines = scalar.split("\n")
        if len(lines) > 1 and "\t" in scalar and not any(line.startswith("\t") for line in lines):
            analysis = super().analyze_scalar(scalar.replace("\t", " "))
            analysis.scalar = scalar
            return analysis
        return super().analyze_scalar(scalar)


def _needs_pure_emitter(data) -> bool:
    if isinstance(data, str):
        return bool(data) and (max(data) > "\uffff" or ("\t" in data and "\n" in data))
    if isinstance(data, dict):
        return any(_needs_pure_emitter(k) or _needs_pure_emitter(v) for k, v in data.items())
    if isinstance(data, (list, tuple)):
        return any(_needs_pure_emitter(item) for item in data)
    return False


def _represent_str(dumper, value: str):
    if "\n" in value:
        return dumper.represent_scalar(_STR_TAG, value, style="|")
    if _reads_as_other_type(value):
        return dumper.represent_scalar(_STR_TAG, value, style="'")
    return dumper.represent_scalar(_STR_TAG, value)


for _cls in (_Dumper, _PureDumper):
    _cls.add_representer(str, _represent_str)
    _cls.add_representer(type(None), lambda d, _: d.represent_scalar("tag:yaml.org,2002:null", ""))
    _cls.add_representer(tuple, yaml.SafeDumper.represent_list)


@functools.cache
def _init_params(cls: type) -> frozenset[str]:
    """Return the names of a class's __init__ parameters, excluding self."""
    return frozenset(inspect.signature(cls.__init__).parameters) - {"self"}


def resource_to_dict(obj) -> dict:
    """Recursively serialize a resource dataclass to a dict.

    Like dataclasses.asdict() but only includes keys that match
    the class's __init__ parameters, so extra dataclass fields
    (e.g. computed or create-only fields) are excluded.
    """
    from dataclasses import fields

    valid_params = _init_params(type(obj))
    result = {}
    for f in fields(obj):
        if f.name not in valid_params:
            continue
        result[f.name] = _serialize_value(getattr(obj, f.name))
    return result


def _serialize_value(value):
    """Recursively serialize a value for status dict storage."""
    from dataclasses import is_dataclass
    from enum import Enum

    if is_dataclass(value) and not isinstance(value, type):
        return resource_to_dict(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, list):
        return [_serialize_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_serialize_value(item) for item in value)
    if isinstance(value, dict):
        return {k: _serialize_value(v) for k, v in value.items()}
    return value


def strip_strings(data):
    """Recursively strip whitespace from the ends of strings and of each line in them.

    A line ending in whitespace, or a string holding U+FEFF (an invisible character pasted in from
    some editors), can't be written as a YAML block scalar, so both are removed to keep multiline
    strings readable.
    """
    if isinstance(data, dict):
        return {k: strip_strings(v) for k, v in data.items()}
    if isinstance(data, list):
        return [strip_strings(item) for item in data]
    if isinstance(data, str):
        stripped = data.replace("\ufeff", "").strip()
        if "\n" in stripped:
            return "\n".join(line.rstrip() for line in stripped.split("\n"))
        return stripped
    return data


def dump_yaml(data, stream=None):
    """Dump data to YAML, with block style for multiline strings.

    Args:
        data: Data structure to dump.
        stream: Optional stream to write to. If None, returns a string.

    Returns:
        str: YAML string if stream is None, otherwise None.
    """
    return yaml.dump(
        data,
        stream,
        Dumper=_PureDumper if _needs_pure_emitter(data) else _Dumper,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
        width=_NO_WRAP,
    )


def load_yaml(content):
    """Load YAML content.

    Args:
        content: YAML string or file-like object.

    Returns:
        Parsed YAML data.
    """
    if not isinstance(content, str):
        content = content.read()
    if ryaml is not None:
        # ryaml reads a byte order mark as the start of a second document
        return ryaml.loads(content.removeprefix("\ufeff"))
    return _fallback_loader.load(content)


def same_yaml_data(a, b) -> bool:
    """Return True if a and b are plain YAML data that dump_yaml renders identically.

    Equality alone is not enough: dicts compare equal regardless of key order, and
    True == 1 == 1.0, yet each of these dumps differently. Comparing the JSON encodings as
    well catches those cases. A False result only means the dumps may differ.

    Args:
        a: Parsed YAML data (dicts, lists and scalars).
        b: Parsed YAML data (dicts, lists and scalars).

    Returns:
        bool: True if dump_yaml(a) == dump_yaml(b) is guaranteed.
    """
    try:
        return a == b and json.dumps(a, default=str) == json.dumps(b, default=str)
    except (TypeError, ValueError):
        return False


def get_diff(original: str, updated: str) -> str:
    """Get the diff between original and updated strings."""

    original_lines = original.splitlines()
    updated_lines = updated.splitlines()

    diff = unified_diff(
        original_lines,
        updated_lines,
        lineterm="",
        fromfile="original",
        tofile="updated",
    )
    return "\n".join(diff)


class MergeConflictError(ValueError):
    """Raised when resource file(s) contain unresolved merge conflict markers.

    Callers pass the offending file path(s); the message is derived from them.
    """

    def __init__(self, file_paths: "str | list[str]"):
        # dedupe: several resources can share one conflicted multi-resource file
        paths = [file_paths] if isinstance(file_paths, str) else list(dict.fromkeys(file_paths))
        self.file_paths = paths
        if len(paths) == 1:
            message = f"{paths[0]} — resolve the conflict markers before continuing"
        else:
            message = "resolve the conflict markers in:\n- " + "\n- ".join(paths)
        super().__init__(message)


class ProjectReadError(ValueError):
    """Raised when several local files can't be read into the project.

    Every file is tried, so the error lists each one that failed. Merge conflicts among them
    are labelled as such.
    """

    def __init__(self, errors: list[ValueError]):
        self.errors = [
            f"Merge conflict: {e}" if isinstance(e, MergeConflictError) else str(e) for e in errors
        ]
        super().__init__("\n".join(self.errors))


def raise_read_errors(errors: list[ValueError]) -> None:
    """Raise the errors from reading local files, if any, as one exception.

    A single error is raised as it is. Merge conflicts alone become one MergeConflictError
    naming every file. Anything else becomes a ProjectReadError listing each error.
    """
    if not errors:
        return
    if len(errors) == 1:
        raise errors[0]
    if all(isinstance(e, MergeConflictError) for e in errors):
        raise MergeConflictError([path for e in errors for path in e.file_paths]) from errors[0]
    raise ProjectReadError(errors) from errors[0]


def raise_if_merge_conflicts(conflict_files: list[str]) -> None:
    """Raise a single aggregated error if any files contain merge conflict markers."""
    if conflict_files:
        raise MergeConflictError(conflict_files)


def contains_merge_conflict(string: str) -> bool:
    """Check if the string contains merge conflict markers."""
    has_start = False
    has_middle = False
    has_end = False
    for line in string.splitlines():
        if "<<<<<<<" in line:
            has_start = True
        elif "=======" in line and has_start:
            has_middle = True
        elif ">>>>>>>" in line and has_middle:
            has_end = True
    return has_start and has_middle and has_end


REFERENCES_PREFIX_MAP = {
    "sms": "twilio_sms",
    "handoff": "ho",
    "attributes": "attr",
    "transition_functions": "ft",
    "global_functions": "fn",
    "entities": "entity",
    "variables": "vrbl",
    "translations": "tn",
}
REFERENCES_PREFIX_MAP_REGEX = {
    reference: re.compile(rf"{{{{{prefix}:([\w-]+)}}}}")
    for reference, prefix in REFERENCES_PREFIX_MAP.items()
}

PREFIX_TO_REFERENCE = {prefix: reference for reference, prefix in REFERENCES_PREFIX_MAP.items()}

# Regex matching any {{prefix:value}} reference in a single pass
_REFERENCE_PATTERN = re.compile(r"\{\{(\w+):([^}]+)\}\}")

# Regex to find variable names defined in function code via conv.state.<name>
# It starts with literal text so the regex engine can jump to each "conv"; the lookbehind after
# it is the word-boundary check, which at the start would run at every position.
CONV_STATE_DOT_NAME = re.compile(r"conv(?<![\w.]conv)\.state\.([a-zA-Z_][a-zA-Z0-9_]*)\b(?!\s*\()")

# Detects the header-ending colon on a def line, ignoring trailing comments
HEADER_END_COLON_RE = re.compile(r":\s*(#.*)?\s*$")


# Not str.isidentifier(): that accepts non-ASCII names the platform's regex rejects.
PYTHON_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")


def validate_python_name(name: str, label: str) -> None:
    """Reject a name the platform would not accept as a Python name.

    Args:
        name: The name to check.
        label: What the name belongs to, used to start the error message
            (e.g. "Function name").

    Raises:
        ValueError: If the name is not an ASCII Python identifier, or is a reserved word.
    """
    if not PYTHON_NAME.fullmatch(name):
        raise ValueError(
            f"{label} '{name}' must be a valid Python identifier: a letter or "
            "underscore followed by letters, digits or underscores"
        )
    if keyword.iskeyword(name):
        raise ValueError(f"{label} '{name}' is a reserved word in Python")


def remove_comments_from_code(code: str) -> str:
    """Return code without comments"""
    clean_code = []
    for line in code.splitlines():
        # remove comments from the line
        line = line.split("#")[0].strip()
        if line:
            clean_code.append(line)

    return "\n".join(clean_code)


def extract_variable_names_from_code(code: str) -> set[str]:
    """Extract variable names used in code via conv.state.<name>"""
    if not code:
        return set()

    names = set(CONV_STATE_DOT_NAME.findall(code))

    return names


def get_references_from_prompt(
    prompt: str, valid_references: list[str] = None, raise_on_invalid: bool = False
) -> dict[str, dict[str, bool]]:
    """Extract references from a prompt string."""
    references: dict[str, dict[str, bool]] = {}
    for reference, regex in REFERENCES_PREFIX_MAP_REGEX.items():
        if valid_references is not None and reference not in valid_references:
            if not raise_on_invalid:
                continue

        references[reference] = {}
        for match in regex.findall(prompt):
            if raise_on_invalid and reference not in valid_references:
                raise ValueError(
                    f"Invalid reference type: {reference} is not a valid reference type for this resource. Valid references are: {valid_references}"
                )
            references[reference][match] = True

    return references


def validate_references(
    references: dict[str, dict[str, bool]],
    resource_mappings: list["ResourceMapping"],
    flow_name: str = None,
) -> tuple[bool, list[str]]:
    """Validate that all references in the prompt are valid.

    Args:
        references (dict[str, dict[str, bool]]): The references to validate.
        resource_mappings (list["ResourceMapping"]): The resource mappings to use for validation.
        flow_name (str): The flow name to use for validation.

    Returns:
        bool: True if all references are valid, False otherwise.
    """
    looking_for = {
        reference: set(values.keys()) for reference, values in references.items() if values
    }

    if not looking_for:
        return True, []

    # Build set of available (reference_type, resource_id) for O(1) lookups
    available = set()
    for rm in resource_mappings:
        if rm.flow_name not in (None, flow_name):
            continue
        ref_type = PREFIX_TO_REFERENCE.get(rm.resource_prefix)
        if ref_type:
            available.add((ref_type, rm.resource_id))

    invalid_references = []
    for reference, ids in looking_for.items():
        for rid in ids:
            if (reference, rid) not in available:
                invalid_references.append(f"{reference}: {rid}")

    return len(invalid_references) == 0, invalid_references


# How many mappings lists each thread keeps tables for. A pull renders resources with the
# original and the incoming mappings in turn, so with one, every switch would rebuild them.
_MAPPINGS_MEMO_SIZE = 4


class _ThreadMappingsMemo(threading.local):
    """Holds each thread's own memo for memo_for_mappings."""

    def __init__(self) -> None:
        # (mappings, len(mappings), {key: table}) for the mappings lists this thread passed
        # most recently, newest first.
        self.memos: list[tuple[list, int, dict]] = []


_thread_mappings_memo = _ThreadMappingsMemo()


def memo_for_mappings(
    mappings: list["ResourceMapping"], key: typing.Hashable, build: Callable[[], _T]
) -> _T:
    """Return build(), reusing the result while the same mappings list is passed again.

    A table derived from the mappings is cached under `key` for as long as calls pass the
    same list object at the same length. Tables are kept for the few lists passed most
    recently, so callers switching between two lists keep both. Each thread keeps its own
    cache, so threads never share or evict each other's tables. A mappings list may be
    extended between calls but must not be edited in place, and callers must not mutate the
    returned table.

    Args:
        mappings: The resource mappings the table is derived from.
        key: Identifies the table among those derived from the same mappings.
        build: Builds the table from the mappings.

    Returns:
        The table built by build(), possibly from an earlier call.
    """
    if not mappings or not isinstance(mappings, list):
        return build()
    memos = _thread_mappings_memo.memos
    index = next((i for i, memo in enumerate(memos) if memo[0] is mappings), None)
    memo = memos.pop(index) if index is not None else None
    if memo is None or memo[1] != len(mappings):
        memo = (mappings, len(mappings), {})
    memos.insert(0, memo)
    del memos[_MAPPINGS_MEMO_SIZE:]
    tables = memo[2]
    if key not in tables:
        tables[key] = build()
    return tables[key]


def _build_reference_lookup(
    resource_mappings: list["ResourceMapping"],
    flow_folder_name: Optional[str],
    names_to_ids: bool,
) -> dict[tuple[str, str], str]:
    """Build the (prefix, from) -> to lookup used by _build_reference_replacer."""
    lookup: dict[tuple[str, str], str] = {}
    for rm in resource_mappings:
        if rm.flow_name and clean_name(rm.flow_name) not in (None, flow_folder_name):
            continue
        if rm.resource_prefix:
            if names_to_ids:
                lookup[(rm.resource_prefix, rm.resource_name)] = rm.resource_id
            else:
                lookup[(rm.resource_prefix, rm.resource_id)] = rm.resource_name
    return lookup


def _build_reference_replacer(
    resource_mappings: list["ResourceMapping"],
    flow_folder_name: str = None,
    *,
    names_to_ids: bool,
) -> "Callable[[re.Match], str]":
    """Build a regex replacer that rewrites {{prefix:from}} references to {{prefix:to}}.

    Args:
        resource_mappings: Mappings providing the name<->id lookup.
        flow_folder_name: Restricts flow-scoped mappings to the current flow.
        names_to_ids: When True, map names -> ids; when False, ids -> names.
    """
    lookup = memo_for_mappings(
        resource_mappings,
        ("refs", flow_folder_name, names_to_ids),
        lambda: _build_reference_lookup(resource_mappings, flow_folder_name, names_to_ids),
    )

    def _replacer(match: re.Match) -> str:
        key = (match.group(1), match.group(2))
        if key in lookup:
            return f"{{{{{key[0]}:{lookup[key]}}}}}"
        return match.group(0)

    return _replacer


def build_reference_swapper(
    resource_mappings: list["ResourceMapping"],
    flow_folder_name: str = None,
    *,
    names_to_ids: bool,
) -> "Callable[[str], str]":
    """Build a reusable swapper that rewrites references in a string.

    Args:
        resource_mappings: Mappings providing the name<->id lookup.
        flow_folder_name: Restricts flow-scoped mappings to the current flow.
        names_to_ids: When True, map names -> ids; when False, ids -> names.

    Returns:
        Callable[[str], str]: Rewrites {{prefix:from}} references in the given string.
    """
    replacer = _build_reference_replacer(
        resource_mappings, flow_folder_name, names_to_ids=names_to_ids
    )
    return lambda prompt: _REFERENCE_PATTERN.sub(replacer, prompt)


def replace_resource_ids_with_names(
    prompt: str,
    resource_mappings: list["ResourceMapping"],
    flow_folder_name: str = None,
) -> str:
    """Replace resource IDs with names in the prompt string."""
    return build_reference_swapper(resource_mappings, flow_folder_name, names_to_ids=False)(prompt)


def replace_resource_names_with_ids(
    prompt: str,
    resource_mappings: list["ResourceMapping"],
    flow_folder_name: str = None,
) -> str:
    """Replace resource names with IDs in the prompt string."""
    return build_reference_swapper(resource_mappings, flow_folder_name, names_to_ids=True)(prompt)


def replace_resource_names_with_ids_in_data(
    data: object,
    resource_mappings: list["ResourceMapping"],
    flow_folder_name: str = None,
) -> object:
    """Replace resource names with IDs in every scalar string leaf of a parsed structure.

    Recursively walks dicts and lists, rewriting {{prefix:name}} references in string
    values; keys and non-string values are left unchanged. Returns freshly constructed
    dict/list containers.
    """
    replacer = _build_reference_replacer(resource_mappings, flow_folder_name, names_to_ids=True)

    def _walk(node: object) -> object:
        if isinstance(node, dict):
            return {k: _walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if isinstance(node, str):
            return _REFERENCE_PATTERN.sub(replacer, node)
        return node

    return _walk(data)


def get_flow_id_from_flow_name(
    formatted_flow_name: str, resource_mappings: list["ResourceMapping"]
) -> tuple[Optional[str], Optional[str]]:
    """Get the flow ID corresponding to the given flow name from resource mappings."""
    for res in resource_mappings:
        if (
            res.resource_type.__name__ == "FlowConfig"
            and clean_name(res.flow_name) == formatted_flow_name
        ):
            return res.resource_id, res.resource_name
    return None, None


def get_flow_name_from_path(file_path: str) -> Optional[str]:
    """Extract the flow name from the file path."""
    parts = os.path.normpath(file_path).split(os.sep)
    if "flows" in parts:
        flow_index = parts.index("flows")
        if flow_index < len(parts) - 1:
            flow_name = parts[flow_index + 1]
            return flow_name
    return None


def compute_hash(content: str) -> str:
    """Compute a hash of the given content string."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _canonicalize_for_hash(obj) -> str | int | float | bool | list | dict:
    """Convert to JSON-serializable form for deterministic hashing."""
    if isinstance(obj, dict):
        return {k: _canonicalize_for_hash(v) for k, v in sorted(obj.items())}
    if isinstance(obj, list):
        return [_canonicalize_for_hash(item) for item in obj]
    if isinstance(obj, (str, int, float, bool, type(None))):
        return obj
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    if isinstance(obj, Enum):
        return obj.value
    return str(obj)


def compute_hash_from_dict(data: dict) -> str:
    """Compute a hash of a dict without YAML serialization. Faster than compute_hash(dump_yaml(data))."""
    canonical = _canonicalize_for_hash(data)
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _format_def_line(line: str) -> str:
    line = line.strip()

    # remove spaces just inside parentheses
    line = re.sub(r"\(\s+", "(", line)
    line = re.sub(r"\s+\)", ")", line)

    # remove space before colon
    line = re.sub(r"\s+:", ":", line)

    # normalize multiple spaces everywhere else
    line = re.sub(r"\s+", " ", line)

    # remove comma after last parameter
    line = re.sub(r",\):$", "):", line)

    # PEP 8: two spaces before inline comment (only the comment-starting #)
    line = re.sub(r"\)\s*:\s*#", "):  #", line)

    return line + "\n"


@functools.lru_cache(maxsize=4)
def parse_python(source: str) -> ast.Module:
    """Parse Python source, reusing the tree for the same source.

    Reading one function file parses the same source in consecutive steps, so they
    share one parse. Trees are about 45 times the size of their source, so only the
    last few are kept. The tree is shared between callers, so it must not be modified.
    """
    return ast.parse(source)


def restore_function_def_line(file_content: str, file_name: str) -> str:
    """Restore the main function definition to be formatted on one line.

    In AS, the main function is the same as the file name and is required
    to be formatted on one line. This function restores the main function
    definition to be formatted on one line.

    Args:
        file_content (str): The file content
        file_name (str): The name of the file and main function to be formatted

    Returns:
        str: The formatted file content
    """

    try:
        tree = parse_python(file_content)
    except SyntaxError:
        return file_content

    fn = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == file_name:
            fn = node
            break

    if fn is None:
        return file_content

    lines = file_content.splitlines(keepends=True)
    i = fn.lineno - 1
    header_lines = []
    end_line = None
    for j in range(i, len(lines)):
        header_lines.append(lines[j])
        if HEADER_END_COLON_RE.search(lines[j]):
            end_line = j
            break

    if end_line is None:
        return file_content

    one_line_header = " ".join(h.strip() for h in header_lines)
    formatted_one_line_header = _format_def_line(one_line_header)

    return "".join(lines[:i]) + formatted_one_line_header + "".join(lines[end_line + 1 :])


# Function files start with `from _gen import *`, which ruff can't see into. F403 flags that import
# and F405 every name it provides, so they are ignored on top of any user config.
_RUFF_CHECK_FIX = ["check", "--fix", "--ignore", "F403,F405"]


@functools.cache
def _ruff_command() -> list[str]:
    """Return the command that runs the ruff installed alongside this package.

    The ruff binary is called directly where it can be found, which saves starting a Python
    interpreter for every call.
    """
    try:
        from ruff.__main__ import find_ruff_bin

        return [os.fsdecode(find_ruff_bin())]
    except (ImportError, FileNotFoundError):
        return [sys.executable, "-m", "ruff"]


def format_code_with_ruff(code: str, file_name: str) -> str:
    """Format the given code string using ruff (no PATH required).

    Uses the ruff installed in the running environment (e.g. as a dependency of this package).

    Args:
        code (str): The code to format.
        file_name (str): The name of the file being formatted.

    Returns:
        str: The formatted code.
    """
    stamp, results = _preformatted
    if code in results and stamp == _config_stamp(_ruff_config_for_stdin(os.getcwd())):
        formatted, error = results[code]
        if error:
            logger.error(f"Ruff formatting failed for {file_name}. {error}")
        return formatted

    ruff_cmd = _ruff_command()

    # Run ruff format
    process = subprocess.run(
        ruff_cmd + ["format", "-"],
        input=code.encode(),
        capture_output=True,
    )
    if process.returncode != 0:
        logger.error(f"Ruff formatting failed for {file_name}. " + process.stderr.decode())
        return code  # Return original code if ruff fails

    output = process.stdout.decode()

    # Run ruff check --fix to apply any additional fixes. Exit code 1 means some problems
    # couldn't be fixed; the fixes it could make are still in its output.
    process = subprocess.run(
        ruff_cmd + _RUFF_CHECK_FIX + ["-"],
        input=output.encode(),
        capture_output=True,
    )

    if process.returncode not in (0, 1):
        logger.error(f"Ruff check --fix failed for {file_name}. " + process.stderr.decode())
        return output  # Return code after format if check fails
    output = process.stdout.decode()

    return output


@functools.lru_cache(maxsize=8)
def _ruff_config_for_stdin(cwd: str) -> Optional[str]:
    """Return the config file ruff uses for code it reads from stdin in cwd, if there is one.

    For stdin, ruff looks from the working directory upwards for `.ruff.toml`, `ruff.toml`, or a
    `pyproject.toml` with a `[tool.ruff]` table, in that order within each directory.
    """
    directory = cwd
    while True:
        for name in (".ruff.toml", "ruff.toml"):
            path = os.path.join(directory, name)
            if os.path.isfile(path):
                return path
        path = os.path.join(directory, "pyproject.toml")
        if os.path.isfile(path):
            try:
                with open(path, "rb") as f:
                    if "ruff" in tomllib.load(f).get("tool", {}):
                        return path
            except (OSError, tomllib.TOMLDecodeError):
                pass
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent


def _config_stamp(config: Optional[str]) -> Optional[tuple[str, int, int]]:
    """Identify a ruff config file's current contents by its path, modification time and size."""
    if config is None:
        return None
    try:
        stat = os.stat(config)
    except OSError:
        return None
    return (config, stat.st_mtime_ns, stat.st_size)


# The latest batch from preformat_with_ruff: the stamp of the stdin config it was formatted with,
# and each code's formatted text with the error ruff reported for it, if any.
_preformatted: tuple[Optional[tuple[str, int, int]], dict[str, tuple[str, Optional[str]]]] = (
    None,
    {},
)

_RUFF_PARSE_ERROR = re.compile(r"Failed to parse .*?code_(?P<index>\d+)\.py:(?P<message>.*)")

# Windows caps a command line at 32,767 characters, so each ruff run is given file names
# adding up to at most this many.
_MAX_FILE_ARGUMENTS_LENGTH = 24_000


def _split_file_arguments(names: list[str]) -> list[list[str]]:
    """Split file names into groups short enough to pass on one command line."""
    groups: list[list[str]] = [[]]
    length = 0
    for name in names:
        if groups[-1] and length + len(name) + 1 > _MAX_FILE_ARGUMENTS_LENGTH:
            groups.append([])
            length = 0
        groups[-1].append(name)
        length += len(name) + 1
    return groups


def preformat_with_ruff(codes: typing.Iterable[str]) -> None:
    """Format many code strings with two ruff runs in total, for format_code_with_ruff to return.

    format_code_with_ruff starts two ruff processes for each call. A caller about to format many
    strings calls this first, and those calls then return the results of this batch, which are
    the same as formatting each string on its own. If ruff fails for any reason other than code
    it can't parse, such as an invalid config, no results are kept, and each call runs ruff
    itself and reports the failure.

    Args:
        codes: The code strings that are about to be formatted.
    """
    global _preformatted
    _preformatted = (None, {})
    unique = list(dict.fromkeys(codes))
    if not unique:
        return
    config = _ruff_config_for_stdin(os.getcwd())
    # Without a cache, ruff leaves no .ruff_cache folder behind, which formatting stdin never does.
    options = ["--no-cache", "--no-force-exclude"] + (["--config", config] if config else [])

    with tempfile.TemporaryDirectory() as directory:
        names = [f"code_{index}.py" for index in range(len(unique))]
        for name, code in zip(names, unique):
            with open(os.path.join(directory, name), "w", encoding="utf-8", newline="") as f:
                f.write(code)

        # ruff leaves files it can't parse as they were, as format_code_with_ruff returns them.
        errors: dict[int, str] = {}
        for command in (["format"], _RUFF_CHECK_FIX):
            for group in _split_file_arguments(names):
                try:
                    process = subprocess.run(
                        _ruff_command() + command + options + group,
                        capture_output=True,
                        cwd=directory,
                    )
                except OSError as error:
                    logger.debug(f"Couldn't run ruff on a batch: {error}")
                    return
                lines = [line for line in process.stderr.decode().splitlines() if line.strip()]
                parse_errors = [m for line in lines if (m := _RUFF_PARSE_ERROR.search(line))]
                if process.returncode not in (0, 1) and (
                    not lines or len(parse_errors) < len(lines)
                ):
                    logger.debug(f"ruff failed on a batch: {process.stderr.decode()}")
                    return
                for match in parse_errors:
                    errors.setdefault(int(match["index"]), match["message"].strip())

        results = {}
        for index, (name, code) in enumerate(zip(names, unique)):
            with open(os.path.join(directory, name), encoding="utf-8", newline="") as f:
                results[code] = (f.read(), errors.get(index))

    _preformatted = (_config_stamp(config), results)


def format_yaml(yaml_content: str, file_name: str) -> str:
    """Format YAML content (no external tools).

    Args:
        yaml_content: Raw YAML string.

    Returns:
        Formatted YAML string, or original on parse error.
    """
    try:
        data = load_yaml(yaml_content)
        if data is None:
            return yaml_content
        return dump_yaml(strip_strings(data))
    except Exception:
        return yaml_content


def format_json(json_content: str) -> str:
    """Format JSON content (no external tools).

    Args:
        json_content: Raw JSON string.

    Returns:
        Formatted JSON string (indent=2, sort_keys=True), or original on parse error.
    """
    try:
        data = json.loads(json_content)
        return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    except Exception:
        return json_content


SPACES_REGEX = re.compile(r"\s+")
NON_LETTER_REGEX = re.compile(r"[^\w\s]", re.UNICODE)
MULTI_UNDERSCORE_REGEX = re.compile(r"_+")


def generate_subresource_id(prefix: str, *scope: str) -> str:
    """Derive a stable subresource id from its scoped name.

    Subresources (function parameters, step conditions, delay responses) are matched by
    name within their parent, so deriving the id from the scoped name means any two
    reads - and any two branches - mint the same id for the same subresource. Parent
    NAMES form the scope, never parent ids: ids are what diverge across branches.

    Args:
        prefix (str): The id prefix, e.g. "CONDITION".
        *scope (str): The scoped name parts, outermost first (e.g. flow name, step
            name, condition name).

    Returns:
        str: ``{prefix}-{8 hex chars}`` derived from the scope, matching the shape of
            randomly minted ids.
    """
    digest = hashlib.sha1("/".join(scope).encode("utf-8")).hexdigest()
    return f"{prefix}-{digest[:8]}"


@functools.cache
def clean_name(name: str, lowercase: bool = True) -> str:
    """Convert a resource name to a folder-friendly format."""
    # Convert to lowercase if requested
    if lowercase:
        name = name.lower()
    # Replace all punctuation with spaces
    name = NON_LETTER_REGEX.sub(" ", name)
    # Replace spaces with underscores
    name = SPACES_REGEX.sub("_", name)
    # Replace multiple underscores with single underscore
    name = MULTI_UNDERSCORE_REGEX.sub("_", name)
    # Trim leading/trailing underscores
    name = name.strip("_")

    return name


def drop_unset(values: dict) -> dict:
    """Drop keys whose value is None, so unset optional fields don't surface as nulls."""
    return {key: value for key, value in values.items() if value is not None}


def resource_name_for_id(
    resource_id: str, resource_type: type, resource_mappings: Optional[list["ResourceMapping"]]
) -> Optional[str]:
    """Return the name of the `resource_type` resource with `resource_id`, or None if unknown."""
    return next(
        (
            mapping.resource_name
            for mapping in resource_mappings or []
            if mapping.resource_type == resource_type and mapping.resource_id == resource_id
        ),
        None,
    )


def resource_id_for_name(
    resource_name: str, resource_type: type, resource_mappings: Optional[list["ResourceMapping"]]
) -> Optional[str]:
    """Return the id of the `resource_type` resource named `resource_name`, or None if unknown."""
    return next(
        (
            mapping.resource_id
            for mapping in resource_mappings or []
            if mapping.resource_type == resource_type and mapping.resource_name == resource_name
        ),
        None,
    )


def to_camel_case(s: str) -> str:
    """Convert a string to camelCase from snake_case"""
    word = "".join(word.capitalize() for word in s.split("_"))
    return word[0].lower() + word[1:]


def to_snake_case(s: str) -> str:
    """Convert a string to snake_case."""
    return "".join([("_" + c.lower()) if c.isupper() else c for c in s]).lstrip("_")


def convert_keys_to_snake_case(dict_obj: dict) -> dict:
    """Convert config keys to snake_case for consistency."""
    return {to_snake_case(k): v for k, v in dict_obj.items()}


def is_blank(value: object) -> bool:
    """Check if a value is empty, counting a whitespace-only string as empty."""
    if isinstance(value, str):
        return not value.strip()
    return not value


def is_valid_language_code(code: str) -> bool:
    """Check if the given code is a valid BCP 47 language code."""
    import langcodes

    return langcodes.tag_is_valid(code)


def _unwrap_optional(hint: type) -> type:
    """Strip Optional[X] / X | None down to X."""
    origin = typing.get_origin(hint)
    if origin is Union or origin is types.UnionType:
        args = [a for a in typing.get_args(hint) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return hint


_SCALAR_TYPES = (str, int, float, bool)


def _matches_scalar(value: object, expected: type) -> bool:
    """Check if a value matches a scalar type, with YAML-aware compatibility.

    bool is excluded from int/float checks because YAML's yes/no auto-cast
    should not silently pass as a number. int is accepted for float because
    YAML parses 500 as int but 500.0 as float — both are valid numerics.
    """
    if expected is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, expected)


@functools.cache
def _field_type_hints(cls: type) -> tuple[tuple[str, object, tuple, tuple], ...]:
    """Return (field name, unwrapped hint, list args, dict args) for each dataclass field."""
    hints = typing.get_type_hints(cls)
    plan = []
    for f in fields(cls):
        hint = _unwrap_optional(hints.get(f.name, type(None)))
        list_args = typing.get_args(hint) if typing.get_origin(hint) is list else ()
        dict_args = typing.get_args(hint) if typing.get_origin(hint) is dict else ()
        plan.append((f.name, hint, list_args, dict_args))
    return tuple(plan)


def check_yaml_field_types(instance: object, _path: str = "") -> None:
    """Validate that scalar and list[scalar] fields have the correct type after YAML parsing."""
    for name, hint, list_args, dict_args in _field_type_hints(type(instance)):
        value = getattr(instance, name)
        if value is None:
            continue
        field_path = f"{_path}.{name}" if _path else name

        if hint in _SCALAR_TYPES and not _matches_scalar(value, hint):
            raise ValueError(
                f"'{field_path}' should be {hint.__name__} but got {type(value).__name__}."
            )
        if list_args and list_args[0] in _SCALAR_TYPES:
            expected_item_type = list_args[0]
            if not isinstance(value, list):
                raise ValueError(
                    f"'{field_path}' should be a list of {expected_item_type.__name__} "
                    f"but got {type(value).__name__}."
                )
            for i, item in enumerate(value):
                if not _matches_scalar(item, expected_item_type):
                    raise ValueError(
                        f"'{field_path}[{i}]' should be {expected_item_type.__name__} "
                        f"but got {type(item).__name__}."
                    )
        if len(dict_args) == 2 and isinstance(value, dict):
            key_type, val_type = dict_args
            for k, v in value.items():
                if key_type in _SCALAR_TYPES and not _matches_scalar(k, key_type):
                    raise ValueError(
                        f"'{field_path}' has key {k!r} which should be {key_type.__name__} "
                        f"but got {type(k).__name__}."
                    )
                if val_type in _SCALAR_TYPES and not _matches_scalar(v, val_type):
                    raise ValueError(
                        f"'{field_path}[{k!r}]' should be {val_type.__name__} "
                        f"but got {type(v).__name__}."
                    )
        if is_dataclass(value) and not isinstance(value, type):
            check_yaml_field_types(value, field_path)


def assign_flow_positions(
    nodes: list["BaseFlowStep"],
    start_node_id: str,
    x_start: float = 0.0,
    y_start: float = 0.0,
    x_gap: float = 600.0,
    y_gap: float = 500.0,
) -> None:
    """Assign positions to flow nodes in a grid layout.

    Args:
        nodes (list[dict]): List of node dictionaries to assign positions to.
        x_start (float): Starting x position.
        y_start (float): Starting y position.
        x_gap (float): Gap between nodes in the x direction.
        y_gap (float): Gap between nodes in the y direction.
    """
    known_positions = [node.position for node in nodes if node.position]

    x_max = x_start
    if known_positions:
        x_max = max(pos["x"] for pos in known_positions)

    # Assign start node position first
    assigning_order: list[BaseFlowStep] = []
    for node in nodes:
        if node.step_id != start_node_id:
            assigning_order.append(node)
        else:
            assigning_order.insert(0, node)

    for node in assigning_order:
        if node.position:
            continue

        if node.step_id == start_node_id and not known_positions:
            node.position = {"x": x_start, "y": y_start}
        else:
            x_max = assign_flow_node_position(
                node,
                nodes,
                visited_node_ids=set(),
                x_start=x_max,
                y_start=y_start,
                x_gap=x_gap,
                y_gap=y_gap,
            )

    # Assign conditions label positions
    for node in nodes:
        if not hasattr(node, "conditions"):
            continue
        for condition in node.conditions:
            if condition.position:
                continue
            # If child_node position condition between parent and child
            if condition.child_step:
                child_node = next((n for n in nodes if n.step_id == condition.child_step), None)
                if child_node and child_node.position and node.position:
                    condition.position = {
                        "x": (node.position["x"] + child_node.position["x"]) / 2,
                        "y": (node.position["y"] + child_node.position["y"]) / 2,
                    }
            elif not condition.exit_flow_position:
                # Collect sibling positions: child nodes and other exit_flow_positions
                sibling_x_positions = []

                # Get positions of child node siblings and other exit_flow_positions
                for other_condition in node.conditions:
                    if other_condition == condition:
                        continue

                    # Check for child node siblings
                    if other_condition.child_step:
                        sibling_node = next(
                            (n for n in nodes if n.step_id == other_condition.child_step),
                            None,
                        )
                        if sibling_node and sibling_node.position:
                            sibling_x_positions.append(sibling_node.position["x"])

                    # Check for other exit_flow_positions
                    if other_condition.exit_flow_position:
                        sibling_x_positions.append(other_condition.exit_flow_position["x"])

                max_x_sibling = (
                    max(sibling_x_positions + [node.position["x"]]) + x_gap
                    if sibling_x_positions
                    else node.position["x"]
                )
                condition.exit_flow_position = {
                    "x": max_x_sibling,
                    "y": node.position["y"] + y_gap,
                }
                condition.position = {
                    "x": (node.position["x"] + condition.exit_flow_position["x"]) / 2,
                    "y": node.position["y"] + y_gap / 2,
                }


def assign_flow_node_position(
    node: "BaseFlowStep",
    nodes: list["BaseFlowStep"],
    visited_node_ids: set[str] = None,
    x_start: float = 0.0,
    y_start: float = 0.0,
    x_gap: float = 600.0,
    y_gap: float = 150.0,
) -> float:
    """Assign positions to flow nodes in a grid layout.

    Args:
        nodes (list[dict]): List of node dictionaries to assign positions to.
        x_start (float): Starting x position.
        y_start (float): Starting y position.
        x_gap (float): Gap between nodes in the x direction.
        y_gap (float): Gap between nodes in the y direction.

    Returns:
        float: The maximum x position assigned.
    """
    if node.position:
        return x_start

    if not visited_node_ids:
        visited_node_ids = set()

    if node.step_id in visited_node_ids:
        # Prevent infinite recursion on cycles
        node.position = {
            "x": x_start + x_gap,
            "y": y_start,
        }
        return node.position["x"]

    # Work out if node has a parent node
    parent_node = None
    max_x_sibling = None
    for potential_parent in nodes:
        if not hasattr(potential_parent, "conditions"):
            continue
        for condition in potential_parent.conditions:
            if condition.child_step == node.step_id:
                parent_node = potential_parent

                if not parent_node.position:
                    # Parent has no position yet, assign it first
                    x_start = assign_flow_node_position(
                        parent_node,
                        nodes,
                        visited_node_ids | {node.step_id},
                        x_start,
                        y_start,
                        x_gap,
                        y_gap,
                    )

                sibling_ids = [
                    c.child_step for c in parent_node.conditions if c.child_step != node.step_id
                ]
                sibling_x_positions = [
                    n.position["x"] for n in nodes if n.step_id in sibling_ids and n.position
                ]
                # Add x positions for end flow conditions
                for c in parent_node.conditions:
                    if c.exit_flow_position and c.child_step not in sibling_ids:
                        sibling_x_positions.append(c.exit_flow_position["x"])

                max_x_sibling = (
                    max(sibling_x_positions + [parent_node.position["x"]]) + x_gap
                    if sibling_x_positions
                    else parent_node.position["x"]
                )
                break

    if parent_node:
        # Position below parent node
        node.position = {
            "x": max_x_sibling,
            "y": parent_node.position["y"] + y_gap,
        }

        return max(x_start, node.position["x"])

    else:
        # Position to the right of the last node
        node.position = {
            "x": x_start + x_gap,
            "y": y_start,
        }
        return node.position["x"]


_WEBCHAT_CONFIG_TYPES: list[str] = [
    "ChatGreeting",
    "ChatSafetyFilters",
    "ChatStylePrompt",
    "ChatLLMSettings",
]


def assign_campaign_positions(
    nodes: list,
    targets: Callable[[object], list[str]],
    x_gap: float = 400.0,
    y_gap: float = 200.0,
) -> None:
    """Give every campaign node without a `position` one, keeping the positions already set.

    A node is placed `x_gap` to the right of the first placed node that routes to it, one
    `y_gap` lower for each sibling already placed there. A node nothing placed routes to goes
    to the right of everything placed so far. Nodes are visited from the trigger along routes,
    so parents are placed before their children.

    Args:
        nodes: Objects with `node_id`, `position` (a `{x, y}` dict or None) and `data`.
        targets: Returns the node ids a node routes to.
    """
    by_id = {node.node_id: node for node in nodes}
    order: list = []
    queue = [node for node in nodes if (node.data or {}).get("type") == "trigger"]
    queue += [node for node in nodes if node not in queue]
    while queue:
        node = queue.pop(0)
        if node in order:
            continue
        order.append(node)
        queue[:0] = [by_id[target] for target in targets(node) if target in by_id]

    parents: dict[str, str] = {}
    for node in order:
        for target in targets(node):
            parents.setdefault(target, node.node_id)

    children_placed: dict[str, int] = {}
    placed_x = [node.position["x"] for node in nodes if node.position]
    for node in order:
        if node.position:
            continue
        parent = by_id.get(parents.get(node.node_id, ""))
        if parent is not None and parent.position:
            count = children_placed.get(parent.node_id, 0)
            children_placed[parent.node_id] = count + 1
            node.position = {
                "x": float(parent.position["x"] + x_gap),
                "y": float(parent.position["y"] + count * y_gap),
            }
        else:
            node.position = {"x": float(max(placed_x) + x_gap) if placed_x else 0.0, "y": 0.0}
        placed_x.append(node.position["x"])


def validate_webchat_siblings(
    self_type: type, resource_mappings: list["ResourceMapping"] | None
) -> None:
    """Raise if some but not all webchat config resources are present."""
    if not resource_mappings:
        return
    sibling_names = [n for n in _WEBCHAT_CONFIG_TYPES if n != self_type.__name__]
    present_types = {rm.resource_type.__name__ for rm in resource_mappings}
    missing = [n for n in sibling_names if n not in present_types]
    if missing:
        raise ValueError(
            f"Webchat config resources must all be present together. Missing: {', '.join(missing)}."
        )
