"""Dialog Studio project management

Copyright PolyAI Limited
"""

import base64
import contextlib
import copy
import json
import logging
import os
import shutil
import time
import uuid
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime, timedelta
from enum import Enum
from functools import cached_property
from http import HTTPStatus
from pathlib import PurePath
from typing import TYPE_CHECKING, Any, Optional, TypeAlias
from zoneinfo import ZoneInfo

import poly.resources.resource_utils as resource_utils
import poly.utils as utils
from poly.call.session import CallSession
from poly.constants import (
    DATA_AGGS,
    DATA_CHANNELS,
    DATA_CLIENT_ENVS,
    DATA_CONVERSATION_FILTER_OPS,
    DATA_CONVERSATION_SORT_FIELDS,
    DATA_FILTER_OPS,
    DATA_GROUP_BY,
    DATA_HAVING_OPS,
    DATA_INTERVALS,
    DATA_LIST_OPS,
    DATA_MAX_LIMIT,
    DATA_MAX_OFFSET,
    DATA_TRANSCRIPT_MAX_CONTEXT_TURNS,
    DATA_TRANSCRIPT_QUERY_MAX_CHARS,
    DATA_TRANSCRIPT_QUERY_MIN_CHARS,
    POLY_SCORE_VERSIONS,
)
from poly.handlers.campaigns import CampaignHandler
from poly.handlers.interface import (
    AgentStudioInterface,
)
from poly.handlers.platform_api import PlatformAPIError
from poly.handlers.sdk import SourcererAPIError
from poly.library import Library
from poly.migration_utils import (
    MigrationFlag,
    get_all_migration_flags,
    load_migration_flags,
    run_migrations,
)
from poly.resources import (
    ApiIntegration,
    AsrSettings,
    BaseFlowStep,
    ChildTopic,
    Document,
    FlowConfig,
    FlowStep,
    Function,
    FunctionStep,
    MCPServer,
    MultiResourceYamlResource,
    OutboundCampaign,
    OutboundCampaignNode,
    Pronunciation,
    Resource,
    ResourceMap,
    ResourceMapping,
    ResourceType,
    SubResourceMap,
    TestCase,
    Topic,
    Variable,
)
from poly.resources.api_integration import MCP_KIND
from poly.resources.channel_settings import VoiceLLMSettings
from poly.resources.outbound_campaign import (
    campaign_folder_of,
    route_targets,
)
from poly.resources.resource import (
    RESOURCE_CLASS_TO_NAME,
    RESOURCE_NAME_TO_CLASS,
    _parse_multi_resource_path,
    load_resources_from_projection,
)
from poly.utils import prepush
from poly.utils.commands import queue_set_default_commands
from poly.utils.locked_file import open_locked, read_locked
from poly.utils.ty_check import ImportCheckError, function_code_errors
from poly.version import __version__ as ADK_VERSION

if TYPE_CHECKING:
    from google.protobuf.message import Message

logger = logging.getLogger(__name__)


PROJECT_CONFIG_FILE = "project.yaml"
STATUS_FILE = os.path.join("_gen", ".agent_studio_config")

DECORATORS = ["func_parameter", "func_description", "func_latency_control"]
MAX_TEST_RUN_NAME_LENGTH = 120
# How long tab-completion trusts the saved branch names before listing branches again.
BRANCH_NAMES_MAX_AGE_SECONDS = 600

AB_TEST_ACTIVE = "AB_TEST_ACTIVE"
# The platform's limit on experiments running at once in a project.
MAX_RUNNING_EXPERIMENTS = 8

DiscoveredResourcePaths: TypeAlias = dict[ResourceType, list[str]]
ResourceUpdatePair: TypeAlias = tuple[ResourceMap, ResourceMap]


TEST_CONTACT_KEYS = frozenset({"phone", "firstName", "lastName", "externalId", "metadata"})


@dataclass
class SecretUpdate:
    """Account secret metadata and requested edits, without stored or pending values."""

    name: str
    existing: Optional[dict]
    value_type: str
    description: Optional[str]
    access: list[str]
    access_requested: bool
    delete_keys: list[str]

    @property
    def type_changed(self) -> bool:
        return self.existing is not None and self.value_type != self.existing["value_type"]

    @property
    def patches_keys(self) -> bool:
        return (
            self.existing is not None and not self.type_changed and self.value_type == "key-value"
        )

    def validate_remaining_keys(self, values: Optional[dict[str, Optional[str]]] = None) -> None:
        """Reject a key edit that would leave a known key set empty."""
        keys = (self.existing or {}).get("keys")
        if not isinstance(keys, list):
            return
        remaining = set(keys).difference(self.delete_keys)
        for key, value in (values or {}).items():
            if value is None:
                remaining.discard(key)
            else:
                remaining.add(key)
        if not remaining:
            raise ValueError("A key-value secret must retain at least one key.")


@dataclass
class ResourceChangeSet:
    new: ResourceMap
    updated: ResourceMap
    deleted: ResourceMap


@dataclass
class SubResourceChangeSet:
    new: SubResourceMap
    updated: SubResourceMap
    deleted: SubResourceMap


@dataclass
class PushPhaseChangeSet:
    main: ResourceChangeSet
    pre: ResourceChangeSet
    post: ResourceChangeSet


class DeploymentMode(Enum):
    """Deployment mode for the project"""

    SIMPLE = "simple"
    RELEASES = "releases"
    RELEASES_BRANCHES = "releases_branches"


def _active_experiment_message(acknowledged: bool) -> str:
    """Explain an AB_TEST_ACTIVE merge rejection and how to get past it."""
    if acknowledged:
        # The platform only honours the acknowledgement for projects with it enabled.
        return (
            "An experiment is running, and this project does not allow merging into main "
            "during an experiment. End the experiment before merging."
        )
    return (
        "An experiment is running. Merging into main changes the live version it compares "
        "against, which may affect its result. To merge anyway, re-run with "
        "--acknowledge-experiment (acknowledge_active_experiment=True), or end the experiment."
    )


def _non_empty_types(resources: ResourceMap) -> ResourceMap:
    """Return resources without the types that have none."""
    return {resource_type: typed for resource_type, typed in resources.items() if typed}


@contextlib.contextmanager
def _reading_resource(resource_name: str, file_path: str) -> Iterator[None]:
    """Re-raise an error from reading a resource's file with the resource and file named."""
    try:
        yield
    except FileNotFoundError as e:
        raise FileNotFoundError(
            f"File not found for resource {resource_name} at {file_path}"
        ) from e
    except resource_utils.MergeConflictError:
        raise
    except Exception as e:
        raise ValueError(f"Error reading resource {resource_name} at {file_path}: {str(e)}") from e


POLY_SCORE_DEFAULT_DAYS = 7


def _zone(timezone: Optional[str]) -> Optional[ZoneInfo]:
    """The ``ZoneInfo`` for an IANA timezone name, or ``None`` when none is given.

    Raises:
        ValueError: If the name is not a known timezone.
    """
    if timezone is None:
        return None
    try:
        return ZoneInfo(timezone)
    except (KeyError, ValueError, OSError) as e:
        raise ValueError(
            f"Unknown timezone {timezone!r}. Use an IANA name such as Europe/London."
        ) from e


def _window_bound(value: str, zone: Optional[ZoneInfo], *, exclusive_end: bool = False) -> str:
    """Normalise a ``from``/``to`` bound into an ISO 8601 string for the Data API.

    Accepts a date (``2026-09-01``) or a datetime (``2026-09-01T09:30``, with or
    without an offset). A bare date for an exclusive end bound rolls to the next
    midnight so ``to="2026-09-30"`` includes the whole of the 30th.

    A bound with no offset is local time in ``zone`` and is sent with that
    offset. The Data API applies ``timezone`` to such bounds only on hourly
    and daily queries, so sending the offset is what makes a window cover the
    same conversations whatever the interval.

    Raises:
        ValueError: If the value is not a date or datetime.
    """
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as e:
        raise ValueError(f"Invalid date {value!r}. Use YYYY-MM-DD or an ISO 8601 datetime.") from e
    if exclusive_end and len(text) == 10:
        parsed = parsed + timedelta(days=1)
    if parsed.tzinfo is None and zone is not None:
        parsed = parsed.replace(tzinfo=zone)
    return parsed.isoformat()


def _check_paging(limit: int, offset: int) -> None:
    """Raise ``ValueError`` if ``limit`` or ``offset`` is outside the Data API's bounds."""
    if not 1 <= limit <= DATA_MAX_LIMIT:
        raise ValueError(f"Limit must be between 1 and {DATA_MAX_LIMIT}. Got {limit}.")
    if not 0 <= offset <= DATA_MAX_OFFSET:
        raise ValueError(f"Offset must be between 0 and {DATA_MAX_OFFSET}. Got {offset}.")


def _check_filters(filters: Optional[list[dict]], allowed_ops: list[str]) -> list[dict]:
    """Normalise filter dicts and raise ``ValueError`` on an operator the route rejects."""
    checked = []
    for item in filters or []:
        op = str(item.get("op", "")).lower()
        if op not in allowed_ops:
            raise ValueError(
                f"Unknown filter operator {item.get('op')!r}. Use one of: {', '.join(allowed_ops)}."
            )
        if op in DATA_LIST_OPS and not isinstance(item.get("value"), list):
            raise ValueError(f"Filter operator {op!r} takes a list of values.")
        if not item.get("metric"):
            raise ValueError("Each filter needs a metric name.")
        checked.append({"metric": item["metric"], "op": op, "value": item.get("value")})
    return checked


def _check_sort(sort: Optional[dict], allowed_fields: Optional[list[str]] = None) -> Optional[dict]:
    """Normalise a sort dict and raise ``ValueError`` on a bad field or order."""
    if not sort:
        return None
    order = str(sort.get("order") or "asc").lower()
    if order not in ("asc", "desc"):
        raise ValueError(f"Sort order must be 'asc' or 'desc'. Got {sort.get('order')!r}.")
    field = sort.get("field")
    if not field:
        raise ValueError("Sort needs a field.")
    if allowed_fields is not None and field not in allowed_fields:
        raise ValueError(f"Sort field must be one of: {', '.join(allowed_fields)}. Got {field!r}.")
    return {"field": field, "order": order}


def _bucket_window(
    from_dt: Optional[str],
    to_dt: Optional[str],
    interval: Optional[str],
    timezone: Optional[str] = None,
) -> tuple[Optional[str], Optional[str], bool]:
    """Normalise a window and widen it to whole weekly or monthly buckets.

    Bounds with no offset are read in ``timezone`` when one is given, except
    for weekly and monthly buckets: those are UTC whatever the timezone, so
    their bounds stay UTC dates too. Reading them in the zone would move a
    bound across a bucket boundary and widen the window by a whole bucket.

    Weekly and monthly buckets are whole calendar weeks (Monday, UTC) and
    months, and the Data API keeps a bucket only when the bucket's start is
    inside the window. A window that cuts through a bucket would lose its
    first bucket and over-count its last, so the start moves back to the
    bucket boundary and a past end moves forward to the next one. An end that
    has not happened yet is left alone: nothing lies beyond it.

    Returns:
        The ``from`` and ``to`` bounds as ISO 8601 strings (``None`` when not
        given) and whether either bound moved.

    Raises:
        ValueError: If a bound is not a date or datetime, or the timezone is unknown.
    """
    zone = _zone(timezone)
    if interval in ("weekly", "monthly"):
        zone = None
    start = _window_bound(from_dt, zone) if from_dt else None
    end = _window_bound(to_dt, zone, exclusive_end=True) if to_dt else None
    if interval not in ("weekly", "monthly"):
        return start, end, False

    def floor(moment: datetime) -> datetime:
        midnight = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        if interval == "weekly":
            return midnight - timedelta(days=midnight.weekday())
        return midnight.replace(day=1)

    def as_utc(text: str) -> datetime:
        moment = datetime.fromisoformat(text)
        return moment.astimezone(UTC) if moment.tzinfo else moment

    snapped_start, snapped_end = start, end
    if start:
        snapped_start = floor(as_utc(start)).isoformat()
    if end:
        moment = as_utc(end)
        now = datetime.now(UTC) if moment.tzinfo else datetime.now(UTC).replace(tzinfo=None)
        if moment < now and floor(moment) != moment:
            following = floor(moment) + timedelta(days=7 if interval == "weekly" else 32)
            snapped_end = floor(following).isoformat()
    widened = (snapped_start, snapped_end) != (start, end)
    if not widened:
        return start, end, False
    return snapped_start, snapped_end, True


def _check_choices(name: str, values: Optional[list[str]], allowed: list[str]) -> None:
    """Raise ``ValueError`` if any of ``values`` is not in ``allowed``."""
    for value in values or []:
        if value not in allowed:
            raise ValueError(f"{name} must be one of: {', '.join(allowed)}. Got {value!r}.")


