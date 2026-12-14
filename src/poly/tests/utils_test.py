"""Unit tests for ADK Utils

Copyright PolyAI Limited
"""

import copy
import datetime
import importlib
import importlib.resources
import os
import pkgutil
import platform
import re
import shutil
import sys
import tempfile
import threading
import types
import unittest
from importlib.metadata import requires
from pathlib import Path
from typing import Callable
from unittest.mock import patch

from packaging.requirements import Requirement
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.main import CParser

import poly.resources.resource_utils as resource_utils
from poly import utils
from poly.resources import (
    Entity,
    FlowConfig,
    Function,
    Handoff,
    OutboundCampaignNode,
    ResourceMapping,
    SMSTemplate,
    Variable,
    Variant,
    VariantAttribute,
)
from poly.resources.flows import (
    ASRBiasing,
    ASRConfig,
    BargeInConfig,
    DTMFConfig,
    FlowSettings,
    FlowStep,
    LLMConfig,
    ReasoningEffort,
    StepType,
    VADConfig,
)
from poly.utils import prepush, stub_gen
from poly.utils.locked_file import open_locked, read_locked
from poly.utils.request_context import current_command, running_command, source_headers
from poly.version import __version__


class MergeUtilsTests(unittest.TestCase):
    """Tests for merge and conflict related utilities."""

    def test_merge_strings(self):
        original = "Line 1\nLine 2\nLine 3\nLine 4\nLine 5"
        updated = "Line 1 Updated\nLine 2\nLine 3 Updated\nLine 4\nLine 5"
        incoming = "Line 1\nLine 2\nLine 3 Incoming\nLine 4\nLine 5 Incoming"

        expected = [
            "Line 1 Updated",
            "Line 2",
            "<<<<<<<",
            "Line 3 Updated",
            "=======",
            "Line 3 Incoming",
            ">>>>>>>",
            "Line 4",
            "Line 5 Incoming",
        ]
        expected = "\n".join(expected)
        result = utils.merge_strings(original, updated, incoming)

        self.assertEqual(result, expected)

    def test_merge_strings_no_changes(self):
        original = "Line 1\nLine 2\nLine 3"
        result = utils.merge_strings(original, original, original)
        self.assertEqual(result, original)

    def test_merge_strings_only_updated_changes(self):
        original = "Line 1\nLine 2\nLine 3"
        updated = "Line 1 Updated\nLine 2\nLine 3"
        result = utils.merge_strings(original, updated, original)
        self.assertEqual(result, updated)

    def test_merge_strings_only_incoming_changes(self):
        original = "Line 1\nLine 2\nLine 3"
        incoming = "Line 1\nLine 2\nLine 3 Incoming"
        result = utils.merge_strings(original, original, incoming)
        self.assertEqual(result, incoming)

    def test_merge_strings_both_same_change(self):
        original = "Line 1\nLine 2\nLine 3"
        changed = "Line 1\nLine 2 Changed\nLine 3"
        result = utils.merge_strings(original, changed, changed)
        self.assertEqual(result, changed)

    def test_merge_strings_non_overlapping_changes(self):
        original = "Line 1\nLine 2\nLine 3\nLine 4\nLine 5"
        updated = "Line 1 Updated\nLine 2\nLine 3\nLine 4\nLine 5"
        incoming = "Line 1\nLine 2\nLine 3\nLine 4\nLine 5 Incoming"
        result = utils.merge_strings(original, updated, incoming)
        self.assertEqual(result, "Line 1 Updated\nLine 2\nLine 3\nLine 4\nLine 5 Incoming")

    def test_merge_strings_updated_adds_lines(self):
        original = "Line 1\nLine 3"
        updated = "Line 1\nLine 2 New\nLine 3"
        result = utils.merge_strings(original, updated, original)
        self.assertEqual(result, updated)

    def test_merge_strings_incoming_adds_lines(self):
        original = "Line 1\nLine 3"
        incoming = "Line 1\nLine 2 New\nLine 3"
        result = utils.merge_strings(original, original, incoming)
        self.assertEqual(result, incoming)

    def test_merge_strings_updated_deletes_line(self):
        original = "Line 1\nLine 2\nLine 3"
        updated = "Line 1\nLine 3"
        result = utils.merge_strings(original, updated, original)
        self.assertEqual(result, updated)

    def test_merge_strings_incoming_deletes_line(self):
        original = "Line 1\nLine 2\nLine 3"
        incoming = "Line 1\nLine 3"
        result = utils.merge_strings(original, original, incoming)
        self.assertEqual(result, incoming)

    def test_merge_strings_both_delete_same_line(self):
        original = "Line 1\nLine 2\nLine 3"
        deleted = "Line 1\nLine 3"
        result = utils.merge_strings(original, deleted, deleted)
        self.assertEqual(result, deleted)

    def test_merge_strings_empty_original(self):
        result = utils.merge_strings("", "", "")
        self.assertEqual(result, "")

    def test_merge_strings_empty_original_both_add(self):
        result = utils.merge_strings("", "added by a", "added by b")
        self.assertIn("<<<<<<<", result)
        self.assertIn("added by a", result)
        self.assertIn("added by b", result)

    def test_merge_strings_multiple_conflicts(self):
        original = "A\nB\nC\nD\nE"
        updated = "A1\nB\nC1\nD\nE"
        incoming = "A2\nB\nC2\nD\nE"
        result = utils.merge_strings(original, updated, incoming)
        # Both A and C should have conflicts
        self.assertEqual(result.count("<<<<<<<"), 2)
        self.assertEqual(result.count("======="), 2)
        self.assertEqual(result.count(">>>>>>>"), 2)
        self.assertIn("A1", result)
        self.assertIn("A2", result)
        self.assertIn("C1", result)
        self.assertIn("C2", result)
        # B, D, E should be clean
        self.assertIn("B", result)
        self.assertIn("D", result)
        self.assertIn("E", result)

    def test_merge_strings_conflict_markers_in_result(self):
        """Verify conflict output has correct marker structure."""
        original = "keep\nchange me\nkeep"
        updated = "keep\nversion A\nkeep"
        incoming = "keep\nversion B\nkeep"
        result = utils.merge_strings(original, updated, incoming)
        expected = "\n".join(
            [
                "keep",
                "<<<<<<<",
                "version A",
                "=======",
                "version B",
                ">>>>>>>",
                "keep",
            ]
        )
        self.assertEqual(result, expected)

    def test_merge_strings_with_trailing_newlines(self):
        original = "Line 1\nLine 2\n"
        updated = "Line 1 Updated\nLine 2\n"
        incoming = "Line 1\nLine 2\n"
        result = utils.merge_strings(original, updated, incoming)
        self.assertEqual(result, "Line 1 Updated\nLine 2\n")

    def test_merge_strings_conflict_newline_before_markers(self):
        """Conflict content without trailing newlines gets a newline appended.

        When the last line in a conflict region lacks a trailing newline
        (e.g. file has no final newline), the merge must still place
        ======= and >>>>>>> on their own lines.
        """
        original = "line"
        updated = "updated"
        incoming = "incoming"
        result = utils.merge_strings(original, updated, incoming)
        # Each marker must be on its own line, not glued to content
        self.assertIn("updated\n=======\n", result)
        self.assertIn("incoming\n>>>>>>>\n", result)
        # Full structure check
        self.assertEqual(
            result,
            "<<<<<<<\nupdated\n=======\nincoming\n>>>>>>>\n",
        )

    def test_contains_merge_conflict(self):
        no_merge_conflict_code = """import random
def test_code(conv: Conversation, test_param: int):
    print(random.randint(1, test_param))
        """

        self.assertFalse(resource_utils.contains_merge_conflict(no_merge_conflict_code))

        merge_conflict_code = "\n".join(
            [
                "import random",
                "",
                "<<<<<<<",
                "def test_code(conv: Conversation, test_param: int):",
                "    print(random.randint(1, test_param))",
                "=======",
                "def test_code(conv: Conversation, diff_param: int):",
                "    print(random.randint(1, diff_param))",
                ">>>>>>>",
                "",
            ]
        )

        self.assertTrue(resource_utils.contains_merge_conflict(merge_conflict_code))

        merge_conflict_wrong_order = "\n".join(
            [
                "import random",
                "",
                "=======",
                "def test_code(conv: Conversation, test_param: int):",
                "    print(random.randint(1, test_param))",
                "<<<<<<<",
                "def test_code(conv: Conversation, diff_param: int):",
                "    print(random.randint(1, diff_param))",
                ">>>>>>>",
                "",
            ]
        )
        self.assertFalse(resource_utils.contains_merge_conflict(merge_conflict_wrong_order))


class ImportUtilsTests(unittest.TestCase):
    """Tests for import and file generation utilities."""

    def test_create_import_file_contents(self):
        """Test creating import file contents"""
        contents = utils.create_import_file_contents()

        self.assertIn("# flake8: noqa", contents)
        self.assertIn("# <AUTO GENERATED>", contents)

    def test_create_import_file_contents_exports_and_imports_type_names(self):
        """The contents advertise each exported type and import it from its module."""
        contents = utils.create_import_file_contents()

        self.assertIn('"Conversation"', contents)
        self.assertIn("from .conversation import", contents)

    def test_load_file_class_maps_keys_stub_exports_by_importable_module_name(self):
        """__all__ is read from the committed .py stub modules, keyed by filename."""
        file_class_maps = stub_gen._load_file_class_maps()

        self.assertIn("conversation.py", file_class_maps)
        self.assertIn("Conversation", file_class_maps["conversation.py"])


