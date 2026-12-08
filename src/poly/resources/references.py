"""What resources refer to, and which IDs and names exist now.

A saved resource holds IDs where its file shows names. While every name its file shows still
stands for the IDs it did, and no name it couldn't resolve has appeared, an unedited file still
means exactly its saved resource, so the ADK needn't read it.

Copyright PolyAI Limited
"""

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

import poly.resources.resource_utils as utils
from poly.resources.flows import BaseFlowStep, FlowConfig
from poly.resources.resource import ResourceMapping

if TYPE_CHECKING:
    from poly.library import Library

# (kind, value). The kind is a template reference kind from utils.reference_kind, such as
# "global_functions", a resource class name such as "Variant", or one of the shared kinds below.
# The value is an ID, or a name that didn't resolve.
Reference = tuple[str, str]

# Any flow step (FlowStep or FunctionStep), by "<flow ID>_<step ID>". Its name is
# "<flow ID>_<step name>", since a flow names its steps and names are unique only within it.
FLOW_STEP = "flow_step"
# The models in the region's library, which reading uses to turn model names into IDs. Its one
# ID is "library", and its name is a digest of the models, so any change to them re-reads the
# files that name a model.
MODEL_LIBRARY = "model_library"
# A flow as code imports it: functions.<cleaned flow ID>, flows.<cleaned flow name>.functions.
FLOW_MODULE = "flow_module"


@dataclass
class KnownIds:
    """The IDs that exist now with their names, and the IDs each name has, per reference kind."""

    ids: dict[str, dict[str, str]] = field(default_factory=lambda: defaultdict(dict))
    names: dict[str, dict[str, set[str]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(set))
    )

    def _add(self, kind: str, resource_id: str, name: str) -> None:
        self.ids[kind][resource_id] = name
        self.names[kind][name].add(resource_id)

    @classmethod
    def from_mappings(
        cls, mappings: Iterable[ResourceMapping], library: Optional["Library"] = None
    ) -> "KnownIds":
        """Index mappings by class name, template reference kind and the shared kinds, and the
        library's models."""
        known = cls()
        known._add(MODEL_LIBRARY, "library", _models_digest(library))
        for mapping in mappings:
            known._add(mapping.resource_type.__name__, mapping.resource_id, mapping.resource_name)
            if mapping.resource_prefix:
                known._add(
                    utils.reference_kind(mapping.resource_prefix),
                    mapping.resource_id,
                    mapping.resource_name,
                )
            if issubclass(mapping.resource_type, BaseFlowStep):
                known._add(
                    FLOW_STEP, mapping.resource_id, f"{mapping.flow_id}_{mapping.resource_name}"
                )
            if mapping.resource_type is FlowConfig:
                known._add(
                    FLOW_MODULE,
                    utils.clean_name(mapping.resource_id),
                    utils.clean_name(mapping.resource_name),
                )
        return known

    def exists(self, kind: str, value: str) -> bool:
        """Whether `value` is the ID of something of this kind."""
        return value in self.ids.get(kind, ())

    def name_of(self, kind: str, resource_id: str) -> str:
        """The name the resource with this ID has now."""
        return self.ids[kind][resource_id]

    def name_exists(self, kind: str, value: str) -> bool:
        """Whether something of this kind is now named `value`."""
        return bool(self.names.get(kind, {}).get(value))

    def resolve(self, kind: str, value: str) -> tuple[list[str], bool]:
        """Return the IDs `value` stands for now, and whether it resolved at all.

        An ID stands for itself. A name stands for the IDs of everything with that name.
        """
        if self.exists(kind, value):
            return [value], True
        ids = self.names.get(kind, {}).get(value)
        return sorted(ids or ()), bool(ids)


def _models_digest(library: Optional["Library"]) -> str:
    """A digest of the library's models, which is the same for the same models."""
    models = {
        "asr": [model.to_dict() for model in library.asr_models] if library else [],
        "llm": [model.to_dict() for model in library.llm_models] if library else [],
    }
    return hashlib.sha256(json.dumps(models, sort_keys=True).encode("utf-8")).hexdigest()