def _build_metric_query(
    metric: str,
    aggs: Optional[list[str]],
    *,
    from_dt: Optional[str] = None,
    to_dt: Optional[str] = None,
    interval: Optional[str] = None,
    timezone: Optional[str] = None,
    group_by: Optional[list[str]] = None,
    channel: Optional[list[str]] = None,
    client_env: Optional[list[str]] = None,
    deployment_id: Optional[list[str]] = None,
    variant_id: Optional[list[str]] = None,
    filters: Optional[list[dict]] = None,
    match_any: bool = False,
    having: Optional[list[dict]] = None,
    sort: Optional[dict] = None,
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """Validate the arguments of :meth:`AgentStudioProject.query_metric` and build the body.

    ``from_dt`` and ``to_dt`` are sent as given: the caller passes the window
    it got from :func:`_bucket_window`.

    Raises:
        ValueError: On anything the Data API would reject.
    """
    if not metric or not str(metric).strip():
        raise ValueError("A metric name is required. See `poly metrics available`.")
    aggs = list(aggs) if aggs else ["avg", "conversation_count"]
    _check_choices("Aggregation", aggs, DATA_AGGS)
    if interval is not None and interval not in DATA_INTERVALS:
        raise ValueError(f"Interval must be one of: {', '.join(DATA_INTERVALS)}. Got {interval!r}.")
    _check_choices("Group-by dimension", group_by, DATA_GROUP_BY)
    _check_choices("Channel", channel, DATA_CHANNELS)
    _check_choices("Environment", client_env, DATA_CLIENT_ENVS)
    _check_paging(limit, offset)
    checked_filters = _check_filters(filters, DATA_FILTER_OPS)

    checked_having = []
    for item in having or []:
        field = item.get("field")
        if field not in DATA_AGGS:
            raise ValueError(f"Having field must be one of: {', '.join(DATA_AGGS)}. Got {field!r}.")
        op = str(item.get("op", "")).lower()
        if op not in DATA_HAVING_OPS:
            raise ValueError(
                f"Having operator must be one of: {', '.join(DATA_HAVING_OPS)}. Got {op!r}."
            )
        try:
            number = float(item.get("value"))
        except (TypeError, ValueError) as e:
            raise ValueError(f"Having value must be a number, got {item.get('value')!r}.") from e
        checked_having.append({"field": field, "op": op, "value": number})

    checked_sort = _check_sort(sort)

    body: dict[str, Any] = {
        "metric": str(metric).strip(),
        "aggs": aggs,
        "limit": limit,
        "offset": offset,
    }
    optional = {
        "from_datetime": from_dt,
        "to_datetime": to_dt,
        "interval": interval,
        "timezone": timezone,
        "group_by": list(group_by) if group_by else None,
        "channel": list(channel) if channel else None,
        "client_env": list(client_env) if client_env else None,
        "deployment_id": list(deployment_id) if deployment_id else None,
        "variant_id": list(variant_id) if variant_id else None,
        "filters": checked_filters or None,
        "filter_operator": "or" if match_any else None,
        "having": checked_having or None,
        "sort": checked_sort,
    }
    body.update({k: v for k, v in optional.items() if v is not None})
    return body


@dataclass
class AgentStudioProject:
    """Dataclass representing a Dialog Studio Project"""

    region: str
    account_id: str
    project_id: str
    root_path: str
    resources: ResourceMap
    last_updated: datetime
    slim_resources: list[ResourceMapping] = field(default_factory=list)
    branch_id: str = None
    # Branch ID -> name, from the last branch listing. Lets status show the branch name
    # without an API call.
    branch_names: dict[str, str] = field(default_factory=dict)
    # When branch_names last came from a listing, in seconds since the epoch, as of the last
    # time it was saved.
    branch_names_listed_at: Optional[float] = None
    project_name: Optional[str] = None
    account_name: Optional[str] = None
    _api_handler: AgentStudioInterface = None
    _campaign_handler: CampaignHandler = None
    file_structure_info: dict[str, dict[str, str]] = None
    _migration_flags: set[MigrationFlag] = None
    rtc_metadata: Optional[dict[str, dict]] = None
    _deployment_mode: Optional[DeploymentMode] = None
    library: Optional[Library] = None

    # Store resources that were not loaded from the status file
    # So they aren't considered locally deleted when pushing/pulling
    # before they are saved.
    _not_loaded_resources: list[ResourceType] = field(default_factory=list)

    @property
    def all_resources(self) -> list[Resource]:
        """Get all resources in the project"""
        all_resources = []
        for resources_dict in self.resources.values():
            all_resources.extend(resources_dict.values())
        return all_resources

    @property
    def campaign_handler(self) -> CampaignHandler:
        """Get the handler that sends live campaign changes to main"""
        if self._campaign_handler is None:
            self._campaign_handler = CampaignHandler(self.region, self.account_id, self.project_id)
        return self._campaign_handler

    @property
    def api_handler(self) -> AgentStudioInterface:
        """Get the API handler for the project"""
        if self._api_handler is None:
            self._api_handler = AgentStudioInterface(
                self.region,
                self.account_id,
                self.project_id,
                self.branch_id,
            )
        branch_id = self._api_handler.branch_id
        if branch_id != self.branch_id:
            self.branch_id = branch_id
            if branch_id:
                self.save_config()  # The branch changed, e.g. it was deleted in Dialog Studio
        return self._api_handler

    def build_project_config(self) -> dict:
        """Build the project configuration dictionary"""
        config = {
            "project_id": self.project_id,
            "account_id": self.account_id,
            "region": self.region,
        }
        if self.project_name:
            config["project_name"] = self.project_name
        if self.account_name:
            config["account_name"] = self.account_name
        return config

    @classmethod
    def _load_resources_from_status_dict(
        cls, status_dict: dict
    ) -> tuple[ResourceMap, list[ResourceType], list[ResourceMapping]]:
        resources: ResourceMap = {}
        not_loaded_resources: list[ResourceType] = []
        slim_resources: list[ResourceMapping] = []
        for resource_name, resource_class in RESOURCE_NAME_TO_CLASS.items():
            resource_dicts: Optional[dict[str, dict[str, Any]]] = status_dict.get(
                "resources", {}
            ).get(resource_name, None)
            if resource_dicts is None:
                not_loaded_resources.append(resource_class)
                resources[resource_class] = {}
                continue

            init_field_names = {f.name for f in fields(resource_class) if f.init}
            resources[resource_class] = {
                resource_id: resource_class(
                    **{k: v for k, v in resource_dict.items() if k in init_field_names}
                )
                for resource_id, resource_dict in resource_dicts.items()
            }
        for slim_resource_dict in status_dict.get("slim_resources", []):
            resource_mapping = ResourceMapping.from_dict(slim_resource_dict)
            if resource_mapping is not None:
                slim_resources.append(resource_mapping)

        return resources, not_loaded_resources, slim_resources

    @classmethod
    def from_file_path(cls, root_path: str) -> "AgentStudioProject":
        """Load project class from a file path"""
        # Load config file
        config_file_path = os.path.join(root_path, PROJECT_CONFIG_FILE)
        if not os.path.exists(config_file_path):
            raise FileNotFoundError(f"Config file not found at {config_file_path}")

        with open(config_file_path, "r", encoding="utf-8") as f:
            config_dict = resource_utils.load_yaml(f) or {}

        # Load status file
        status_file_path = os.path.join(root_path, STATUS_FILE)
        status_dict = {}
        if not os.path.exists(status_file_path):
            logger.info(
                f"Status file not found at {status_file_path}, initialising with no resources"
            )
        else:
            json_bytes = base64.b64decode(read_locked(status_file_path))
            status_dict = json.loads(json_bytes.decode("utf-8"))

        loaded_flags = load_migration_flags(status_dict.get("migration_flags", []))
        migration_flags = run_migrations(root_path, loaded_flags, status_dict=status_dict)

        # Load resources
        resources, not_loaded_resources, slim_resources = cls._load_resources_from_status_dict(
            status_dict
        )
        file_structure_info = cls._saved_file_structure_info(
            status_dict, resources, migrated=migration_flags != loaded_flags
        )

        last_updated_str = status_dict.get("last_updated")
        if last_updated_str:
            last_updated = datetime.fromisoformat(last_updated_str)
        else:
            last_updated = datetime.now()

        # Load library
        region = config_dict.get("region", "")
        try:
            library = Library.load_library_from_file(region=region)
        except ValueError as e:
            logger.error(f"Error loading library for region '{region}': {e}")
            library = None
        except FileNotFoundError:
            library = None

        return cls(
            region=region,
            account_id=config_dict.get("account_id", ""),
            project_id=config_dict.get("project_id", ""),
            resources=resources,
            root_path=root_path,
            last_updated=last_updated,
            file_structure_info=file_structure_info,
            slim_resources=slim_resources,
            branch_id=status_dict.get("branch_id", "main"),
            branch_names=status_dict.get("branch_names", {}),
            branch_names_listed_at=status_dict.get("branch_names_listed_at"),
            project_name=config_dict.get("project_name") or status_dict.get("project_name"),
            account_name=config_dict.get("account_name") or status_dict.get("account_name"),
            _not_loaded_resources=not_loaded_resources,
            _migration_flags=migration_flags,
            rtc_metadata=status_dict.get("rtc_metadata"),
            library=library,
        )

    def to_dict(self) -> dict:
        """Convert dataclass to a dictionary for serialization"""
        return {
            "region": self.region,
            "account_id": self.account_id,
            "project_id": self.project_id,
            "resources": {
                RESOURCE_CLASS_TO_NAME[rt]: {
                    r_id: resource_utils.resource_to_dict(r) for r_id, r in rs.items()
                }
                for rt, rs in self.resources.items()
            },
            "slim_resources": [r.to_dict() for r in self.slim_resources or []],
            "last_updated": (self.last_updated.isoformat() if self.last_updated else None),
            "file_structure_info": self.file_structure_info,
            "adk_version": ADK_VERSION,
            "branch_id": self.branch_id,
            "branch_names": self.branch_names,
            "branch_names_listed_at": self.branch_names_listed_at,
            "project_name": self.project_name,
            "account_name": self.account_name,
            "migration_flags": [flag.value for flag in self._migration_flags]
            if self._migration_flags
            else [],
            "rtc_metadata": self.rtc_metadata or {},
        }

    @classmethod
    def from_dict(cls, data: dict, root_path: str) -> "AgentStudioProject":
        """Load whole project class from a dictionary"""
        loaded_flags = load_migration_flags(data.get("migration_flags", []))
        migration_flags = run_migrations(root_path, loaded_flags, status_dict=data)

        resources, not_loaded_resources, slim_resources = cls._load_resources_from_status_dict(data)

        file_structure_info = cls._saved_file_structure_info(
            data, resources, migrated=migration_flags != loaded_flags
        ) or cls.compute_file_structure_info(resources)

        # Load library
        region = data.get("region", "")
        try:
            library = Library.load_library_from_file(region=region)
        except ValueError as e:
            logger.error(f"Error loading library for region '{region}': {e}")
            library = None
        except FileNotFoundError:
            library = None

        return cls(
            region=data.get("region", ""),
            account_id=data.get("account_id", ""),
            project_id=data.get("project_id", ""),
            resources=resources,
            root_path=root_path,
            last_updated=datetime.fromisoformat(data.get("last_updated", "1970-01-01T00:00:00")),
            file_structure_info=file_structure_info,
            branch_id=data.get("branch_id", "main"),
            branch_names=data.get("branch_names", {}),
            branch_names_listed_at=data.get("branch_names_listed_at"),
            project_name=data.get("project_name"),
            account_name=data.get("account_name"),
            _migration_flags=migration_flags,
            _not_loaded_resources=not_loaded_resources,
            slim_resources=slim_resources,
            rtc_metadata=data.get("rtc_metadata"),
            library=library,
        )

    @staticmethod
    def _saved_file_structure_info(
        status_dict: dict, resources: ResourceMap, migrated: bool
    ) -> dict[str, dict[str, str]]:
        """Return the file hashes saved in the status file, if they still describe `resources`.

        Every change to the saved resources recomputes the hashes before saving, so they
        stay valid, except when a migration changed the project on this load or a different
        ADK version wrote them (it may format and so hash resources differently). In those
        cases, or when they don't key exactly the loaded resources by the paths this OS gives
        them, this returns {} and the hashes are computed when needed.
        """
        saved = status_dict.get("file_structure_info") or {}
        if migrated or not saved or status_dict.get("adk_version") != ADK_VERSION:
            return {}
        loaded = {
            resource.file_path: (RESOURCE_CLASS_TO_NAME[resource_type], resource_id)
            for resource_type, resource_dict in resources.items()
            for resource_id, resource in resource_dict.items()
        }
        saved_ids = {
            path: (info.get("type"), info.get("resource_id")) for path, info in saved.items()
        }
        if saved_ids != loaded:
            return {}
        return saved

    @staticmethod
    def compute_file_structure_info(
        resources: ResourceMap,
    ) -> dict[str, dict[str, str]]:
        """Compute file structure info for the project"""

        # For each file in the project, we want to store:
        # - file path
        # - resource type
        # - resource id
        # - resource name
        # - hash of the file contents

        file_structure_info = {}
        for resource_type, resource_dict in resources.items():
            for resource in resource_dict.values():
                file_path = resource.file_path
                file_hash = resource.compute_hash()
                file_structure_info[file_path] = {
                    "type": RESOURCE_CLASS_TO_NAME[resource_type],
                    "resource_id": resource.resource_id,
                    "resource_name": resource.name,
                    "hash": file_hash,
                }

        return file_structure_info

    @classmethod
    def init_project(
        cls,
        base_path: str,
        region: str,
        account_id: str,
        project_id: str,
        project_name: str = None,
        account_name: str = None,
        format: bool = False,
        projection_json: Optional[dict[str, Any]] = None,
        on_save: Callable[[int, int], None] | None = None,
    ) -> tuple["AgentStudioProject", dict[str, Any]]:
        """Get project from the Dialog Studio Interactor

        Args:
            base_path (str): The base path where the project will be saved
            region (str): The region of the project
            account_id (str): The account ID of the project
            project_id (str): The project ID
            project_name (str): The human-readable project name
            account_name (str): The human-readable account/workspace name
            format (bool): If True, format resources after pulling
            projection_json (dict[str, Any]): A dictionary containing the projection
                If provided, the projection will be used instead of fetching it from the API.
            on_save: Optional callback invoked with (current, total)
                during the resource save loop.

        Returns:
            AgentStudioProject: An instance of AgentStudioProject with functions loaded
            dict[str, Any]: The projection data
        """

        account_path = os.path.join(base_path, account_id)
        project_path = os.path.join(account_path, project_id)

        project = cls(
            region=region,
            account_id=account_id,
            project_id=project_id,
            root_path=project_path,
            resources={},
            last_updated=datetime.now(),
            branch_id="main",
            project_name=project_name,
            account_name=account_name,
            _migration_flags=get_all_migration_flags(),
        )

        try:
            project.resources, slim_resources, projection = project.api_handler.pull_resources(
                projection_json=projection_json
            )
        except (ValueError, PlatformAPIError):
            if os.path.exists(project_path):
                shutil.rmtree(project_path)
            if os.path.exists(account_path) and not os.listdir(account_path):
                shutil.rmtree(account_path)
            raise

        library = project.refresh_library()

        project._check_no_duplicate_resource_paths(project.resources)

        resource_mappings: list[ResourceMapping] = (
            project._make_resource_mappings(project.resources) + slim_resources
        )

        all_resources = project.all_resources
        total = len(all_resources)

        MultiResourceYamlResource._file_cache.clear()

        for i, resource in enumerate(all_resources, 1):
            if on_save:
                on_save(i, total)
            is_multi = isinstance(resource, MultiResourceYamlResource)
            resource.save(
                project_path,
                resource_mappings=resource_mappings,
                library=library,
                resource_name=resource.name,
                format=format,
                save_to_cache=is_multi,
            )

        MultiResourceYamlResource.write_cache_to_file()
        MultiResourceYamlResource._file_cache.clear()

        project.save_config(write_project_yaml=True)

        utils.export_decorators(DECORATORS, project_path)
        utils.save_imports(project_path)

        return project, projection

    def save_config(self, write_project_yaml: bool = False) -> None:
        """Save the project configuration to a file

        Args:
            write_project_yaml: If True, write project.yaml file. Defaults to False.
        """
        status_file_path = os.path.join(self.root_path, STATUS_FILE)

        self.last_updated = datetime.now()
        status_dict = self.to_dict()

        json_bytes = json.dumps(status_dict).encode("utf-8")
        encoded = base64.b64encode(json_bytes)
        os.makedirs(os.path.dirname(status_file_path), exist_ok=True)

        with open_locked(status_file_path) as f:
            f.write(encoded)
            f.truncate()

        if write_project_yaml:
            config_file_path = os.path.join(self.root_path, PROJECT_CONFIG_FILE)
            config_dict = self.build_project_config()
            with open(config_file_path, "w", encoding="utf-8") as f:
                yaml_content = resource_utils.dump_yaml(config_dict)
                f.write(yaml_content)

    def _save_branch_names(self) -> None:
        """Write branch_names to the status file, leaving the rest of it as it was.

        Unlike save_config, this doesn't write the in-memory resources or change the
        last pulled time, so it's safe to call from a read in the middle of any operation.
        The read and the write happen under one lock, so another command's save can't land
        between them and be overwritten. The names only save an API call, so a status file that
        can't be written, e.g. a read-only one, is left as it was.
        """
        status_file_path = os.path.join(self.root_path, STATUS_FILE)
        if not os.path.exists(status_file_path):
            return
        try:
            with open_locked(status_file_path) as f:
                status_dict = json.loads(base64.b64decode(f.read()).decode("utf-8"))
                status_dict["branch_names"] = self.branch_names
                status_dict["branch_names_listed_at"] = self.branch_names_listed_at
                f.seek(0)
                f.write(base64.b64encode(json.dumps(status_dict).encode("utf-8")))
                f.truncate()
        except OSError as error:
            logger.debug(f"Couldn't save branch names to {status_file_path}: {error}")

    def load_project(
        self,
        preserve_not_loaded_resources: bool = False,
        projection_json: Optional[dict[str, Any]] = None,
    ) -> tuple[dict[str, list["Resource"]], dict[str, Any]]:
        """Load the current state of project on Dialog Studio into memory.

        Pulls resources from the API (or a projection dict), updates in-memory
        state and the status file, but does **not** touch working-tree files.

        Args:
            preserve_not_loaded_resources: If True, retain the current
                _not_loaded_resources value across the load (used when reloading
                for comparison without affecting local state).
            projection_json: If set, build resources from this projection dict
                instead of fetching from the API (same shape as a sourcerer projection).

        Returns:
            A tuple of (resources dict, projection dict).
        """
        resources, slim_resources, projection = self.api_handler.pull_resources(
            projection_json=projection_json
        )
        self._check_no_duplicate_resource_paths(resources)

        self.resources = resources
        self.slim_resources = slim_resources
        self.file_structure_info = self.compute_file_structure_info(resources)
        if not preserve_not_loaded_resources:
            self._not_loaded_resources = []

        if projection_json is None:
            self.branch_id = self.api_handler.branch_id
            self.refresh_library()

        self.save_config()
        return resources, projection

    def fetch_project(
        self,
        branch_name: Optional[str] = None,
        projection_json: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Fetch the latest remote state, optionally switching branch first.

        Handles branch switching then delegates to ``load_project``.

        Args:
            branch_name: If provided, switch the API context to this branch
                before fetching.  Raises ``ValueError`` if the branch does not
                exist.
            projection_json: If set, build resources from this projection dict
                instead of fetching from the API.

        Returns:
            The projection dict.
        """
        if branch_name is not None:
            branches = self.api_handler.get_branches()
            if branch_name not in branches:
                raise ValueError(f"Branch '{branch_name}' does not exist.")
            branch_id = branches[branch_name]["branchId"]
            self.branch_id = branch_id
            self.api_handler.switch_branch(branch_id)

        _, projection = self.load_project(projection_json=projection_json)
        return projection

    @staticmethod
    def run_model_turn(
        region: str, jwt_token: str, account_id: str, api_key: str, source: str = "adk"
    ) -> dict[str, Any]:
        """Run one Dialog-RSN-1 turn on an account API key, never raising.

        Args:
            region: The region the key is for.
            jwt_token: A valid JWT access token for a user of the account.
            account_id: The account the key belongs to.
            api_key: The account API key to make the turn on.
            source: Value for the ``X-Poly-Source`` header.

        Returns:
            dict[str, Any]: ``outcome`` (``success``, ``invalid_key``, ``timeout``,
                ``unavailable``, ``model_error``, or ``error`` when the request
                itself failed), ``reply`` (the model's text, possibly empty),
                ``first_token_ms`` (or None) and ``http_status`` (the refused
                request's status, or None).
        """
        import requests

        result: dict[str, Any] = {
            "outcome": "error",
            "reply": "",
            "first_token_ms": None,
            "http_status": None,
        }
        try:
            result.update(
                AgentStudioInterface.realtime_probe_internal(
                    region, jwt_token, account_id, api_key, source=source
                )
            )
        except requests.Timeout:
            result["outcome"] = "timeout"
        except PlatformAPIError as e:
            result["http_status"] = getattr(e.response, "status_code", None)
        except Exception as e:
            # The key is already saved; a failed turn is reported, never raised.
            logger.debug(f"Model turn failed: {type(e).__name__}")
        return result

    @staticmethod
    def list_templates(region: str) -> list[dict[str, Any]]:
        """List available template projects for a region.

        Args:
            region: The region to query.

        Returns:
            list[dict[str, Any]]: A list of template project summaries.
        """
        return AgentStudioInterface.list_template_projects(region)

    def load_template(self, region: str, template_id: str) -> None:
        """Load a template into the project.

        Writes template resources to disk without updating the tracked state,
        so the next ``poly push`` detects the template files as changes.
        """
        template_resources, template_slim_resources = AgentStudioInterface.get_template_resources(
            template_id, region
        )

        self._not_loaded_resources = []
        self.slim_resources = template_slim_resources
        self.save_config()

        # Delete only ADK-managed resource files, leaving non-ADK files intact.
        for resource_class in RESOURCE_NAME_TO_CLASS.values():
            for path in self._sort_paths_for_reverse_deletion(
                resource_class.discover_resources(self.root_path), resource_class
            ):
                resource_class.delete_resource(path)

        # Empty original_resources so all template resources are treated as new
        # and saved directly, bypassing the three-way merge.
        empty_resources: ResourceMap = {}
        self._update_pulled_resources(
            original_resources=empty_resources,
            incoming_resources=template_resources,
            force=True,
            original_slim_resources=[],
            incoming_slim_resources=template_slim_resources,
        )

    def pull_project(
        self,
        force: bool = False,
        format: bool = False,
        projection_json: Optional[dict[str, Any]] = None,
        on_save: Callable[[int, int], None] | None = None,
    ) -> tuple[list[str], dict[str, Any]]:
        """Pull the project configuration from the Dialog Studio Interactor.

        If there are local changes, it will merge them with the incoming changes.
        If there are merge conflicts, it will return a list of files with conflicts.
        If force is True, it will overwrite local changes without merging and delete
            any local resources that are not in the remote project.
        If the resource does not exist locally, it will save it directly.
        If the resource has been removed from the project, it will delete the local
            file.

        Args:
            force (bool): If True, overwrite local changes.
            format (bool): If True, format the resource before saving.

        Returns:
            list[str]: A list of file names with merge conflicts.
            dict[str, Any]: The projection data
        """

        # -------
        # Pull resources
        # -------

        incoming_resources, slim_resources, projection = self.api_handler.pull_resources(
            projection_json=projection_json
        )
        # Only update branch id and library if we used the API to pull the resources
        if projection_json is None:
            self.branch_id = self.api_handler.branch_id
            self.refresh_library()

        self._check_no_duplicate_resource_paths(incoming_resources)
        # -------
        # Update resources
        # -------

        files_with_conflicts = self._update_pulled_resources(
            original_resources=self.resources,
            incoming_resources=incoming_resources,
            force=force,
            format=format,
            on_save=on_save,
            original_slim_resources=self.slim_resources,
            incoming_slim_resources=slim_resources,
        )

        # -------
        # Deal with empty flow folders
        # -------

        OutboundCampaign.remove_empty_files(self.root_path)
        for folder in ("flows", "outbound_campaigns"):
            folder_path = os.path.join(self.root_path, folder)
            if os.path.exists(folder_path):
                self._delete_empty_folders(folder_path)

        # Save the updated project configuration
        self.resources = incoming_resources
        self.slim_resources = slim_resources

        # Update file_structure_info
        self.file_structure_info = self.compute_file_structure_info(incoming_resources)

        # Delete all new resources
        if force:
            self._delete_new_resources()

        utils.export_decorators(DECORATORS, self.root_path)
        utils.save_imports(self.root_path)
        self.save_config()

        return files_with_conflicts, projection

    def pull_project_from_env(self, env: str = "sandbox", format: bool = False) -> list[str]:
        """Pull resources from a named environment (live / pre-release / sandbox) and apply
        them as a force-overwrite, discarding any local changes.

        NB: Can potentially make more modular to avoid duplication of pull_project,
        currently leaving as is for stability.

        Raises ValueError if no active deployment exists for the requested environment.

        Args:
            env (str): Target environment name — "live", "pre-release", or "sandbox".
            format (bool): If True, format resources after writing.

        Returns:
            list[str]: Always empty (force overwrite produces no conflicts).
        """
        incoming_resources, slim_resources = self.get_remote_resources_by_name(env)
        if not incoming_resources:
            raise ValueError(f"No resources returned from environment '{env}'.")
        self.branch_id = self.api_handler.branch_id

        self._check_no_duplicate_resource_paths(incoming_resources)

        self._delete_all_local_resources()

        files_with_conflicts = self._update_pulled_resources(
            original_resources=self.resources,
            incoming_resources=incoming_resources,
            force=True,
            format=format,
            on_save=None,
            original_slim_resources=self.slim_resources,
            incoming_slim_resources=slim_resources,
        )
        self.slim_resources = slim_resources

        utils.export_decorators(DECORATORS, self.root_path)
        utils.save_imports(self.root_path)

        return files_with_conflicts

    def _delete_all_local_resources(self) -> None:
        """Delete every local resource file, leaving a clean slate."""
        discovered = self.discover_local_resources()
        pronunciations: list[str] = []
        for resource_class, file_paths in discovered.items():
            if resource_class is Pronunciation:
                pronunciations.extend(file_paths)
            else:
                for file_path in file_paths:
                    resource_class.delete_resource(file_path)

        for file_path in self._sort_paths_for_reverse_deletion(pronunciations, Pronunciation):
            Pronunciation.delete_resource(file_path)

        for entry in os.listdir(self.root_path):
            entry_path = os.path.join(self.root_path, entry)
            if os.path.isdir(entry_path) and entry not in {"_gen", ".git"}:
                self._delete_empty_folders(entry_path)

    def _delete_new_resources(self) -> None:
        """Delete locally-new resources that don't exist on the remote."""
        # Variables have no files, so finding them (which reads every function) is skipped.
        discovered = self.discover_local_resources(skip=(Variable,))
        known_files = {
            os.path.join(self.root_path, file_path) for file_path in self.file_structure_info
        }
        # Usually the pull has just written every local file, so none is new and matching them
        # all to resources would find nothing to delete.
        if known_files and all(
            file_path in known_files for paths in discovered.values() for file_path in paths
        ):
            return
        new_resources, _, _ = self.find_new_kept_deleted(discovered)
        pronunciations = []
        for resource_mapping in new_resources:
            # Pronunciation uses position as a "name" — deleting out of order
            # effectively "changes" the name, causing some resources not to be deleted.
            if resource_mapping.resource_type == Pronunciation:
                pronunciations.append(resource_mapping.file_path)
            else:
                resource_mapping.resource_type.delete_resource(resource_mapping.file_path)

        for file_path in self._sort_paths_for_reverse_deletion(pronunciations, Pronunciation):
            Pronunciation.delete_resource(file_path)

    @staticmethod
    def _delete_empty_folders(folder_path: str) -> None:
        """Delete empty flow folders in the given path recursively."""
        if not os.path.isdir(folder_path):
            return

        # Recursively delete empty subfolders
        for subfolder in os.listdir(folder_path):
            subfolder_path = os.path.join(folder_path, subfolder)
            AgentStudioProject._delete_empty_folders(subfolder_path)

        # If the folder is empty after deleting subfolders, delete it
        if not os.listdir(folder_path):
            logger.info(f"Deleting empty folder: {folder_path}")
            os.rmdir(folder_path)

    @staticmethod
    def _sort_paths_for_reverse_deletion(
        paths: set[str] | list[str], resource_type: type[Resource]
    ) -> list[str]:
        """Return paths in the order they should be deleted (highest index first).

        For Pronunciation, uses the integer position segment so indices 10, 11, ...
        come before 9. Other multi-resource types use lexicographic path order.
        """
        if resource_type is Pronunciation:
            return sorted(
                paths,
                key=lambda p: int(_parse_multi_resource_path(p)[1][-1]),
                reverse=True,
            )
        return sorted(paths, reverse=True)

    def _check_no_duplicate_resource_paths(
        self,
        resources: ResourceMap,
    ) -> None:
        """Check that there are no duplicate resource file paths in the given resources.

        Args:
            resources (ResourceMap): A dictionary mapping resource types to
                dictionaries of resource IDs and Resource instances.

        Raises:
            ValueError: If duplicate resource file paths are found.
        """
        seen_paths = set()
        for resource_type, resource_dict in resources.items():
            for resource in resource_dict.values():
                file_path = resource.get_path(self.root_path)
                if file_path in seen_paths:
                    raise ValueError(
                        f"Duplicate resource file path found: {file_path} for resource {resource.name}\nPlease rename the resource to avoid conflicts."
                    )
                seen_paths.add(file_path)

    @staticmethod
    def _snapshot_multi_resource_file_cache() -> dict[str, dict]:
        """Return {file path: top-level YAML data} for every file in the multi-resource cache.

        The data is not copied; clearing the cache afterwards leaves it intact.
        """
        return {
            file: top_level_yaml_dict
            for file, (_, top_level_yaml_dict) in MultiResourceYamlResource._file_cache.items()
        }

    def _follow_moved_multi_resources(
        self, original_resources: ResourceMap, incoming_resources: ResourceMap
    ) -> tuple[ResourceMap, dict[tuple[type[Resource], str], Resource]]:
        """Find saved multi-resource entries whose file was renamed upstream.

        Returns:
            The original resources with each moved entry placed where it now lives, so it
            merges there, and each entry whose new file is not yet on disk, as it was saved,
            by type and id. An entry whose old file is gone and new file is on disk, because
            the same rename was made here, only merges there.
        """
        moved: dict[tuple[type[Resource], str], Resource] = {}
        followed = dict(original_resources)
        for resource_type, originals in original_resources.items():
            if not issubclass(resource_type, MultiResourceYamlResource):
                continue
            incoming = incoming_resources.get(resource_type) or {}
            for resource_id, original in originals.items():
                if resource_id not in incoming:
                    continue
                old_file = _parse_multi_resource_path(original.get_path(self.root_path))[0]
                new_file = _parse_multi_resource_path(
                    incoming[resource_id].get_path(self.root_path)
                )[0]
                relocated = original.moved_to(incoming[resource_id])
                if old_file == new_file or relocated is None:
                    continue
                if os.path.isfile(old_file) == os.path.exists(new_file):
                    continue
                if os.path.exists(new_file):
                    followed[resource_type] = {**followed[resource_type], resource_id: relocated}
                    continue
                moved[(resource_type, resource_id)] = original
                followed[resource_type] = {**followed[resource_type], resource_id: relocated}
        return followed, moved

    @staticmethod
    def _write_yaml_or_remove(file: str, data: dict) -> None:
        if data:
            MultiResourceYamlResource.save_to_file(resource_utils.dump_yaml(data), file)
        elif os.path.exists(file):
            os.remove(file)

    def _update_multi_resource_yaml_resources(
        self,
        original_resources: ResourceMap,
        incoming_resources: ResourceMap,
        original_resource_mappings: list[ResourceMapping],
        incoming_resource_mappings: list[ResourceMapping],
        force: bool,
        format: bool = False,
        on_save: Callable[[int, int], None] | None = None,
        progress_offset: int = 0,
        progress_total: int = 0,
        moved: Optional[dict[tuple[type[Resource], str], Resource]] = None,
    ) -> tuple[list[str], int]:
        """Merge MultiResourceYaml resources when pulling

        As files are merged on a per file basis, we must first compute the whole file:
        - From the original resources
        - From the incoming resources
        - From what's currently on disk (read + applying formatting)
        Then perform the merge with that and the current file contents.

        `moved` holds, by type and id, the saved entries that moved to another file upstream.
        Their local version is read from the old file, so local edits move with them.
        """
        files_with_conflicts = []
        moved = moved or {}
        moved_from: set[str] = set()

        # Merge MultiResourceYaml:
        # Compute original file data
        original_file_data: dict[str, dict] = {}
        local_file_paths: dict[type[Resource], list[str]] = {}
        if not force:
            # Get file for original resources
            # To do this, we simulate a revert but only in cache
            # 1. Save all original resources
            # 2. Delete local resources that are not in the original resources
            # 3. Save the cache and reset
            MultiResourceYamlResource._file_cache.clear()
            for resource_type, resources in original_resources.items():
                if not issubclass(resource_type, MultiResourceYamlResource):
                    continue

                # Find local resources
                local_resources_file_paths = resource_type.discover_resources(self.root_path)
                original_resources_file_paths = set()

                for resource in resources.values():
                    original_resources_file_paths.add(resource.get_path(self.root_path))
                    resource.save(
                        self.root_path,
                        resource_name=resource.name,
                        resource_mappings=original_resource_mappings,
                        library=self.library,
                        format=format,
                        save_to_cache=True,
                    )

                # Delete local resources that are not in the original resources
                deleted_file_paths = set(local_resources_file_paths) - original_resources_file_paths
                for file_path in self._sort_paths_for_reverse_deletion(
                    deleted_file_paths, resource_type
                ):
                    resource_type.delete_resource(file_path, save_to_cache=True)

                local_file_paths[resource_type] = local_resources_file_paths

            original_file_data = self._snapshot_multi_resource_file_cache()

        # Compute incoming file data
        MultiResourceYamlResource._file_cache.clear()
        for resource_type, resources in incoming_resources.items():
            if not issubclass(resource_type, MultiResourceYamlResource):
                continue

            # If the resource was added locally but not in the original resources,
            # we need to discover the resources on disk
            if resource_type not in local_file_paths:
                local_file_paths[resource_type] = resource_type.discover_resources(self.root_path)

            incoming_file_paths = set()
            for resource in resources.values():
                file_path = resource.get_path(self.root_path)
                incoming_file_paths.add(file_path)
                resource.save(
                    self.root_path,
                    resource_name=resource.name,
                    resource_mappings=incoming_resource_mappings,
                    library=self.library,
                    format=format,
                    save_to_cache=True,
                )
            if (
                self._not_loaded_resources is not None
                and resource_type in self._not_loaded_resources
            ):
                self._not_loaded_resources.remove(resource_type)

            local_resource_file_paths = set(local_file_paths.get(resource_type, []))
            deleted_file_paths = local_resource_file_paths - incoming_file_paths
            for file_path in self._sort_paths_for_reverse_deletion(
                deleted_file_paths, resource_type
            ):
                resource_type.delete_resource(file_path, save_to_cache=True)

            progress_offset += len(resources)
            if on_save:
                on_save(progress_offset, progress_total)

        incoming_file_data = self._snapshot_multi_resource_file_cache()

        # Normalise local resources through resource classes to ensure
        # serialization differences don't cause merge conflicts
        local_file_data: dict[str, dict] = {}
        local_file_text: dict[str, str] = {}
        MultiResourceYamlResource._file_cache.clear()
        if not force:
            for resource_type, resources in incoming_resources.items():
                if not issubclass(resource_type, MultiResourceYamlResource):
                    continue
                for resource in resources.values():
                    try:
                        old = moved.get((resource_type, resource.resource_id))
                        mapping = self._make_resource_mapping(old or resource)
                        local_resource = self.read_local_resource(
                            resource=mapping,
                            resource_mappings=incoming_resource_mappings,
                        )
                        if old is not None:
                            local_resource = local_resource.moved_to(resource)
                            old_path = old.get_path(self.root_path)
                            resource_type.delete_resource(old_path, save_to_cache=True)
                            moved_from.add(_parse_multi_resource_path(old_path)[0])
                        local_resource.save(
                            self.root_path,
                            resource_name=local_resource.name,
                            resource_mappings=incoming_resource_mappings,
                            library=self.library,
                            format=format,
                            save_to_cache=True,
                        )
                    except (FileNotFoundError, ValueError, TypeError):
                        continue

            local_file_data = self._snapshot_multi_resource_file_cache()

            for file in incoming_file_data:
                if file not in local_file_data:
                    try:
                        contents = Resource.read_from_file(file)
                        if format:
                            contents = MultiResourceYamlResource.format_resource(
                                contents, file_name=file
                            )
                        local_file_text[file] = contents
                    except FileNotFoundError:
                        local_file_text[file] = ""

        # Save and compute merges
        for file, incoming_data in incoming_file_data.items():
            if force:
                MultiResourceYamlResource.save_to_file(
                    resource_utils.dump_yaml(incoming_data), file
                )
                continue
            original_data = original_file_data.get(file)
            local_data = local_file_data.get(file)
            if local_data is not None:
                # Local already matches incoming, or only local changed: keep local
                if resource_utils.same_yaml_data(local_data, incoming_data) or (
                    original_data is not None
                    and resource_utils.same_yaml_data(original_data, incoming_data)
                ):
                    if file in moved_from:
                        self._write_yaml_or_remove(file, local_data)
                    continue
                # Only incoming changed: take incoming
                if original_data is not None and resource_utils.same_yaml_data(
                    original_data, local_data
                ):
                    incoming_content = resource_utils.dump_yaml(incoming_data)
                    if resource_utils.contains_merge_conflict(incoming_content):
                        files_with_conflicts.append(file)
                    MultiResourceYamlResource.save_to_file(incoming_content, file)
                    continue
                local_content = resource_utils.dump_yaml(local_data)
            else:
                local_content = local_file_text.get(file, "")
            original_content = (
                resource_utils.dump_yaml(original_data) if original_data is not None else ""
            )
            incoming_content = resource_utils.dump_yaml(incoming_data)
            merged_contents = utils.merge_strings(original_content, local_content, incoming_content)

            if not merged_contents and os.path.exists(file):
                # Delete the file
                os.remove(file)
                continue

            if merged_contents == local_content and file not in moved_from:
                continue

            if resource_utils.contains_merge_conflict(merged_contents):
                files_with_conflicts.append(file)
            MultiResourceYamlResource.save_to_file(merged_contents, file)
        MultiResourceYamlResource._file_cache.clear()

        # Delete multi-resource types whose entire type is absent from incoming
        for resource_type, original in original_resources.items():
            if not issubclass(resource_type, MultiResourceYamlResource):
                continue
            if resource_type in incoming_resources:
                continue
            if (
                self._not_loaded_resources is not None
                and resource_type in self._not_loaded_resources
            ):
                continue
            deleted_paths = {res.get_path(self.root_path) for res in original.values()}
            for file_path in self._sort_paths_for_reverse_deletion(deleted_paths, resource_type):
                resource_type.delete_resource(file_path, save_to_cache=True)

        # The deletions above only reached the cache. Flush them, then clear: a cached
        # entry carries the pre-write mtime, so anything left behind makes every later
        # read in this process see a file state that is not on disk.
        MultiResourceYamlResource.write_cache_to_file()
        MultiResourceYamlResource._file_cache.clear()

        return files_with_conflicts, progress_offset

    def _update_pulled_resources(
        self,
        original_resources: ResourceMap,
        incoming_resources: ResourceMap,
        force: bool,
        format: bool = False,
        on_save: Callable[[int, int], None] | None = None,
        *,
        original_slim_resources: list[ResourceMapping],
        incoming_slim_resources: list[ResourceMapping],
    ) -> list[str]:
        # Nothing changed upstream, so every merge would keep the local side. Types with
        # no resources are left out: the status file and a projection record them differently.
        if (
            not force
            and _non_empty_types(original_resources) == _non_empty_types(incoming_resources)
            and original_slim_resources == incoming_slim_resources
        ):
            if on_save:
                total = sum(len(res) for res in incoming_resources.values())
                on_save(total, total)
            return []

        files_with_conflicts = []
        moved: dict[tuple[type[Resource], str], Resource] = {}
        if not force:
            original_resources, moved = self._follow_moved_multi_resources(
                original_resources, incoming_resources
            )

        # Generate resource mappings
        incoming_resource_mappings: list[ResourceMapping] = (
            self._make_resource_mappings(incoming_resources) + incoming_slim_resources
        )

        # If not force, compare with original and local changes
        original_resource_mappings: list[ResourceMapping] = (
            self._make_resource_mappings(original_resources) + original_slim_resources
        )

        unchanged_types = (
            set()
            if force
            else self._types_unchanged_upstream(
                original_resources,
                incoming_resources,
                original_resource_mappings,
                incoming_resource_mappings,
            )
        )

        if format:
            # One ruff run for all the code the loop below formats, so its calls return the results.
            resource_utils.preformat_with_ruff(
                self._pulled_code_to_format(
                    original_resources,
                    incoming_resources,
                    original_resource_mappings,
                    incoming_resource_mappings,
                    force=force,
                )
            )

        # Merging is done on a per file basis.
        # For most resources - a resource is a single file
        # For MultiResourceYamlResources - a resource is a part of a file,
        # So first compute the whole file, then do merge process separately for each file.
        total = sum(len(res) for res in incoming_resources.values())

        multi_conflicts, current = self._update_multi_resource_yaml_resources(
            original_resources=original_resources,
            incoming_resources=incoming_resources,
            original_resource_mappings=original_resource_mappings,
            incoming_resource_mappings=incoming_resource_mappings,
            force=force,
            format=format,
            on_save=on_save,
            progress_offset=0,
            progress_total=total,
            moved=moved,
        )

        files_with_conflicts.extend(multi_conflicts)

        # For other resources, we follow the usual process
        for resource_type, incoming in incoming_resources.items():
            if issubclass(resource_type, MultiResourceYamlResource):
                continue
            if resource_type in unchanged_types:
                current += len(incoming)
                if on_save:
                    on_save(current, total)
                continue

            for resource_id, incoming_resource in incoming.items():
                current += 1
                if on_save:
                    on_save(current, total)
                # If force is True, overwrite local changes
                # If the resource is not loaded, save it directly
                if force or (
                    self._not_loaded_resources is not None
                    and resource_type in self._not_loaded_resources
                ):
                    incoming_resource.save(
                        self.root_path,
                        resource_name=incoming_resource.name,
                        resource_mappings=incoming_resource_mappings,
                        library=self.library,
                        format=format,
                    )
                    continue

                file_path = incoming_resource.get_path(self.root_path)
                original_resource = (
                    original_resources.get(resource_type, {}).get(resource_id)
                    if original_resources.get(resource_type) is not None
                    else None
                )

                if original_resource is not None:
                    # Merge the original, local, and incoming contents
                    original_content = original_resource.to_pretty(
                        resource_name=original_resource.name,
                        resource_mappings=original_resource_mappings,
                        library=self.library,
                    )
                    local_file_path = original_resource.get_path(self.root_path)
                else:
                    original_content = ""
                    local_file_path = incoming_resource.get_path(self.root_path)

                incoming_content = incoming_resource.to_pretty(
                    resource_name=incoming_resource.name,
                    resource_mappings=incoming_resource_mappings,
                    library=self.library,
                )

                # Unchanged upstream and in the same file, so whatever is on disk (edited, deleted
                # or unreadable) the merge would leave it as it is: skip reading and merging it.
                if (
                    original_resource is not None
                    and incoming_content == original_content
                    and local_file_path == file_path
                ):
                    continue

                try:
                    # Normalise the local resource to ensure formatting differences don't cause unnecessary merge conflicts
                    local_resource, local_file_path = self._read_pulled_resource_locally(
                        incoming_resource, original_resource, incoming_resource_mappings
                    )
                    local_content = local_resource.to_pretty(
                        resource_name=incoming_resource.name,
                        resource_mappings=incoming_resource_mappings,
                        library=self.library,
                    )
                except FileNotFoundError:
                    # If local file doesn't exist:
                    # If no original content, save the incoming content
                    # If original, assume user deleted it and don't save anything
                    if not original_content:
                        logger.info(
                            f"Resource {incoming_resource.name} does not exist locally, "
                            "saving directly."
                        )
                        incoming_resource.save(
                            self.root_path,
                            resource_name=incoming_resource.name,
                            resource_mappings=incoming_resource_mappings,
                            library=self.library,
                            format=format,
                        )
                    continue
                except Exception:
                    # If can't read file but file exists, use local version
                    local_content = resource_type.read_from_file(local_file_path)

                # If formatting is requested, format the original and incoming contents
                if format:
                    incoming_content = resource_type.format_resource(
                        incoming_content,
                        file_name=incoming_resource.name,
                    )
                    if original_content:
                        original_content = resource_type.format_resource(
                            original_content,
                            file_name=original_resource.name,
                        )
                    local_content = resource_type.format_resource(
                        local_content,
                        file_name=incoming_resource.name,
                    )

                merged_contents = utils.merge_strings(
                    original_content, local_content, incoming_content
                )

                if merged_contents == local_content and local_file_path == file_path:
                    continue

                if resource_utils.contains_merge_conflict(merged_contents):
                    files_with_conflicts.append(file_path)

                incoming_resource.save_to_file(
                    merged_contents,
                    file_path,
                )

                if (
                    original_resource is not None
                    and original_resource.get_path(self.root_path) != file_path
                ):
                    # If the file path has changed, remove the old file
                    old_file_path = original_resource.get_path(self.root_path)
                    if os.path.exists(old_file_path):
                        os.remove(old_file_path)

            # Delete resources that are no longer present in the project
            original_files = {
                res.get_path(self.root_path)
                for res in original_resources.get(resource_type, {}).values()
            }
            incoming_files = {res.get_path(self.root_path) for res in incoming.values()}
            deleted_files = set(original_files) - set(incoming_files)
            for file_path in deleted_files:
                resource_type.delete_resource(file_path)

            if (
                self._not_loaded_resources is not None
                and resource_type in self._not_loaded_resources
            ):
                self._not_loaded_resources.remove(resource_type)

        # Delete resources whose entire type is absent from incoming
        for resource_type, original in original_resources.items():
            if resource_type in incoming_resources:
                continue
            if issubclass(resource_type, MultiResourceYamlResource):
                continue
            if (
                self._not_loaded_resources is not None
                and resource_type in self._not_loaded_resources
            ):
                continue
            for resource in original.values():
                resource_type.delete_resource(resource.get_path(self.root_path))

        return files_with_conflicts

    @staticmethod
    def _types_unchanged_upstream(
        original_resources: ResourceMap,
        incoming_resources: ResourceMap,
        original_resource_mappings: list[ResourceMapping],
        incoming_resource_mappings: list[ResourceMapping],
    ) -> set[type[Resource]]:
        """Return the resource types a merging pull can leave as they are on disk.

        A type whose resources are all unchanged upstream merges back to the local side, as
        long as each renders as before. Rendering turns IDs into names, so that holds unless
        a resource it could refer to was renamed or removed; resources added elsewhere can't
        change it. Then the types that differ, for example ones a newer ADK version added,
        are the only ones merged.
        """
        incoming_names = {
            (m.resource_type, m.resource_id): (m.resource_name, m.flow_name)
            for m in incoming_resource_mappings
        }
        if any(
            incoming_names.get((m.resource_type, m.resource_id)) != (m.resource_name, m.flow_name)
            for m in original_resource_mappings
        ):
            return set()
        return {
            resource_type
            for resource_type, incoming in incoming_resources.items()
            if incoming and original_resources.get(resource_type) == incoming
        }

    def _pulled_code_to_format(
        self,
        original_resources: ResourceMap,
        incoming_resources: ResourceMap,
        original_resource_mappings: list[ResourceMapping],
        incoming_resource_mappings: list[ResourceMapping],
        *,
        force: bool,
    ) -> list[str]:
        """Return the code a formatted pull runs through ruff.

        For each resource formatted with ruff, that is the incoming version it saves when the
        pull is forced or the resource isn't loaded. Otherwise it is the incoming, original and
        local versions it merges, for resources that changed upstream.
        """
        codes = []
        for resource_type, incoming in incoming_resources.items():
            if not resource_type.formats_with_ruff:
                continue
            originals = original_resources.get(resource_type) or {}
            saved_directly = force or (
                self._not_loaded_resources is not None
                and resource_type in self._not_loaded_resources
            )
            for resource_id, incoming_resource in incoming.items():
                incoming_code = incoming_resource.to_pretty(
                    resource_name=incoming_resource.name,
                    resource_mappings=incoming_resource_mappings,
                    library=self.library,
                )
                if saved_directly:
                    codes.append(incoming_code)
                    continue
                original_resource = originals.get(resource_id)
                original_code = ""
                if original_resource is not None:
                    original_code = original_resource.to_pretty(
                        resource_name=original_resource.name,
                        resource_mappings=original_resource_mappings,
                        library=self.library,
                    )
                if (
                    original_resource is not None
                    and original_code == incoming_code
                    and original_resource.get_path(self.root_path)
                    == incoming_resource.get_path(self.root_path)
                ):
                    continue  # Unchanged upstream and in the same file, so the merge skips it
                codes.append(incoming_code)
                if original_code:
                    codes.append(original_code)
                try:
                    local_resource, _ = self._read_pulled_resource_locally(
                        incoming_resource, original_resource, incoming_resource_mappings
                    )
                except Exception:  # noqa: BLE001
                    continue  # The merge reads it again and handles the error
                codes.append(
                    local_resource.to_pretty(
                        resource_name=incoming_resource.name,
                        resource_mappings=incoming_resource_mappings,
                        library=self.library,
                    )
                )
        return codes

    def _read_pulled_resource_locally(
        self,
        incoming_resource: Resource,
        original_resource: Optional[Resource],
        resource_mappings: list[ResourceMapping],
    ) -> tuple[Resource, str]:
        incoming_path = incoming_resource.get_path(self.root_path)
        try:
            resource = self.read_local_resource(
                resource=self._make_resource_mapping(incoming_resource),
                resource_mappings=resource_mappings,
            )
            return resource, incoming_path
        except FileNotFoundError:
            if original_resource is None:
                raise
            original_path = original_resource.get_path(self.root_path)
            if original_path == incoming_path:
                raise
        resource = self.read_local_resource(
            resource=self._make_resource_mapping(original_resource),
            resource_mappings=resource_mappings,
        )
        return resource, original_path

    def _stage_commands(
        self,
        new_state: ResourceMap,
        new_resources: ResourceMap,
        updated_resources: ResourceMap,
        deleted_resources: ResourceMap,
    ) -> list[Message]:
        """Stage commands for the project."""

        # Group flow resources together
        # Creating flow config, group all new steps/functions under it and remove from
        # new resources
        push_changes = self._clean_resources_before_push(
            new_state,
            new_resources,
            updated_resources,
            deleted_resources,
        )
        new_resources = push_changes.main.new
        updated_resources = push_changes.main.updated
        deleted_resources = push_changes.main.deleted
        pre_changes = push_changes.pre
        post_changes = push_changes.post

        # Assign positions to new flows
        new_resources, updated_resources = self._assign_flow_positions(
            new_resources,
            updated_resources,
            new_state,
        )
        self._assign_campaign_positions(new_state, new_resources, post_changes.new)

        # Queue new/updated/deleted resources
        commands = self.api_handler.get_queued_commands()
        if pre_changes.new or pre_changes.deleted or pre_changes.updated:
            commands.extend(
                self.api_handler.queue_resources(
                    new_resources=pre_changes.new,
                    deleted_resources=pre_changes.deleted,
                    updated_resources=pre_changes.updated,
                )
            )

        if new_resources or deleted_resources or updated_resources:
            commands.extend(
                self.api_handler.queue_resources(
                    new_resources=new_resources,
                    deleted_resources=deleted_resources,
                    updated_resources=updated_resources,
                )
            )

        if post_changes.new or post_changes.deleted or post_changes.updated:
            commands.extend(
                self.api_handler.queue_resources(
                    new_resources=post_changes.new,
                    deleted_resources=post_changes.deleted,
                    updated_resources=post_changes.updated,
                )
            )

        queue_set_default_commands(
            new_resources,
            updated_resources,
            commands,
            queue_command=lambda command: self.api_handler.queue_command(command),
        )

        return commands

    def push_project(
        self,
        force=False,
        skip_validation=False,
        dry_run=False,
        format=False,
        projection_json: Optional[dict[str, Any]] = None,
        parent_projection_json: Optional[dict[str, Any]] = None,
    ) -> tuple[bool, str, list[Message]]:
        """Push the project configuration to the Dialog Studio Interactor.

        Args:
            force (bool): If True, overwrite remote changes.
            skip_validation (bool): If True, skip local validation.
            dry_run (bool): If True, do not actually push changes.
            format (bool): If True, format the resource before saving.
            projection_json (dict[str, Any]): A dictionary containing the projection
                If provided, the projection will be used instead of fetching it from the API.
            parent_projection_json (Optional[dict[str, Any]]): The parent branch's
                projection. When provided, parent ids are adopted from it entirely
                offline (also on dry runs); an empty dict means "no parent". When
                None, the parent branch is fetched from the platform instead.

        Returns:
            Tuple[bool, str, list[Message]]:
                - Boolean indicating success.
                - String message.
                - List of commands serialized to protobuf.
        """

        if not dry_run:
            # If force, load latest version of the project
            # to compare against
            if force:
                self.load_project(
                    preserve_not_loaded_resources=True, projection_json=projection_json
                )
            # If not force, pull and merge latest version of the project
            else:
                files_with_conflicts, _ = self.pull_project(
                    format=format, projection_json=projection_json
                )

                if files_with_conflicts:
                    conflicts = "\n- ".join(files_with_conflicts)
                    return (
                        False,
                        f"Merge conflicts detected in the following files:\n- {conflicts}\nPlease resolve the conflicts and try again.",
                        [],
                    )

        # New local resources that path-match a parent branch resource adopt the
        # parent's ids at mint time, so pushing does not mint ids that diverge from
        # resources the parent already has. A supplied parent projection is used
        # entirely offline (also on dry runs); otherwise dry runs skip the parent
        # fetch unless the test env var forces it (to inspect the adopted ids
        # without pushing).
        parent_resources: ResourceMap = {}
        if parent_projection_json is not None:
            parent_resources, _ = load_resources_from_projection(parent_projection_json)
        elif not dry_run or os.environ.get("POLY_ADK_SYNC_PARENT_IDS_TEST"):
            try:
                parent_resources = self._fetch_parent_resources()
            except Exception as e:
                raise SourcererAPIError("Failed to fetch parent resources") from e
        parent_branch_paths_to_resource = self._resources_by_absolute_path(parent_resources)

        # Push Algorithm
        # 1. Get new/kept/deleted resources
        read_errors: list[ValueError] = []
        new_resource_mappings, kept_resource_mappings, deleted_resource_mappings = (
            self.find_new_kept_deleted(
                self.discover_local_resources(),
                parent_lookup=parent_branch_paths_to_resource,
                read_errors=read_errors,
            )
        )
        local_resource_mappings = new_resource_mappings + kept_resource_mappings
        # Slim resources have no file to read - they exist only so that references
        # to them still resolve to a name. Keep them out of the list we iterate,
        # and only in the list we resolve references against.
        resource_mappings = local_resource_mappings + self.slim_resources

        if format:
            # format all local resources before pushing
            self._format_resources(local_resource_mappings)

        new_resource_ids: dict[type[Resource], set[str]] = {
            rt: {rm.resource_id for rm in new_resource_mappings if rm.resource_type == rt}
            for rt in set(rm.resource_type for rm in new_resource_mappings)
        }

        # 2. Read all new/kept resources from disk
        new_state: ResourceMap = {}

        new_file_paths = {rm.file_path for rm in new_resource_mappings}
        for resource_mapping in local_resource_mappings:
            # The parent resource supplies known_* subresource ids (function parameters,
            # step conditions): new resources take the parent's wholesale, kept resources
            # only inherit subresources they do not already have by name.
            parent_resource = parent_branch_paths_to_resource.get(resource_mapping.file_path)
            if resource_mapping.file_path in new_file_paths:
                original_resource = parent_resource
            elif parent_resource is not None:
                branch_resource = self.resources.get(resource_mapping.resource_type, {}).get(
                    resource_mapping.resource_id
                )
                original_resource = (
                    self._augment_original_with_parent_subresources(
                        branch_resource, parent_resource
                    )
                    if branch_resource
                    else None
                )
            else:
                original_resource = None
            try:
                local_resource = self.read_local_resource(
                    resource=resource_mapping,
                    resource_mappings=resource_mappings,
                    original_resource=original_resource,
                )
            except ValueError as e:
                read_errors.append(e)
                continue
            new_state.setdefault(resource_mapping.resource_type, {})[
                resource_mapping.resource_id
            ] = local_resource

        resource_utils.raise_read_errors(read_errors)

        # 3. Work out kept resources that have changed
        new_resources: ResourceMap = {}
        updated_resources: ResourceMap = {}
        deleted_resources: ResourceMap = {}

        for resource_type, resources_dict in new_state.items():
            for resource_id, resource in resources_dict.items():
                if resource_id in new_resource_ids.get(resource_type, set()):
                    new_resources.setdefault(resource_type, {})[resource_id] = resource
                    continue

                if self._kept_resource_changed(resource, resource.file_path):
                    updated_resources.setdefault(resource_type, {})[resource_id] = resource

        for resource_mapping in deleted_resource_mappings:
            original_resource = self.resources.get(resource_mapping.resource_type, {}).get(
                resource_mapping.resource_id
            )
            deleted_resources.setdefault(resource_mapping.resource_type, {})[
                resource_mapping.resource_id
            ] = original_resource

        # 3.1 Check sub-resources for changes if applicable
        subresource_changes = self._get_updated_subresources(
            new_resources,
            updated_resources,
            self.resources,
        )

        new_resources.update(subresource_changes.new)
        updated_resources.update(subresource_changes.updated)
        deleted_resources.update(subresource_changes.deleted)

        if not (updated_resources or new_resources or deleted_resources):
            return True, "No changes detected", []

        # 4. Validate all resources with new state
        if not skip_validation:
            validation_errors = self.validate_resources(
                resources_dict=new_state,
                resource_mappings=resource_mappings,
                new_resources=new_resources,
                deleted_resources=deleted_resources,
                library=self.library,
            )
            if validation_errors:
                error_messages = "\n".join(validation_errors)
                return False, f"Validation errors detected:\n{error_messages}", []

        commands = self._stage_commands(
            new_state, new_resources, updated_resources, deleted_resources
        )
        if not dry_run:
            try:
                self.api_handler.send_queued_commands()
            except PlatformAPIError as e:
                self.branch_id = self.api_handler.branch_id
                return False, f"{e}\nNothing was pushed.", commands
            self.branch_id = self.api_handler.branch_id
        else:
            self.api_handler.clear_command_queue()

        if dry_run:
            return True, "Dry run completed. No changes were pushed.", commands
        else:
            self.resources = new_state
            self.file_structure_info = self.compute_file_structure_info(self.resources)
            self.save_config()

        return True, "Resources pushed successfully.", commands

    @staticmethod
    def _assign_campaign_positions(new_state: ResourceMap, *new_resources: ResourceMap) -> None:
        """Lay out the new nodes of each campaign around the nodes it already has."""
        campaign_ids = {
            node.campaign_id
            for changes in new_resources
            for node in changes.get(OutboundCampaignNode, {}).values()
        }
        for campaign_id in campaign_ids:
            nodes = [
                node
                for node in new_state.get(OutboundCampaignNode, {}).values()
                if node.campaign_id == campaign_id
            ]
            resource_utils.assign_campaign_positions(nodes, lambda node: route_targets(node.data))

    @staticmethod
    def _assign_flow_positions(
        new_resources: ResourceMap,
        updated_resources: ResourceMap,
        new_state: ResourceMap,
    ) -> ResourceUpdatePair:
        """Assign positions to flows with new/updated steps."""
        for flow_config in new_resources.get(FlowConfig, {}).values():
            if not isinstance(flow_config, FlowConfig):
                raise TypeError(f"Flow config is not a FlowConfig: {flow_config}")
            resource_utils.assign_flow_positions(flow_config.steps, flow_config.start_step)

        # Assign positions to flows with new/updated steps
        updated_flow_ids = set()
        for flow_step in (
            list(new_resources.get(FlowStep, {}).values())
            + list(updated_resources.get(FlowStep, {}).values())
            + list(new_resources.get(FunctionStep, {}).values())
            + list(updated_resources.get(FunctionStep, {}).values())
        ):
            if not isinstance(flow_step, BaseFlowStep):
                raise TypeError(f"Flow step is not a FlowStep: {flow_step}")
            updated_flow_ids.add(flow_step.flow_id)

        for updated_flow_id in updated_flow_ids:
            flow_config = new_state.get(FlowConfig, {}).get(updated_flow_id)
            if not flow_config:
                raise ValueError(f"Flow config not found for flow id: {updated_flow_id}")
            if not isinstance(flow_config, FlowConfig):
                raise TypeError(f"Flow config is not a FlowConfig: {flow_config}")
            flow_steps = [
                step
                for step in (
                    list(new_state.get(FlowStep, {}).values())
                    + list(new_state.get(FunctionStep, {}).values())
                )
                if isinstance(step, BaseFlowStep) and step.flow_id == updated_flow_id
            ]

            resource_utils.assign_flow_positions(flow_steps, flow_config.start_step)

        return new_resources, updated_resources

    @staticmethod
    def _get_updated_subresources(
        new_resources: ResourceMap,
        updated_resources: ResourceMap,
        original_resources: ResourceMap,
    ) -> SubResourceChangeSet:
        """Get updated subresources from new and updated resources.

        Args:
            new_resources (ResourceMap): New resources to be pushed.
            updated_resources (ResourceMap): Updated resources to be pushed.
            original_resources (ResourceMap): Original resources to be pushed.

        Returns:
            SubResourceChangeSet: New, updated, and deleted subresources grouped by type.
        """
        new_subresources: SubResourceMap = {}
        updated_subresources: SubResourceMap = {}
        deleted_subresources: SubResourceMap = {}

        for resource_type, resources_dict in updated_resources.items():
            for resource_id, resource in resources_dict.items():
                new, updated, deleted = resource.get_new_updated_deleted_subresources(
                    old_resource=original_resources[resource_type][resource_id]
                )
                for sub_resource in new:
                    new_subresources.setdefault(type(sub_resource), {})[
                        sub_resource.resource_id
                    ] = sub_resource
                for sub_resource in updated:
                    updated_subresources.setdefault(type(sub_resource), {})[
                        sub_resource.resource_id
                    ] = sub_resource
                for sub_resource in deleted:
                    deleted_subresources.setdefault(type(sub_resource), {})[
                        sub_resource.resource_id
                    ] = sub_resource

        for resource_type, resources_dict in new_resources.items():
            for resource_id, resource in resources_dict.items():
                new, updated, deleted = resource.get_new_updated_deleted_subresources(
                    old_resource=None
                )
                for sub_resource in new:
                    new_subresources.setdefault(type(sub_resource), {})[
                        sub_resource.resource_id
                    ] = sub_resource
                # A new parent can carry update-only sub-resources — e.g. a TestCase's
                # prompt_assertions/tags, applied via set_test_case_assertions (no create
                # proto). Forward updated + deleted too, or they're dropped on create.
                for sub_resource in updated:
                    updated_subresources.setdefault(type(sub_resource), {})[
                        sub_resource.resource_id
                    ] = sub_resource
                for sub_resource in deleted:
                    deleted_subresources.setdefault(type(sub_resource), {})[
                        sub_resource.resource_id
                    ] = sub_resource

        return SubResourceChangeSet(
            new=new_subresources,
            updated=updated_subresources,
            deleted=deleted_subresources,
        )

    def _clean_resources_before_push(
        self,
        state: ResourceMap,
        new_resources: ResourceMap,
        updated_resources: ResourceMap,
        deleted_resources: ResourceMap,
    ) -> PushPhaseChangeSet:
        """Clean resources before pushing to the API.

        On creating a new flow, group flow steps/functions under
        their flow config.

        If new flow has function step as start step, create referencing a dummy default step.
        Then update the flow config to use the new step.

        A renamed test case (same scenario, new file) is pushed as an update of
        the saved case, keeping its id, rather than a delete and a create.

        When deleting a flow, only send a command to delete the flow config,
        not the steps/functions.

        Remove subresource containers from updated resources. ASR settings are pushed
        only as their per-section voice channel commands, and removed background ambience
        is switched off since it can't be cleared.

        If a flow step has changed type, delete the old step and create a new one.
        For the start step, use a dummy workaround as we can't delete a start step
            (pre: create empty default_step, use it as start step,
            normal push: update step type and revert it as start step
            post push: delete dummy
        )

        If a function is new or updated and it references a variable, update the variable references.

        An API integration whose kind changed has its old operations deleted, its kind updated,
        and the file's operations and its test case mocks sent after that update.

        Args:
            state (ResourceMap): State of the project after pushes.
            new_resources (ResourceMap): New resources to be pushed.
            updated_resources (ResourceMap): Updated resources to be pushed.
            deleted_resources (ResourceMap): Deleted resources to be pushed.
            resource_mappings (list[ResourceMapping]): List of resource mappings.

        Returns:
            PushPhaseChangeSet: Main, pre-push, and post-push change sets.
        """
        pre_push_new_resources: ResourceMap = {}
        pre_push_updated_resources: ResourceMap = {}
        pre_push_deleted_resources: ResourceMap = {}
        post_push_new_resources: ResourceMap = {}
        post_push_updated_resources: ResourceMap = {}
        post_push_deleted_resources: ResourceMap = {}

        prepush.enable_webchat_channel(
            new_resources,
            pre_push_updated_resources,
            # Lazy lambda: only touch the api_handler property (which saves config
            # as a side effect) if a webchat command is actually queued
            queue_command=lambda command: self.api_handler.queue_command(command),
        )
        prepush.pair_renamed_test_cases(state, new_resources, updated_resources, deleted_resources)
        prepush.create_operations_after_kind_change(
            state,
            new_resources,
            updated_resources,
            post_push_new_resources,
            post_push_updated_resources,
        )
        prepush.group_outbound_campaign_changes(
            state,
            new_resources,
            updated_resources,
            deleted_resources,
            pre_push_updated_resources,
            pre_push_deleted_resources,
        )
        prepush.fix_orphaned_variables(
            state,
            new_resources,
            updated_resources,
            deleted_resources,
            current_resources=self.resources,
            make_resource_mappings=self._make_resource_mappings,
        )
        prepush.group_new_flow_resources(
            new_resources, updated_resources, post_push_deleted_resources
        )
        prepush.prune_cascade_deleted_flow_children(deleted_resources)
        prepush.push_asr_settings_by_section(new_resources, updated_resources)
        prepush.replace_flow_steps_with_dummy_workaround(
            state,
            new_resources,
            updated_resources,
            deleted_resources,
            pre_push_new_resources,
            pre_push_updated_resources,
            post_push_deleted_resources,
            current_resources=self.resources,
        )
        prepush.default_new_variant_attributes(
            new_resources, deleted_resources, current_resources=self.resources
        )
        prepush.fix_conditions_for_deleted_steps(
            new_resources,
            updated_resources,
            deleted_resources,
            current_resources=self.resources,
        )

        prepush.clear_unused_settings_from_flow_step(
            updated_resources,
            current_resources=self.resources,
            queue_command=lambda command: self.api_handler.queue_command(command),
        )

        return PushPhaseChangeSet(
            main=ResourceChangeSet(
                new=new_resources,
                updated=updated_resources,
                deleted=deleted_resources,
            ),
            pre=ResourceChangeSet(
                new=pre_push_new_resources,
                updated=pre_push_updated_resources,
                deleted=pre_push_deleted_resources,
            ),
            post=ResourceChangeSet(
                new=post_push_new_resources,
                updated=post_push_updated_resources,
                deleted=post_push_deleted_resources,
            ),
        )

    def project_status(self) -> tuple[list[str], list[str], list[str], list[str]]:
        """Check the status of the project.

        Returns:
            tuple[list[str], list[str], list[str], list[str]]: A tuple containing four
                lists:
                - List of files with merge conflicts.
                - List of modified files.
                - List of new files.
                - List of deleted files.
        """
        files_with_conflicts: list[str] = []
        modified_files = []

        # Multi-resource files that fail to parse (conflict markers) are collected here so
        # their resources are skipped by the comparison rather than raising or being counted
        # as deleted. Single-file conflicts are caught in the kept loop below.
        new_resources_mappings, kept_resources_mappings, deleted_resources_mappings = (
            self.find_new_kept_deleted(
                self.discover_local_resources(conflict_files=files_with_conflicts),
                conflict_files=files_with_conflicts,
            )
        )

        new_files = [resource.file_path for resource in new_resources_mappings]

        deleted_files = [resource.file_path for resource in deleted_resources_mappings]

        local_resources_mappings = new_resources_mappings + kept_resources_mappings
        local_resources_mappings.extend(self.slim_resources)

        for kept_local_resource_mapping in kept_resources_mappings:
            try:
                local_resource = self.read_local_resource(
                    resource=kept_local_resource_mapping,
                    resource_mappings=local_resources_mappings,
                )
            except resource_utils.MergeConflictError as e:
                files_with_conflicts.extend(e.file_paths)
                continue

            if self._kept_resource_changed(
                local_resource,
                self._relative_path(kept_local_resource_mapping.file_path),
            ):
                modified_files.append(kept_local_resource_mapping.file_path)

        # dedupe: several resources can share one conflicted multi-resource file
        files_with_conflicts = list(dict.fromkeys(files_with_conflicts))

        return files_with_conflicts, modified_files, new_files, deleted_files

    def revert_changes(self, file_paths: list[str] = None) -> list[str]:
        """Revert changes in the project.

        Args:
            file_paths (list[str]): List of specific files to revert. If None, revert all changes.
        """
        reverted_files = []
        resource_mappings = self._make_resource_mappings(self.resources)
        all_files = not file_paths
        MultiResourceYamlResource._file_cache.clear()
        try:
            for resource in self.all_resources:
                if not all_files and resource.get_path(self.root_path) not in file_paths:
                    continue

                resource.save(
                    self.root_path,
                    resource_mappings=resource_mappings,
                    library=self.library,
                    save_to_cache=isinstance(resource, MultiResourceYamlResource),
                )
                reverted_files.append(resource.get_path(self.root_path))

            MultiResourceYamlResource.write_cache_to_file()
        finally:
            MultiResourceYamlResource._file_cache.clear()

        return reverted_files

    def get_diffs(self, file_paths: list[str] = None) -> dict[str, str]:
        """Get the diffs of all resources in the project.

        Args:
            file_paths (list[str]): List of specific files to get diffs for. If None, diff all.

        Returns:
            dict[str, str]: A dictionary mapping resource file names to their diffs.
        """
        diffs = {}
        conflict_files: list[str] = []
        all_files = not file_paths
        new_resources_mappings, kept_resources_mappings, deleted_resources_mappings = (
            self.find_new_kept_deleted(self.discover_local_resources())
        )
        local_resources_mappings = new_resources_mappings + kept_resources_mappings
        local_resources_mappings.extend(self.slim_resources)

        for local_resource_mapping in kept_resources_mappings:
            if not all_files and file_paths and local_resource_mapping.file_path not in file_paths:
                continue

            try:
                local_resource = self.read_local_resource(
                    resource=local_resource_mapping, resource_mappings=local_resources_mappings
                )
            except resource_utils.MergeConflictError as e:
                conflict_files.extend(e.file_paths)
                continue

            if not self._kept_resource_changed(
                local_resource,
                self._relative_path(local_resource_mapping.file_path),
            ):
                continue

            original_resource = self.resources.get(type(local_resource), {}).get(
                local_resource.resource_id
            )
            if not original_resource:
                raise ValueError(f"Original resource not found for {local_resource.file_path}")

            if diff := original_resource.get_diff(local_resource):
                diffs[local_resource.file_path] = diff

        for resource_mapping in new_resources_mappings:
            try:
                resource = self.read_local_resource(
                    resource=resource_mapping, resource_mappings=local_resources_mappings
                )
            except resource_utils.MergeConflictError as e:
                conflict_files.extend(e.file_paths)
                continue

            diffs[resource.file_path] = resource_utils.get_diff(
                "",
                resource.read_to_raw(
                    resource.get_path(self.root_path),
                    resource_name=resource.name,
                    resource_mappings=local_resources_mappings,
                    library=self.library,
                ),
            )

        resource_utils.raise_if_merge_conflicts(conflict_files)

        for resource_mapping in deleted_resources_mappings:
            if not all_files and file_paths and resource_mapping.file_path not in file_paths:
                continue

            original_resource = self.resources.get(resource_mapping.resource_type, {}).get(
                resource_mapping.resource_id
            )
            if not original_resource:
                raise ValueError(f"Original resource not found for {resource_mapping.file_path}")
            diffs[resource_mapping.file_path] = resource_utils.get_diff(original_resource.raw, "")

        return diffs

    def get_deployments(
        self, client_env: str = "sandbox"
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Get the deployments for the project.
        Args:
            client_env (str): The client environment (sandbox, pre-release, live)
                defaults to sandbox
        Returns:
            tuple[list[dict[str, Any]], dict[str, str]]: A tuple containing:
                - list[dict[str, Any]]: A list of deployment information
                - dict[str, str]: A dictionary mapping environment names to deployment hashes
        """
        env_names = {"sandbox", "pre-release", "live"}
        if client_env not in env_names:
            raise ValueError(f"Invalid client environment: {client_env}")

        active_deployments = self.api_handler.get_active_deployments(
            region=self.region,
            account_id=self.account_id,
            project_id=self.project_id,
        )
        active_deployment_hashes = {
            env: deployment.get("version") for env, deployment in active_deployments.items()
        }

        deployments = self.api_handler.get_deployments(
            region=self.region,
            account_id=self.account_id,
            project_id=self.project_id,
            client_env=client_env,
        )

        return deployments, active_deployment_hashes

    def get_remote_resources_by_name(self, name: str) -> tuple[ResourceMap, list[ResourceMapping]]:
        """Resolve and fetch a remote project state by name.
        Supports:
        - **Environments**: sandbox / pre-release / live (active deployments)
        - **Branches**: branch names (event sourcing projects only)
        - **Deployment versions**: version hash prefix (first 9 chars)
        - **Local**: "local" for local resources
        """
        env_names = {"sandbox", "pre-release", "live"}

        # 1) Environment name -> active deployment
        if name in env_names:
            deployments = self.api_handler.get_active_deployments(
                region=self.region,
                account_id=self.account_id,
                project_id=self.project_id,
            )
            deployment_id = (deployments.get(name) or {}).get("deployment_id")
            if not deployment_id:
                logger.error(f"No active deployment found for environment '{name}'.")
                return {}, []
            logger.info(f"Pulling resources from deployment '{deployment_id}' ({name})...")
            return self.api_handler.pull_deployment_resources(deployment_id)

        # 2) Branch name -> branch resources (event sourcing only)
        branches = self.api_handler.get_branches()
        if name in branches:
            branch_id = branches[name]["branchId"]
            branch_api_handler = AgentStudioInterface(
                self.region, self.account_id, self.project_id, branch_id
            )
            logger.info(f"Pulling resources from branch '{name}'...")
            resources, branch_slim_resources, _ = branch_api_handler.pull_resources()
            return resources, branch_slim_resources

        # 3) Deployment version hash prefix -> deployment resources
        version_hash = (name or "")[:9].lower()
        if version_hash:
            deployments, _ = self.get_deployments()
            deployment = next(
                (d for d in deployments if (d.get("version_hash") or "")[:9] == version_hash), {}
            )
            deployment_id = deployment.get("id")
            if deployment_id:
                logger.info(
                    f"Pulling resources from deployment '{deployment_id}' (version {version_hash})..."
                )
                return self.api_handler.pull_deployment_resources(deployment_id)

        # 4) Local resources -> local resources
        if name == "local":
            new_resources_mappings, kept_resources_mappings, _ = self.find_new_kept_deleted(
                self.discover_local_resources()
            )
            local_resources_mappings = new_resources_mappings + kept_resources_mappings
            # Slim resources have no file to read - resolve references against
            # them, but never iterate them looking for one.
            resource_mappings = local_resources_mappings + self.slim_resources
            resources: ResourceMap = {}
            for resource_mapping in local_resources_mappings:
                resource = self.read_local_resource(
                    resource=resource_mapping, resource_mappings=resource_mappings
                )
                resources.setdefault(resource_mapping.resource_type, {})[
                    resource_mapping.resource_id
                ] = resource
            return resources, self.slim_resources

        logger.error(f"Name '{name}' not found in environments, branches, or deployments.")
        return {}, []

    def diff_remote_named_versions(
        self, before_name: str, after_name: str
    ) -> Optional[dict[str, str]]:
        """Compute diffs between two remote project states (branches / envs / deployments)."""
        before_resources, before_slim_resources = self.get_remote_resources_by_name(before_name)
        after_resources, after_slim_resources = self.get_remote_resources_by_name(after_name)

        for name, resources in ((before_name, before_resources), (after_name, after_resources)):
            if not resources:
                raise ValueError(
                    f"No branch, environment or deployment version named '{name}' was found."
                )

        diffs = self.diff_resource_maps(
            before_resources, before_slim_resources, after_resources, after_slim_resources
        )
        if diffs is None:
            logger.info(
                f"No differences detected between names '{before_name}' and '{after_name}'."
            )
        return diffs

    def diff_projections(
        self, before_projection: dict[str, Any], after_projection: dict[str, Any]
    ) -> Optional[dict[str, str]]:
        """Compute diffs between two sourcerer projections without any API calls.

        Empty projections are valid (e.g. diffing a branch against an empty main).
        """
        before_resources, before_slim_resources = load_resources_from_projection(before_projection)
        after_resources, after_slim_resources = load_resources_from_projection(after_projection)
        return self.diff_resource_maps(
            before_resources,
            before_slim_resources,
            after_resources,
            after_slim_resources,
        )

    def diff_resource_maps(
        self,
        before_resources: ResourceMap,
        before_resource_slim_mappings: list[ResourceMapping],
        after_resources: ResourceMap,
        after_resource_slim_mappings: list[ResourceMapping],
    ) -> Optional[dict[str, str]]:
        """Compute per-file diffs between two in-memory resource maps.

        Returns a mapping of file path to unified diff, or None when the two
        states render identically.
        """
        before_resources_by_path: dict[tuple[ResourceType, str], Resource] = {}
        for resource_type, resources_dict in before_resources.items():
            for resource_id, resource in resources_dict.items():
                before_resources_by_path[(resource_type, resource.file_path)] = resource

        after_resources_by_path: dict[tuple[ResourceType, str], Resource] = {}
        for resource_type, resources_dict in after_resources.items():
            for resource_id, resource in resources_dict.items():
                after_resources_by_path[(resource_type, resource.file_path)] = resource

        before_resource_mappings = (
            self._make_resource_mappings(before_resources) + before_resource_slim_mappings
        )
        after_resource_mappings = (
            self._make_resource_mappings(after_resources) + after_resource_slim_mappings
        )

        diffs: dict[str, str] = {}

        all_resource_paths = set(before_resources_by_path.keys()) | set(
            after_resources_by_path.keys()
        )

        for resource_key in all_resource_paths:
            before_resource = before_resources_by_path.get(resource_key)
            after_resource = after_resources_by_path.get(resource_key)

            if before_resource and after_resource:
                before_pretty = before_resource.to_pretty(
                    resource_mappings=before_resource_mappings,
                    library=self.library,
                )
                after_pretty = after_resource.to_pretty(
                    resource_mappings=after_resource_mappings,
                    library=self.library,
                )
                if before_pretty != after_pretty:
                    diffs[before_resource.file_path] = resource_utils.get_diff(
                        before_pretty, after_pretty
                    )
            elif before_resource and not after_resource:
                before_pretty = before_resource.to_pretty(
                    resource_mappings=before_resource_mappings,
                    library=self.library,
                )
                diffs[before_resource.file_path] = resource_utils.get_diff(before_pretty, "")
            elif not before_resource and after_resource:
                after_pretty = after_resource.to_pretty(
                    resource_mappings=after_resource_mappings, library=self.library
                )
                diffs[after_resource.file_path] = resource_utils.get_diff("", after_pretty)

        if not diffs:
            return None

        return diffs

    def _resolve_branch_fork_point(
        self, branch_name: Optional[str] = None
    ) -> tuple[ResourceMap, list[ResourceMapping], ResourceMap, list[ResourceMapping]]:
        """Fetch parent (at fork point) and branch (latest) resource maps.

        Args:
            branch_name: Name of the branch. Defaults to the current branch.

        Returns:
            tuple[ResourceMap, list[ResourceMapping], ResourceMap, list[ResourceMapping]]:
                A tuple containing:
                1. The parent's resources at the fork point.
                2. The parent's slim resources.
                3. The branch's latest resources.
                4. The branch's slim resources.

        Raises:
            ValueError: If on main with no branch specified, or the branch
                does not exist.
        """
        current_name, branches = self.get_branches()

        if branch_name:
            if branch_name not in branches:
                raise ValueError(f"Branch '{branch_name}' does not exist.")
            branch_meta = branches[branch_name]
        else:
            if self.branch_id == "main" or current_name is None:
                raise ValueError(
                    "Cannot diff main branch. Switch to a branch or specify a branch name."
                )
            branch_meta = branches[current_name]

        branch_id = branch_meta["branchId"]
        parent_branch_id = branch_meta.get("parentBranchId")
        parent_sequence_raw = branch_meta.get("parentSequence")

        parent_at_sequence: Optional[int] = None
        if parent_sequence_raw is not None:
            try:
                parent_at_sequence = int(parent_sequence_raw)
            except (TypeError, ValueError):
                logger.warning(
                    f"Invalid parentSequence '{parent_sequence_raw}', "
                    "falling back to latest parent projection."
                )

        if parent_at_sequence is None:
            logger.warning(
                "Fork-point sequence unavailable; comparing against latest parent state."
            )

        parent_id = parent_branch_id or "main"
        parent_resources, parent_slim_resources = self.api_handler.pull_branch_resources(
            parent_id, parent_at_sequence
        )
        branch_resources, branch_slim_resources = self.api_handler.pull_branch_resources(branch_id)

        return parent_resources, parent_slim_resources, branch_resources, branch_slim_resources

    def diff_branch(
        self,
        branch_name: Optional[str] = None,
        file_paths: Optional[list[str]] = None,
    ) -> Optional[dict[str, str]]:
        """Compute diffs showing what a branch changed relative to its fork point.

        Args:
            branch_name: Name of the branch to diff. Defaults to the current branch.
            file_paths: When provided, only include diffs for these files.

        Returns:
            A mapping of file path to unified diff text, or None when there
            are no differences.

        Raises:
            ValueError: If on main with no branch specified, or the branch
                does not exist.
        """
        parent_resources, parent_slim_resources, branch_resources, branch_slim_resources = (
            self._resolve_branch_fork_point(branch_name)
        )
        diffs = self.diff_resource_maps(
            parent_resources, parent_slim_resources, branch_resources, branch_slim_resources
        )

        if diffs and file_paths:
            diffs = {fp: d for fp, d in diffs.items() if fp in file_paths}
            if not diffs:
                return None

        return diffs

    def branch_status(
        self, branch_name: Optional[str] = None
    ) -> tuple[list[str], list[str], list[str]]:
        """Categorize files changed on a branch relative to its fork point.

        Args:
            branch_name: Name of the branch. Defaults to the current branch.

        Returns:
            (new_files, modified_files, deleted_files) — lists of file paths.

        Raises:
            ValueError: If on main with no branch specified, or the branch
                does not exist.
        """
        parent_resources, parent_slim_resources, branch_resources, branch_slim_resources = (
            self._resolve_branch_fork_point(branch_name)
        )

        parent_by_path: dict[tuple, Resource] = {}
        for resources_dict in parent_resources.values():
            for resource in resources_dict.values():
                parent_by_path[(type(resource), resource.file_path)] = resource

        branch_by_path: dict[tuple, Resource] = {}
        for resources_dict in branch_resources.values():
            for resource in resources_dict.values():
                branch_by_path[(type(resource), resource.file_path)] = resource

        before_resource_mappings = (
            self._make_resource_mappings(parent_resources) + parent_slim_resources
        )
        after_resource_mappings = (
            self._make_resource_mappings(branch_resources) + branch_slim_resources
        )

        new_files: list[str] = []
        modified_files: list[str] = []
        deleted_files: list[str] = []

        all_keys = set(parent_by_path.keys()) | set(branch_by_path.keys())
        for key in all_keys:
            parent_r = parent_by_path.get(key)
            branch_r = branch_by_path.get(key)

            if parent_r and branch_r:
                if parent_r.to_pretty(
                    resource_mappings=before_resource_mappings,
                    library=self.library,
                ) != branch_r.to_pretty(
                    resource_mappings=after_resource_mappings, library=self.library
                ):
                    modified_files.append(branch_r.file_path)
            elif branch_r and not parent_r:
                new_files.append(branch_r.file_path)
            elif parent_r and not branch_r:
                deleted_files.append(parent_r.file_path)

        return new_files, modified_files, deleted_files

    def discover_local_resources(
        self,
        conflict_files: Optional[list[str]] = None,
        skip: Collection[type[Resource]] = (),
    ) -> DiscoveredResourcePaths:
        """Return a dict of all discovered resources locally
        Using the resource name as the key

        Args:
            conflict_files (Optional[list[str]]): If provided, files whose discovery hits a
                merge conflict are appended here and that resource type is skipped instead of
                raising. If None, a MergeConflictError propagates.
            skip (Collection[type[Resource]]): Resource types not to discover.

        Returns:
            DiscoveredResourcePaths: A dictionary mapping resource types to
                lists of discovered resource file paths.
        """
        discovered_resources: DiscoveredResourcePaths = {}
        for resource_class in RESOURCE_NAME_TO_CLASS.values():
            if resource_class in skip:
                continue
            try:
                discovered = resource_class.discover_resources(self.root_path)
            except resource_utils.MergeConflictError as e:
                if conflict_files is None:
                    raise
                conflict_files.extend(e.file_paths)
                continue
            discovered_resources[resource_class] = discovered or []
        return discovered_resources

    def read_local_resource(
        self,
        resource: ResourceMapping,
        resource_mappings: list[ResourceMapping],
        original_resource: Optional[Resource] = None,
    ) -> Resource:
        """Read a local resource from the given resource mapping.

        Args:
            resource (ResourceMapping): The resource mapping information.
            resource_mappings (list[ResourceMapping]): All resource mappings for reference resolution.
            original_resource (Resource): Optional. When provided (e.g. sync re-read), use for
                known_* kwargs instead of looking up by resource.resource_id. This is used to read
                ids/positions for subresources.
        Returns:
            Resource: The resource instance.
        """
        resource_class = resource.resource_type

        additional_kwargs = {}
        if original_resource is None:
            original_resource = self.resources.get(resource_class, {}).get(resource.resource_id)
        # Need to pass parameters for Function resources to extract param ids
        if resource_class == Function:
            additional_kwargs["known_parameters"] = []
            additional_kwargs["known_latency_control"] = {}

            if original_resource:
                if not isinstance(original_resource, Function):
                    raise TypeError(f"Original resource is not a Function: {original_resource}")
                additional_kwargs["known_parameters"] = original_resource.parameters
                additional_kwargs["known_latency_control"] = original_resource.latency_control

        if resource_class == FlowStep:
            additional_kwargs["known_conditions"] = []
            additional_kwargs["known_position"] = None

            if original_resource:
                if not isinstance(original_resource, FlowStep):
                    raise ValueError(f"Original resource is not a FlowStep: {original_resource}")
                additional_kwargs["known_conditions"] = original_resource.conditions
                additional_kwargs["known_position"] = original_resource.position

        if resource_class == FunctionStep:
            additional_kwargs["known_function_id"] = None
            additional_kwargs["known_position"] = None
            additional_kwargs["known_latency_control"] = {}

            if original_resource:
                if not isinstance(original_resource, FunctionStep):
                    raise ValueError(
                        f"Original resource is not a FunctionStep: {original_resource}"
                    )
                additional_kwargs["known_function_id"] = original_resource.function_id
                additional_kwargs["known_position"] = original_resource.position
                additional_kwargs["known_latency_control"] = original_resource.latency_control

        if resource_class == OutboundCampaign:
            saved_campaign = (
                original_resource if isinstance(original_resource, OutboundCampaign) else None
            )
            additional_kwargs["known_identity"] = (
                saved_campaign.identity if saved_campaign else None
            )
            additional_kwargs["known_status"] = saved_campaign.status if saved_campaign else None
            additional_kwargs["known_settings"] = (
                saved_campaign.settings if saved_campaign else None
            )
            additional_kwargs["had_trigger"] = any(
                node.campaign_id == resource.resource_id and node.data.get("type") == "trigger"
                for node in self.resources.get(OutboundCampaignNode, {}).values()
            )

        if resource_class == OutboundCampaignNode:
            saved_node = (
                original_resource if isinstance(original_resource, OutboundCampaignNode) else None
            )
            additional_kwargs["known_position"] = saved_node.position if saved_node else None
            additional_kwargs["known_type"] = saved_node.data.get("type") if saved_node else None
            additional_kwargs["known_label"] = saved_node.platform_name if saved_node else None
            additional_kwargs["known_data"] = saved_node.data if saved_node else None
            additional_kwargs["known_code"] = saved_node.code if saved_node else None
            additional_kwargs["known_published"] = bool(
                saved_node and saved_node.campaign_published
            )

        if resource_class == ApiIntegration and original_resource:
            if not isinstance(original_resource, ApiIntegration):
                raise TypeError(f"Original resource is not an ApiIntegration: {original_resource}")
            additional_kwargs["known_kind"] = original_resource.kind

        if resource_class == MCPServer and original_resource:
            if not isinstance(original_resource, MCPServer):
                raise TypeError(f"Original resource is not an MCPServer: {original_resource}")
            additional_kwargs["known_last_discovered_at"] = original_resource.last_discovered_at
            additional_kwargs["known_last_discovered_tool_count"] = (
                original_resource.last_discovered_tool_count
            )

        with _reading_resource(resource.resource_name, resource.file_path):
            return resource_class.read_local_resource(
                file_path=resource.file_path,
                resource_id=resource.resource_id,
                resource_name=resource.resource_name,
                resource_mappings=resource_mappings,
                library=self.library,
                **additional_kwargs,
            )

    def _read_local_name(self, resource: ResourceMapping, known_files: set[str]) -> str:
        """Return the name a read of the mapping's file gives, reading only the name if it can.

        Matching files to resources needs only names. A file known from the last pull or push
        is read in full later, which reports any other error in it, so only its name is read
        when its type can. A new file is read in full here, as status doesn't read it again.
        The full read has no mappings, as nothing is resolved yet.
        """
        if resource.file_path in known_files:
            with _reading_resource(resource.resource_name, resource.file_path):
                name = resource.resource_type.read_local_name(resource.file_path)
            if name is not None:
                return name
        return self.read_local_resource(resource, resource_mappings=[]).name

    def _relative_path(self, path: str) -> str:
        """Return `path` relative to the project root, as `os.path.relpath` gives it.

        Paths under the root are built by joining onto `root_path`, so the root is cut off as a
        string. `os.path.relpath` makes both paths absolute, asking the OS for the working
        directory each time, which is slow over thousands of files. Anything the string cut
        can't give exactly falls back to it.
        """
        prefix = os.path.join(self.root_path, "")
        if path.startswith(prefix):
            relative = path[len(prefix) :]
            if (
                relative
                and os.path.splitroot(relative)[:2] == ("", "")
                and os.path.normpath(relative) == relative
            ):
                return relative
        return os.path.relpath(path, self.root_path)

    def _kept_resource_changed(self, local_resource: Resource, file_path: str) -> bool:
        """Return whether a kept resource differs from the last pull.

        `file_path` is relative to the project root. A pronunciation rule is compared with
        the pulled rule it matched, whose index may differ, and counts as changed when its
        index did, so its new position is pushed.
        """
        if isinstance(local_resource, Pronunciation):
            pulled = self.resources.get(Pronunciation, {}).get(local_resource.resource_id)
            if pulled is not None:
                if pulled.position != local_resource.position:
                    return True
                file_path = pulled.file_path
        return local_resource.is_modified(self.file_structure_info.get(file_path, {}).get("hash"))

    def find_new_kept_deleted(
        self,
        discovered_resources: dict[type[Resource], list[str]],
        conflict_files: Optional[list[str]] = None,
        parent_lookup: Optional[dict[str, Resource]] = None,
        read_errors: Optional[list[ValueError]] = None,
    ) -> tuple[
        list[ResourceMapping],
        list[ResourceMapping],
        list[ResourceMapping],
    ]:
        """Find new, kept and deleted resources compared to the current project.

        Args:
            discovered_resources (dict[type[Resource], list[str]]): The discovered
                resources to compare against.
            conflict_files (Optional[list[str]]): If provided, files whose discovery hits a
                merge conflict are appended here and that resource type is skipped instead of
                raising. If None, a MergeConflictError propagates.
            parent_lookup (Optional[dict[str, Resource]]): Parent branch resources keyed by
                absolute file path. When provided, a new resource whose file path-matches a
                parent resource adopts the parent's id at mint time instead of a fresh one.
            read_errors (Optional[list[ValueError]]): If provided, a file that can't be read
                while its name is recovered is left out of the results and its error appended
                here, so the caller can report every such file together. If None, the error
                propagates.

        Returns:
            tuple[
                list[ResourceMapping],
                list[ResourceMapping],
                list[ResourceMapping],
            ]: A tuple containing three lists:
                - New resources
                - Kept resources
                - Deleted resources
        """
        parent_lookup = parent_lookup or {}
        deleted_resource_mappings: list[ResourceMapping] = []
        new_resource_mappings: list[ResourceMapping] = []
        kept_resource_mappings: list[ResourceMapping] = []

        if not self.file_structure_info:
            self.file_structure_info = self.compute_file_structure_info(self.resources)

        known_files = set(
            os.path.join(self.root_path, file_path) for file_path in self.file_structure_info.keys()
        )

        # Build a map of flow config paths to flow names
        flow_configs = discovered_resources.get(FlowConfig, {})
        flow_paths_to_names: dict[str, str] = {}
        for flow_config_path in flow_configs:
            config_name = self._read_local_name(
                ResourceMapping(
                    resource_id="temp_id",
                    resource_type=FlowConfig,
                    resource_name="flow_config",
                    file_path=flow_config_path,
                    flow_name="temp_name",
                    resource_prefix=FlowConfig.get_resource_prefix(file_path=flow_config_path),
                ),
                known_files,
            )
            flow_paths_to_names[resource_utils.clean_name(config_name)] = config_name

        # Build a map of clean flow folder names to flow IDs (from existing resources)
        flow_paths_to_ids: dict[str, str] = {}
        for flow_id, flow_cfg in self.resources.get(FlowConfig, {}).items():
            flow_paths_to_ids[resource_utils.clean_name(flow_cfg.name)] = flow_id

        # Add to mapping for new flows: adopt the parent branch's flow id when the flow
        # config path-matches a parent resource, otherwise mint a fresh id. Resolving
        # flows first keeps every composite step id consistent with its flow_id below.
        for flow_path in discovered_resources.get(FlowConfig, []):
            flow_name = resource_utils.get_flow_name_from_path(flow_path)
            if resource_utils.clean_name(flow_name) not in flow_paths_to_ids:
                parent_flow = parent_lookup.get(flow_path)
                flow_paths_to_ids[resource_utils.clean_name(flow_name)] = (
                    parent_flow.resource_id if parent_flow else self.generate_uuid(FlowConfig)
                )

        campaign_folders_to_ids = {
            campaign.folder: campaign_id
            for campaign_id, campaign in self.resources.get(OutboundCampaign, {}).items()
        }
        for campaign_path in discovered_resources.get(OutboundCampaign, []):
            folder = campaign_folder_of(campaign_path)
            if folder not in campaign_folders_to_ids:
                parent_campaign = parent_lookup.get(campaign_path)
                campaign_folders_to_ids[folder] = (
                    parent_campaign.resource_id
                    if parent_campaign
                    else self.generate_uuid(OutboundCampaign)
                )

        discovered_files = set()
        local_pronunciations: list[tuple[str, str, Pronunciation]] = []

        for resource_type, resource_files in discovered_resources.items():
            # Build a map of resource name to resource instance for current resources
            for file_path in resource_files:
                discovered_files.add(file_path)

                # Load resource name, flow name, flow id
                resource_name = os.path.splitext(os.path.basename(file_path))[0]

                flow_name = flow_paths_to_names.get(
                    resource_utils.get_flow_name_from_path(file_path),
                )
                flow_id = flow_paths_to_ids.get(
                    resource_utils.get_flow_name_from_path(file_path),
                )

                if resource_type == FlowConfig:
                    resource_name = flow_name

                mapping = ResourceMapping(
                    resource_id="temp_id",
                    resource_type=resource_type,
                    resource_name=resource_name,
                    file_path=file_path,
                    flow_name=flow_name,
                    resource_prefix=resource_type.get_resource_prefix(file_path=file_path),
                )
                try:
                    # Resource name in file path is cleaned, so we need to get the original name
                    if resource_type in (FlowStep, Topic, ChildTopic):
                        resource_name = self._read_local_name(mapping, known_files)
                    elif issubclass(resource_type, MultiResourceYamlResource):
                        resource = self.read_local_resource(mapping, resource_mappings=[])
                        resource_name = resource.name
                except ValueError as e:
                    if read_errors is None:
                        raise
                    read_errors.append(e)
                    continue

                if resource_type is Pronunciation:
                    local_pronunciations.append((file_path, resource_name, resource))
                    continue

                if file_path in known_files:
                    resource_info = self.file_structure_info.get(self._relative_path(file_path))
                    if not resource_info:
                        raise ValueError(f"Resource info not found for {file_path}")

                    kept_resource_mappings.append(
                        ResourceMapping(
                            resource_id=resource_info["resource_id"],
                            resource_type=resource_type,
                            resource_name=resource_name,
                            file_path=file_path,
                            flow_name=flow_name,
                            resource_prefix=resource_type.get_resource_prefix(file_path=file_path),
                            flow_id=flow_id,
                        )
                    )

                else:
                    # Compute new resource ID, adopting the parent branch's id on a
                    # file path match so the ids never diverge from the parent's.
                    parent_resource = parent_lookup.get(file_path)

                    if resource_type in (FlowStep, FunctionStep):
                        if parent_resource:
                            # Re-composite the parent's bare step id under the local flow
                            # id: in a kept flow whose id diverges from the parent's, the
                            # prefix must still agree with the flow_id that step_id
                            # derivation strips.
                            parent_flow_id = getattr(parent_resource, "flow_id", None) or ""
                            bare_step_id = parent_resource.resource_id.removeprefix(
                                f"{parent_flow_id}_"
                            )
                            resource_id = f"{flow_id}_{bare_step_id}"
                        else:
                            resource_id = f"{flow_id}_{self.generate_uuid(resource_type)}"
                    elif resource_type == FlowConfig:
                        resource_id = flow_id
                    elif resource_type == Document:
                        resource_id = os.path.basename(file_path).upper()
                    elif resource_type == OutboundCampaign:
                        resource_id = campaign_folders_to_ids[campaign_folder_of(file_path)]
                    elif resource_type == OutboundCampaignNode:
                        campaign_id = campaign_folders_to_ids.get(campaign_folder_of(file_path), "")
                        node_id = (
                            parent_resource.node_id
                            if isinstance(parent_resource, OutboundCampaignNode)
                            else f"{resource.data.get('type') or 'node'}-{uuid.uuid4()}"
                        )
                        resource_id = f"{campaign_id}:{node_id}"
                    elif parent_resource:
                        resource_id = parent_resource.resource_id
                    else:
                        resource_id = self.generate_uuid(resource_type)

                    new_resource_mappings.append(
                        ResourceMapping(
                            resource_id=resource_id,
                            resource_type=resource_type,
                            resource_name=resource_name,
                            file_path=file_path,
                            flow_name=flow_name,
                            flow_id=flow_id,
                            resource_prefix=resource_type.get_resource_prefix(file_path=file_path),
                        )
                    )

        # Resources belonging to a conflicted (unparseable) file can't be enumerated, so
        # they must not be counted as deleted just because discovery skipped them.
        conflict_prefixes = tuple(f"{cf}{os.sep}" for cf in (conflict_files or []))

        # Pronunciation paths are list indexes, so after a rule is inserted, deleted or moved
        # an index holds a different rule than at the last pull. Rules are matched by content
        # instead, and a pulled rule is deleted when no local rule matched it.
        local_pronunciations.sort(key=lambda entry: entry[2].position)
        pulled_pronunciations = sorted(
            self.resources.get(Pronunciation, {}).values(), key=lambda rule: rule.position
        )
        pronunciation_ids = Pronunciation.match_pulled(
            pulled_pronunciations, [rule for _, _, rule in local_pronunciations]
        )
        # A new rule with the content of a rule the parent has and this branch doesn't takes
        # that rule's id, so merging into the parent doesn't add the rule twice.
        branch_ids = {rule.resource_id for rule in pulled_pronunciations}
        parent_ids_by_hash: dict[str, list[str]] = {}
        for parent_rule in sorted(
            (r for r in parent_lookup.values() if isinstance(r, Pronunciation)),
            key=lambda rule: rule.position,
        ):
            if parent_rule.resource_id not in branch_ids:
                parent_ids_by_hash.setdefault(parent_rule.compute_hash(), []).append(
                    parent_rule.resource_id
                )

        for (file_path, resource_name, rule), resource_id in zip(
            local_pronunciations, pronunciation_ids
        ):
            mappings = kept_resource_mappings if resource_id else new_resource_mappings
            if not resource_id:
                same_on_parent = parent_ids_by_hash.get(rule.compute_hash())
                resource_id = (
                    same_on_parent.pop(0) if same_on_parent else self.generate_uuid(Pronunciation)
                )
            mappings.append(
                ResourceMapping(
                    resource_id=resource_id,
                    resource_type=Pronunciation,
                    resource_name=resource_name,
                    file_path=file_path,
                    flow_name=None,
                    resource_prefix=Pronunciation.get_resource_prefix(file_path=file_path),
                )
            )

        matched_pronunciation_ids = set(filter(None, pronunciation_ids))
        pronunciation_paths = {
            os.path.join(self.root_path, rule.file_path) for rule in pulled_pronunciations
        }
        deleted_file_paths = (known_files - discovered_files - pronunciation_paths) | {
            os.path.join(self.root_path, rule.file_path)
            for rule in pulled_pronunciations
            if rule.resource_id not in matched_pronunciation_ids
        }
        for file_path in deleted_file_paths:
            if file_path in (conflict_files or []) or file_path.startswith(conflict_prefixes):
                continue
            resource_info = self.file_structure_info[self._relative_path(file_path)]
            if resource_info["type"] not in RESOURCE_NAME_TO_CLASS:
                continue
            resource_type = RESOURCE_NAME_TO_CLASS[resource_info["type"]]

            # Don't consider a resource "deleted" if it was not loaded from the status file.
            if (
                self._not_loaded_resources is not None
                and resource_type in self._not_loaded_resources
            ):
                continue

            resource_id = resource_info["resource_id"]
            resource_mapping = ResourceMapping(
                resource_id=resource_id,
                resource_type=resource_type,
                resource_name=os.path.splitext(os.path.basename(file_path))[0],
                flow_name=flow_paths_to_names.get(
                    resource_utils.get_flow_name_from_path(file_path),
                ),
                file_path=file_path,
                resource_prefix=resource_type.get_resource_prefix(file_path=file_path),
                flow_id=flow_paths_to_ids.get(
                    resource_utils.get_flow_name_from_path(file_path),
                ),
            )
            deleted_resource_mappings.append(resource_mapping)

        return new_resource_mappings, kept_resource_mappings, deleted_resource_mappings

    @staticmethod
    def generate_uuid(resource_type: type[Resource]) -> str:
        """Generate a new UUID for resource IDs.

        Args:
            resource_type (type[Resource]): The type of resource.

        Returns:
            str: A new UUID string.
        """
        prefix = getattr(resource_type, "resource_id_prefix", None)
        if prefix:
            return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"
        return f"{RESOURCE_CLASS_TO_NAME[resource_type].upper()}-{uuid.uuid4().hex[:8]}"

    def get_branches(self) -> tuple[Optional[str], dict[str, dict[str, Any]]]:
        """Get a list of all branches in the (remote) project.

        Returns:
            The current branch name (None if the local branch no longer exists
            on the remote) and a dictionary mapping branch names to their full
            metadata dicts (each containing at least ``branchId``).
        """
        branches = self.api_handler.get_branches()
        current_branch = next(
            (name for name, meta in branches.items() if meta["branchId"] == self.branch_id),
            None,
        )
        branch_names = {meta["branchId"]: name for name, meta in branches.items()}
        # An unchanged listing is saved only once the saved time has gone stale, so listing
        # branches doesn't rewrite the status file every time.
        if branch_names != self.branch_names or self._branch_names_are_stale():
            self.branch_names = branch_names
            self.branch_names_listed_at = time.time()
            self._save_branch_names()
        return current_branch, branches

    def _branch_names_are_stale(self) -> bool:
        """Whether the saved branch names are older than tab-completion trusts.

        A listing time in the future, e.g. after the clock was corrected, counts as stale too.
        """
        if self.branch_names_listed_at is None:
            return True
        age = time.time() - self.branch_names_listed_at
        return age < 0 or age > BRANCH_NAMES_MAX_AGE_SECONDS

    def create_branch(
        self,
        branch_name: str = None,
        source_branch_name: Optional[str] = None,
        force: bool = False,
    ) -> str:
        """Create a new branch in the project and make it the current branch.

        A branch created from the current branch holds what the project already tracks, so
        uncommitted changes carry over. A branch created from another branch holds that
        branch's content, so the project's files are pulled from it, as a switch does; with
        uncommitted changes that needs force, which discards them.

        Args:
            branch_name (str): The name of the new branch
            source_branch_name (str): Name of the branch to create the new branch from.
                Defaults to the current branch.
            force (bool): If True, discard uncommitted changes when the new branch is created
                from another branch.

        Returns:
            str: The ID of the newly created branch

        Raises:
            ValueError: If the branch cannot be created due to deployment mode restrictions,
                source_branch_name does not exist, or the new branch is created from another
                branch while there are uncommitted changes and force is False.
        """
        source_branch_id = self._new_branch_source(source_branch_name)
        from_other_branch = source_branch_id != self.branch_id
        if from_other_branch and not force and self.get_diffs():
            raise ValueError(
                "Cannot create a branch from another branch with uncommitted changes. Use "
                "--force to create it and discard your changes."
            )
        branch_id = self._start_branch(branch_name, source_branch_id)
        if from_other_branch:
            self.pull_project(force=True)
        return branch_id

    def _new_branch_source(self, source_branch_name: Optional[str]) -> str:
        """Return the ID of the branch a new branch starts from, checking it is allowed.

        Raises:
            ValueError: If the deployment mode doesn't allow a branch from that source, or
                source_branch_name does not exist.
        """
        branches = None
        if source_branch_name is not None or self.deployment_mode in (
            DeploymentMode.SIMPLE,
            DeploymentMode.RELEASES_BRANCHES,
        ):
            branches = self.api_handler.get_branches()

        if source_branch_name is not None:
            if source_branch_name not in branches:
                raise ValueError(f"Branch '{source_branch_name}' does not exist.")
            source_branch_id = branches[source_branch_name]["branchId"]
        else:
            source_branch_id = self.branch_id

        if self.deployment_mode == DeploymentMode.SIMPLE:
            if len(branches) >= 2:
                raise ValueError(
                    "Cannot create branch. Only one branch is allowed in simple deployment mode. Please delete/merge existing branches before creating a new one."
                )
        if self.deployment_mode == DeploymentMode.RELEASES:
            if source_branch_id != "main":
                raise ValueError(
                    "Cannot create branch. Branches can only be created from the main branch in releases deployment mode."
                )
        if self.deployment_mode == DeploymentMode.RELEASES_BRANCHES:
            source_branch_meta = next(
                (meta for meta in branches.values() if meta["branchId"] == source_branch_id),
                None,
            )
            if source_branch_meta is None or (
                not source_branch_id == "main"
                and source_branch_meta.get("parentBranchId") != "main"
            ):
                raise ValueError(
                    "Cannot create branch. Branches with depth above 2 are not allowed in releases-branches deployment mode."
                )
        return source_branch_id

    def _start_branch(self, branch_name: Optional[str], source_branch_id: str) -> str:
        """Create a branch from source_branch_id and track it, leaving the project's files as
        they are."""
        branch_id = self.api_handler.create_branch(branch_name, source_branch_id)
        self.branch_id = branch_id
        if branch_name:
            self.branch_names[branch_id] = branch_name
        self.save_config()
        return branch_id

    def switch_branch(
        self,
        branch_name: str,
        force: bool = False,
        format: bool = False,
        projection_json: Optional[dict[str, Any]] = None,
        on_save: Callable[[int, int], None] | None = None,
        keep_files: bool = False,
        create: bool = False,
        source_branch_name: Optional[str] = None,
    ) -> tuple[bool, dict[str, Any]]:
        """Switch to a different branch in the project.

        Args:
            branch_name (str): The name of the branch
            force (bool): If True, discard uncommitted changes when switching branches.
            format (bool): If True, format resources after switching branches.
            projection_json (dict[str, Any]): A dictionary containing the projection
                If provided, the projection will be used instead of fetching it from the API.
            on_save: Optional callback invoked with (current, total)
                during the resource save loop.
            keep_files (bool): If True, track the branch without touching the project files,
                so the next push sends the current working copy to it.
            create (bool): If True, create the branch when it doesn't exist, from the
                current branch or source_branch_name, as create_branch does.
            source_branch_name (str): The branch to create from. Requires create.

        Returns:
            bool: True if the switch was successful, False otherwise
            dict[str, Any]: The projection data

        Raises:
            ValueError: If the options conflict, there are uncommitted changes without force
                or keep_files, or the branch doesn't exist and can't be created.
        """
        if keep_files and (force or format):
            raise ValueError("--keep-files cannot be combined with --force or --format.")
        if source_branch_name is not None and not create:
            raise ValueError("--from requires --create.")
        if not keep_files and not force and self.get_diffs():
            raise ValueError(
                "Cannot switch branches with uncommitted changes. Use --force to switch and discard changes, or --keep-files to switch and keep them."
            )

        _, branches = self.get_branches()
        if branch_name in branches:
            branch_id = branches[branch_name]["branchId"]
            if not self.api_handler.switch_branch(branch_id):
                return False, {}
            self.branch_id = branch_id
        elif create:
            self._start_branch(branch_name, self._new_branch_source(source_branch_name))
        else:
            raise ValueError(f"Branch {branch_name} does not exist.")

        if keep_files:
            _, projection = self.load_project(projection_json=projection_json)
        else:
            _, projection = self.pull_project(
                force=True, format=format, projection_json=projection_json, on_save=on_save
            )
        return True, projection

    def get_current_branch(self) -> Optional[str]:
        """Get the current branch name.

        Uses the name saved from the last branch listing, and asks the API only when the
        current branch isn't in it. A rename made in Agent Studio shows up after the next
        listing, e.g. `poly branch list` or `poly branch current`.

        Returns:
            Optional[str]: The saved name if the current branch is in the last listing, even
            if it has since been deleted in Agent Studio. Otherwise the name from a new
            listing, or None if the branch isn't in it.
        """
        if self.branch_id in self.branch_names:
            return self.branch_names[self.branch_id]
        return self.get_branches()[0]

    def branch_names_starting_with(self, prefix: str, exclude: tuple[str, ...] = ()) -> list[str]:
        """Branch names starting with `prefix`, for tab-completion.

        Uses the names saved from the last branch listing. Fetches the list instead when none of
        them match, or when they're older than BRANCH_NAMES_MAX_AGE_SECONDS, so a branch created
        elsewhere completes. Fetching refreshes the saved names.

        Args:
            prefix: The text typed so far.
            exclude: Names never to return.
        """
        # A saved match that is excluded still counts, so completing "ma" with main excluded
        # doesn't fetch on every press.
        names = [name for name in self.branch_names.values() if name.startswith(prefix)]
        if not names or self._branch_names_are_stale():
            _, branches = self.get_branches()
            names = [name for name in branches if name.startswith(prefix)]
        return [name for name in names if name not in exclude]

    @classmethod
    def discover_docs(cls) -> list[str]:
        """Discover the documentation files in the docs directory.

        Returns:
            list[str]: A list of the documentation file names.
        """
        docs_path = os.path.join(os.path.dirname(__file__), "docs")
        if not os.path.exists(docs_path):
            return []
        return [
            file_name.removesuffix(".md")
            for file_name in os.listdir(docs_path)
            if file_name.endswith(".md") and file_name != "docs.md"
        ]

    @classmethod
    def load_docs(cls, document_name: str) -> str:
        """Load the relevant documentation '.md' file for the project."""
        docs_path = os.path.join(os.path.dirname(__file__), "docs", f"{document_name}.md")
        if not os.path.exists(docs_path):
            raise ValueError(f"Documentation file {document_name}.md not found.")

        with open(docs_path, encoding="utf-8") as f:
            content = f.read()
        return content

    # ── Chat ──────────────────────────────────────────────────────

    def create_chat_session(
        self,
        environment: str,
        channel: str,
        variant: Optional[str],
        input_lang: Optional[str] = None,
        output_lang: Optional[str] = None,
        sip_headers: Optional[dict[str, str]] = None,
    ) -> dict:
        """Create a chat session (standard or draft).

        Pass environment="draft" to start a branch draft session, which fetches
        branch deployment info from sourcerer before creating the conversation.

        Args:
            environment (str): The environment to create the chat session in: draft, sandbox, pre-release or live.
            channel (str): The channel to create the chat session in: chat.polyai or webchat.polyai.
            variant (ty.Optional[str]): The variant ID to create the chat session in.
            input_lang (str): Optional. The language code for the input messages, e.g. "en-GB" or "fr-FR".
            output_lang (str): Optional. The language code for the agent's responses, e.g. "en-GB" or "fr-FR".
            sip_headers (dict[str, str]): Optional. Simulated SIP headers exposed to
                project functions through conv.sip_headers.

        Returns:
            dict: API response with conversation_id and initial greeting.

        Raises:
            PlatformAPIError: If any API call fails.
            ValueError: If the branch chat info response is incomplete.
        """
        if environment == "draft":
            chat_info = self.api_handler.get_branch_chat_info(self.branch_id)

            artifact_version = chat_info.get("artifactVersion")
            lambda_deployment_version = chat_info.get("lambdaDeploymentVersion")
            if not artifact_version or not lambda_deployment_version:
                raise ValueError(f"Unexpected response from branch chat info: {chat_info}")

            return AgentStudioInterface.create_draft_chat(
                region=self.region,
                account_id=self.account_id,
                project_id=self.project_id,
                artifact_version=artifact_version,
                lambda_deployment_version=lambda_deployment_version,
                channel=channel,
                variant_id=variant,
                input_lang=input_lang,
                output_lang=output_lang,
                sip_headers=sip_headers,
            )

        return AgentStudioInterface.create_chat(
            region=self.region,
            account_id=self.account_id,
            project_id=self.project_id,
            environment=environment,
            variant_id=variant,
            channel=channel,
            input_lang=input_lang,
            output_lang=output_lang,
            sip_headers=sip_headers,
        )

    def create_call_session(
        self,
        environment: str,
        variant: Optional[str] = None,
    ) -> CallSession:
        """Bootstrap a WebRTC voice call session against a branch draft build.

        Prepares the branch deployment and mints the studio token that places the
        call on the WebRTC bridge. Only draft/branch calls are
        currently supported; deployed environments raise NotImplementedError.

        Args:
            environment (str): The environment to call. Only "draft" is supported.
            variant (ty.Optional[str]): The variant ID to call, if any.

        Returns:
            CallSession: Parameters for opening the WebRTC call.

        Raises:
            NotImplementedError: If a non-draft environment is requested.
            ValueError: If the branch call info response is incomplete.
            PlatformAPIError: If the API call fails.
        """
        if environment != "draft":
            raise NotImplementedError(
                "ad call currently supports only draft/branch calls; "
                "deployed-environment calling is not yet available."
            )

        call_info = self.api_handler.get_branch_call_info(self.branch_id)

        auth_token = call_info.get("authToken")
        if not auth_token:
            raise ValueError("Incomplete branch call info; missing field(s): authToken")

        return CallSession(
            variant_id=variant or "",
            auth_token=auth_token,
            region=self.region,
        )

    def send_message(
        self,
        conversation_id: str,
        text: str,
        environment: str,
        input_lang: str = None,
        output_lang: str = None,
    ) -> dict:
        """Send a message to an active chat conversation.

        Args:
            conversation_id (str): The ID of the conversation to send the message to.
            text (str): The user message text to send.
            environment (str): The environment of the conversation: draft, sandbox, pre-release or live.
            input_lang (str): Optional. The language code of the input message, e.g. "en-GB" or "fr-FR".
            output_lang (str): Optional. The language code for the agent's response, e.g. "en-GB" or "fr-FR".

        Returns:
            dict: API response with the agent's reply.

        Raises:
            PlatformAPIError: If the API call fails.
        """
        if environment == "draft":
            return AgentStudioInterface.send_draft_chat_message(
                region=self.region,
                account_id=self.account_id,
                project_id=self.project_id,
                conversation_id=conversation_id,
                text=text,
                input_lang=input_lang,
                output_lang=output_lang,
            )
        return AgentStudioInterface.send_chat_message(
            region=self.region,
            account_id=self.account_id,
            project_id=self.project_id,
            conversation_id=conversation_id,
            text=text,
            environment=environment,
            input_lang=input_lang,
            output_lang=output_lang,
        )

    def end_chat(
        self,
        conversation_id: str,
        environment: str,
    ) -> dict:
        """End a chat conversation.

        Args:
            conversation_id (str): The ID of the conversation to end.
            environment (str): The environment of the conversation: draft, sandbox, pre-release or live.

        Returns:
            dict: API response.

        Raises:
            PlatformAPIError: If the API call fails.
        """
        return AgentStudioInterface.end_chat(
            region=self.region,
            account_id=self.account_id,
            project_id=self.project_id,
            conversation_id=conversation_id,
            environment=environment,
        )

    @property
    def studio_base_url(self) -> str:
        """Base Dialog Studio URL for this project's region."""
        region_link_map = {"uk-1": "uk", "euw-1": "eu", "us-1": "us", "studio": ""}
        short = region_link_map.get(self.region, self.region)
        domain = f"studio.{short}.poly.ai" if short else "studio.poly.ai"
        return f"https://{domain}/{self.account_id}/{self.project_id}"

    def get_conversation_url(self, conversation_id: str) -> str:
        """Build the Studio URL for a conversation.

        Args:
            conversation_id (str): The ID of the conversation to get the URL for.

        Returns:
            str: The URL of the conversation.
        """
        return f"{self.studio_base_url}/conversations/{conversation_id}"

    def _make_resource_mappings(self, resources: ResourceMap) -> list[ResourceMapping]:
        resource_mappings: list[ResourceMapping] = []
        for resources_dict in resources.values():
            for resource in resources_dict.values():
                resource_mappings.append(self._make_resource_mapping(resource))
        return resource_mappings

    def _make_resource_mapping(self, resource: Resource) -> ResourceMapping:
        return ResourceMapping(
            resource_id=resource.resource_id,
            resource_type=type(resource),
            resource_name=resource.name,
            file_path=resource.get_path(self.root_path),
            flow_name=(
                resource.name
                if isinstance(resource, FlowConfig)
                else getattr(resource, "flow_name", None)
            ),
            resource_prefix=resource.get_resource_prefix(file_path=resource.file_path),
            flow_id=(
                resource.resource_id
                if isinstance(resource, FlowConfig)
                else getattr(resource, "flow_id", None)
            ),
        )

    def format_files(
        self, files: list[str] = None, check_only: bool = False
    ) -> tuple[list[str], list[str]]:
        """Format resources in the project.

        Args:
            files (list[str]): List of specific file paths to format. If None, format all resources.
            check_only: If True, do not write; return paths that would change and any errors.

        Returns:
            tuple[list[str], list[str]]: (affected_paths, errors). When check_only, affected_paths
            are paths that would change; otherwise paths that were formatted. errors are messages.
        """
        new_resources_mappings, kept_resources_mappings, _ = self.find_new_kept_deleted(
            self.discover_local_resources()
        )
        all_mappings = new_resources_mappings + kept_resources_mappings
        filtered_resource_mappings: list[ResourceMapping] = [
            m
            for m in all_mappings
            if not files
            or m.file_path in files
            or (
                issubclass(m.resource_type, MultiResourceYamlResource)
                and _parse_multi_resource_path(m.file_path)[0] in files
            )
        ]
        return self._format_resources(filtered_resource_mappings, check_only=check_only)

    def _format_resources(
        self, resource_mappings: list[ResourceMapping], check_only: bool = False
    ) -> tuple[list[str], list[str]]:
        """Format resources in the project.

        Args:
            resource_mappings: List of resource mappings to format.
            check_only: If True, do not write; only report what would change.

        Returns:
            tuple[list[str], list[str]]: (affected_paths, errors). When check_only, affected_paths
            are paths that would change; otherwise paths that were written. errors are messages.
        """
        affected: list[str] = []
        errors: list[str] = []

        # Multi-resource YAML files share a single .yaml file across many virtual
        # sub-paths. Format at the whole-file level instead of per-resource.
        multi_file_paths: set[str] = set()
        regular_mappings: list[ResourceMapping] = []
        for resource_mapping in resource_mappings:
            if issubclass(resource_mapping.resource_type, MultiResourceYamlResource):
                true_path, _ = _parse_multi_resource_path(resource_mapping.file_path)
                multi_file_paths.add(true_path)
            else:
                regular_mappings.append(resource_mapping)

        for file_path in multi_file_paths:
            try:
                content = Resource.read_from_file(file_path)
                formatted_content = MultiResourceYamlResource.format_resource(
                    content, file_name=file_path
                )
                if check_only:
                    if formatted_content.strip() != content.strip():
                        affected.append(file_path)
                elif formatted_content.strip() != content.strip():
                    Resource.save_to_file(formatted_content, file_path)
                    affected.append(file_path)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{file_path}: {e}")

        ruff_contents = []
        for resource_mapping in regular_mappings:
            if resource_mapping.resource_type.formats_with_ruff:
                try:
                    ruff_contents.append(
                        resource_mapping.resource_type.read_from_file(resource_mapping.file_path)
                    )
                except Exception:  # noqa: BLE001
                    pass  # The loop below reports it
        # One ruff run for all of them, so the format calls below return its results.
        resource_utils.preformat_with_ruff(ruff_contents)

        for resource_mapping in regular_mappings:
            try:
                content = resource_mapping.resource_type.read_from_file(resource_mapping.file_path)
                formatted_content = resource_mapping.resource_type.format_resource(
                    content,
                    file_name=resource_mapping.resource_name,
                )
                if check_only:
                    if formatted_content.strip() != content.strip():
                        affected.append(resource_mapping.file_path)
                elif formatted_content.strip() != content.strip():
                    resource_mapping.resource_type.save_to_file(
                        formatted_content, resource_mapping.file_path
                    )
                    affected.append(resource_mapping.file_path)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{resource_mapping.file_path}: {e}")
        return (affected, errors)

    def validate_project(self) -> list[str]:
        """Validate all resources in the project.

        Returns:
            list[str]: A list of validation error messages.
        """
        # Read local resources
        read_errors: list[ValueError] = []
        new_resource_mappings, kept_resource_mappings, deleted_resource_mappings = (
            self.find_new_kept_deleted(self.discover_local_resources(), read_errors=read_errors)
        )
        local_resource_mappings = new_resource_mappings + kept_resource_mappings

        resource_mappings = local_resource_mappings + self.slim_resources

        resources: ResourceMap = {}
        for resource_mapping in local_resource_mappings:
            try:
                local_resource = self.read_local_resource(
                    resource=resource_mapping,
                    resource_mappings=resource_mappings,
                )
            except ValueError as e:
                read_errors.append(e)
                continue
            resources.setdefault(resource_mapping.resource_type, {})[
                resource_mapping.resource_id
            ] = local_resource

        resource_utils.raise_read_errors(read_errors)

        new_resources: ResourceMap = {}
        for mapping in new_resource_mappings:
            new_resources.setdefault(mapping.resource_type, {})[mapping.resource_id] = resources[
                mapping.resource_type
            ][mapping.resource_id]
        deleted_resources: ResourceMap = {}
        for mapping in deleted_resource_mappings:
            saved = self.resources.get(mapping.resource_type, {}).get(mapping.resource_id)
            if saved is not None:
                deleted_resources.setdefault(mapping.resource_type, {})[mapping.resource_id] = saved

        return self.validate_resources(
            resources_dict=resources,
            resource_mappings=resource_mappings,
            new_resources=new_resources,
            deleted_resources=deleted_resources,
            library=self.library,
        )

    def validate_resources(
        self,
        resources_dict: ResourceMap,
        resource_mappings: list[ResourceMapping],
        new_resources: Optional[ResourceMap] = None,
        deleted_resources: Optional[ResourceMap] = None,
        library: Optional[Library] = None,
    ) -> list[str]:
        """Validate all resources in the project.

        Args:
            resources_dict: Every local resource, by type and id.
            resource_mappings: The mappings to resolve references with.
            new_resources: The resources the push would create, to check deletes against.
            deleted_resources: The saved resources the push would delete.
            library: The region's model lists, to check model references against.

        Returns:
            list[str]: A list of validation error messages.
        """
        validation_errors = [
            f"Validation error: {error}"
            for resource_type in {**(new_resources or {}), **(deleted_resources or {})}
            if issubclass(resource_type, Resource)
            for error in resource_type.validate_creates_and_deletes(
                new_resources or {}, deleted_resources or {}
            )
        ]
        seen_paths: set[str] = set()
        for mapping in resource_mappings:
            if mapping.file_path in seen_paths:
                resource = resources_dict.get(mapping.resource_type, {}).get(mapping.resource_id)
                validation_errors.append(
                    f"Validation error in {resource.file_path if resource else mapping.file_path}: "
                    f"Duplicate name '{mapping.resource_name}'. Names must be unique, ignoring "
                    "punctuation and spacing."
                )
            seen_paths.add(mapping.file_path)

        for resource_type, resources in resources_dict.items():
            additional_kwargs = {}
            # Functions check their calls to other functions against those functions' parameters
            if issubclass(resource_type, Function):
                additional_kwargs["functions"] = resources_dict.get(Function, {})
            # Test cases check an MCP tool's mocks against the tool result shape
            if issubclass(resource_type, TestCase):
                additional_kwargs["mcp_integrations"] = frozenset(
                    integration.name
                    for integration in resources_dict.get(ApiIntegration, {}).values()
                    if integration.kind == MCP_KIND
                )
            for resource_id, resource in resources.items():
                try:
                    kwargs = {}
                    if isinstance(resource, AsrSettings):
                        kwargs["voice_llm_settings"] = next(
                            iter(resources_dict.get(VoiceLLMSettings, {}).values()), None
                        )

                    resource.validate(
                        resource_mappings=resource_mappings,
                        library=library,
                        **additional_kwargs,
                        **kwargs,
                    )
                except ValueError as e:
                    # ValueError already contains context, just add file path if missing
                    error_msg = str(e)
                    validation_errors.append(
                        f"Validation error in {resource.file_path}: {error_msg}"
                    )
                except Exception as e:
                    # For other exceptions, provide full context
                    try:
                        resource_name = resource.name
                    except Exception:
                        resource_name = "unknown"
                    try:
                        file_path = resource.file_path
                    except Exception:
                        file_path = "unknown path"
                    validation_errors.append(
                        f"Validation error in {file_path} "
                        f"(resource: {resource_name}, ID: {resource_id}, type: {resource_type.__name__}): "
                        f"{type(e).__name__}: {e}"
                    )

            try:
                # Ensures cleaner error output for collections of resources (e.g., handoffs.yaml)
                resource_type.validate_collection(resources)
            except ValueError as e:
                validation_errors.append(f"Validation error: {e}")

        validation_errors.extend(self._function_code_errors())
        return validation_errors

    def _function_code_errors(self) -> list[str]:
        """Imports between functions that don't resolve.

        Each file compiles on its own, so a function importing a helper that no longer exists
        only fails at runtime; ty resolves imports across the project. If ty can't run, that is
        an error too, so the check can't pass without having run.
        """
        try:
            errors = function_code_errors(self.root_path)
        except ImportCheckError as e:
            return [f"Validation error: Couldn't check imports between functions with ty: {e}"]
        messages = []
        for error in errors:
            path = os.path.join(self.root_path, *error.path.split("/"))
            messages.append(f"Validation error in {path}, line {error.line}: {error.message}")
        return messages

    def merge_branch(
        self,
        message: Optional[str],
        conflict_resolutions: list[dict[str, Any]] = None,
        acknowledge_active_experiment: bool = False,
    ) -> tuple[bool, list[dict[str, str]], list[dict[str, str]]]:
        """Merge the current branch into main in the project.

        Args:
            message (Optional[str]): The merge commit message.
            conflict_resolutions (list[dict[str, Any]]): A list of conflict
                resolutions. Each resolution should have:
                - path: List of strings representing the path to the conflicted field (e.g., ["users", "1", "name"])
                - strategy: Resolution strategy - "ours", "theirs", or "base"
                - value: Optional custom value
            acknowledge_active_experiment (bool): Allow a merge into main while an
                experiment is running, changing the live version it compares against.

        Returns:
            bool: True if the merge was successful, False otherwise
            list[dict[str, str]]: A list of conflicts
            list[dict[str, str]]: A list of errors
        """
        branches = self.api_handler.get_branches()
        branch_meta = {meta["branchId"]: meta for meta in branches.values()}
        current_branch_meta = branch_meta.get(self.branch_id)

        if not current_branch_meta:
            raise ValueError(f"Branch {self.branch_id} does not exist.")

        if self.branch_id == "main":
            raise ValueError("Merging from 'main' branch is not supported.")

        if diffs := self.get_diffs():
            raise ValueError(
                f"Cannot merge branch with uncommitted changes, diffs: {list(diffs.keys())}"
            )

        for resolution in conflict_resolutions or []:
            if "path" not in resolution or "strategy" not in resolution:
                raise ValueError(f"Resolution must include 'path' and 'strategy': {resolution}")
            if resolution["strategy"] not in {"ours", "theirs", "base"}:
                raise ValueError(
                    f"Invalid conflict resolution strategy: {resolution['strategy']} for path {resolution['path']}. "
                    f"Must be one of 'ours', 'theirs', or 'base'."
                )

        success, conflicts, errors = self.api_handler.merge_branch(
            message=message,
            conflict_resolutions=conflict_resolutions,
            acknowledge_active_experiment=acknowledge_active_experiment,
        )
        if success:
            parent_branch_id = current_branch_meta.get("parentBranchId")
            parent_branch_meta = branch_meta.get(parent_branch_id) or {}
            parent_branch_name = parent_branch_meta.get("name")
            if not parent_branch_name:
                logger.warning(
                    f"Could not resolve parent branch for '{self.branch_id}' "
                    f"(parentBranchId={parent_branch_id!r}); defaulting to 'main'."
                )
                parent_branch_name = "main"
            success, _ = self.switch_branch(parent_branch_name, force=True)
            return success, [], []

        errors = [
            {**err, "message": _active_experiment_message(acknowledge_active_experiment)}
            if AB_TEST_ACTIVE in str(err.get("message", ""))
            else err
            for err in errors
        ]
        return False, conflicts, errors

    def sync_branch(
        self, conflict_resolutions: list[dict[str, Any]] = None
    ) -> tuple[bool, list[dict[str, str]], list[dict[str, str]]]:
        """Sync the current branch with its parent in the project.

        Args:
            conflict_resolutions (list[dict[str, Any]]): A list of conflict
                resolutions. Each resolution should have:
                - path: List of strings representing the path to the conflicted field (e.g., ["users", "1", "name"])
                - strategy: Resolution strategy - "ours", "theirs", or "base"
                - value: Optional custom value

        Returns:
            bool: True if the sync was successful, False otherwise
            list[dict[str, str]]: A list of conflicts
            list[dict[str, str]]: A list of errors
        """
        branches = self.api_handler.get_branches()
        branch_ids = {meta["branchId"] for meta in branches.values()}
        if self.branch_id not in branch_ids:
            raise ValueError(f"Branch {self.branch_id} does not exist.")

        if self.branch_id == "main":
            raise ValueError("Syncing 'main' branch is not supported.")

        if diffs := self.get_diffs():
            raise ValueError(
                f"Cannot sync branch with uncommitted changes, diffs: {list(diffs.keys())}"
            )

        for resolution in conflict_resolutions or []:
            if "path" not in resolution or "strategy" not in resolution:
                raise ValueError(f"Resolution must include 'path' and 'strategy': {resolution}")
            if resolution["strategy"] not in {"ours", "theirs", "base"}:
                raise ValueError(
                    f"Invalid conflict resolution strategy: {resolution['strategy']} for path {resolution['path']}. "
                    f"Must be one of 'ours', 'theirs', or 'base'."
                )

        success, conflicts, errors = self.api_handler.sync_branch(
            conflict_resolutions=conflict_resolutions
        )
        if success:
            self.pull_project(force=True)
            return True, [], []

        return False, conflicts, errors

    def delete_branch(self, branch_name: str) -> bool:
        """Delete a branch in the project.

        Args:
            branch_name (str): The name of the branch to delete.

        Returns:
            bool: True if the branch was deleted successfully, False otherwise
        """
        _, branches = self.get_branches()
        if branch_name not in branches:
            raise ValueError(f"Branch {branch_name} does not exist.")

        if branch_name == "main":
            raise ValueError("Deleting 'main' branch is not supported.")

        branch_id = branches[branch_name]["branchId"]
        success = self.api_handler.delete_branch(branch_id)
        if success:
            self.branch_names.pop(branch_id, None)
            self._save_branch_names()
        if success and self.branch_id == branch_id:
            self.switch_branch("main", force=True)
        return True

    def _fetch_parent_resources(self) -> ResourceMap:
        """Fetch the parent branch's resources from the platform.

        Returns:
            ResourceMap: The parent branch's resources. Empty when on main, when the
                local branch no longer exists remotely, or when the branch has no
                parent.
        """
        current_branch, branches = self.get_branches()
        if current_branch is None or current_branch == "main":
            return {}

        parent_branch_id = branches.get(current_branch, {}).get("parentBranchId")
        if not parent_branch_id:
            return {}

        branch_api_handler = AgentStudioInterface(
            self.region, self.account_id, self.project_id, parent_branch_id
        )
        resources, _, _ = branch_api_handler.pull_resources()
        return resources

    def _resources_by_absolute_path(self, resources: ResourceMap) -> dict[str, Resource]:
        """Key a ResourceMap's resources by absolute file path.

        Args:
            resources (ResourceMap): Resources grouped by type and id.

        Returns:
            dict[str, Resource]: The same resources keyed by absolute file path.
        """
        return {
            os.path.join(self.root_path, resource.file_path): resource
            for resources_dict in resources.values()
            for resource in resources_dict.values()
        }

    def _augment_original_with_parent_subresources(
        self, branch_resource: Resource, parent_resource: Resource
    ) -> Resource:
        """Merge parent-only subresources into a copy of a kept resource.

        Subresources (function parameters, flow step conditions) are matched by name
        when local files are read, so a subresource added both on the parent branch and
        locally would otherwise mint a fresh id here and diverge from the parent's. The
        branch resource wins for every name it already knows; only names the branch does
        not have inherit the parent's subresource (and therefore its id).

        Args:
            branch_resource (Resource): This branch's version of the resource.
            parent_resource (Resource): The parent branch's path-matched version.

        Returns:
            Resource: A copy of ``branch_resource`` with parent-only subresources
                appended, or ``branch_resource`` itself when there is nothing to merge.
        """
        # Exact-type gates mirror read_local_resource's known_* extraction; note a
        # FunctionStep is a Function subclass but takes no known_parameters there.
        if type(branch_resource) is Function and type(parent_resource) is Function:
            branch_names = {param.name for param in branch_resource.parameters}
            extra = [
                param for param in parent_resource.parameters if param.name not in branch_names
            ]
            if extra:
                augmented = copy.copy(branch_resource)
                augmented.parameters = [*branch_resource.parameters, *extra]
                return augmented
        elif type(branch_resource) is FlowStep and type(parent_resource) is FlowStep:
            branch_names = {cond.name for cond in branch_resource.conditions}
            extra = [cond for cond in parent_resource.conditions if cond.name not in branch_names]
            if extra:
                augmented = copy.copy(branch_resource)
                augmented.conditions = [*branch_resource.conditions, *extra]
                return augmented
        return branch_resource

    def sync_ids_with_sandbox(self) -> bool:
        """Sync ids of resources in sandbox into current branch.

        Returns:
            bool: True if the sync was successful, False otherwise
        """
        return self.sync_ids_with_parent(parent_name="main")

    def sync_ids_with_parent(self, parent_name: Optional[str] = None) -> bool:
        """Sync ids of resources of the parent branch into the current branch.

        Args:
            parent_name (Optional[str]): Name of the branch to sync ids from. Defaults
                to the current branch's parent, falling back to "main" when the parent
                cannot be resolved.

        Returns:
            bool: True if the sync was successful, False otherwise
        """
        if self.branch_id == "main":
            raise ValueError("Cannot sync ids while on main branch.")

        if self.get_diffs():
            raise ValueError("Cannot sync ids due to uncommitted changes.")

        # Parent slim mappings describe what the parent withheld; local files resolve
        # their references against this branch's own slim mappings, so they are not
        # needed here.
        if parent_name is None:
            parent_resources = self._fetch_parent_resources()
            if not parent_resources:
                logger.warning(
                    f"Could not resolve parent branch for '{self.branch_id}'; defaulting to 'main'."
                )
                parent_resources, _ = self.get_remote_resources_by_name("main")
        else:
            parent_resources, _ = self.get_remote_resources_by_name(parent_name)
        parent_resource_lookup: dict[str, Resource] = {
            resource.file_path: resource
            for resources_dict in parent_resources.values()
            for resource in resources_dict.values()
        }

        # 1a. Resolve synced FlowConfig ids first, so flow-scoped resources below can
        # translate their (stale, local) flow_id to the id the flow was synced to.
        flow_id_translation: dict[str, str] = {}
        for resources_dict in self.resources.values():
            for resource in resources_dict.values():
                if not isinstance(resource, FlowConfig):
                    continue
                parent_version = parent_resource_lookup.get(resource.file_path)
                flow_id_translation[resource.resource_id] = (
                    parent_version.resource_id if parent_version else resource.resource_id
                )

        # 1b. Build sync resource_mappings: use parent id when there is a parent match by file_path
        sync_mappings: list[ResourceMapping] = []
        for resource_type, resources_dict in self.resources.items():
            for resource_id, resource in resources_dict.items():
                parent_version = parent_resource_lookup.get(resource.file_path)
                local_flow_id = getattr(resource, "flow_id", None)

                if isinstance(resource, FlowConfig):
                    mapping_resource_id = (
                        parent_version.resource_id if parent_version else resource.resource_id
                    )
                    mapping_flow_id = mapping_resource_id
                else:
                    mapping_flow_id = flow_id_translation.get(local_flow_id, local_flow_id)
                    if parent_version:
                        mapping_resource_id = parent_version.resource_id
                    else:
                        # No parent counterpart, so this resource was added on the branch and
                        # its composite `{flow_id}_{step_id}` id still carries the pre-sync flow
                        # id. Re-point it at the synced flow id, otherwise the prefix and flow_id
                        # disagree and references (start_step, child_step) cannot be resolved
                        # back to bare step ids.
                        #
                        # Only flow steps embed the flow id in their own id. Flow-scoped
                        # functions also carry a flow_id but keep a standalone id, so
                        # prepending the synced flow id to those would corrupt them.
                        mapping_resource_id = resource.resource_id
                        old_prefix = f"{local_flow_id}_"
                        if (
                            local_flow_id
                            and mapping_flow_id != local_flow_id
                            and issubclass(resource_type, BaseFlowStep)
                            and mapping_resource_id.startswith(old_prefix)
                        ):
                            mapping_resource_id = (
                                f"{mapping_flow_id}_{mapping_resource_id.removeprefix(old_prefix)}"
                            )

                resource_path = resource.get_path(self.root_path)
                sync_mappings.append(
                    ResourceMapping(
                        resource_id=mapping_resource_id,
                        resource_type=resource_type,
                        resource_name=resource.name,
                        file_path=resource_path,
                        flow_name=(
                            resource.name
                            if isinstance(resource, FlowConfig)
                            else getattr(resource, "flow_name", None)
                        ),
                        resource_prefix=resource.get_resource_prefix(file_path=resource.file_path),
                        flow_id=mapping_flow_id,
                    )
                )

        # 2. Re-read all resources with sync mappings (references resolve from mappings)
        branch_by_path: dict[str, tuple[type[Resource], str, Resource]] = {}
        for resource_type, resources_dict in self.resources.items():
            for resource_id, resource in resources_dict.items():
                path = resource.file_path
                branch_by_path[path] = (resource_type, resource_id, resource)

        resource_mappings = [*self.slim_resources, *sync_mappings]
        new_state: ResourceMap = {}
        for mapping in sync_mappings:
            relative_file_path = self._relative_path(mapping.file_path)
            original = branch_by_path.get(relative_file_path)
            branch_resource = original[2] if original else None
            parent_resource = parent_resource_lookup.get(relative_file_path, branch_resource)
            local_resource = self.read_local_resource(
                resource=mapping,
                resource_mappings=resource_mappings,
                original_resource=parent_resource,
            )

            new_state.setdefault(mapping.resource_type, {})[mapping.resource_id] = local_resource

        # 3. Compare new_state vs self.resources by file_path -> new/deleted/updated
        deleted_resources: ResourceMap = {}
        new_resources: ResourceMap = {}
        updated_resources: ResourceMap = {}

        for resource_type, resources_dict in new_state.items():
            for new_id, resource in resources_dict.items():
                path = resource.get_path(self.root_path)
                relative_file_path = self._relative_path(path)
                branch = branch_by_path.get(relative_file_path)
                if not branch:
                    continue
                _, old_id, branch_resource = branch
                if old_id != new_id:
                    new_resources.setdefault(resource_type, {})[new_id] = resource
                    deleted_resources.setdefault(resource_type, {})[old_id] = branch_resource
                elif resource != branch_resource:
                    updated_resources.setdefault(resource_type, {})[new_id] = resource

        if not (new_resources or deleted_resources or updated_resources):
            logger.info("No resources required to be synced.")
            return True

        subresource_changes = self._get_updated_subresources(
            new_resources,
            updated_resources,
            self.resources,
        )

        new_resources.update(subresource_changes.new)
        updated_resources.update(subresource_changes.updated)
        deleted_resources.update(subresource_changes.deleted)

        if not (updated_resources or new_resources or deleted_resources):
            return True

        self._stage_commands(new_state, new_resources, updated_resources, deleted_resources)
        success = self.api_handler.send_queued_commands()

        self.branch_id = self.api_handler.branch_id

        if not success:
            return False

        self.resources = new_state
        self.file_structure_info = self.compute_file_structure_info(self.resources)
        self.save_config()

        return True

    def promote_deployment(self, deployment_id: str, target_env: str, message: str) -> bool:
        """Promote a deployment to specified environment.

        Args:
            deployment_id (str): The ID of the deployment to promote.
            target_env (str): The target environment to promote to (pre-release or live)
            message (str, optional): Optional message to include with the promotion

        Returns:
            bool: True if the promotion was successful, False otherwise
        """
        if target_env not in {"pre-release", "live"}:
            raise ValueError("target_env must be either 'pre-release' or 'live'.")
        self.api_handler.promote_deployment(
            region=self.region,
            project_id=self.project_id,
            deployment_id=deployment_id,
            target_env=target_env,
            message=message,
        )
        return True

    def rollback_deployment(self, deployment_id: str, message: str) -> bool:
        """Rollback sandbox/main to a previous deployment.

        Args:
            deployment_id (str): The ID of the deployment to rollback.
            message (str, optional): Optional message to include with the rollback

        Returns:
            bool: True if the rollback was successful, False otherwise
        """
        self.api_handler.rollback_deployment(
            region=self.region,
            project_id=self.project_id,
            deployment_id=deployment_id,
            message=message,
        )
        return True

    # ── Simulation tests ───────────────────────────────────────────────────

    def resolve_tests(self, files: list[str] = None, tags: list[str] = None) -> list["TestCase"]:
        """Resolve which tests match the given criteria.

        Runs all tests by default. Use files or tags to filter.

        Args:
            files: Test files to select. Each matches the end of a test's path, so a
                bare file name (with or without .yaml) or a glob such as "smoke_*" works.
            tags: List of tags to filter by.

        Returns:
            list[TestCase]: The matched test cases.

        Raises:
            ValueError: If any entry in files or tags matches no test.
        """
        tests: dict[str, TestCase] = self.resources.get(TestCase, {})
        matched: list[TestCase] = []
        if tags:
            unmatched = set(tags)
            for test in tests.values():
                if any(tag in test.tags.tags for tag in tags):
                    matched.append(test)
                    unmatched -= set(test.tags.tags)
            if unmatched:
                raise ValueError(f"No tests match these tags: {', '.join(sorted(unmatched))}")
        elif files:
            patterns = {f: self._relative_path(f) if os.path.isabs(f) else f for f in files}
            unmatched = set(files)
            for test in tests.values():
                path = PurePath(test.file_path)
                hits = {f for f, p in patterns.items() if path.match(p) or path.match(f"{p}.yaml")}
                if hits:
                    matched.append(test)
                    unmatched -= hits

            if unmatched:
                raise ValueError(f"No tests match these files: {', '.join(sorted(unmatched))}")
        else:
            matched = list(tests.values())

        if not matched:
            raise ValueError("No tests found to run based on the provided criteria.")

        return matched

    @property
    def outbound_campaigns_enabled(self) -> bool:
        """Whether outbound campaigns are turned on for this project in Dialog Studio."""
        return self.api_handler.feature_flag_enabled(
            key="outbound-campaigns",
            region=self.region,
            project_id=self.project_id,
            account_id=self.account_id,
            default=False,
        )

    def get_campaign(self, name: str) -> OutboundCampaign:
        """Return the pulled campaign with this name or folder name.

        Raises:
            ValueError: if no campaign matches, or several share the name.
        """
        campaigns = list(self.resources.get(OutboundCampaign, {}).values())
        known = ", ".join(sorted(campaign.name for campaign in campaigns)) or "none"
        return self._match_campaign(
            name, campaigns, f"No campaign named '{name}'. Campaigns: {known}."
        )

    @staticmethod
    def _match_campaign(
        name: str, campaigns: list[OutboundCampaign], not_found: str
    ) -> OutboundCampaign:
        found = [
            campaign
            for campaign in campaigns
            if name in (campaign.name, campaign.platform_label, campaign.folder)
        ]
        if len(found) > 1:
            folders = ", ".join(sorted(campaign.folder for campaign in found))
            raise ValueError(
                f"More than one campaign is named '{name}'. Name it by its folder instead: "
                f"{folders}."
            )
        if not found:
            raise ValueError(not_found)
        return found[0]

    def get_live_campaign(self, name: str) -> OutboundCampaign:
        """Return the campaign on main with this name or folder name, as main has it.

        Raises:
            ValueError: if main has no campaign by that name, or several.
        """
        resources, _ = self.api_handler.pull_branch_resources("main")
        live = list(resources.get(OutboundCampaign, {}).values())
        known = ", ".join(sorted(campaign.name for campaign in live)) or "none"
        return self._match_campaign(
            name,
            live,
            f"No campaign named '{name}' on main. A campaign made on a branch must be merged "
            f"first. Campaigns on main: {known}.",
        )

    def campaign_node_names(self, campaign: OutboundCampaign) -> dict[str, str]:
        """Return the names of a pushed campaign's nodes, by node id."""
        return {
            node.node_id: node.name
            for node in self.resources.get(OutboundCampaignNode, {}).values()
            if node.campaign_id == campaign.resource_id
        }

    def _live_campaign_node_names(self, campaign: OutboundCampaign) -> dict[str, str]:
        resources, _ = self.api_handler.pull_branch_resources("main")
        return {
            node.node_id: node.name
            for node in resources.get(OutboundCampaignNode, {}).values()
            if node.campaign_id == campaign.resource_id
        }

    @staticmethod
    def _campaign_node_id(campaign: OutboundCampaign, names: dict[str, str], node: str) -> str:
        if node in names:
            return node
        ids = {resource_utils.clean_name(name): node_id for node_id, name in names.items()}
        if resource_utils.clean_name(node) in ids:
            return ids[resource_utils.clean_name(node)]
        known = ", ".join(sorted(names.values())) or "none"
        raise ValueError(f"Campaign '{campaign.name}' has no node named '{node}'. Nodes: {known}.")

    @staticmethod
    def _campaign_steps_with_node_names(
        result: dict[str, Any], names: dict[str, str]
    ) -> dict[str, Any]:
        def name(node_id: str) -> str:
            return names.get(node_id) or node_id

        named = dict(result)
        if "steps" in result:
            named["steps"] = []
            for step in result.get("steps") or []:
                step = dict(step)
                if step.get("node_id"):
                    step["node"] = name(step["node_id"])
                if step.get("next_node_id"):
                    step["next_node"] = name(step["next_node_id"])
                named["steps"].append(step)
        if result.get("stopped_at"):
            named["stopped_at_node"] = name(result["stopped_at"])
        if result.get("resume_node_id"):
            named["resume_node"] = name(result["resume_node_id"])
        failure = result.get("error")
        if isinstance(failure, dict) and failure.get("node_id"):
            named["error"] = {**failure, "node": name(failure["node_id"])}
        return named

    @staticmethod
    def _campaign_error(
        action: str, campaign: OutboundCampaign, error: SourcererAPIError
    ) -> SourcererAPIError:
        reason = error.server_message or str(error)
        if not error.server_message and error.status_code:
            try:
                reason = f"HTTP {error.status_code} {HTTPStatus(error.status_code).phrase}"
            except ValueError:
                reason = f"HTTP {error.status_code}"
        reason = reason.replace(campaign.resource_id, campaign.name)
        message = f"Could not {action} campaign '{campaign.name}': {reason}"
        if not error.server_message:
            if error.error_code == "OUTBOUND_CAMPAIGNS_DISABLED":
                message += "\nOutbound campaigns aren't turned on for this project."
        return SourcererAPIError(
            message,
            status_code=error.status_code,
            error_code=error.error_code,
            server_message=error.server_message,
        )

    def validate_campaign(self, name: str) -> dict[str, Any]:
        """Check the campaign as pushed to the current branch.

        Returns:
            The platform's result: `valid`, plus `errors` and `warnings`, each issue naming
            its node by name in `node` and in its `message`.
        """
        campaign = self.get_campaign(name)
        try:
            result = self.api_handler.validate_outbound_campaign(campaign.resource_id)
        except SourcererAPIError as e:
            raise self._campaign_error("validate", campaign, e) from e
        names = self.campaign_node_names(campaign)
        for key in ("errors", "warnings"):
            result[key] = [
                self._campaign_issue_with_node_names(issue, names)
                for issue in result.get(key) or []
            ]
        return result

    @staticmethod
    def _replace_campaign_node_ids(text: str, names: dict[str, str]) -> str:
        for node_id in sorted(names, key=len, reverse=True):
            if names[node_id]:
                text = text.replace(node_id, names[node_id])
        return text

    @classmethod
    def _campaign_issue_with_node_names(
        cls, issue: dict[str, Any], names: dict[str, str]
    ) -> dict[str, Any]:
        named = dict(issue)
        if issue.get("node_id"):
            named["node"] = names.get(issue["node_id"]) or issue["node_id"]
        if issue.get("message") is not None:
            named["message"] = cls._replace_campaign_node_ids(str(issue["message"]), names)
        return named

    @staticmethod
    def _send_outcome(
        send_result: Optional[str], send_state: Optional[dict[str, Any]]
    ) -> Optional[dict[str, Any]]:
        if send_result == "":
            raise ValueError("A result can't be empty. Leave it out for none.")
        if send_result is None and not send_state:
            return None
        return {"result": send_result, "state": dict(send_state or {})}

    def preview_campaign(
        self,
        name: str,
        contact_data: dict[str, Any],
        sample_outputs: Optional[dict[str, dict[str, Any]]] = None,
        start_node: Optional[str] = None,
        send_result: Optional[str] = None,
        send_state: Optional[dict[str, Any]] = None,
        ask_branches: Optional[bool] = None,
        last_send: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Walk a made-up contact through the campaign on the current branch. Nothing is sent.

        Nodes are given by name (or id): `start_node`, and the keys of `sample_outputs`. The
        result names each node, next to its id: `node` and `next_node` on each step, and
        `stopped_at_node`, `resume_node` and the error's `node`.
        `send_result` and `send_state` say what the call or text at `start_node` reported,
        when carrying on from one. `last_send` is the `last_send` the previous step returned:
        a dry run keeps nothing between steps, so it reaches `journey.last_send` only if sent.

        Raises:
            ValueError: if the contact, sample outputs or last send aren't JSON objects, a last
                send is given without a node to carry on from, or a node name matches no node.
        """
        if not isinstance(contact_data, dict):
            raise ValueError("Contact data must be a JSON object.")
        if sample_outputs is not None and (
            not isinstance(sample_outputs, dict)
            or not all(isinstance(output, dict) for output in sample_outputs.values())
        ):
            raise ValueError("Sample outputs must be a JSON object of node name to object.")
        if last_send is not None:
            if not isinstance(last_send, dict):
                raise ValueError("The last send must be a JSON object.")
            if not start_node:
                raise ValueError("Only a step that carries on from a node has a last send.")
            journey = contact_data.get("journey")
            contact_data = {
                **contact_data,
                "journey": {
                    **(journey if isinstance(journey, dict) else {}),
                    "last_send": last_send,
                },
            }
        campaign = self.get_campaign(name)
        names = self.campaign_node_names(campaign)
        body: dict[str, Any] = {"contactData": contact_data}
        if sample_outputs:
            body["sampleOutputs"] = {
                self._campaign_node_id(campaign, names, node): output
                for node, output in sample_outputs.items()
            }
        if start_node:
            body["startNodeId"] = self._campaign_node_id(campaign, names, start_node)
        if outcome := self._send_outcome(send_result, send_state):
            if not start_node:
                raise ValueError(
                    "Only a step that carries on from a node can say how a call or text went. "
                    "Give the node to carry on from too."
                )
            body["sendOutcome"] = outcome
        if ask_branches is not None:
            body["askBranches"] = ask_branches
        try:
            result = self.api_handler.dry_run_outbound_campaign(campaign.resource_id, body)
        except SourcererAPIError as e:
            raise self._campaign_error("preview", campaign, e) from e
        return self._campaign_steps_with_node_names(result, names)

    def _campaign_test_body(
        self,
        campaign: OutboundCampaign,
        contact: dict[str, Any],
        start_node: Optional[str],
        run: Optional[dict[str, str]],
        send_result: Optional[str],
        send_state: Optional[dict[str, Any]],
    ) -> dict[str, Any]:
        if not isinstance(contact, dict) or not isinstance(contact.get("phone"), str):
            raise ValueError("The test contact needs a phone number.")
        unknown = sorted(set(contact) - TEST_CONTACT_KEYS)
        if unknown:
            raise ValueError(
                f"The test contact has keys the platform doesn't take: {', '.join(unknown)}. "
                "Use phone, firstName, lastName, externalId and metadata, and put other columns "
                "in metadata."
            )
        outcome = self._send_outcome(send_result, send_state)
        if outcome is not None and run is None:
            raise ValueError(
                "Only a later test step can say how a call or text went. Give the previous "
                "step's run too."
            )
        if (run is None) != (start_node is None):
            raise ValueError(
                "A later test step needs both the node to carry on from and the previous "
                "step's run; a first step needs neither."
            )
        body: dict[str, Any] = {"contact": contact}
        if run is not None:
            if not isinstance(run, dict):
                raise ValueError("The run must be a JSON object.")
            missing = [
                key for key in ("contact_id", "enrolment_id", "graph_hash") if not run.get(key)
            ]
            if missing:
                raise ValueError(f"The run is missing {', '.join(missing)}.")
            names = self._live_campaign_node_names(campaign)
            body["startNodeId"] = self._campaign_node_id(campaign, names, start_node)
            body["run"] = {
                "contactId": run["contact_id"],
                "enrolmentId": run["enrolment_id"],
                "graphHash": run["graph_hash"],
            }
        if outcome is not None:
            body["sendOutcome"] = outcome
        return body

    def check_campaign_test(
        self,
        campaign: OutboundCampaign,
        contact: dict[str, Any],
        start_node: Optional[str] = None,
        run: Optional[dict[str, str]] = None,
        send_result: Optional[str] = None,
        send_state: Optional[dict[str, Any]] = None,
    ) -> None:
        """Check a test step's inputs without starting it, as `start_campaign_test` would.

        Takes the same arguments as `start_campaign_test`.

        Raises:
            ValueError: if the inputs would be refused.
        """
        self._campaign_test_body(campaign, contact, start_node, run, send_result, send_state)

    def start_campaign_test(
        self,
        campaign: OutboundCampaign,
        contact: dict[str, Any],
        start_node: Optional[str] = None,
        run: Optional[dict[str, str]] = None,
        send_result: Optional[str] = None,
        send_state: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Start one real test step of the live campaign, which calls and texts its contact.

        A first step takes neither `start_node` nor `run`; a later step needs both, from the
        step before it. Carrying on from a call or text, `send_result` and `send_state` say
        what it reported.

        Args:
            campaign: The campaign as main has it, from `get_live_campaign`.
            contact: The test contact: phone, firstName, lastName, externalId and metadata.
            start_node: The node to carry on from, by its name (or id) on main.
            run: The run the previous step returned.
            send_result: How the call or text at `start_node` went.
            send_state: What that call or text reported back.

        Returns:
            The platform's answer: the new step's `step_id` and its `run`.

        Raises:
            ValueError: if the contact has no phone or keys the platform doesn't take, the step
                inputs don't fit together, or `start_node` names no node of the campaign.
            SourcererAPIError: if the step could not be started.
        """
        body = self._campaign_test_body(campaign, contact, start_node, run, send_result, send_state)
        try:
            return self.api_handler.start_outbound_campaign_test_step(campaign.resource_id, body)
        except SourcererAPIError as e:
            raise self._campaign_error("test", campaign, e) from e

    def publish_campaign(self, campaign: OutboundCampaign) -> None:
        """Publish the campaign's draft to live, so it starts contacting people.

        Args:
            campaign: The campaign as main has it, from `get_live_campaign`.
        """
        try:
            self.campaign_handler.publish(campaign.resource_id)
        except SourcererAPIError as e:
            raise self._campaign_error("publish", campaign, e) from e

    def pause_campaign(self, campaign: OutboundCampaign) -> None:
        """Pause the live campaign.

        Args:
            campaign: The campaign as main has it, from `get_live_campaign`.
        """
        try:
            self.campaign_handler.pause(campaign.resource_id)
        except SourcererAPIError as e:
            raise self._campaign_error("pause", campaign, e) from e

    def resume_campaign(self, campaign: OutboundCampaign) -> None:
        """Resume the paused live campaign, so it contacts people again.

        Args:
            campaign: The campaign as main has it, from `get_live_campaign`.
        """
        try:
            self.campaign_handler.resume(campaign.resource_id)
        except SourcererAPIError as e:
            raise self._campaign_error("resume", campaign, e) from e

    def archive_campaign(self, campaign: OutboundCampaign) -> None:
        """Archive the campaign on live.

        Args:
            campaign: The campaign as main has it, from `get_live_campaign`.
        """
        try:
            self.campaign_handler.archive(campaign.resource_id)
        except SourcererAPIError as e:
            raise self._campaign_error("archive", campaign, e) from e

    def wait_for_campaign_test_step(
        self,
        campaign: OutboundCampaign,
        step_id: str,
        timeout: float = 600,
        poll_interval: float = 5,
    ) -> dict[str, Any]:
        """Poll a test step until it stops running and return it.

        Its `result` names each node as main has it, as `preview_campaign`'s does.

        Args:
            campaign: The campaign as main has it, from `get_live_campaign`.
            step_id: The step `start_campaign_test` returned.
            timeout: Seconds to wait for the step to stop running.
            poll_interval: Seconds between polls.

        Raises:
            TimeoutError: if it is still queued or running after `timeout` seconds.
            SourcererAPIError: if a poll fails.
        """
        deadline = time.monotonic() + timeout
        while True:
            try:
                step = self.api_handler.get_outbound_campaign_test_step(
                    campaign.resource_id, step_id
                )
            except SourcererAPIError as e:
                raise self._campaign_error("check the test step of", campaign, e) from e
            if step.get("status") not in ("queued", "running"):
                if step.get("result"):
                    names = self._live_campaign_node_names(campaign)
                    step = {
                        **step,
                        "result": self._campaign_steps_with_node_names(step["result"], names),
                    }
                return step
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Test step {step_id} of campaign '{campaign.name}' is still "
                    f"{step.get('status')} after {timeout:g} seconds."
                )
            time.sleep(poll_interval)

    def trigger_tests(self, test_ids: list[str], name: str | None = None) -> dict:
        """Trigger tests for the project.

        Args:
            test_ids: List of test case resource IDs to run.
            name: Optional name for the run.

        Returns:
            dict: API response with test run details.
        """
        if not test_ids:
            raise ValueError("No test IDs provided.")

        name = (name or "").strip() or None
        if name and len(name) > MAX_TEST_RUN_NAME_LENGTH:
            raise ValueError(
                f"Test run name must be at most {MAX_TEST_RUN_NAME_LENGTH} characters."
            )

        return self.api_handler.trigger_test_run(
            self.region,
            self.project_id,
            test_ids,
            self.branch_id,
            name=name,
        )

    def get_test_run(self, test_run_id: str) -> dict:
        """Get a test run by ID, including individual test results.

        Args:
            test_run_id: The test run ID.

        Returns:
            dict: The test run detail response.
        """
        return self.api_handler.get_test_run(self.region, self.project_id, test_run_id)

    def list_test_runs(self, limit: int = 10, offset: int = 0) -> dict:
        """List test runs for the project.

        Args:
            limit: The maximum number of test runs to return.
            offset: The number of test runs to skip before starting to collect the result set.

        Returns:
            dict: The list of test runs.
        """
        return self.api_handler.list_test_runs(
            self.region, self.project_id, limit, offset, branch_id=self.branch_id
        )

    # ── Experiments ─────────────────────────────────────────────────

    @property
    def experiments_enabled(self) -> bool:
        """Check if the project is eligible to use experiments.

        Experiments require both the simplified deployment model (flag +
        convergence, see ``using_simplified_deployments``) and a
        ``deployment_mode`` that supports top-level branches — a ``simple``
        mode project has no branch to test.
        """
        return self.using_simplified_deployments and self.deployment_mode != DeploymentMode.SIMPLE

    def create_experiment(self, name: str, branch_id: str, traffic_percentage: int) -> dict:
        """Create a new experiment for the project.

        Args:
            name: Display name for the experiment.
            branch_id: ID of the top-level branch to test as the variant.
            traffic_percentage: Percentage of traffic routed to the variant (1-99).

        Returns:
            dict: The created experiment record.

        Raises:
            ValueError: If the name is empty, the traffic percentage is outside 1-99, or
                the branch doesn't exist or isn't an eligible variant (the platform
                rejects ``main``, child branches, diverged branches and branches already
                under test in a running experiment), or the project is already running
                the maximum number of experiments.
        """
        if not name.strip():
            raise ValueError("Experiment name is required and cannot be empty.")
        if not 1 <= traffic_percentage <= 99:
            raise ValueError("Traffic percentage must be an integer between 1 and 99.")

        _, branches = self.get_branches()
        branch_name = next(
            (n for n, meta in branches.items() if meta["branchId"] == branch_id), None
        )
        if branch_name is None:
            raise ValueError(f"No branch found with ID '{branch_id}'.")
        meta = branches[branch_name]
        if branch_name == "main":
            raise ValueError(
                "Cannot test 'main' against itself — choose a different branch as the variant."
            )
        if meta.get("parentBranchId") not in (None, "main"):
            raise ValueError(
                f"Branch '{branch_name}' is not a top-level branch — only a top-level"
                " branch can be tested as a variant."
            )
        if meta.get("isDiverged"):
            raise ValueError(
                f"Branch '{branch_name}' is diverged from its parent. Switch to it and run"
                " 'poly branch sync' before testing it as a variant."
            )
        running = self.get_running_experiments()
        if len(running) >= MAX_RUNNING_EXPERIMENTS:
            raise ValueError(
                f"This project already has {MAX_RUNNING_EXPERIMENTS} running experiments."
                " End one before starting another."
            )
        for experiment in running:
            if any(
                v.get("kind") != "control" and v.get("branch_id") == branch_id
                for v in experiment.get("versions") or []
            ):
                raise ValueError(
                    f"Branch '{branch_name}' is already under test in experiment"
                    f" '{experiment.get('name')}'. End that experiment or choose another branch."
                )

        return self.api_handler.create_experiment(
            region=self.region,
            account_id=self.account_id,
            project_id=self.project_id,
            name=name,
            branch_id=branch_id,
            traffic_percentage=traffic_percentage,
        )

    def list_experiments(
        self, limit: int | None = None, offset: int | None = None, status: str | None = None
    ) -> list[dict]:
        """List experiments for the project.

        Args:
            limit: Maximum number of experiments to return.
            offset: Number of experiments to skip before collecting results.
            status: ``"running"`` to list only experiments that have not ended.

        Returns:
            list[dict]: A list of experiment records.
        """
        result = self.api_handler.list_experiments(
            region=self.region,
            account_id=self.account_id,
            project_id=self.project_id,
            limit=limit,
            offset=offset,
            status=status,
        )
        return result.get("experiments", [])

    def get_experiment(self, experiment_id: str) -> dict:
        """Get a single experiment by ID.

        Args:
            experiment_id: The experiment ID.

        Returns:
            dict: The experiment record.
        """
        return self.api_handler.get_experiment(
            region=self.region,
            account_id=self.account_id,
            project_id=self.project_id,
            experiment_id=experiment_id,
        )

    def get_running_experiments(self) -> list[dict]:
        """Get the experiments currently running for the project, newest first.

        Returns:
            list[dict]: The running experiment records, empty if none.
        """
        return self.list_experiments(status="running")

    def end_experiment(
        self,
        experiment_id: str,
        chosen_branch_id: str,
        acknowledge_active_experiment: bool = False,
    ) -> dict:
        """End an experiment and choose a winning branch.

        The platform redeploys the winning branch to live automatically as
        part of ending the experiment — no separate promotion call is needed.

        Args:
            experiment_id: The experiment ID.
            chosen_branch_id: ID of the branch to keep (control or variant).
            acknowledge_active_experiment: Allow a variant win, which deploys to live,
                while other experiments are running and compare against that version.

        Returns:
            dict: The ended experiment record.
        """
        return self.api_handler.end_experiment(
            region=self.region,
            account_id=self.account_id,
            project_id=self.project_id,
            experiment_id=experiment_id,
            chosen_branch_id=chosen_branch_id,
            acknowledge_active_experiment=acknowledge_active_experiment,
        )

    def update_experiment(
        self,
        experiment_id: str,
        name: str | None = None,
        branch_id: str | None = None,
        traffic_percentage: int | None = None,
    ) -> dict:
        """Update the name and/or traffic split for an experiment.

        Args:
            experiment_id: The experiment ID.
            name: New display name, if renaming.
            branch_id: ID of the variant branch whose traffic share is changing.
                Required together with ``traffic_percentage``.
            traffic_percentage: New percentage of traffic to route to the variant (1-99).

        Returns:
            dict: The updated experiment record.

        Raises:
            ValueError: If only one of ``branch_id`` and ``traffic_percentage`` is given.
        """
        if (branch_id is None) != (traffic_percentage is None):
            raise ValueError("branch_id and traffic_percentage must be given together.")
        return self.api_handler.update_experiment(
            region=self.region,
            account_id=self.account_id,
            project_id=self.project_id,
            experiment_id=experiment_id,
            name=name,
            branch_id=branch_id,
            traffic_percentage=traffic_percentage,
        )

    # ── RTC (Real-Time Configuration) ──
    RTC_ENV_TO_DIR = {
        "sandbox": "draft_and_sandbox",
        "pre-release": "pre_release",
        "live": "live",
    }

    def get_rtc_last_updated(self, env: str) -> Optional[str]:
        """Get the stored lastUpdated for an RTC environment."""
        if not self.rtc_metadata:
            return None
        env_meta = self.rtc_metadata.get(env)
        if not env_meta:
            return None
        return env_meta.get("last_updated")

    def set_rtc_last_updated(self, env: str, last_updated: Optional[str]) -> None:
        """Set the lastUpdated for an RTC environment and save."""
        self._update_rtc_metadata(env, last_updated=last_updated)

    def get_rtc_base(self, env: str) -> tuple[Optional[dict], Optional[dict]]:
        """Get the base copies of schema and data for an environment.

        Returns:
            (base_schema, base_data) or (None, None) if not stored.
        """
        if not self.rtc_metadata:
            return None, None
        env_meta = self.rtc_metadata.get(env)
        if not env_meta:
            return None, None
        return env_meta.get("base_schema"), env_meta.get("base_data")

    def set_rtc_base(
        self,
        env: str,
        schema: Optional[dict] = None,
        variables: Optional[dict] = None,
    ) -> None:
        """Set the base copies for an RTC environment.

        Only updates the fields that are provided (not None).
        """
        self._update_rtc_metadata(env, schema=schema, variables=variables)

    def _update_rtc_metadata(
        self,
        env: str,
        last_updated: Optional[str] = None,
        schema: Optional[dict] = None,
        variables: Optional[dict] = None,
    ) -> None:
        """Update RTC metadata for an environment in a single write."""
        if self.rtc_metadata is None:
            self.rtc_metadata = {}
        if env not in self.rtc_metadata:
            self.rtc_metadata[env] = {}
        if last_updated is not None:
            self.rtc_metadata[env]["last_updated"] = last_updated
        if schema is not None:
            self.rtc_metadata[env]["base_schema"] = schema
        if variables is not None:
            self.rtc_metadata[env]["base_data"] = variables
        self.save_config()

    def _rtc_env_dir(self, env: str) -> str:
        """Get the local directory path for an RTC environment."""
        dir_name = self.RTC_ENV_TO_DIR[env]
        return os.path.join(self.root_path, "real_time_configuration", dir_name)

    def rtc_fetch_config(self, env: str) -> dict:
        """Fetch RTC config for an environment from the API.

        Args:
            env: The environment (sandbox, pre-release, live).

        Returns:
            dict: The RTC config with schema, variables, clientEnv, lastUpdated.
        """
        return AgentStudioInterface.get_rtc_config(
            region=self.region,
            project_id=self.project_id,
            client_env=env,
        )

    def rtc_load_local(
        self,
        env: str,
        schema_only: bool = False,
        data_only: bool = False,
    ) -> dict:
        """Load local RTC files for an environment.

        Args:
            env: The environment to load.
            schema_only: If True, only load schema.
            data_only: If True, only load data.

        Returns:
            dict with 'schema' and 'variables' keys (None if not loaded).

        Raises:
            FileNotFoundError: If required files are missing.
            ValueError: If JSON is invalid.
        """
        env_dir = self._rtc_env_dir(env)
        schema_path = os.path.join(env_dir, "schema.json")
        data_path = os.path.join(env_dir, "data.json")

        schema = None
        variables = None

        if not data_only:
            if not os.path.exists(schema_path):
                raise FileNotFoundError(f"schema.json not found at {schema_path}")
            try:
                with open(schema_path, "r", encoding="utf-8") as f:
                    schema = json.load(f)
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON in {schema_path}: {e}") from e

        if not schema_only:
            if not os.path.exists(data_path):
                raise FileNotFoundError(f"data.json not found at {data_path}")
            try:
                with open(data_path, "r", encoding="utf-8") as f:
                    variables = json.load(f)
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON in {data_path}: {e}") from e

        return {"schema": schema, "variables": variables}

    def check_rtc_drift(self, env: str) -> dict:
        """Check for drift between local and remote RTC config.

        Args:
            env: The environment to check.

        Returns:
            dict with:
                - status: "no_metadata" | "in_sync" | "drifted"
                - remote_config: dict (only when drifted)
                - local_last_updated: str (when metadata exists)
                - remote_last_updated: str (when metadata exists)
        """
        local_last_updated = self.get_rtc_last_updated(env)
        if local_last_updated is None:
            return {"status": "no_metadata"}

        remote_config = self.rtc_fetch_config(env)
        remote_last_updated = remote_config.get("lastUpdated")

        if remote_last_updated == local_last_updated:
            return {
                "status": "in_sync",
                "local_last_updated": local_last_updated,
                "remote_last_updated": remote_last_updated,
            }

        return {
            "status": "drifted",
            "remote_config": remote_config,
            "local_last_updated": local_last_updated,
            "remote_last_updated": remote_last_updated,
        }

    def rtc_pull_env(
        self,
        env: str,
        schema_only: bool = False,
        data_only: bool = False,
    ) -> dict:
        """Pull RTC config for a single environment from the API and write to disk.

        Args:
            env: The environment to pull (sandbox, pre-release, live).
            schema_only: If True, only pull schema.
            data_only: If True, only pull data.

        Returns:
            dict with environment, schema_file, data_file paths.
        """
        config = self.rtc_fetch_config(env)

        env_dir = self._rtc_env_dir(env)
        os.makedirs(env_dir, exist_ok=True)

        schema = config.get("schema") or {}
        variables = config.get("variables") or {}

        schema_path = os.path.join(env_dir, "schema.json")
        data_path = os.path.join(env_dir, "data.json")

        if not data_only:
            utils.write_json_file(schema_path, schema)
        if not schema_only:
            utils.write_json_file(data_path, variables)

        self._update_rtc_metadata(
            env,
            last_updated=config.get("lastUpdated"),
            schema=schema,
            variables=variables,
        )

        result = {"environment": env}
        if not data_only:
            result["schema_file"] = schema_path
        if not schema_only:
            result["data_file"] = data_path
        return result

    def rtc_push_to_api(
        self,
        env: str,
        schema: Optional[dict] = None,
        variables: Optional[dict] = None,
        schema_only: bool = False,
        data_only: bool = False,
    ) -> dict:
        """Push RTC config to the API and update local state.

        Args:
            env: The environment to push to.
            schema: Schema dict to push (None to skip).
            variables: Variables dict to push (None to skip).
            schema_only: If True, only push schema.
            data_only: If True, only push data.

        Returns:
            dict with success status.
        """

        last_response = None
        if schema is not None and not data_only:
            try:
                last_response = AgentStudioInterface.put_rtc_schema(
                    region=self.region,
                    project_id=self.project_id,
                    client_env=env,
                    schema=schema,
                )
            except PlatformAPIError as e:
                return {"success": False, "error": str(e), "step": "schema"}

        if variables is not None and not schema_only:
            try:
                last_response = AgentStudioInterface.patch_rtc_variables(
                    region=self.region,
                    project_id=self.project_id,
                    client_env=env,
                    variables=variables,
                )
            except PlatformAPIError as e:
                if last_response and last_response.get("lastUpdated"):
                    self.set_rtc_last_updated(env, last_response["lastUpdated"])
                return {
                    "success": False,
                    "error": f"Schema pushed but variables failed: {e}",
                    "step": "variables",
                }

        base_schema, base_data = self.get_rtc_base(env)
        self._update_rtc_metadata(
            env,
            last_updated=last_response.get("lastUpdated") if last_response else None,
            schema=schema if schema is not None else base_schema,
            variables=variables if variables is not None else base_data,
        )

        env_dir = self._rtc_env_dir(env)
        os.makedirs(env_dir, exist_ok=True)
        if schema is not None:
            utils.write_json_file(os.path.join(env_dir, "schema.json"), schema)
        if variables is not None:
            utils.write_json_file(os.path.join(env_dir, "data.json"), variables)

        return {
            "success": True,
            "environment": env,
            "schema_file": os.path.join(env_dir, "schema.json"),
            "data_file": os.path.join(env_dir, "data.json"),
        }

    def rtc_diff_env(self, env: str) -> dict:
        """Compare local RTC files against remote for one environment.

        Args:
            env: The environment to diff.

        Returns:
            dict with environment, schema changes, data changes.
        """
        env_dir = self._rtc_env_dir(env)
        schema_path = os.path.join(env_dir, "schema.json")
        data_path = os.path.join(env_dir, "data.json")

        if not os.path.exists(schema_path) and not os.path.exists(data_path):
            return {"environment": env, "status": "no_local_files"}

        remote_config = self.rtc_fetch_config(env)
        env_diff: dict = {"environment": env, "schema": [], "data": []}

        if os.path.exists(schema_path):
            with open(schema_path, "r", encoding="utf-8") as f:
                local_schema = json.load(f)
            remote_schema = remote_config.get("schema") or {}
            env_diff["schema"] = utils.diff_dicts(local_schema, remote_schema)

        if os.path.exists(data_path):
            with open(data_path, "r", encoding="utf-8") as f:
                local_data = json.load(f)
            remote_data = remote_config.get("variables") or {}
            env_diff["data"] = utils.diff_dicts(local_data, remote_data)

        return env_diff

    def rtc_validate_env(self, env: str) -> dict:
        """Validate local RTC data against its schema for one environment.

        Args:
            env: The environment to validate.

        Returns:
            dict with environment, valid status, and any errors.
        """
        env_dir = self._rtc_env_dir(env)
        schema_path = os.path.join(env_dir, "schema.json")
        data_path = os.path.join(env_dir, "data.json")

        if not os.path.exists(schema_path) or not os.path.exists(data_path):
            return {"environment": env, "status": "skipped"}

        try:
            with open(schema_path, "r", encoding="utf-8") as f:
                schema = json.load(f)
            with open(data_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            return {"environment": env, "valid": False, "errors": [f"Invalid JSON: {e}"]}

        validation_errors = self.validate_rtc_data(schema, data)
        if validation_errors:
            return {"environment": env, "valid": False, "errors": validation_errors}
        return {"environment": env, "valid": True}

    @staticmethod
    def validate_rtc_data(schema: dict, data: dict) -> list[str]:
        """Validate RTC data against its schema using JSON Schema Draft 7.

        Returns:
            List of validation error messages, empty if valid.
        """
        import jsonschema

        if not schema:
            return []

        try:
            jsonschema.Draft7Validator.check_schema(schema)
        except (jsonschema.SchemaError, jsonschema.exceptions.UnknownType) as e:
            return [f"Invalid schema: {e}"]

        try:
            validator = jsonschema.Draft7Validator(schema)
            errors = sorted(
                validator.iter_errors(data),
                key=lambda e: [str(p) for p in e.absolute_path],
            )
            return [
                f"{'.'.join(str(p) for p in e.absolute_path) or '(root)'}: {e.message}"
                for e in errors
            ]
        except (jsonschema.SchemaError, jsonschema.exceptions.UnknownType) as e:
            return [f"Invalid schema: {e}"]

    def list_secrets(self, project_only: bool = False) -> list[dict]:
        """List account secret metadata, optionally filtering to this project's access."""
        secrets = AgentStudioInterface.get_secrets(self.region, self.account_id)
        if project_only:
            return [
                secret
                for secret in secrets
                if self.project_id in (secret.get("access_config") or [])
            ]
        return secrets

    def get_secret_metadata(self, name: str) -> Optional[dict]:
        """Find a secret in the metadata list without requesting its value."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("A nonempty secret name is required.")
        return next(
            (secret for secret in self.list_secrets() if secret.get("display_name") == name), None
        )

    @staticmethod
    def resolve_secret_type(
        existing: Optional[dict], value_type: Optional[str], delete_keys: Optional[list[str]]
    ) -> str:
        """Resolve the requested type and check whether individual keys can be deleted."""
        stored_type = existing["value_type"] if existing is not None else None
        if value_type is None:
            value_type = stored_type or "single"
        if value_type not in ("single", "key-value"):
            raise ValueError("Secret type must be single or key-value.")
        if delete_keys:
            if stored_type is not None and value_type != stored_type:
                raise ValueError("--delete-key cannot be used when changing secret type.")
            if stored_type != "key-value":
                raise ValueError("--delete-key requires an existing key-value secret.")
        return value_type

    def set_secret(
        self,
        name: str,
        value: Optional[str | dict[str, Optional[str]]] = None,
        *,
        description: Optional[str] = None,
        value_type: Optional[str] = None,
        projects: Optional[list[str]] = None,
        no_projects: bool = False,
        grant: Optional[list[str]] = None,
        revoke: Optional[list[str]] = None,
        delete_keys: Optional[list[str]] = None,
    ) -> dict:
        """Save an account secret immediately, preserving omitted value and metadata.

        Changing type replaces the entire value. Updates that keep the key-value
        type preserve omitted keys and accept None to delete a key.
        """
        update = self.prepare_secret_update(
            name,
            self.get_secret_metadata(name),
            description=description,
            value_type=value_type,
            projects=projects,
            no_projects=no_projects,
            grant=grant,
            revoke=revoke,
            delete_keys=delete_keys,
        )
        return self.save_secret_update(update, value)

    def get_account_projects(self) -> dict[str, str]:
        """Return visible project names keyed by their IDs."""
        return AgentStudioInterface.get_projects(self.region, self.account_id)

    def prepare_secret_update(
        self,
        name: str,
        existing: Optional[dict],
        *,
        description: Optional[str] = None,
        value_type: Optional[str] = None,
        projects: Optional[list[str]] = None,
        no_projects: bool = False,
        grant: Optional[list[str]] = None,
        revoke: Optional[list[str]] = None,
        delete_keys: Optional[list[str]] = None,
        account_projects: Optional[dict[str, str]] = None,
    ) -> SecretUpdate:
        """Validate metadata edits and resolve the access list before collecting values."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("A nonempty secret name is required.")
        for project_ids in (projects, grant, revoke):
            if project_ids is not None and (
                not isinstance(project_ids, list)
                or not all(isinstance(project, str) and project.strip() for project in project_ids)
            ):
                raise ValueError("Project IDs must be a list of nonempty strings.")
        if description is not None and not isinstance(description, str):
            raise ValueError("Secret descriptions must be strings.")
        if (projects is not None and no_projects) or (
            (projects is not None or no_projects) and (grant or revoke)
        ):
            raise ValueError("Choose project replacement, --no-projects, or --grant/--revoke.")
        if set(grant or []) & set(revoke or []):
            raise ValueError("The same project cannot be both granted and revoked.")
        if not existing and (grant or revoke):
            raise ValueError("--grant and --revoke require an existing secret.")
        if delete_keys is not None and (
            not isinstance(delete_keys, list)
            or not all(isinstance(key, str) and key for key in delete_keys)
        ):
            raise ValueError("Keys to delete must be a list of nonempty strings.")

        value_type = self.resolve_secret_type(existing, value_type, delete_keys)
        access = list(existing.get("access_config") or []) if existing else [self.project_id]
        # Allow revoking stale IDs that are still on the secret's access list.
        requested_projects = set(projects or []) | set(grant or [])
        requested_projects.update(project for project in (revoke or []) if project not in access)
        if requested_projects:
            if account_projects is None:
                account_projects = self.get_account_projects()
            unknown_projects = requested_projects.difference(account_projects)
            if unknown_projects:
                raise ValueError(
                    "Project IDs not found or not visible in this account: "
                    + ", ".join(sorted(unknown_projects))
                )
        if projects is not None:
            access = projects
        elif no_projects:
            access = []
        else:
            access = [project for project in access if project not in (revoke or [])]
            access.extend(grant or [])
        if not all(isinstance(project, str) and project.strip() for project in access):
            raise ValueError("Project IDs must be nonempty strings.")
        return SecretUpdate(
            name=name,
            existing=existing,
            value_type=value_type,
            description=description,
            access=list(dict.fromkeys(access)),
            access_requested=projects is not None or no_projects or bool(grant or revoke),
            delete_keys=delete_keys or [],
        )

    def save_secret_update(
        self, update: SecretUpdate, value: Optional[str | dict[str, Optional[str]]]
    ) -> dict:
        """Validate the supplied value and apply the prepared edits."""
        existing = update.existing
        delete_keys = update.delete_keys
        if value is None and update.type_changed:
            raise ValueError("Changing secret type requires a complete replacement value.")
        if value is None and existing is None:
            raise ValueError("A value is required to create a secret.")
        if value is not None:
            if update.value_type == "key-value":
                if (
                    not isinstance(value, dict)
                    or not value
                    or not all(
                        isinstance(key, str)
                        and key
                        and (isinstance(item, str) or (update.patches_keys and item is None))
                        for key, item in value.items()
                    )
                ):
                    raise ValueError(
                        "Key-value input requires a nonempty object with nonempty keys and string "
                        "values. Use null only to delete keys when updating a key-value secret."
                    )
            elif not isinstance(value, str) or not value:
                raise ValueError("A single-value secret requires a nonempty string.")

        if update.patches_keys and (value is not None or delete_keys):
            changes = dict(value or {})
            if set(changes) & set(delete_keys or []):
                raise ValueError("A key cannot be supplied in both the value and --delete-key.")
            update.validate_remaining_keys(changes)
            changes.update(dict.fromkeys(delete_keys or []))
            body = {"display_name": update.name, "secret_value": changes}
            if update.description is not None:
                body["description"] = update.description
            if update.access_requested:
                body["access_config"] = update.access
            return AgentStudioInterface.patch_secret(self.region, self.account_id, body)

        body = {
            "display_name": update.name,
            "description": update.description
            if update.description is not None
            else ((existing or {}).get("description") or ""),
            "value_type": update.value_type,
            "access_config": update.access,
        }
        if value is not None:
            body["secret_value"] = value
        return AgentStudioInterface.set_secret(
            self.region, self.account_id, body, create=existing is None
        )

    def delete_secrets(self, names: list[str]) -> None:
        """Request deletion of the named account secrets in one batch."""
        if (
            not isinstance(names, list)
            or not names
            or not all(isinstance(name, str) and name.strip() for name in names)
        ):
            raise ValueError("At least one nonempty secret name is required.")
        unique_names = list(dict.fromkeys(names))
        AgentStudioInterface.delete_secrets(self.region, self.account_id, unique_names)

    def get_custom_metrics(self) -> list[dict]:
        """List all custom metrics for the project.

        Returns:
            list[dict]: List of custom metric records.
        """
        return AgentStudioInterface.get_custom_metrics(
            self.region, self.account_id, self.project_id
        )

    def export_custom_metrics(self) -> dict:
        """Export all custom metrics as a YAML-parsed dict.

        Returns:
            dict: Mapping of metric name to metric definition.
        """
        return AgentStudioInterface.export_custom_metrics(
            self.region, self.account_id, self.project_id
        )

    def get_available_metrics(self) -> dict:
        """List every metric the project can query, built-in metrics included.

        Returns:
            dict: ``{"metrics": [...], "total": n}`` from the Data API.
        """
        return AgentStudioInterface.get_available_metrics(self.region, project_id=self.project_id)

    def query_metric(
        self,
        metric: str,
        aggs: Optional[list[str]] = None,
        *,
        from_dt: Optional[str] = None,
        to_dt: Optional[str] = None,
        interval: Optional[str] = None,
        timezone: Optional[str] = None,
        group_by: Optional[list[str]] = None,
        channel: Optional[list[str]] = None,
        client_env: Optional[list[str]] = None,
        deployment_id: Optional[list[str]] = None,
        variant_id: Optional[list[str]] = None,
        filters: Optional[list[dict]] = None,
        match_any: bool = False,
        having: Optional[list[dict]] = None,
        sort: Optional[dict] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict:
        """Aggregate one metric over a window for this project.

        Args:
            metric: Metric name from :meth:`get_available_metrics` (case-insensitive).
            aggs: Aggregations to compute; defaults to ``avg`` and ``conversation_count``.
            from_dt: Inclusive start, ``YYYY-MM-DD`` or an ISO 8601 datetime.
            to_dt: Exclusive end. A bare date includes the whole of that day.
            interval: Time bucket (``hourly``, ``daily``, ``weekly``, ``monthly``), or
                ``None`` for one total. Weekly and monthly buckets are whole
                weeks (from Monday, UTC) and months, so the window is widened
                to the bucket boundaries.
            timezone: IANA timezone for hourly and daily buckets. ``from_dt``
                and ``to_dt`` with no offset are read in it for hourly, daily and
                unbucketed queries; weekly and monthly bounds stay UTC.
            group_by: Dimensions to group by.
            channel: Restrict to these channels.
            client_env: Restrict to these environments.
            deployment_id: Restrict to these deployment IDs.
            variant_id: Restrict to these variant IDs.
            filters: Conversation filters, each ``{"metric", "op", "value"}``.
            match_any: Match conversations that satisfy any filter instead of all.
            having: Bucket thresholds, each ``{"field", "op", "value"}``.
            sort: Secondary sort, ``{"field", "order"}``.
            limit: Rows per page, 1 to 100.
            offset: Rows to skip, up to 1000.

        Returns:
            dict: Columns, rows and paging from the Data API, plus ``window``
            (``{"from_datetime", "to_datetime"}``) when the window was widened.

        Raises:
            ValueError: If any argument is outside what the Data API accepts.
        """
        window_from, window_to, widened = _bucket_window(from_dt, to_dt, interval, timezone)
        result = self._query_metric(
            metric,
            aggs,
            from_dt=window_from,
            to_dt=window_to,
            interval=interval,
            timezone=timezone,
            group_by=group_by,
            channel=channel,
            client_env=client_env,
            deployment_id=deployment_id,
            variant_id=variant_id,
            filters=filters,
            match_any=match_any,
            having=having,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        if widened:
            result = {**result, "window": {"from_datetime": window_from, "to_datetime": window_to}}
        return result

    def _query_metric(self, metric: str, aggs: Optional[list[str]], **query: Any) -> dict:
        """Validate one metric query, scope it to this project and send it."""
        body = _build_metric_query(metric, aggs, **query)
        return AgentStudioInterface.query_metric(
            self.region, body={**body, "project_id": self.project_id}
        )

    def get_poly_score(
        self,
        *,
        from_dt: Optional[str] = None,
        to_dt: Optional[str] = None,
        interval: Optional[str] = "daily",
        timezone: Optional[str] = None,
        group_by: Optional[list[str]] = None,
        channel: Optional[list[str]] = None,
        client_env: Optional[list[str]] = None,
        limit: int = 20,
        offset: int = 0,
        version: str = "v2",
    ) -> dict:
        """Poly Score for this project: an overall summary plus a bucketed table.

        Reads Poly Score (1-5), the score new conversations get (``v2`` in the
        Data API). Pass ``version="v1"`` for the previous Poly Score (0-10) on
        older conversations.

        The summary comes from its own unbucketed, ungrouped query, so it covers
        the whole window whatever ``limit`` and ``offset`` leave in the table.
        For weekly and monthly buckets both queries use the window widened to
        whole buckets, as in :meth:`query_metric`.
        With neither bound given, the window is the last
        ``POLY_SCORE_DEFAULT_DAYS`` days.

        Args:
            from_dt: Inclusive start, as for :meth:`query_metric`.
            to_dt: Exclusive end, as for :meth:`query_metric`.
            interval: Time bucket for the table; defaults to ``daily``.
            timezone: IANA timezone for hourly and daily buckets. Bounds with
                no offset are read in it, for the summary as well as the table,
                except for weekly and monthly buckets, whose bounds stay UTC.
            group_by: Dimensions to group the table by.
            channel: Restrict to these channels.
            client_env: Restrict to these environments.
            limit: Table rows per page.
            offset: Table rows to skip.
            version: Poly Score version, ``v2`` or ``v1``.

        Returns:
            dict: The bucketed table (``columns``, ``rows``, ``limit``, ``offset``) plus
            ``summary``: ``{"version", "scale", "average", "conversations",
            "from_datetime", "to_datetime"}``, and ``window`` when the window was widened.

        Raises:
            ValueError: If any argument is outside what the Data API accepts.
        """
        if version not in POLY_SCORE_VERSIONS:
            raise ValueError(
                f"Poly Score version must be one of: {', '.join(POLY_SCORE_VERSIONS)}. "
                f"Got {version!r}."
            )
        score = POLY_SCORE_VERSIONS[version]
        default_end = None
        if from_dt is None and to_dt is None:
            now = datetime.now(UTC).replace(microsecond=0)
            from_dt = (now - timedelta(days=POLY_SCORE_DEFAULT_DAYS)).isoformat()
            default_end = now.isoformat()
        # Widen here, not only in the table query, so the summary and the
        # table always cover the same window.
        from_dt, to_dt, widened = _bucket_window(from_dt, to_dt, interval, timezone)
        to_dt = to_dt or default_end
        cohort = {
            "from_dt": from_dt,
            "to_dt": to_dt,
            "channel": channel,
            "client_env": client_env,
        }
        aggs = ["avg", "conversation_count"]

        overall = self._query_metric(score["metric"], aggs, limit=1, **cohort)
        columns = overall.get("columns") or []
        rows = overall.get("rows") or []
        summary: dict[str, Any] = {
            "version": version,
            "scale": score["scale"],
            "average": None,
            "conversations": 0,
            "from_datetime": from_dt,
            "to_datetime": to_dt,
        }
        if rows:
            row = dict(zip(columns, rows[0]))
            average = row.get("avg")
            summary["average"] = round(float(average), 2) if average is not None else None
            summary["conversations"] = int(row.get("conversation_count") or 0)

        table = self._query_metric(
            score["metric"],
            aggs,
            interval=interval,
            timezone=timezone,
            group_by=group_by,
            limit=limit,
            offset=offset,
            **cohort,
        )
        result = {**table, "summary": summary}
        if widened:
            result["window"] = {"from_datetime": from_dt, "to_datetime": to_dt}
        return result

    def search_conversations(
        self,
        *,
        from_dt: Optional[str] = None,
        to_dt: Optional[str] = None,
        filters: Optional[list[dict]] = None,
        match_any: bool = False,
        channel: Optional[list[str]] = None,
        client_env: Optional[list[str]] = None,
        fields: Optional[list[str]] = None,
        sort: Optional[dict] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict:
        """Search this project's conversations by metric values, cohort and window.

        Args:
            from_dt: Inclusive lower bound on start time, ``YYYY-MM-DD`` or ISO 8601.
            to_dt: Exclusive upper bound. A bare date includes the whole of that day.
            filters: Conversation filters, each ``{"metric", "op", "value"}``. The
                metric may also be ``conversation_id`` or ``CUSTOM_SCORE_<id>``.
            match_any: Match conversations that satisfy any filter instead of all.
            channel: Restrict to these channels.
            client_env: Restrict to these environments.
            fields: Metric keys to include per conversation; ``None`` returns all.
            sort: ``{"field", "order"}``; field is ``started_at``, ``duration`` or
                ``conversation_id``.
            limit: Conversations per page, 1 to 100.
            offset: Conversations to skip, up to 1000.

        Returns:
            dict: ``{"conversations": [...], "total", "limit", "offset"}`` from the Data API.

        Raises:
            ValueError: If any argument is outside what the Data API accepts.
        """
        _check_choices("Channel", channel, DATA_CHANNELS)
        _check_choices("Environment", client_env, DATA_CLIENT_ENVS)
        _check_paging(limit, offset)
        body: dict[str, Any] = {"project_id": self.project_id, "limit": limit, "offset": offset}
        optional = {
            "from": _window_bound(from_dt, None) if from_dt else None,
            "to": _window_bound(to_dt, None, exclusive_end=True) if to_dt else None,
            "filters": _check_filters(filters, DATA_CONVERSATION_FILTER_OPS) or None,
            "filter_operator": "or" if match_any else None,
            "channel": list(channel) if channel else None,
            "client_env": list(client_env) if client_env else None,
            "fields": list(fields) if fields else None,
            "sort": _check_sort(sort, DATA_CONVERSATION_SORT_FIELDS),
        }
        body.update({k: v for k, v in optional.items() if v is not None})
        return AgentStudioInterface.search_conversations(self.region, body=body)

    def search_transcripts(
        self,
        query: str,
        *,
        from_dt: Optional[str] = None,
        to_dt: Optional[str] = None,
        context_turns: int = 1,
        limit: int = 20,
        offset: int = 0,
    ) -> dict:
        """Search this project's transcripts for a phrase.

        The project id is always sent: Personal Access Tokens need it on this
        route, and account keys accept it as a scope.

        Args:
            query: Phrase to search for, 3 to 300 characters.
            from_dt: Inclusive lower bound on start time.
            to_dt: Exclusive upper bound. A bare date includes the whole of that day.
            context_turns: Turns of context on each side of a match, 0 to 3.
            limit: Conversations per page, 1 to 100.
            offset: Conversations to skip, up to 1000.

        Returns:
            dict: ``{"results": [...], "total", "limit", "offset"}`` from the Data API.

        Raises:
            ValueError: If any argument is outside what the Data API accepts.
        """
        phrase = (query or "").strip()
        if not DATA_TRANSCRIPT_QUERY_MIN_CHARS <= len(phrase) <= DATA_TRANSCRIPT_QUERY_MAX_CHARS:
            raise ValueError(
                "The search phrase must be "
                f"{DATA_TRANSCRIPT_QUERY_MIN_CHARS} to {DATA_TRANSCRIPT_QUERY_MAX_CHARS} characters."
            )
        if not 0 <= context_turns <= DATA_TRANSCRIPT_MAX_CONTEXT_TURNS:
            raise ValueError(
                f"Context turns must be between 0 and {DATA_TRANSCRIPT_MAX_CONTEXT_TURNS}. "
                f"Got {context_turns}."
            )
        _check_paging(limit, offset)
        params: dict[str, Any] = {
            "q": phrase,
            "project_id": self.project_id,
            "context_turns": context_turns,
            "limit": limit,
            "offset": offset,
        }
        if from_dt:
            params["from"] = _window_bound(from_dt, None)
        if to_dt:
            params["to"] = _window_bound(to_dt, None, exclusive_end=True)
        return AgentStudioInterface.search_transcripts(self.region, params=params)

    def get_transcript(self, conversation_id: str) -> dict:
        """Fetch one conversation's transcript, scoped to this project.

        Args:
            conversation_id: The conversation ID.

        Returns:
            dict: ``{"conversation_id", "project_id", "turns": [...], "total_turns"}``.

        Raises:
            ValueError: If the conversation id is empty.
        """
        if not conversation_id or not conversation_id.strip():
            raise ValueError("A conversation ID is required.")
        return AgentStudioInterface.get_transcript(
            self.region, conversation_id=conversation_id.strip(), project_id=self.project_id
        )

    def create_custom_metric(self, data: dict) -> dict:
        """Validate and create a new custom metric.

        Validates that ``expected_values`` is only set for string-type metrics,
        then creates the metric. Works around a server bug where the ``api``
        flag is ignored on create by issuing a follow-up update when ``api``
        is ``True``.

        Args:
            data: Metric payload — name, type, description, expected_values, api.

        Returns:
            dict: The created metric record.

        Raises:
            ValueError: If expected_values is set for a non-string metric.
        """
        if data.get("expected_values") and data.get("type") != "string":
            raise ValueError("--expected-values is only valid for string metrics.")

        result = AgentStudioInterface.create_custom_metric(
            self.region, self.account_id, self.project_id, data
        )

        if data.get("api"):
            result = AgentStudioInterface.set_custom_metric_api_flag(
                self.region, self.account_id, self.project_id, data["name"], True
            )

        return result

    def update_custom_metric(self, metric_name: str, data: dict) -> dict:
        """Validate and update an existing custom metric.

        Validates that ``expected_values`` is only set for string-type metrics
        by fetching the metric's current type when ``expected_values`` is present.

        Args:
            metric_name: Name of the metric to update.
            data: Fields to update — description, expected_values, active, api.

        Returns:
            dict: The updated metric record.

        Raises:
            ValueError: If expected_values is set for a non-string metric.
        """
        if data.get("expected_values") is not None:
            metrics = AgentStudioInterface.get_custom_metrics(
                self.region, self.account_id, self.project_id
            )
            metric = next((m for m in metrics if m.get("name") == metric_name), None)
            if metric and metric.get("type") != "string":
                raise ValueError("--expected-values is only valid for string metrics.")

        return AgentStudioInterface.update_custom_metric(
            self.region, self.account_id, self.project_id, metric_name, data
        )

    def import_metrics_from_file(self, file_path: str, dry_run: bool = False) -> dict:
        """Read a YAML file and import its metrics, or preview the import.

        Args:
            file_path: Path to the YAML file with metric definitions.
            dry_run: If True, return a preview without applying changes.

        Returns:
            dict: In dry-run mode, a preview dict with ``would_create``,
            ``would_skip``, and ``remote_only``. Otherwise, the import result
            with ``metadata.created`` and ``metadata.ignored``.

        Raises:
            FileNotFoundError: If the file does not exist.
            ValueError: If the file contains invalid YAML.
        """
        from ruamel.yaml import YAML, YAMLError

        if not os.path.exists(file_path):
            raise FileNotFoundError(f"File not found: {file_path}")

        with open(file_path) as f:
            yaml_content = f.read()

        try:
            ry = YAML()
            local_metrics = ry.load(yaml_content) or {}
        except YAMLError as e:
            raise ValueError(f"Invalid YAML: {e}") from e

        local_names = set(local_metrics.keys())

        return AgentStudioInterface.import_metrics_from_file(
            self.region, self.account_id, self.project_id, yaml_content, local_names, dry_run
        )

    def get_branch_history(self, branch_id: str) -> list[dict[str, Any]]:
        """Get the history of a branch.

        Args:
            branch_id (str): The ID of the branch to get history for.

        Returns:
            list[dict[str, Any]]: A list of commit history entries for the branch.
        """
        return self.api_handler.get_branch_history(branch_id)

    def rename_branch(self, new_branch_name: str) -> bool:
        """Rename the current branch.

        Args:
            new_branch_name (str): The new name for the current branch.

        Returns:
            bool: True if the rename was successful, False otherwise.
        """
        if not new_branch_name:
            raise ValueError("New branch name must be provided.")

        if self.branch_id == "main":
            raise ValueError("Renaming 'main' branch is not supported.")

        branches = self.api_handler.get_branches()

        if new_branch_name in branches:
            raise ValueError(f"Branch {new_branch_name} already exists.")

        success = self.api_handler.rename_branch(new_branch_name=new_branch_name)
        if success:
            self.branch_names[self.branch_id] = new_branch_name
            self._save_branch_names()
        return success

    def list_archived_branches(self) -> list[dict[str, Any]]:
        """List soft-deleted (archived) branches for the project.

        Returns:
            list[dict[str, Any]]: A list of archived branch entries.
        """
        return self.api_handler.list_archived_branches()

    def restore_branch(self, branch_id: str) -> bool:
        """Restore a soft-deleted branch from the archive.

        Identified by id rather than name because archived names are not unique —
        the same branch name can be archived repeatedly. Use
        ``list_archived_branches`` to find the id.

        Args:
            branch_id (str): The branch id of the archived branch to restore.

        Returns:
            bool: True if the branch was restored successfully, False otherwise.
        """
        if not branch_id:
            raise ValueError("Branch id must be provided.")

        archived = self.api_handler.list_archived_branches()
        if not any(branch.get("branchId") == branch_id for branch in archived):
            raise ValueError(
                f"Branch '{branch_id}' not found in archive. "
                "Use 'poly branch list --archived' to see available branches."
            )

        return self.api_handler.restore_branch(branch_id)

    def tag_branch(self, branch_name: str = None) -> bool:
        """Tag the current branch with a new tag.

        Args:
            branch_name (str): The name of the branch to tag. If None, tags the current branch.
        Returns:
            bool: True if the tagging was successful, False otherwise.
        """
        branches = self.api_handler.get_branches()
        if branch_name is None:
            branch_id = self.branch_id
            branch_name = next(
                (name for name, meta in branches.items() if meta["branchId"] == branch_id), None
            )
            if branch_name is None:
                raise ValueError(f"Current branch ID {branch_id} does not exist.")
        else:
            if branch_name not in branches:
                raise ValueError(f"Branch {branch_name} does not exist.")
            branch_id = branches[branch_name]["branchId"]

        if branch_id == "main":
            raise ValueError("Tagging 'main' branch is not supported.")

        success = self.api_handler.tag_branch(branch_id)
        return success

    def untag_branch(self, branch_name: str = None) -> bool:
        """Remove a tag from a branch.

        Args:
            branch_name (str): The name of the branch to untag. If None, untags the current branch.
        Returns:
            bool: True if the untagging was successful, False otherwise.
        """
        branches = self.api_handler.get_branches()
        if branch_name is None:
            branch_id = self.branch_id
            branch_name = next(
                (name for name, meta in branches.items() if meta["branchId"] == branch_id), None
            )
            if branch_name is None:
                raise ValueError(f"Current branch ID {branch_id} does not exist.")
        else:
            if branch_name not in branches:
                raise ValueError(f"Branch {branch_name} does not exist.")
            branch_id = branches[branch_name]["branchId"]

        if branch_id == "main":
            raise ValueError("Untagging 'main' branch is not supported.")

        success = self.api_handler.untag_branch(branch_id)
        return success

    def get_project_info(self) -> dict[str, Any]:
        """Get basic information about the project from the API.

        Returns:
            dict[str, Any]: A dictionary containing project information.
        """
        return self.api_handler.get_project(self.region, self.account_id, self.project_id)

    @property
    def deployment_mode(self) -> DeploymentMode:
        """Get the deployment mode for the project.

        Mirrors the platform: template-engine children are always simple, other
        projects get sub-branches once simplified deployments are on. The stored
        `config.deployment_mode` is no longer used.
        """
        if self._deployment_mode is None:
            if self.get_project_info().get("parent_template_ref_id"):
                deployment_mode = DeploymentMode.SIMPLE
            elif self.using_simplified_deployments:
                deployment_mode = DeploymentMode.RELEASES_BRANCHES
            else:
                deployment_mode = DeploymentMode.RELEASES
            self._deployment_mode = deployment_mode
        return self._deployment_mode

    @cached_property
    def using_simplified_deployments(self) -> bool:
        """Check if the project is using simplified deployments.

        Requires both the rollout flag and convergence.
        """
        flag_enabled = self.api_handler.feature_flag_enabled(
            key="deployment-simplification",
            region=self.region,
            project_id=self.project_id,
            account_id=self.account_id,
            default=False,
        )
        if not flag_enabled:
            return False

        return self._has_converged()

    def _has_converged(self) -> bool:
        """Whether main and live hold the same version.

        main's version is the newest deployment across live and sandbox: it has
        no environment of its own.
        """
        live_deployments = self._active_deployments("live")
        sandbox_deployments = self._active_deployments("sandbox")

        # Tagging a branch deploys it to sandbox, which is only possible under
        # simplified deployments — so a tagged sandbox deployment settles the
        # question on its own. It also holds a branch's version rather than
        # main's, which the comparison below would read as diverged.
        if any(self._tag_of(deployment) for deployment in sandbox_deployments):
            return True

        live_head = self._newest(live_deployments)
        main_head = self._newest(live_deployments + sandbox_deployments)

        # Nothing deployed at all: no live content to regress.
        if live_head is None and main_head is None:
            return True

        if live_head is None or main_head is None:
            return False

        # Past that, a usable hash on both sides is what makes equality provable.
        # Draft deploys record an empty hash, and treating two unknowns as equal
        # would report converged when it cannot be known.
        live_hash = live_head.get("version_hash")
        main_hash = main_head.get("version_hash")
        if not live_hash or not main_hash:
            return False

        return live_hash == main_hash

    def _active_deployments(self, client_env: str) -> list[dict[str, Any]]:
        """Deployments for an environment, excluding deleted ones."""
        deployments = self.api_handler.get_deployments(
            self.region, self.account_id, self.project_id, client_env=client_env
        )
        return [d for d in (deployments or []) if not d.get("deleted", False)]

    @staticmethod
    def _tag_of(deployment: dict[str, Any]) -> Optional[str]:
        """The tag a deployment was made under, if any.

        Only the tag that deploys to sandbox appears here; the other deploys to
        pre-release, which convergence does not read.
        """
        return (deployment.get("deployment_metadata") or {}).get("tag")

    @staticmethod
    def _newest(deployments: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
        """The most recently created deployment, by date rather than list order."""

        def created_at(deployment: dict[str, Any]) -> datetime:
            return datetime.strptime(deployment["created_at"], "%a, %d %b %Y %H:%M:%S %Z")

        return max(deployments, key=created_at, default=None)

    def refresh_library(self, force_refresh: bool = False) -> Library:
        """Load the library for the current region.

        The library will be refreshed if:
        - No library has been loaded
        - The force_refresh flag is set to True
        - The library was last refreshed more than a day ago

        Args:
            force_refresh (bool): Whether to force a refresh of the library.

        Returns:
            Library: The refreshed library object.
        """
        if not self.library or force_refresh or self.library.is_stale:
            try:
                library = Library.load_library_from_api(self.region, self.api_handler)
                self.library = library
            except Exception as e:
                if not force_refresh:
                    logger.warning(f"Failed to refresh library: {e}")
                else:
                    raise
        return self.library