class GeneratedTypeStubPackageTests(unittest.TestCase):
    """Tests for save_imports turning the poly.types stubs into an importable _gen package.

    These run against the real installed poly.types package, writing _gen into a
    temporary directory, because the value of _gen is that it works as a package
    on disk — something only end-to-end generation can show.
    """

    def setUp(self) -> None:
        """Generate a real _gen package from the installed poly.types stubs."""
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.project_path = tmp_dir.name
        self.gen_dir = Path(self.project_path) / "_gen"

        self._original_sys_path = list(sys.path)
        self._original_pydantic = sys.modules.get("pydantic")

        utils.save_imports(self.project_path)

    def tearDown(self) -> None:
        """Undo the sys.path and sys.modules changes made to import the generated package."""
        sys.path[:] = self._original_sys_path
        for module_name in [n for n in sys.modules if n == "_gen" or n.startswith("_gen.")]:
            del sys.modules[module_name]
        if self._original_pydantic is None:
            sys.modules.pop("pydantic", None)
        else:
            sys.modules["pydantic"] = self._original_pydantic

    def test_stubs_are_written_out_as_importable_py_modules(self):
        """_gen holds .py modules only — a .pyi stub is not importable at runtime."""
        file_names = sorted(path.name for path in self.gen_dir.iterdir() if path.is_file())

        self.assertIn("conversation.py", file_names)
        self.assertIn("api_connector.py", file_names)
        self.assertEqual([name for name in file_names if name.endswith(".pyi")], [])

    def test_subpackages_are_generated_with_their_own_modules(self):
        """Nested stub packages such as connectors/ are copied across, not flattened or dropped."""
        connector_names = sorted(
            path.name for path in (self.gen_dir / "connectors").iterdir() if path.is_file()
        )

        self.assertIn("__init__.py", connector_names)
        self.assertIn("janus_api_connector.py", connector_names)

    def test_every_generated_file_starts_with_linter_suppression_header(self):
        """Stub conventions are not lint-clean as plain .py, so every file opts out of linting."""
        expected_header = ["# flake8: noqa", "# ruff: noqa", "# type: ignore"]

        for path in sorted(self.gen_dir.rglob("*.py")):
            with self.subTest(path.relative_to(self.gen_dir).as_posix()):
                # Copied stub modules open with a copyright line; the generated
                # __init__.py opens with the suppression lines directly.
                first_lines = path.read_text(encoding="utf-8").splitlines()[:4]
                for header_line in expected_header:
                    self.assertIn(header_line, first_lines)

    def test_init_advertises_public_types_but_not_typing_closure_modules(self):
        """__all__ lists the types users write against; api_connector only closes annotations."""
        contents = (self.gen_dir / "__init__.py").read_text(encoding="utf-8")

        self.assertIn("# <AUTO GENERATED>", contents)
        self.assertIn('"Conversation"', contents)
        self.assertNotIn('"ApiConnector"', contents)

    def test_generated_package_imports_and_binds_every_exported_name(self):
        """Importing _gen works and every name in its __all__ is bound at runtime.

        This is the regression guard for the ways stub-to-module conversion has
        broken before: circular imports between modules (conversation and
        api_connector reference each other), module-level annotation-only
        declarations (``X: Any`` binds nothing at runtime, so importing X fails),
        and names re-exported in __all__ that the stubs never defined.
        """
        # The stubs import pydantic, which is not a test dependency.
        sys.modules["pydantic"] = _fake_pydantic()
        sys.path.insert(0, self.project_path)
        importlib.invalidate_caches()

        gen = importlib.import_module("_gen")

        unbound = [name for name in gen.__all__ if not hasattr(gen, name)]
        self.assertEqual(unbound, [])
        self.assertIn("Conversation", gen.__all__)


class CommittedTypeStubTests(unittest.TestCase):
    """Tests for the committed poly.types modules themselves.

    Because the committed files are byte-identical to what _gen ships, they
    must already be importable and self-contained.
    """

    def setUp(self) -> None:
        """Fake pydantic (a runtime-only dependency the stubs import)."""
        self._original_pydantic = sys.modules.get("pydantic")
        sys.modules["pydantic"] = _fake_pydantic()

    def tearDown(self) -> None:
        """Restore pydantic and drop poly.types submodules imported by the walk."""
        if self._original_pydantic is None:
            sys.modules.pop("pydantic", None)
        else:
            sys.modules["pydantic"] = self._original_pydantic
        for module_name in [n for n in sys.modules if n.startswith("poly.types.")]:
            del sys.modules[module_name]

    def test_every_types_module_imports_and_binds_its_exports(self):
        """Import each committed module directly and check its __all__ binds."""
        package = importlib.import_module("poly.types")
        module_names = [
            module.name for module in pkgutil.walk_packages(package.__path__, "poly.types.")
        ]
        self.assertGreater(len(module_names), 30)

        for module_name in module_names:
            with self.subTest(module_name):
                module = importlib.import_module(module_name)
                unbound = [n for n in getattr(module, "__all__", []) if not hasattr(module, n)]
                self.assertEqual(unbound, [])

    def test_no_stub_contains_absolute_runtime_imports(self):
        """The sync relativizes runtime./utils. imports; none may survive."""
        absolute_import = re.compile(r"^(?:from|import) (?:runtime|utils)\b", re.MULTILINE)

        def _walk(pkg):
            for resource in pkg.iterdir():
                if resource.is_dir():
                    yield from _walk(resource)
                elif resource.name.endswith(".py"):
                    yield resource

        for resource in _walk(importlib.resources.files("poly.types")):
            with self.subTest(resource.name):
                match = absolute_import.search(resource.read_text(encoding="utf-8"))
                self.assertIsNone(match)


def _fake_pydantic() -> types.ModuleType:
    """A stand-in for the pydantic names the stubs import."""
    fake = types.ModuleType("pydantic")
    fake.BaseModel = fake.Json = object
    fake.StrictBool, fake.StrictStr = bool, str
    return fake


class CodeUtilsTests(unittest.TestCase):
    """Tests for code manipulation and formatting utilities."""

    def test_format_code_with_ruff_keeps_fixes_when_problems_remain(self):
        # The unused import can be fixed; the undefined name can't.
        code = "import os\n\n\ndef f():\n    return undefined_name\n"

        formatted = resource_utils.format_code_with_ruff(code, "f")

        self.assertNotIn("import os", formatted)
        self.assertIn("return undefined_name", formatted)

    def test_format_code_with_ruff_finds_no_problems_in_a_clean_function_file(self):
        code = (
            "from _gen import *\n\n\n"
            '@func_description("Says hello")\n'
            "def greet(conv: Conversation):\n"
            "    return conv.state\n"
        )

        real_run = resource_utils.subprocess.run
        exit_codes = []

        def run(*args, **kwargs):
            process = real_run(*args, **kwargs)
            exit_codes.append(process.returncode)
            return process

        with patch.object(resource_utils.subprocess, "run", side_effect=run):
            formatted = resource_utils.format_code_with_ruff(code, "greet")

        self.assertEqual(formatted, code)
        self.assertEqual(exit_codes, [0, 0])  # ruff format, then ruff check --fix

    def test_preformat_with_ruff_matches_formatting_each_code(self):
        codes = [
            "values=[1,2 ,3]\n",
            "import os\n\n\ndef f():\n    return undefined_name\n",
            "def f(:\n    pass\n",
            "values=[1,2 ,3]\n",
        ]
        logger_name = resource_utils.logger.name

        with patch.object(resource_utils, "_preformatted", (None, {})):
            with self.assertLogs(logger_name, "ERROR"):
                one_at_a_time = [resource_utils.format_code_with_ruff(code, "f") for code in codes]
            resource_utils.preformat_with_ruff(codes)
            with (
                patch.object(resource_utils.subprocess, "run", side_effect=AssertionError),
                self.assertLogs(logger_name, "ERROR") as logs,
            ):
                together = [resource_utils.format_code_with_ruff(code, "f") for code in codes]

        self.assertEqual(together, one_at_a_time)
        self.assertIn("Ruff formatting failed for f.", "\n".join(logs.output))

    def _work_in_temp_dir(self) -> str:
        """Change into a new temp dir until the test ends, and return its path."""
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory)
        return directory

    def test_preformat_with_ruff_splits_a_long_list_of_files(self):
        codes = [f"values=[{index},2 ,3]\n" for index in range(5)]
        one_at_a_time = [resource_utils.format_code_with_ruff(code, "f") for code in codes]

        with (
            patch.object(resource_utils, "_preformatted", (None, {})),
            # Room for the names of two files per ruff run.
            patch.object(resource_utils, "_MAX_FILE_ARGUMENTS_LENGTH", 20),
            patch.object(
                resource_utils.subprocess, "run", wraps=resource_utils.subprocess.run
            ) as run,
        ):
            resource_utils.preformat_with_ruff(codes)
            self.assertEqual(run.call_count, 6)
            for call in run.call_args_list:
                self.assertLessEqual(len([a for a in call.args[0] if a.endswith(".py")]), 2)
            run.side_effect = AssertionError
            together = [resource_utils.format_code_with_ruff(code, "f") for code in codes]

        self.assertEqual(together, one_at_a_time)

    def test_preformat_with_ruff_keeps_nothing_when_ruff_fails(self):
        directory = self._work_in_temp_dir()
        with open(os.path.join(directory, "ruff.toml"), "w", encoding="utf-8") as f:
            f.write('line-length = "long"\n')
        code = "values=[1,2 ,3]\n"

        with patch.object(resource_utils, "_preformatted", (None, {})):
            resource_utils.preformat_with_ruff([code])
            with self.assertLogs(resource_utils.logger.name, "ERROR") as logs:
                formatted = resource_utils.format_code_with_ruff(code, "f")

        self.assertEqual(formatted, code)
        self.assertIn("Ruff formatting failed for f.", "\n".join(logs.output))

    def test_preformat_with_ruff_results_are_dropped_when_the_config_changes(self):
        directory = self._work_in_temp_dir()
        config_path = os.path.join(directory, "ruff.toml")
        with open(config_path, "w", encoding="utf-8") as f:
            f.write("line-length = 100\n")
        code = "values = [111111, 222222, 333333]\n"

        with patch.object(resource_utils, "_preformatted", (None, {})):
            resource_utils.preformat_with_ruff([code])
            with open(config_path, "w", encoding="utf-8") as f:
                f.write("line-length = 20\n")
            formatted = resource_utils.format_code_with_ruff(code, "f")

        self.assertEqual(formatted, "values = [\n    111111,\n    222222,\n    333333,\n]\n")

    def test_restore_function_def_line(self):
        # Test restoring function definition line
        expected_function_def_line = "def test_code(conv: Conversation, param1: str, param2: int):"

        contents = """import random
def test_code(
    conv: Conversation, param1: str, param2: int
):
    print(random.randint(1, param2))
        """

        restored_code = resource_utils.restore_function_def_line(contents, "test_code")
        self.assertIn(
            expected_function_def_line,
            restored_code,
        )

        one_line_code = """import random
def test_code(conv: Conversation, param1: str, param2: int):
    print(random.randint(1, param2))
        """

        restored_code = resource_utils.restore_function_def_line(one_line_code, "test_code")
        self.assertIn(
            expected_function_def_line,
            restored_code,
        )

        multi_line_code = """import random
def test_code(
    conv: Conversation,
    param1: str,
    param2: int
):
    print(random.randint(1, param2))
        """

        restored_code = resource_utils.restore_function_def_line(multi_line_code, "test_code")
        self.assertIn(
            expected_function_def_line,
            restored_code,
        )

        multi_line_code_comma = """import random
def test_code(
    conv: Conversation,
    param1: str,
    param2: int,
):
    print(random.randint(1, param2))
        """

        restored_code = resource_utils.restore_function_def_line(multi_line_code_comma, "test_code")
        self.assertIn(
            expected_function_def_line,
            restored_code,
        )

        with_docstring_code = """import random
def test_code(
    conv: Conversation,
    param1: str,
    param2: int
):
    \"\"\"This is a docstring.\"\"\"
    print(random.randint(1, param2))
        """

        restored_code = resource_utils.restore_function_def_line(with_docstring_code, "test_code")
        self.assertIn(
            expected_function_def_line,
            restored_code,
        )

        with_decorator_code = """import random
@decorator
def test_code(
    conv: Conversation,
    param1: str,
    param2: int
):
    print(random.randint(1, param2))
        """

        restored_code = resource_utils.restore_function_def_line(with_decorator_code, "test_code")
        self.assertIn(
            expected_function_def_line,
            restored_code,
        )

        invalid_code = """import random
def test_code(
    conv: Conversation,
    param1: str,
    param2: int
):
    print(random.randint(1, param2
        """
        restored_code = resource_utils.restore_function_def_line(invalid_code, "test_code")
        self.assertEqual(restored_code, invalid_code)

    def test_restore_function_def_line_with_inline_comment(self):
        """Test that inline comments after the colon don't break header detection."""
        code = (
            "def test_code(\n"
            "    conv: Conversation, flow: Flow\n"
            "):  # custom inline comment\n"
            '    """Stub..."""\n'
            "    pass\n"
            "\n"
            "def other_func(card) -> set:\n"
            "    return card.number[:6]\n"
        )
        expected_code = (
            "def test_code(conv: Conversation, flow: Flow):  # custom inline comment\n"
            '    """Stub..."""\n'
            "    pass\n"
            "\n"
            "def other_func(card) -> set:\n"
            "    return card.number[:6]\n"
        )
        restored = resource_utils.restore_function_def_line(code, "test_code")
        self.assertEqual(restored, expected_code)
        # Comments with multiple colons should also be preserved on the def line.
        code_multi_colon = (
            "def test_code(\n"
            "    conv: Conversation\n"
            "):  # note: this is important: do not remove\n"
            "    pass\n"
        )
        expected_code_multi_colon = (
            "def test_code(conv: Conversation):  # note: this is important: do not remove\n"
            "    pass\n"
        )
        restored = resource_utils.restore_function_def_line(code_multi_colon, "test_code")
        self.assertEqual(restored, expected_code_multi_colon)

    def test_restore_function_def_line_comment_with_hash_in_body(self):
        """Test that a # inside the comment text is not double-spaced."""
        code = "def test_code(\n    conv: Conversation\n):  # see issue #123\n    pass\n"
        expected = "def test_code(conv: Conversation):  # see issue #123\n    pass\n"
        restored = resource_utils.restore_function_def_line(code, "test_code")
        self.assertEqual(restored, expected)

    def test_get_diff(self):
        """Test getting diff between strings"""
        original = "line1\nline2\nline3"
        updated = "line1\nmodified line2\nline3"

        diff = resource_utils.get_diff(original, updated)

        self.assertIn("line2", diff)
        self.assertIn("modified line2", diff)


class StringUtilsTests(unittest.TestCase):
    """Tests for string manipulation and formatting utilities."""

    def test_clean_name(self):
        alphanumeric = "Valid Name 123"
        self.assertEqual(resource_utils.clean_name(alphanumeric), "valid_name_123")

        punctuation = "This is a Test_Name! With@Special#Chars$ %^&*()"
        cleaned_name = resource_utils.clean_name(punctuation)
        self.assertEqual(cleaned_name, "this_is_a_test_name_with_special_chars")

        allow_uppercase = "ThisIsATestName"
        self.assertEqual(
            resource_utils.clean_name(allow_uppercase, lowercase=False), "ThisIsATestName"
        )

        allow_non_english = "こんにちは"
        self.assertEqual(
            resource_utils.clean_name(allow_non_english, lowercase=False), "こんにちは"
        )

    def test_to_snake_case(self):
        camel_case = "ThisIsATestName"
        self.assertEqual(resource_utils.to_snake_case(camel_case), "this_is_a_test_name")

        mixed_case = "thisIsAnotherTestName"
        self.assertEqual(resource_utils.to_snake_case(mixed_case), "this_is_another_test_name")

    def test_to_camel_case(self):
        snake_case = "this_is_a_test_name"
        self.assertEqual(resource_utils.to_camel_case(snake_case), "thisIsATestName")

        mixed_case = "this_is_another_test_name"
        self.assertEqual(resource_utils.to_camel_case(mixed_case), "thisIsAnotherTestName")


class SameYamlDataTests(unittest.TestCase):
    """same_yaml_data is True only when dump_yaml is guaranteed to render both sides the same."""

    def test_equal_data_is_same(self):
        data = {
            "entities": [
                {"name": "a", "enabled": True, "count": 1, "ratio": 0.5, "tags": ["x", "y"]},
                {"name": "b", "nested": {"list": [[1, 2], [3]], "empty": None}},
            ]
        }

        self.assertTrue(resource_utils.same_yaml_data(data, copy.deepcopy(data)))

    def test_values_that_compare_equal_but_dump_differently_are_not_same(self):
        cases = {
            "key order": ({"a": 1, "b": 2}, {"b": 2, "a": 1}),
            "True vs 1": ({"a": True}, {"a": 1}),
            "1 vs 1.0": ({"a": 1}, {"a": 1.0}),
            "-0.0 vs 0.0": ({"a": -0.0}, {"a": 0.0}),
            "True key vs 1 key": ({True: "x"}, {1: "x"}),
            "nested key order": ({"a": [{"x": 1, "y": 2}]}, {"a": [{"y": 2, "x": 1}]}),
        }
        for label, (a, b) in cases.items():
            with self.subTest(label):
                self.assertEqual(a, b)
                self.assertNotEqual(resource_utils.dump_yaml(a), resource_utils.dump_yaml(b))
                self.assertFalse(resource_utils.same_yaml_data(a, b))

    def test_different_values_are_not_same(self):
        cases = {
            "date vs str": ({"a": datetime.date(2024, 1, 1)}, {"a": "2024-01-01"}),
            "int key vs str key": ({1: "x"}, {"1": "x"}),
            "nested list item": ({"a": [[1, 2]]}, {"a": [[1, 3]]}),
            "list length": ({"a": [1]}, {"a": [1, 1]}),
        }
        for label, (a, b) in cases.items():
            with self.subTest(label):
                self.assertFalse(resource_utils.same_yaml_data(a, b))

    def test_nan_is_never_same(self):
        self.assertFalse(
            resource_utils.same_yaml_data({"a": float("nan")}, {"a": float("nan")})
        )

    def test_unserialisable_keys_are_not_same(self):
        key = datetime.date(2024, 1, 1)

        self.assertFalse(resource_utils.same_yaml_data({key: "x"}, {key: "x"}))


class GenerateSubresourceIdTests(unittest.TestCase):
    """Tests for generate_subresource_id deriving ids from a subresource's scoped name.

    Subresources (conditions, parameters, delay responses) are matched by name inside
    their parent, so deriving the id from that scoped name is what makes two reads - and
    two branches - agree on an id instead of each minting a random one.
    """

    def test_same_scope_always_yields_the_same_id(self):
        """The same scope derives the same id, however many times it is asked for."""
        first = resource_utils.generate_subresource_id(
            "CONDITION", "Booking Flow", "Greeting", "Go to menu"
        )
        second = resource_utils.generate_subresource_id(
            "CONDITION", "Booking Flow", "Greeting", "Go to menu"
        )

        self.assertEqual(first, second)

    def test_id_has_the_shape_of_a_randomly_minted_id(self):
        """Derived ids must be drop-in replacements for the random ids they replaced."""
        derived = resource_utils.generate_subresource_id("PARAMETER", "look_up_booking", "ref")

        self.assertRegex(derived, r"^PARAMETER-[a-f0-9]{8}$")

    def test_different_scopes_yield_different_ids(self):
        """The same condition name under a different step is a different subresource."""
        under_greeting = resource_utils.generate_subresource_id(
            "CONDITION", "Booking Flow", "Greeting", "Go to menu"
        )
        under_farewell = resource_utils.generate_subresource_id(
            "CONDITION", "Booking Flow", "Farewell", "Go to menu"
        )

        self.assertNotEqual(under_greeting, under_farewell)

    def test_scope_order_is_significant(self):
        """Scope parts are ordered outermost first, so swapping them is a different scope."""
        flow_then_step = resource_utils.generate_subresource_id("CONDITION", "booking", "greeting")
        step_then_flow = resource_utils.generate_subresource_id("CONDITION", "greeting", "booking")

        self.assertNotEqual(flow_then_step, step_then_flow)

    def test_different_prefixes_yield_different_ids(self):
        """Two kinds of subresource sharing a scope must not share an id."""
        condition = resource_utils.generate_subresource_id("CONDITION", "greet", "confirm")
        parameter = resource_utils.generate_subresource_id("PARAMETER", "greet", "confirm")

        self.assertNotEqual(condition, parameter)


class ResourceReferenceTests(unittest.TestCase):
    """Tests for resource reference extraction and manipulation."""

    def test_get_references_from_prompt_all_types(self):
        prompt = (
            "Use the following resources:\n"
            "- {{twilio_sms:sms-id}} and {{twilio_sms:sms-id-2}}\n"
            "- {{ho:handoff-id}}\n"
            "- {{attr:attribute-id}}\n"
            "- {{ft:transition_function_id}}\n"
            "- {{fn:global_function_id}}\n"
            "- {{entity:entity_id}}\n"
            "- {{vrbl:customer_name}}\n"
            "- {{tn:translation_key}}\n"
            "Provide the latest weather and news updates."
        )

        references = resource_utils.get_references_from_prompt(prompt)
        expected_references = {
            "sms": {"sms-id": True, "sms-id-2": True},
            "handoff": {"handoff-id": True},
            "attributes": {"attribute-id": True},
            "transition_functions": {"transition_function_id": True},
            "global_functions": {"global_function_id": True},
            "entities": {"entity_id": True},
            "variables": {"customer_name": True},
            "translations": {"translation_key": True},
        }
        self.assertEqual(references, expected_references)

    def test_get_references_from_prompt_subset(self):
        prompt = (
            "Use the following resources:\n"
            "- {{twilio_sms:sms-id}}\n"
            "- {{handoff:handoff-id}}\n"
            "- {{attr:attribute-id}}\n"
            "- {{ft:transition_function_id}}\n"
            "- {{fn:global_function_id}}\n"
            "- {{entity:entity_id}}\n"
            "Provide the latest weather and news updates."
        )

        subset_references = resource_utils.get_references_from_prompt(
            prompt, valid_references=["sms", "attributes", "entities"]
        )
        expected_subset = {
            "sms": {"sms-id": True},
            "attributes": {"attribute-id": True},
            "entities": {"entity_id": True},
        }
        self.assertEqual(subset_references, expected_subset)

    def test_get_references_from_prompt_no_references(self):
        no_ref_prompt = "This prompt has no resource references."
        no_references = resource_utils.get_references_from_prompt(no_ref_prompt)
        expected = {
            "attributes": {},
            "entities": {},
            "sms": {},
            "handoff": {},
            "transition_functions": {},
            "global_functions": {},
            "translations": {},
            "variables": {},
        }
        self.assertEqual(no_references, expected)

    def test_get_references_from_prompt_variables(self):
        """Test extracting {{vrbl:variable_name}} references from prompts."""
        prompt = (
            "Hello {{vrbl:customer_name}}, your order {{vrbl:order_id}} is ready. "
            "Use {{vrbl:promo_code}} for a discount."
        )
        references = resource_utils.get_references_from_prompt(prompt)
        expected = {
            "variables": {"customer_name": True, "order_id": True, "promo_code": True},
        }
        self.assertEqual(references["variables"], expected["variables"])

    def test_extract_variable_names_from_code(self):
        """Test extracting variable names from conv.state.<name> in function code."""
        code_empty = ""
        self.assertEqual(resource_utils.extract_variable_names_from_code(code_empty), set())

        code_no_vars = "def foo(conv: Conversation):\n    return 'hello'"
        self.assertEqual(resource_utils.extract_variable_names_from_code(code_no_vars), set())

        code_single = "def foo(conv: Conversation):\n    x = conv.state.customer_name"
        self.assertEqual(
            resource_utils.extract_variable_names_from_code(code_single),
            {"customer_name"},
        )

        code_multiple = """
def process(conv: Conversation):
    name = conv.state.customer_name
    order = conv.state.order_id
    return conv.state.order_id
"""
        self.assertEqual(
            resource_utils.extract_variable_names_from_code(code_multiple),
            {"customer_name", "order_id"},
        )

        code_underscore = "conv.state.my_var_name"
        self.assertEqual(
            resource_utils.extract_variable_names_from_code(code_underscore),
            {"my_var_name"},
        )

    def test_extract_variable_names_only_at_a_word_boundary(self):
        """conv.state.<name> counts only when conv isn't part of a longer name or attribute."""
        cases = {
            "conv.state.a": {"a"},
            "(conv.state.b)": {"b"},
            "x = 1\nconv.state.c = 2": {"c"},
            "é conv.state.d": {"d"},
            "myconv.state.e": set(),
            "_conv.state.f": set(),
            "self.conv.state.g": set(),
            "éconv.state.h": set(),
            "conv.state.method()": set(),
            "conv.state.method ()": set(),
            "conv .state.i": set(),
            "conv.conv.state.j": set(),
            "myconv.state.k + conv.state.l": {"l"},
        }
        for code, expected in cases.items():
            with self.subTest(code=code):
                self.assertEqual(resource_utils.extract_variable_names_from_code(code), expected)


class ValidateReferencesTests(unittest.TestCase):
    """Direct unit tests for validate_references."""

    def test_validate_references_empty(self):
        """Empty references return valid."""
        valid, invalid = resource_utils.validate_references({}, [])
        self.assertTrue(valid)
        self.assertEqual(invalid, [])

        valid, invalid = resource_utils.validate_references({"attributes": {}, "variables": {}}, [])
        self.assertTrue(valid)
        self.assertEqual(invalid, [])

    def test_validate_references_valid(self):
        """All references in mappings return valid."""
        mappings = [
            ResourceMapping(
                resource_id="attr-customer",
                resource_name="customer",
                resource_type=VariantAttribute,
                file_path="config/variant_attributes.yaml/variant_attributes/customer",
                flow_name=None,
                resource_prefix="attr",
            ),
            ResourceMapping(
                resource_id="VAR-my_var",
                resource_name="my_var",
                resource_type=Variable,
                file_path="variables/my_var",
                flow_name=None,
                resource_prefix="vrbl",
            ),
        ]
        references = {"attributes": {"attr-customer": True}, "variables": {"VAR-my_var": True}}
        valid, invalid = resource_utils.validate_references(references, mappings)
        self.assertTrue(valid)
        self.assertEqual(invalid, [])

    def test_validate_references_invalid(self):
        """Missing references return invalid list."""
        mappings = [
            ResourceMapping(
                resource_id="attr-customer",
                resource_name="customer",
                resource_type=VariantAttribute,
                file_path="config/variant_attributes.yaml/variant_attributes/customer",
                flow_name=None,
                resource_prefix="attr",
            ),
        ]
        references = {
            "attributes": {"attr-customer": True, "attr-nonexistent": True},
            "variables": {"VAR-missing": True},
        }
        valid, invalid = resource_utils.validate_references(references, mappings)
        self.assertFalse(valid)
        self.assertEqual(
            set(invalid),
            {"attributes: attr-nonexistent", "variables: VAR-missing"},
        )

    def test_validate_references_flow_name_scoping(self):
        """Flow-scoped resources only match when flow_name matches."""
        mappings = [
            ResourceMapping(
                resource_id="FUNCTION-flow_a_func",
                resource_name="flow_a_func",
                resource_type=Function,
                file_path="flows/flow_a/functions/flow_a_func.py",
                flow_name="Flow A",
                resource_prefix="ft",
            ),
        ]
        references = {"transition_functions": {"FUNCTION-flow_a_func": True}}
        valid, invalid = resource_utils.validate_references(
            references, mappings, flow_name="Flow A"
        )
        self.assertTrue(valid)
        self.assertEqual(invalid, [])

        valid, invalid = resource_utils.validate_references(
            references, mappings, flow_name="Flow B"
        )
        self.assertFalse(valid)
        self.assertIn("transition_functions: FUNCTION-flow_a_func", invalid)


class ResourceMappingTests(unittest.TestCase):
    """Tests for resource ID/name mapping utilities."""

    TEST_RESOURCE_MAPPINGS = [
        ResourceMapping(
            resource_id="function-1",
            resource_name="Function 1",
            resource_type=Function,
            file_path="functions/function_1.py",
            flow_name=None,
            resource_prefix="fn",
        ),
        ResourceMapping(
            resource_id="function-2",
            resource_name="Function 2",
            resource_type=Function,
            file_path="functions/function_2.py",
            flow_name=None,
            resource_prefix="fn",
        ),
        ResourceMapping(
            resource_id="flow-function-1",
            resource_name="Flow Function",
            resource_type=Function,
            file_path="functions/flow_1/functions/flow_function.py",
            flow_name="Flow 1",
            resource_prefix="ft",
        ),
        ResourceMapping(
            resource_id="flow-function-2",
            resource_name="Flow Function",
            resource_type=Function,
            file_path="functions/flow_2/functions/flow_function.py",
            flow_name="Flow 2",
            resource_prefix="ft",
        ),
        ResourceMapping(
            resource_id="attr-customer_name",
            resource_name="customer_name",
            resource_type=VariantAttribute,
            file_path="config/variant_attributes.yaml/variant_attributes/customer_name",
            flow_name=None,
            resource_prefix="attr",
        ),
        ResourceMapping(
            resource_id="handoff-1",
            resource_name="default",
            resource_type=Handoff,
            file_path="config/handoffs.yaml/handoffs/default",
            flow_name=None,
            resource_prefix="ho",
        ),
        ResourceMapping(
            resource_id="SMS_TEMPLATE-123",
            resource_name="test_template",
            resource_type=SMSTemplate,
            file_path="config/sms_templates.yaml/sms_templates/test_template",
            flow_name=None,
            resource_prefix="twilio_sms",
        ),
        ResourceMapping(
            resource_id="ENTITY-customer_name",
            resource_name="customer_name",
            resource_type=Entity,
            file_path="config/entities.yaml/entities/customer_name",
            flow_name=None,
            resource_prefix="entity",
        ),
        ResourceMapping(
            resource_id="VAR-customer_name",
            resource_name="customer_name",
            resource_type=Variable,
            file_path="variables/customer_name",
            flow_name=None,
            resource_prefix="vrbl",
        ),
        ResourceMapping(
            resource_id="VAR-order_id",
            resource_name="order_id",
            resource_type=Variable,
            file_path="variables/order_id",
            flow_name=None,
            resource_prefix="vrbl",
        ),
    ]

    def test_replace_resource_ids_with_names_basic(self):
        prompt = "Access {{fn:function-1}} and then call {{fn:function-2}} for processing."

        updated_prompt = resource_utils.replace_resource_ids_with_names(
            prompt, self.TEST_RESOURCE_MAPPINGS
        )

        expected_prompt = "Access {{fn:Function 1}} and then call {{fn:Function 2}} for processing."

        self.assertEqual(updated_prompt, expected_prompt)

    def test_replace_resource_ids_with_names_wrong_ids(self):
        prompt_with_wrong_ids = "Access {{fn:wrong-id-1}} and then call {{fn:wrong-id-2}}."
        updated_prompt_wrong_ids = resource_utils.replace_resource_ids_with_names(
            prompt_with_wrong_ids, self.TEST_RESOURCE_MAPPINGS
        )
        self.assertEqual(updated_prompt_wrong_ids, prompt_with_wrong_ids)

    def test_replace_resource_ids_with_names_wrong_prefixes(self):
        prompt_with_wrong_prefixes = (
            "Access {{ft:function-1}} and then call {{ft:function-2}} for processing."
        )
        updated_prompt_wrong_prefixes = resource_utils.replace_resource_ids_with_names(
            prompt_with_wrong_prefixes, self.TEST_RESOURCE_MAPPINGS
        )
        self.assertEqual(updated_prompt_wrong_prefixes, prompt_with_wrong_prefixes)

    def test_replace_resource_ids_with_names_flow_functions_no_flow(self):
        global_prompt_with_flow_functions = (
            "Access {{ft:flow-function-1}} and then call {{ft:flow-function-2}} for processing."
        )
        updated_prompt = resource_utils.replace_resource_ids_with_names(
            global_prompt_with_flow_functions, self.TEST_RESOURCE_MAPPINGS
        )
        self.assertEqual(updated_prompt, global_prompt_with_flow_functions)

    def test_replace_resource_ids_with_names_flow_functions_with_flow(self):
        prompt_with_flow_functions = "In the flow, call {{ft:flow-function-1}}, {{fn:function-1}} and then {{ft:flow-function-2}}."
        updated_prompt_flow_functions = resource_utils.replace_resource_ids_with_names(
            prompt_with_flow_functions,
            self.TEST_RESOURCE_MAPPINGS,
            flow_folder_name="flow_1",
        )
        expected_prompt_flow_functions = "In the flow, call {{ft:Flow Function}}, {{fn:Function 1}} and then {{ft:flow-function-2}}."
        self.assertEqual(updated_prompt_flow_functions, expected_prompt_flow_functions)

    def test_replace_resource_names_with_ids(self):
        prompt = "Access {{fn:Function 1}} and then call {{fn:Function 2}} for processing."

        updated_prompt = resource_utils.replace_resource_names_with_ids(
            prompt, self.TEST_RESOURCE_MAPPINGS
        )

        expected_prompt = "Access {{fn:function-1}} and then call {{fn:function-2}} for processing."

        self.assertEqual(updated_prompt, expected_prompt)

    def test_replace_resource_names_with_ids_wrong_names(self):
        prompt_with_wrong_names = "Access {{fn:Wrong Name 1}} and then call {{fn:Wrong Name 2}}."
        updated_prompt_wrong_names = resource_utils.replace_resource_names_with_ids(
            prompt_with_wrong_names, self.TEST_RESOURCE_MAPPINGS
        )
        self.assertEqual(updated_prompt_wrong_names, prompt_with_wrong_names)

    def test_replace_resource_names_with_ids_wrong_prefixes(self):
        prompt_with_wrong_prefixes = (
            "Access {{ft:Function 1}} and then call {{ft:Function 2}} for processing."
        )
        updated_prompt_wrong_prefixes = resource_utils.replace_resource_names_with_ids(
            prompt_with_wrong_prefixes, self.TEST_RESOURCE_MAPPINGS
        )
        self.assertEqual(updated_prompt_wrong_prefixes, prompt_with_wrong_prefixes)

    def test_replace_resource_names_with_ids_flow_functions_no_flow(self):
        global_prompt_with_flow_functions = (
            "Access {{ft:Flow Function}} and then call {{ft:Flow Function}} for processing."
        )
        updated_prompt = resource_utils.replace_resource_names_with_ids(
            global_prompt_with_flow_functions, self.TEST_RESOURCE_MAPPINGS
        )
        self.assertEqual(updated_prompt, global_prompt_with_flow_functions)

    def test_replace_resource_names_with_ids_flow_functions_with_flow(self):
        prompt_with_flow_functions = "In the flow, call {{ft:Flow Function}}, {{fn:Function 1}}."

        # Flow 1
        updated_prompt_flow_functions = resource_utils.replace_resource_names_with_ids(
            prompt_with_flow_functions,
            self.TEST_RESOURCE_MAPPINGS,
            flow_folder_name="flow_1",
        )
        expected_prompt_flow_functions = (
            "In the flow, call {{ft:flow-function-1}}, {{fn:function-1}}."
        )
        self.assertEqual(updated_prompt_flow_functions, expected_prompt_flow_functions)

        # Flow 2
        updated_prompt_flow_functions = resource_utils.replace_resource_names_with_ids(
            prompt_with_flow_functions,
            self.TEST_RESOURCE_MAPPINGS,
            flow_folder_name="flow_2",
        )
        expected_prompt_flow_functions = (
            "In the flow, call {{ft:flow-function-2}}, {{fn:function-1}}."
        )
        self.assertEqual(updated_prompt_flow_functions, expected_prompt_flow_functions)

    def test_replace_resource_ids_with_names_attributes_handoff_sms_entities(self):
        """Test IDs->names swap for attr, ho, twilio_sms, entity references."""
        prompt = (
            "Use {{attr:attr-customer_name}}, {{ho:handoff-1}}, "
            "{{twilio_sms:SMS_TEMPLATE-123}} and {{entity:ENTITY-customer_name}}."
        )
        updated = resource_utils.replace_resource_ids_with_names(
            prompt, self.TEST_RESOURCE_MAPPINGS
        )
        expected = (
            "Use {{attr:customer_name}}, {{ho:default}}, "
            "{{twilio_sms:test_template}} and {{entity:customer_name}}."
        )
        self.assertEqual(updated, expected)

    def test_replace_resource_names_with_ids_attributes_handoff_sms_entities(self):
        """Test names->IDs swap for attr, ho, twilio_sms, entity references."""
        prompt = (
            "Use {{attr:customer_name}}, {{ho:default}}, "
            "{{twilio_sms:test_template}} and {{entity:customer_name}}."
        )
        updated = resource_utils.replace_resource_names_with_ids(
            prompt, self.TEST_RESOURCE_MAPPINGS
        )
        expected = (
            "Use {{attr:attr-customer_name}}, {{ho:handoff-1}}, "
            "{{twilio_sms:SMS_TEMPLATE-123}} and {{entity:ENTITY-customer_name}}."
        )
        self.assertEqual(updated, expected)

    def test_replace_resource_ids_with_names_variables(self):
        """Test IDs->names swap for vrbl (variable) references."""
        prompt = "Hello {{vrbl:VAR-customer_name}}, order {{vrbl:VAR-order_id}}."
        updated = resource_utils.replace_resource_ids_with_names(
            prompt, self.TEST_RESOURCE_MAPPINGS
        )
        expected = "Hello {{vrbl:customer_name}}, order {{vrbl:order_id}}."
        self.assertEqual(updated, expected)

    def test_replace_resource_names_with_ids_variables(self):
        """Test names->IDs swap for vrbl (variable) references."""
        prompt = "Hello {{vrbl:customer_name}}, order {{vrbl:order_id}}."
        updated = resource_utils.replace_resource_names_with_ids(
            prompt, self.TEST_RESOURCE_MAPPINGS
        )
        expected = "Hello {{vrbl:VAR-customer_name}}, order {{vrbl:VAR-order_id}}."
        self.assertEqual(updated, expected)


class ReplaceResourceNamesWithIdsInDataTests(unittest.TestCase):
    """Tests for replace_resource_names_with_ids_in_data (dict/list walking variant)."""

    # Reuse the same mappings as the string-based reference tests.
    TEST_RESOURCE_MAPPINGS = ResourceMappingTests.TEST_RESOURCE_MAPPINGS

    def _nested_data(self) -> dict:
        """A representative nested structure with references at multiple depths.

        References appear inside dict values, list items, and deeply nested
        dicts, interleaved with non-string values (int, bool, None).
        """
        return {
            "prompt": "Call {{fn:Function 1}} then {{fn:Function 2}}.",
            "enabled": True,
            "retries": 3,
            "fallback": None,
            "steps": [
                "First use {{fn:Function 1}}.",
                42,
                {
                    "instruction": "Then {{entity:customer_name}} and {{ho:default}}.",
                    "nested": {
                        "deep": "Send {{twilio_sms:test_template}} now.",
                        "count": 7,
                    },
                },
            ],
            "closing": "Finally {{attr:customer_name}}.",
        }

    def test_equivalence_with_string_path_over_serialized_yaml(self):
        """In-data replacement matches the serialize -> string replace -> reparse path.

        The equivalence holds because references only ever appear inside scalar
        string values, never in keys or YAML structure.
        """
        data = self._nested_data()

        # Baseline: run the existing string-based replacer over the serialized YAML.
        yaml_string = resource_utils.dump_yaml(data)
        replaced_yaml = resource_utils.replace_resource_names_with_ids(
            yaml_string, self.TEST_RESOURCE_MAPPINGS
        )
        baseline = resource_utils.load_yaml(replaced_yaml)

        result = resource_utils.replace_resource_names_with_ids_in_data(
            data, self.TEST_RESOURCE_MAPPINGS
        )

        self.assertEqual(result, baseline)

    def test_scalar_string_references_are_replaced_at_all_depths(self):
        """Every string leaf has its references swapped, keys untouched."""
        data = self._nested_data()

        result = resource_utils.replace_resource_names_with_ids_in_data(
            data, self.TEST_RESOURCE_MAPPINGS
        )

        self.assertEqual(result["prompt"], "Call {{fn:function-1}} then {{fn:function-2}}.")
        self.assertEqual(result["steps"][0], "First use {{fn:function-1}}.")
        self.assertEqual(
            result["steps"][2]["instruction"],
            "Then {{entity:ENTITY-customer_name}} and {{ho:handoff-1}}.",
        )
        self.assertEqual(
            result["steps"][2]["nested"]["deep"],
            "Send {{twilio_sms:SMS_TEMPLATE-123}} now.",
        )
        self.assertEqual(result["closing"], "Finally {{attr:attr-customer_name}}.")

    def test_reference_shaped_keys_are_not_rewritten(self):
        """Only scalar string values are rewritten; dict keys are left untouched."""
        data = {"{{fn:Function 1}}": "Refers to {{fn:Function 2}}."}

        result = resource_utils.replace_resource_names_with_ids_in_data(
            data, self.TEST_RESOURCE_MAPPINGS
        )

        # Key preserved verbatim, value rewritten.
        self.assertEqual(result, {"{{fn:Function 1}}": "Refers to {{fn:function-2}}."})

    def test_non_string_leaves_are_preserved(self):
        """Ints, bools, and None pass through unchanged and keep their types."""
        data = self._nested_data()

        result = resource_utils.replace_resource_names_with_ids_in_data(
            data, self.TEST_RESOURCE_MAPPINGS
        )

        self.assertIs(result["enabled"], True)
        self.assertEqual(result["retries"], 3)
        self.assertIsNone(result["fallback"])
        self.assertEqual(result["steps"][1], 42)
        self.assertEqual(result["steps"][2]["nested"]["count"], 7)

    def test_input_is_not_mutated(self):
        """Calling the function leaves the original structure untouched."""
        data = self._nested_data()
        original = copy.deepcopy(data)

        resource_utils.replace_resource_names_with_ids_in_data(data, self.TEST_RESOURCE_MAPPINGS)

        self.assertEqual(data, original)

    def test_result_containers_are_independent_of_input(self):
        """Mutating the returned structure does not affect the input."""
        data = self._nested_data()
        original = copy.deepcopy(data)

        result = resource_utils.replace_resource_names_with_ids_in_data(
            data, self.TEST_RESOURCE_MAPPINGS
        )

        # Mutate nested dict and list containers in the result.
        result["steps"].append("new step")
        result["steps"][2]["nested"]["count"] = 999

        self.assertEqual(data, original)

    def test_empty_containers_round_trip(self):
        """Empty dicts and lists are returned as fresh empty containers."""
        self.assertEqual(
            resource_utils.replace_resource_names_with_ids_in_data({}, self.TEST_RESOURCE_MAPPINGS),
            {},
        )
        self.assertEqual(
            resource_utils.replace_resource_names_with_ids_in_data([], self.TEST_RESOURCE_MAPPINGS),
            [],
        )

    def test_flow_scoped_mappings_only_apply_for_matching_flow(self):
        """Flow-scoped references are swapped only when flow_folder_name matches."""
        data = {
            "prompt": "In the flow, call {{ft:Flow Function}} and {{fn:Function 1}}.",
        }

        flow_1_result = resource_utils.replace_resource_names_with_ids_in_data(
            data, self.TEST_RESOURCE_MAPPINGS, flow_folder_name="flow_1"
        )
        self.assertEqual(
            flow_1_result["prompt"],
            "In the flow, call {{ft:flow-function-1}} and {{fn:function-1}}.",
        )

        flow_2_result = resource_utils.replace_resource_names_with_ids_in_data(
            data, self.TEST_RESOURCE_MAPPINGS, flow_folder_name="flow_2"
        )
        self.assertEqual(
            flow_2_result["prompt"],
            "In the flow, call {{ft:flow-function-2}} and {{fn:function-1}}.",
        )

    def test_flow_scoped_mappings_not_applied_without_flow(self):
        """Without a matching flow_folder_name, flow-scoped references are left as-is."""
        data = {
            "prompt": "Call {{ft:Flow Function}} and {{fn:Function 1}}.",
        }

        result = resource_utils.replace_resource_names_with_ids_in_data(
            data, self.TEST_RESOURCE_MAPPINGS
        )

        # The flow-scoped {{ft:...}} reference is untouched; the global {{fn:...}} is swapped.
        self.assertEqual(result["prompt"], "Call {{ft:Flow Function}} and {{fn:function-1}}.")


class MemoForMappingsTests(unittest.TestCase):
    """Tests for memo_for_mappings and the tables built through it."""

    @staticmethod
    def _variant(resource_id: str, name: str) -> ResourceMapping:
        return ResourceMapping(
            resource_id=resource_id,
            resource_type=Variant,
            resource_name=name,
            file_path=None,
            flow_name=None,
            resource_prefix=None,
        )

    def _counting_build(self) -> tuple[list[int], Callable[[], dict]]:
        calls: list[int] = []

        def build() -> dict:
            calls.append(1)
            return {"built": len(calls)}

        return calls, build

    def test_same_list_reuses_the_built_table(self):
        """A second call with the same list returns the first table without rebuilding."""
        mappings = [self._variant("v1", "one")]
        calls, build = self._counting_build()

        first = resource_utils.memo_for_mappings(mappings, "key", build)
        second = resource_utils.memo_for_mappings(mappings, "key", build)

        self.assertIs(first, second)
        self.assertEqual(len(calls), 1)

    def test_tables_are_kept_per_key(self):
        """Different keys on the same list build and keep separate tables."""
        mappings = [self._variant("v1", "one")]
        calls, build = self._counting_build()

        a = resource_utils.memo_for_mappings(mappings, "a", build)
        b = resource_utils.memo_for_mappings(mappings, "b", build)

        self.assertIsNot(a, b)
        self.assertIs(resource_utils.memo_for_mappings(mappings, "a", build), a)
        self.assertEqual(len(calls), 2)

    def test_extending_the_list_invalidates(self):
        """Appending to the list rebuilds the table on the next call."""
        mappings = [self._variant("v1", "one")]
        calls, build = self._counting_build()

        first = resource_utils.memo_for_mappings(mappings, "key", build)
        mappings.append(self._variant("v2", "two"))
        second = resource_utils.memo_for_mappings(mappings, "key", build)

        self.assertIsNot(first, second)
        self.assertEqual(len(calls), 2)

    def test_a_different_list_of_the_same_length_rebuilds(self):
        """Only the same list object reuses a table, whatever its length."""
        calls, build = self._counting_build()

        resource_utils.memo_for_mappings([self._variant("v1", "one")], "key", build)
        resource_utils.memo_for_mappings([self._variant("v2", "two")], "key", build)

        self.assertEqual(len(calls), 2)

    def test_switching_between_two_lists_keeps_both_tables(self):
        """Alternating between two lists, as a pull does, builds each table once."""
        original = [self._variant("v1", "one")]
        incoming = [self._variant("v2", "two")]
        calls, build = self._counting_build()

        for _ in range(3):
            resource_utils.memo_for_mappings(original, "key", build)
            resource_utils.memo_for_mappings(incoming, "key", build)

        self.assertEqual(len(calls), 2)

    def test_only_the_most_recent_lists_are_kept(self):
        """A list's tables are dropped once enough newer lists have been passed."""
        first = [self._variant("v0", "zero")]
        calls, build = self._counting_build()

        resource_utils.memo_for_mappings(first, "key", build)
        newer = [[self._variant(f"v{i}", "x")] for i in range(resource_utils._MAPPINGS_MEMO_SIZE)]
        for mappings in newer:
            resource_utils.memo_for_mappings(mappings, "key", build)
        resource_utils.memo_for_mappings(first, "key", build)

        self.assertEqual(len(calls), resource_utils._MAPPINGS_MEMO_SIZE + 2)

    def test_empty_mappings_are_never_cached(self):
        """An empty or missing list builds on every call."""
        for mappings in ([], None):
            with self.subTest(mappings=mappings):
                calls, build = self._counting_build()
                resource_utils.memo_for_mappings(mappings, "key", build)
                resource_utils.memo_for_mappings(mappings, "key", build)
                self.assertEqual(len(calls), 2)

    def test_each_thread_keeps_its_own_table(self):
        """A table built on another thread doesn't evict this thread's cached table."""
        mappings = [self._variant("v1", "one")]
        calls, build = self._counting_build()
        mine = resource_utils.memo_for_mappings(mappings, "key", build)

        thread = threading.Thread(
            target=resource_utils.memo_for_mappings,
            args=([self._variant("v2", "two")], "key", build),
        )
        thread.start()
        thread.join()

        self.assertIs(resource_utils.memo_for_mappings(mappings, "key", build), mine)
        self.assertEqual(len(calls), 2)

    def test_reference_swaps_match_the_unmemoised_lookup(self):
        """Cached reference lookups give the same swaps for every flow scope and direction."""
        mappings = list(ResourceMappingTests.TEST_RESOURCE_MAPPINGS)
        prompt = (
            "{{fn:Function 1}} {{fn:function-1}} {{ft:Flow Function}} "
            "{{ft:flow-function-1}} {{ft:flow-function-2}} {{attr:customer_name}} "
            "{{attr:attr-customer_name}} {{fn:unknown}}"
        )
        cases = [(flow, direction) for flow in (None, "flow_1", "flow_2") for direction in (True, False)]
        expected = {
            (flow, direction): resource_utils.build_reference_swapper(
                list(mappings), flow, names_to_ids=direction
            )(prompt)
            for flow, direction in cases
        }

        real_build = resource_utils._build_reference_lookup
        with patch.object(
            resource_utils, "_build_reference_lookup", side_effect=real_build
        ) as build:
            for _ in range(2):
                for flow, direction in cases:
                    with self.subTest(flow=flow, names_to_ids=direction):
                        swapped = resource_utils.build_reference_swapper(
                            mappings, flow, names_to_ids=direction
                        )(prompt)
                        self.assertEqual(swapped, expected[(flow, direction)])

        self.assertEqual(build.call_count, len(cases))
        self.assertNotEqual(expected[("flow_1", True)], expected[("flow_2", True)])

    def test_variant_name_clash_is_found_after_the_list_grows(self):
        """Variant.validate sees a clashing variant appended after an earlier check."""
        mappings = [self._variant("v1", "north"), self._variant("v2", "south")]
        variant = Variant(resource_id="v1", name="north")

        variant.validate(resource_mappings=mappings)
        mappings.append(self._variant("v3", "north"))

        with self.assertRaises(ValueError) as cm:
            variant.validate(resource_mappings=mappings)
        self.assertIn("Variant north already exists", str(cm.exception))

    def test_variant_attribute_pretty_round_trip_uses_current_variants(self):
        """to/from pretty dict map every variant, including one appended between calls."""
        mappings = [self._variant("v1", "north")]
        VariantAttribute.to_pretty_dict({"values": {"v1": "a"}}, resource_mappings=mappings)
        mappings.append(self._variant("v2", "south"))

        pretty = VariantAttribute.to_pretty_dict(
            {"name": "colour", "values": {"v1": "a", "v2": "b"}}, resource_mappings=mappings
        )
        self.assertEqual(pretty["values"], {"north": "a", "south": "b"})
        self.assertEqual(
            VariantAttribute.from_pretty_dict(pretty, resource_mappings=mappings)["values"],
            {"v1": "a", "v2": "b"},
        )

    def test_variant_attribute_validate_reports_missing_variants_by_name(self):
        """VariantAttribute.validate checks against every variant in the current list."""
        mappings = [self._variant("v1", "north")]
        attribute = VariantAttribute(
            resource_id="attr-1", name="colour", mappings={"v1": "red"}
        )
        attribute.validate(resource_mappings=mappings)
        mappings.append(self._variant("v2", "south"))

        with self.assertRaises(ValueError) as cm:
            attribute.validate(resource_mappings=mappings)
        self.assertIn("Missing variants for variant attribute: ['south']", str(cm.exception))


class FlowUtilsTests(unittest.TestCase):
    """Tests for flow-related utilities."""

    def test_get_flow_id_from_flow_name(self):
        resource_mappings = [
            ResourceMapping(
                resource_id="flow-123",
                resource_name="Test Flow Name",
                resource_type=FlowConfig,
                file_path="flows/test_flow_name/flow_config.yaml",
                flow_name="Test Flow Name",
                resource_prefix=None,
            ),
            ResourceMapping(
                resource_id="flow-456",
                resource_name="Another Flow",
                resource_type=FlowConfig,
                file_path="flows/another_flow/flow_config.yaml",
                flow_name="Another Flow",
                resource_prefix=None,
            ),
        ]

        # Test find flow
        formatted_flow_name = "test_flow_name"
        flow_id, flow_name = resource_utils.get_flow_id_from_flow_name(
            formatted_flow_name, resource_mappings
        )
        self.assertEqual(flow_id, "flow-123")
        self.assertEqual(flow_name, "Test Flow Name")

        # Test flow not found
        formatted_flow_name_not_found = "non_existent_flow"
        flow_id_none, flow_name_none = resource_utils.get_flow_id_from_flow_name(
            formatted_flow_name_not_found, resource_mappings
        )
        self.assertIsNone(flow_id_none)
        self.assertIsNone(flow_name_none)

    def test_get_flow_name_from_path(self):
        path_with_flow = "flows/flow_1/functions/flow_function.py"
        flow_name = resource_utils.get_flow_name_from_path(path_with_flow)
        self.assertEqual(flow_name, "flow_1")

        path_without_flow = "functions/global_function.py"
        flow_name_none = resource_utils.get_flow_name_from_path(path_without_flow)
        self.assertIsNone(flow_name_none)

    # TODO: Test assigning positions to flow steps


class ClearUnusedSettingsFromFlowStepTest(unittest.TestCase):
    """Tests for prepush.clear_unused_settings_from_flow_step.

    update_step_settings merges per section, so a section dropped from the local
    YAML is read by the backend as "not updated" rather than "cleared". Removed
    sections therefore need an explicit clear_step_settings command, using the
    section names the backend's enum accepts.
    """

    FLOW_ID = "FLOW-abc"
    STEP_ID = "step-1"
    RESOURCE_ID = "FLOW-abc_step-1"

    def _step(self, **settings_kwargs) -> FlowStep:
        return FlowStep(
            resource_id=self.RESOURCE_ID,
            step_id=self.STEP_ID,
            name="Step 1",
            flow_id=self.FLOW_ID,
            flow_name="Test Flow",
            step_type=StepType.ADVANCED_STEP,
            prompt="Hello",
            settings=FlowSettings(step_id=self.STEP_ID, flow_id=self.FLOW_ID, **settings_kwargs),
        )

    def _all_sections(self) -> dict:
        return {
            "asr_biasing": ASRBiasing(is_enabled=True),
            "dtmf": DTMFConfig(is_enabled=True),
            "asr": ASRConfig(provider="p", model="m"),
            "vad": VADConfig(
                provider="p",
                vad_start=1.0,
                vad_end=2.0,
                speech_threshold=3.0,
                silence_threshold=4.0,
            ),
            "barge_in": BargeInConfig(is_enabled=True),
            "llm": LLMConfig(provider_model_id="model-1", reasoning_effort=ReasoningEffort.MEDIUM),
        }

    def _clear(self, original: FlowStep, updated: FlowStep) -> list[list[str]]:
        """Run the prepush step and return the sections of each queued command."""
        queued = []
        prepush.clear_unused_settings_from_flow_step(
            {FlowStep: {self.RESOURCE_ID: updated}},
            current_resources={FlowStep: {self.RESOURCE_ID: original}},
            queue_command=queued.append,
        )
        return [list(command.clear_step_settings.sections) for command in queued]

    def test_clearing_barge_in_uses_backend_casing(self):
        """barge_in must be sent as bargeIn — the backend validates against an enum."""
        sections = self._all_sections()
        original = self._step(**sections)
        sections.pop("barge_in")
        updated = self._step(**sections)

        self.assertEqual(self._clear(original, updated), [["bargeIn"]])

    def test_clearing_single_word_sections_are_passed_through(self):
        """asr, vad and llm have the same name on both sides."""
        for section in ("asr", "vad", "llm"):
            with self.subTest(section):
                sections = self._all_sections()
                original = self._step(**sections)
                sections.pop(section)
                updated = self._step(**sections)

                self.assertEqual(self._clear(original, updated), [[section]])

    def test_clearing_every_clearable_section(self):
        """All four clearable sections are sent in one command."""
        original = self._step(**self._all_sections())
        updated = self._step()

        self.assertEqual(self._clear(original, updated), [["asr", "bargeIn", "llm", "vad"]])

    def test_asr_biasing_and_dtmf_are_not_clearable(self):
        """These deep-merge into legacy top-level mirrors, so the backend rejects them.

        Sending them would fail validation for the whole command batch.
        """
        sections = self._all_sections()
        original = self._step(**sections)
        sections.pop("asr_biasing")
        sections.pop("dtmf")
        updated = self._step(**sections)

        self.assertEqual(self._clear(original, updated), [])

    def test_unclearable_sections_do_not_suppress_clearable_ones(self):
        """Dropping asr_biasing alongside barge_in still clears barge_in."""
        sections = self._all_sections()
        original = self._step(**sections)
        sections.pop("asr_biasing")
        sections.pop("barge_in")
        updated = self._step(**sections)

        self.assertEqual(self._clear(original, updated), [["bargeIn"]])

    def test_no_command_when_settings_unchanged(self):
        original = self._step(**self._all_sections())
        updated = self._step(**self._all_sections())

        self.assertEqual(self._clear(original, updated), [])

    def test_no_command_when_sections_are_added(self):
        """Added sections go out via update_step_settings, not a clear."""
        original = self._step()
        updated = self._step(**self._all_sections())

        self.assertEqual(self._clear(original, updated), [])

    def test_step_missing_from_current_state_is_skipped(self):
        """A step absent remotely (e.g. new from a linked project sync) is ignored."""
        queued = []
        prepush.clear_unused_settings_from_flow_step(
            {FlowStep: {self.RESOURCE_ID: self._step()}},
            current_resources={FlowStep: {}},
            queue_command=queued.append,
        )

        self.assertEqual(queued, [])

    def test_command_targets_the_right_step(self):
        sections = self._all_sections()
        original = self._step(**sections)
        sections.pop("llm")

        queued = []
        prepush.clear_unused_settings_from_flow_step(
            {FlowStep: {self.RESOURCE_ID: self._step(**sections)}},
            current_resources={FlowStep: {self.RESOURCE_ID: original}},
            queue_command=queued.append,
        )

        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0].type, "clear_step_settings")
        self.assertEqual(queued[0].clear_step_settings.flow_id, self.FLOW_ID)
        self.assertEqual(queued[0].clear_step_settings.step_id, self.STEP_ID)


class RelabelCampaignNodesFirstTest(unittest.TestCase):
    def test_each_node_is_relabelled_after_the_node_giving_up_its_label(self):
        def node(node_id: str, saved_label: str, name: str) -> types.SimpleNamespace:
            return types.SimpleNamespace(
                resource_id=node_id, campaign_id="C", saved_label=saved_label, name=name
            )

        updated = {
            OutboundCampaignNode: {
                "a": node("a", "x", "y"),
                "b": node("b", "y", "z"),
                "c": node("c", "z", "w"),
            }
        }
        pre_push_updated: dict = {}

        prepush.relabel_campaign_nodes_first(updated, {}, pre_push_updated, {})

        self.assertEqual(list(pre_push_updated[OutboundCampaignNode]), ["c", "b", "a"])


class ResourceLookupTest(unittest.TestCase):
    def setUp(self):
        self.mappings = [
            ResourceMapping("H1", Handoff, "Reception", None, None, None),
            ResourceMapping("F1", Function, "Reception", None, None, None),
        ]

    def test_name_and_id_lookups_match_the_resource_type(self):
        self.assertEqual(
            resource_utils.resource_name_for_id("H1", Handoff, self.mappings), "Reception"
        )
        self.assertEqual(
            resource_utils.resource_id_for_name("Reception", Function, self.mappings), "F1"
        )

    def test_unknown_or_missing_mappings_give_none(self):
        self.assertIsNone(resource_utils.resource_name_for_id("F1", Handoff, self.mappings))
        self.assertIsNone(resource_utils.resource_id_for_name("Reception", Handoff, None))

    def test_drop_unset_keeps_falsy_values_that_are_set(self):
        self.assertEqual(
            resource_utils.drop_unset({"a": None, "b": 0, "c": "", "d": False}),
            {"b": 0, "c": "", "d": False},
        )


class JsonIoTests(unittest.TestCase):
    """Tests for JSON file read/write helpers."""

    def test_write_json_file_preserves_unicode(self):
        data = {"site_name": "Côte Barbican"}

        with tempfile.TemporaryDirectory() as tmp_dir:
            path = Path(tmp_dir) / "data.json"
            utils.write_json_file(str(path), data)

            raw = path.read_text(encoding="utf-8")
            self.assertIn("Côte Barbican", raw)
            self.assertNotIn("\\u00f4", raw)

            self.assertEqual(utils.read_json_file(str(path)), data)


TEST_PROJECTS_DIR = Path(__file__).parent / "test_projects"

EDGE_CASE_YAML = """\
time: 12:30
time_with_seconds: 09:00:15
yes_word: yes
on_word: on
off_word: off
leading_zero: 0777
octal: 0o17
hex: 0x1F
underscored: 1_000
date: 2026-09-23
timestamp: 2026-09-23T10:00:00Z
infinity: .inf
tilde: ~
scientific: 1e3
signed: +1
quoted_number: "42"
nbsp: "a\u00a0b"
line_separator: "before\u2028after"
emoji: "\U0001f600"
literal: |
  line one
  line two
folded: >
  folded
  text
flow: {a: [1, 2], b: null}
anchor: &shared
  key: value
alias: *shared
"""


def _clib_requirement() -> Requirement:
    """The ruamel.yaml.clib requirement as declared in the installed package metadata."""
    return next(
        requirement
        for requirement in map(Requirement, requires("polyai-adk"))
        if requirement.name == "ruamel.yaml.clib"
    )


def _libyaml_expected() -> bool:
    """Whether the ruamel.yaml.clib environment marker matches this interpreter and platform."""
    return _clib_requirement().marker.evaluate()


class LoadYamlParserTests(unittest.TestCase):
    """load_yaml reads the same data with the libyaml parser as with the pure-Python one."""

    def setUp(self):
        self.pure_loader = YAML(typ="safe", pure=True)

    def assert_same_load(self, text: str) -> None:
        self.assertEqual(repr(resource_utils.load_yaml(text)), repr(self.pure_loader.load(text)))

    def test_ryaml_is_used(self):
        self.assertIsNotNone(resource_utils.ryaml)

    def test_falls_back_to_ruamel_without_ryaml(self):
        with patch.object(resource_utils, "ryaml", None):
            self.assertEqual(resource_utils.load_yaml("a: 1\nb: [x]\n"), {"a": 1, "b": ["x"]})

    def test_clib_marker_covers_running_python(self):
        covered = _clib_requirement().marker.evaluate(
            {
                "platform_python_implementation": "CPython",
                "platform_machine": "x86_64",
                "sys_platform": "linux",
            }
        )
        self.assertTrue(
            covered,
            f"ruamel.yaml.clib is excluded on Python {platform.python_version()}; re-pin it to "
            "a release with prebuilt wheels for this version and widen the marker",
        )

    @unittest.skipIf(CParser is None, "libyaml parser not installed")
    def test_fixture_project_files_load_identically(self):
        paths = sorted(TEST_PROJECTS_DIR.rglob("*.yaml"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=str(path.relative_to(TEST_PROJECTS_DIR))):
                self.assert_same_load(path.read_text(encoding="utf-8"))

    def test_edge_case_scalars_load_identically_except_dates_and_digit_strings(self):
        loaded = resource_utils.load_yaml(EDGE_CASE_YAML)
        expected = self.pure_loader.load(EDGE_CASE_YAML)
        # ruamel reads these as dates and numbers; ryaml keeps them as written
        expected.update(
            leading_zero="0777", underscored="1_000", date="2026-09-23",
            timestamp="2026-09-23T10:00:00Z",
        )
        self.assertEqual(repr(loaded), repr(expected))

    @unittest.skipIf(CParser is None, "libyaml parser not installed")
    def test_crlf_and_byte_order_mark_load_identically(self):
        self.assert_same_load("\ufeffkey: value\r\nlist:\r\n  - one\r\n  - two\r\n")

    def test_invalid_yaml_raises_yaml_error(self):
        for loader in (resource_utils.load_yaml, self.pure_loader.load):
            with self.subTest(loader=loader), self.assertRaises((YAMLError, ValueError)):
                loader("key: [unclosed")



class DumpYamlTests(unittest.TestCase):
    """dump_yaml writes files that every supported reader loads back to the same data."""

    def setUp(self):
        self.ruamel_loader = YAML(typ="safe")

    def assert_round_trips(self, data):
        text = resource_utils.dump_yaml(data)
        self.assertEqual(resource_utils.load_yaml(text), data)
        self.assertEqual(self.ruamel_loader.load(text), data)
        return text

    def test_multiline_strings_use_block_style(self):
        text = self.assert_round_trips({"prompt": "First line\nSecond line"})
        self.assertEqual(text, "prompt: |-\n  First line\n  Second line\n")

    def test_strings_that_read_as_other_types_are_quoted(self):
        for value in ("0118", "1_000", "2026-11-02T06:30:00Z", "2026-11-02", "true", "null", "1e3"):
            with self.subTest(value=value):
                text = self.assert_round_trips({"value": value})
                self.assertEqual(text, f"value: '{value}'\n")

    def test_plain_strings_stay_unquoted(self):
        self.assertEqual(resource_utils.dump_yaml({"name": "Refunds"}), "name: Refunds\n")

    def test_long_strings_are_not_wrapped(self):
        text = self.assert_round_trips({"description": "word " * 40 + "end"})
        self.assertEqual(len(text.splitlines()), 1)

    def test_emoji_keep_block_style(self):
        text = self.assert_round_trips({"content": "Thanks! \U0001f60a\nAnything else?"})
        self.assertEqual(text, "content: |-\n  Thanks! \U0001f60a\n  Anything else?\n")

    def test_repeated_objects_are_written_in_full(self):
        shared = {"sandbox": "", "live": "+447700900000"}
        text = self.assert_round_trips({"a": shared, "b": shared})
        self.assertNotIn("&", text)
        self.assertNotIn("*", text)

    def test_none_is_written_as_an_empty_value(self):
        self.assertEqual(resource_utils.dump_yaml({"value": None}), "value:\n")

    def test_keys_with_anchor_characters_round_trip(self):
        self.assert_round_trips({"Bull & Anchor": 1, "*starred": 2})

    def test_tabs_inside_lines_keep_block_style(self):
        text = self.assert_round_trips({"table": "Name:\tJohn\nAge:\t42"})
        self.assertEqual(text, "table: |-\n  Name:\tJohn\n  Age:\t42\n")

    def test_lines_starting_with_a_tab_are_escaped(self):
        text = self.assert_round_trips({"code": "def f():\n\treturn 1"})
        self.assertEqual(text, 'code: "def f():\\n\\treturn 1"\n')


class FormatYamlTests(unittest.TestCase):
    def test_trailing_spaces_are_trimmed_so_block_style_survives(self):
        source = 'prompt: "Call the agent \\nThen stop.  "\n'
        self.assertEqual(
            resource_utils.format_yaml(source, "flow.yaml"), "prompt: |-\n  Call the agent\n  Then stop.\n"
        )

    def test_invalid_yaml_is_returned_unchanged(self):
        self.assertEqual(resource_utils.format_yaml("key: [unclosed", "x.yaml"), "key: [unclosed")


class StripStringsTests(unittest.TestCase):
    def test_strips_the_ends_of_single_line_strings(self):
        self.assertEqual(resource_utils.strip_strings({"a": "  text  "}), {"a": "text"})

    def test_strips_trailing_whitespace_from_each_line(self):
        self.assertEqual(
            resource_utils.strip_strings({"a": ["First line  \n\t\nSecond line \n"]}),
            {"a": ["First line\n\nSecond line"]},
        )

    def test_keeps_leading_indentation_of_inner_lines(self):
        self.assertEqual(resource_utils.strip_strings("Steps:\n  - one\n  - two"), "Steps:\n  - one\n  - two")

    def test_removes_zero_width_no_break_spaces(self):
        self.assertEqual(resource_utils.strip_strings("Hello\ufeff\nWorld"), "Hello\nWorld")


class LockedFileTest(unittest.TestCase):
    """Tests for the lock poly commands hold while reading or writing the status file."""

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.path = os.path.join(folder, "status")

    def test_a_read_waits_for_a_rewrite_to_finish(self):
        """Without the lock, a command reading mid-rewrite sees part of the file."""
        read = []
        with open_locked(self.path) as f:
            f.write(b"half")
            f.flush()
            reader = threading.Thread(target=lambda: read.append(read_locked(self.path)))
            reader.start()
            reader.join(0.2)
            self.assertTrue(reader.is_alive())
            f.write(b" and the rest")
        reader.join(15)

        self.assertEqual(read, [b"half and the rest"])

    def test_a_rewrite_keeps_only_the_new_content(self):
        with open_locked(self.path) as f:
            f.write(b"longer content")
        with open_locked(self.path) as f:
            f.write(b"short")
            f.truncate()

        self.assertEqual(read_locked(self.path), b"short")


class SourceHeadersTests(unittest.TestCase):
    """Tests for the headers every platform request starts from."""

    def test_command_header_only_while_a_command_runs(self):
        """Outside a command there is no X-Poly-Command; inside, it names the command."""
        ua = {"User-Agent": f"polyai-adk/{__version__}"}
        self.assertEqual(source_headers("apikey"), {**ua, "X-Poly-Source": "apikey"})

        with running_command("deployments", "list"):
            self.assertEqual(
                source_headers(),
                {**ua, "X-Poly-Source": "adk", "X-Poly-Command": "deployments list"},
            )

        self.assertIsNone(current_command())


if __name__ == "__main__":
    unittest.main()
