"""Client for the Dialog Studio Platform API

Copyright PolyAI Limited
"""

import io
import json
import logging
import os
import re
import time
import typing as ty
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from urllib.parse import quote

from ruamel.yaml import YAML

from poly.constants import DEFAULT_VOICE_ID_FALLBACK, DEFAULT_VOICE_IDS
from poly.handlers.utils import camel_to_snake_keys
from poly.utils import raise_if_no_credentials, retrieve_api_key
from poly.utils.credentials import refused_key_hint
from poly.utils.request_context import source_headers

if ty.TYPE_CHECKING:
    import requests

logger = logging.getLogger(__name__)
ACCOUNTS_URL = "/adk/v1/accounts"
SECRETS_URL = "/adk/v1/accounts/{account_id}/secrets"
# One fixed Dialog-RSN-1 turn on a given key, streamed back as server-sent events.
REALTIME_PROBE_URL = "/jupiter/v2/accounts/{account_id}/developer-home/realtime-probe"
# The server gives the turn 20 seconds; this leaves room for the round trip.
REALTIME_PROBE_TIMEOUT_SECONDS = 25
REALTIME_PROBE_CONNECT_TIMEOUT_SECONDS = 10
# The error codes the probe sends. Anything else is reported as model_error.
REALTIME_PROBE_ERROR_CODES = ("invalid_key", "timeout", "unavailable", "model_error")
PROJECTS_URL = "/adk/v1/accounts/{account_id}/projects"
PROJECT_URL = "/adk/v1/accounts/{account_id}/projects/{project_id}"
DEPLOYMENTS_URL = "/adk/v1/accounts/{account_id}/projects/{project_id}/deployments"
ACTIVE_DEPLOYMENTS_URL = "/adk/v1/accounts/{account_id}/projects/{project_id}/deployments/active"
CHAT_URL = "/adk/v1/accounts/{account_id}/projects/{project_id}/chat"
CHAT_CONVERSATION_URL = "/adk/v1/accounts/{account_id}/projects/{project_id}/chat/{conversation_id}"
DRAFT_CHAT_URL = "/adk/v1/accounts/{account_id}/projects/{project_id}/draft/chat"
DRAFT_CHAT_CONVERSATION_URL = (
    "/adk/v1/accounts/{account_id}/projects/{project_id}/draft/chat/{conversation_id}"
)
CHAT_END_URL = "/adk/v1/accounts/{account_id}/projects/{project_id}/chat/{conversation_id}/end"
# Experiments endpoints return camelCase keys, unlike the rest of the ADK v1 API, so their
# responses are passed through camel_to_snake_keys.
EXPERIMENTS_URL = "/adk/v1/accounts/{account_id}/projects/{project_id}/experiments"
EXPERIMENT_URL = "/adk/v1/accounts/{account_id}/projects/{project_id}/experiments/{experiment_id}"
EXPERIMENT_END_URL = (
    "/adk/v1/accounts/{account_id}/projects/{project_id}/experiments/{experiment_id}/end"
)
CUSTOM_METRICS_URL = "/adk/v1/accounts/{account_id}/projects/{project_id}/custom-metrics"
CUSTOM_METRIC_URL = (
    "/adk/v1/accounts/{account_id}/projects/{project_id}/custom-metrics/{metric_name}"
)
CUSTOM_METRICS_EXPORT_URL = (
    "/adk/v1/accounts/{account_id}/projects/{project_id}/custom-metrics/export"
)
CUSTOM_METRICS_IMPORT_URL = (
    "/adk/v1/accounts/{account_id}/projects/{project_id}/custom-metrics/import"
)
# These use public APIs not /adk endpoints
PROMOTE_URL = "/v1/agents/{project_id}/deployments/{deployment_id}/promote"
ROLLBACK_URL = "/v1/agents/{project_id}/deployments/{deployment_id}/rollback"
CONVERSATIONS_URL = "/v1/agents/{project_id}/conversations"
CONVERSATION_URL = "/v1/agents/{project_id}/conversations/{conversation_id}"
CONVERSATION_AUDIO_URL = "/v1/agents/{project_id}/conversations/{conversation_id}/audio"
AUDIO_CACHE_URL = "/v1/agents/{project_id}/audio-cache"
AUDIO_CACHE_ENTRY_URL = "/v1/agents/{project_id}/audio-cache/{entry_id}"
AUDIO_CACHE_FILE_URL = "/v1/agents/{project_id}/audio-cache/{entry_id}/file"
AUDIO_CACHE_DETAILS_URL = "/v1/agents/{project_id}/audio-cache/{entry_id}/details"
AUDIO_CACHE_SYNTHESIZE_URL = "/v1/agents/{project_id}/audio-cache/{entry_id}/synthesize"
AUDIO_CACHE_BULK_DELETE_URL = "/v1/agents/{project_id}/audio-cache/bulk-delete"
LIST_AGENTS_URL = "/v1/accounts/{account_id}/agents"
DELETE_AGENT_URL = "/v1/agents/{project_id}"
DUPLICATE_AGENT_URL = "/v1/agents/{project_id}/duplicate"
TEST_RUNS_URL = "/v1/agents/{project_id}/testing/test-runs"
TEST_RUN_URL = "/v1/agents/{project_id}/testing/test-runs/{test_run_id}"
TEST_HISTORY_URL = "/v1/agents/{project_id}/testing/test-history"
TRIGGER_TEST_RUN_URL = "/v1/agents/{project_id}/testing/test-runs/trigger"
RTC_CONFIGS_URL = "/v1/agents/{project_id}/real-time-configs"
RTC_CONFIG_URL = "/v1/agents/{project_id}/real-time-configs/{client_env}"
RTC_SCHEMA_URL = "/v1/agents/{project_id}/real-time-configs/{client_env}/schema"
RTC_VARIABLES_URL = "/v1/agents/{project_id}/real-time-configs/{client_env}/variables"
FUNCTIONS_URL = "/v1/agents/{project_id}/branches/{branch_id}/functions"
FUNCTION_EXECUTE_URL = (
    "/v1/agents/{project_id}/branches/{branch_id}/functions/{function_id}/execute"
)
FUNCTIONS_VALIDATE_URL = "/v1/agents/{project_id}/branches/{branch_id}/functions/validate"
OUTBOUND_CAMPAIGN_REQUEST_TIMEOUT = 30
OUTBOUND_CAMPAIGN_TEST_START_TIMEOUT = (10, 300)
OUTBOUND_CAMPAIGN_URL = (
    "/adk/v1/accounts/{account_id}/projects/{project_id}/branches/{branch_id}"
    "/outbound-campaigns/{path}"
)

# Data API routes, served on the regional api.<region>.poly.ai hosts.
DATA_METRICS_URL = "/api/v1/metrics"
DATA_METRICS_AGGREGATE_URL = "/api/v1/metrics/aggregate"
DATA_CONVERSATIONS_SEARCH_URL = "/api/v1/conversations/search"
DATA_TRANSCRIPTS_SEARCH_URL = "/api/v1/transcripts/search"
DATA_TRANSCRIPT_URL = "/api/v1/transcripts/conversation/{conversation_id}"
# Voice calls (`poly call`): the WebRTC bridge, served on the regional api.<region>.poly.ai hosts.
CALL_BRIDGE_URL = "/webrtc-bridge"
CALLS_URL = CALL_BRIDGE_URL + "/api/v1/call"
CALL_URL = CALLS_URL + "/{call_id}"
CALL_TOKEN_HEADER = "X-Call-Token"
CALL_REQUEST_TIMEOUT_SECONDS = 15
LLM_MODELS_API = "/v1/llm-models"
ASR_MODELS_API = "/v1/asr-models"


class PlatformAPIError(Exception):
    """A PolyAI platform API call failed.

    Attributes:
        response: The platform's response, or None when the request got none.
    """

    def __init__(self, message: str, response: ty.Optional["requests.Response"] = None):
        super().__init__(message)
        self.response = response


def _raise_for_status(response: "requests.Response") -> None:
    """Raise PlatformAPIError if the platform refused the request."""
    import requests

    try:
        response.raise_for_status()
    except requests.HTTPError as e:
        logger.debug(
            f"Error in request status_code={response.status_code!r} response={response.text!r}"
        )
        raise PlatformAPIError(str(e), response=response) from e


class PlatformAPIHandler:
    """Class for interacting with the Platform API"""

    region_to_base_url = {
        "dev": "https://api.dev.poly.ai",
        "staging": "https://api.staging.poly.ai",
        "euw-1": "https://api.eu.poly.ai",
        "uk-1": "https://api.uk.poly.ai",
        "us-1": "https://api.us.poly.ai",
        "studio": "https://api.studio.poly.ai",
    }

    @staticmethod
    def get_base_url(region: str) -> str:
        """Get the base URL for the Platform API based on the region.

        Args:
            region (str): The region name
        Returns:
            str: The base URL for the Platform API
        """
        if base_url := PlatformAPIHandler.region_to_base_url.get(region):
            return base_url
        raise ValueError(f"Unknown region: {region}")

    @staticmethod
    def get_call_bridge_url(region: str) -> str:
        """Get the base URL of the WebRTC bridge that places voice calls in a region.

        Args:
            region (str): The region name
        Returns:
            str: The bridge base URL
        """
        return PlatformAPIHandler.get_base_url(region) + CALL_BRIDGE_URL

    @staticmethod
    def _call_headers(auth: dict) -> dict:
        """Headers for a WebRTC bridge request.

        The bridge takes its own credentials in place of the API key, and the request
        still carries the headers that trace it back to the ADK.

        Args:
            auth (dict): The credential and content headers for the request
        Returns:
            dict: The complete request headers
        """
        return {
            "X-PolyAI-Correlation-Id": f"adk-{uuid.uuid4()}",
            **source_headers(),
            **auth,
        }

    @staticmethod
    def create_call(region: str, auth_token: str, body: dict) -> dict:
        """Provision a voice call on the WebRTC bridge.

        Args:
            region (str): The region name
            auth_token (str): The studio token that authorizes the call
            body (dict): The call request (mode, variant, caller label)
        Returns:
            dict: The call id and the credentials for the rest of the call
        """
        return PlatformAPIHandler.make_request(
            region,
            CALLS_URL,
            method="POST",
            data=body,
            headers=PlatformAPIHandler._call_headers(
                {"Authorization": f"Bearer {auth_token}", "Content-Type": "application/json"}
            ),
            timeout=CALL_REQUEST_TIMEOUT_SECONDS,
        )

    @staticmethod
    def post_call_signaling(region: str, path: str, call_token: str, body: dict) -> dict:
        """Post one signalling step of a voice call to the WebRTC bridge.

        Args:
            region (str): The region name
            path (str): The step's path on the bridge, from the call's credentials
            call_token (str): The call's own short-lived token
            body (dict): The step's payload
        Returns:
            dict: The bridge's reply, empty when the step returns no content
        """
        return PlatformAPIHandler.make_request(
            region,
            CALL_BRIDGE_URL + path,
            method="POST",
            data=body,
            headers=PlatformAPIHandler._call_headers(
                {CALL_TOKEN_HEADER: call_token, "Content-Type": "application/json"}
            ),
            timeout=CALL_REQUEST_TIMEOUT_SECONDS,
        )

    @staticmethod
    def delete_call(region: str, call_id: str, call_token: str) -> None:
        """End a voice call on the WebRTC bridge.

        Args:
            region (str): The region name
            call_id (str): The call to end
            call_token (str): The call's own short-lived token
        """
        PlatformAPIHandler.make_request(
            region,
            CALL_URL.format(call_id=quote(call_id, safe="")),
            method="DELETE",
            headers=PlatformAPIHandler._call_headers({CALL_TOKEN_HEADER: call_token}),
            timeout=CALL_REQUEST_TIMEOUT_SECONDS,
        )

    @staticmethod
    def make_request(
        region: str,
        endpoint: str,
        method: str = "GET",
        data: ty.Optional[dict] = None,
        params: ty.Optional[dict] = None,
        headers: ty.Optional[dict] = None,
        files: ty.Optional[dict] = None,
        response_format: str = "json",
        timeout: ty.Optional[ty.Union[float, tuple[float, float]]] = None,
        sensitive: bool = False,
    ) -> dict:
        """Make a request to the Platform API.

        Args:
            region (str): The region name.
            endpoint (str): The API endpoint.
            method (str): The HTTP method.
            data (dict | None): The request body for POST/PUT requests.
            params (dict | None): Query string parameters.
            headers (dict | None): Override headers. Built automatically when None.
            files (dict | None): Multipart file upload fields. When set, ``data``
                is ignored and ``Content-Type`` is omitted so ``requests`` can set
                the multipart boundary automatically.
            response_format (str): How to parse the response. "json" (default)
                or "yaml".
            timeout (float | tuple[float, float] | None): Seconds to wait for the server to
                connect and to send data, or a (connect, read) pair. None waits forever.
            sensitive (bool): Suppress payload logs and redact errors for secrets.

        Returns:
            dict: The parsed response.
        """
        import requests

        url = PlatformAPIHandler.get_base_url(region) + endpoint
        correlation_id = f"adk-{uuid.uuid4()}"

        if headers is None:
            headers = {
                "X-API-KEY": retrieve_api_key(region),
                "X-PolyAI-Correlation-Id": correlation_id,
                **source_headers(),
            }
            if not files:
                headers["Content-Type"] = "application/json"

        if email := os.environ.get("ADK_COMMAND_USER_OVERRIDE"):
            headers["X-PolyAI-Email"] = email

        logger.info(f"Making {method} request to {url}")

        # Use requests.request() to handle all HTTP methods uniformly
        try:
            api_response = requests.request(
                method=method,
                url=url,
                headers=headers,
                params=params,
                allow_redirects=False,
                files=files,
                data=json.dumps(data) if data and not files else None,
                timeout=30 if sensitive and timeout is None else timeout,
            )
        except requests.RequestException as e:
            if sensitive:
                from poly.handlers.sdk import SourcererAPIError

                raise SourcererAPIError("Secret request failed; check your connection.") from None
            raise PlatformAPIError(str(e)) from e

        if sensitive:
            status = api_response.status_code
            if not 200 <= status < 300:
                from poly.handlers.sdk import SourcererAPIError

                message = f"Secret request failed (HTTP {status})."
                if 400 <= status < 500:
                    details = PlatformAPIHandler._secret_error_details(api_response, data)
                    if details:
                        message += f" {details}"
                if status in (401, 403):
                    message += " Check your API key and account secrets permissions."
                elif status == 404:
                    message += (
                        " The account-secrets API or requested secret was not found; "
                        "check the account, secret name and API availability in your region."
                    )
                raise SourcererAPIError(message) from None
        else:
            logger.debug(
                f"Request/response url={url!r} body={data!r}"
                f" status_code={api_response.status_code!r} response={api_response.text!r}"
            )
            _raise_for_status(api_response)

        if api_response.status_code == 204:
            logger.info(f"Request to {url} successful (no content)")
            return {}

        if response_format == "yaml":
            content = api_response.text.strip()
            if not content:
                return {}
            ry = YAML()
            result = ry.load(content)
            return dict(result) if result else {}

        decode_error = ValueError if sensitive else json.JSONDecodeError
        try:
            parsed = api_response.json()
        except decode_error as e:
            if sensitive:
                raise ValueError("The API returned invalid secret metadata.") from None
            raise ValueError(f"Failed to parse JSON response: {e}")

        logger.info(f"Request to {url} successful")
        return parsed

    @staticmethod
    def _secret_error_details(response, data: ty.Optional[dict]) -> str:
        """Read the API's structured client error without exposing a request or response body."""
        try:
            error = response.json()
        except ValueError:
            return ""
        if not isinstance(error, dict):
            return ""
        code = error.get("error_code")
        message = error.get("error_message")
        if not isinstance(code, str) or not isinstance(message, str):
            return ""

        # The gateway can wrap a downstream JSON error inside its error_message.
        if message.lstrip().startswith(("{", "[")):
            try:
                nested = json.loads(message)
            except ValueError:
                return ""
            if not isinstance(nested, dict):
                return ""
            code = nested.get("error_code", code)
            message = nested.get("error_message")
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", code):
            return ""
        if (
            not isinstance(message, str)
            or not message.strip()
            or message.lstrip().startswith(("{", "["))
        ):
            return ""

        details = f"{code}: {message}"
        value = (data or {}).get("secret_value")
        values = value.values() if isinstance(value, dict) else [value]
        for item in values:
            if (
                isinstance(item, str)
                and item
                and (item in details or json.dumps(item)[1:-1] in details)
            ):
                return ""
        return details

    @staticmethod
    def _secret_metadata(record: dict) -> dict:
        """Accept metadata fields only, even if a server unexpectedly returns a value."""
        if not isinstance(record, dict):
            raise ValueError("The API returned invalid secret metadata.")
        fields = {
            "id",
            "account_id",
            "display_name",
            "description",
            "value_type",
            "access_config",
            "created_at",
            "last_updated",
            "keys",
        }
        return {key: value for key, value in record.items() if key in fields}

    @staticmethod
    def get_secrets(region: str, account_id: str) -> list[dict]:
        """List account secret metadata without making a named value read."""
        records = PlatformAPIHandler.make_request(
            region, SECRETS_URL.format(account_id=account_id), sensitive=True
        )
        if not isinstance(records, list):
            raise ValueError("The API returned invalid secret metadata.")
        return [PlatformAPIHandler._secret_metadata(record) for record in records]

    @staticmethod
    def set_secret(region: str, account_id: str, data: dict, create: bool) -> dict:
        """Create or replace an account secret and return metadata only."""
        record = PlatformAPIHandler.make_request(
            region,
            SECRETS_URL.format(account_id=account_id),
            method="POST" if create else "PUT",
            data=data,
            sensitive=True,
        )
        return PlatformAPIHandler._secret_metadata(record)

    @staticmethod
    def patch_secret(region: str, account_id: str, data: dict) -> dict:
        """Patch selected key-value entries and accept metadata only in the reply."""
        record = PlatformAPIHandler.make_request(
            region,
            SECRETS_URL.format(account_id=account_id),
            method="PATCH",
            data=data,
            sensitive=True,
        )
        return PlatformAPIHandler._secret_metadata(record)

    @staticmethod
    def delete_secrets(region: str, account_id: str, names: list[str]) -> None:
        """Delete account secrets. The endpoint requires display_name as an array in the body."""
        PlatformAPIHandler.make_request(
            region,
            SECRETS_URL.format(account_id=account_id),
            method="DELETE",
            data={"display_name": names},
            sensitive=True,
        )

    @staticmethod
    def get_accessible_regions(regions: list[str]) -> list[str]:
        """Return the subset of regions the current API key can access.

        Probes each region concurrently by calling get_accounts. A region is
        considered accessible if the call succeeds and returns at least one
        account.

        Args:
            regions (list[str]): The full list of region names to probe.

        Returns:
            list[str]: Regions that returned at least one account, preserving
                the original ordering.
        """

        # Raises a ValueError with instructions on how to get an ADK key
        raise_if_no_credentials()

        accessible: set[str] = set()

        def _probe(region: str) -> str | None:
            try:
                accounts = PlatformAPIHandler.get_accounts(region)
                if accounts:
                    return region
            except Exception:
                logger.debug(f"Region {region} is not accessible for this API key")
            return None

        with ThreadPoolExecutor(max_workers=len(regions)) as executor:
            futures = {executor.submit(_probe, r): r for r in regions}
            for future in as_completed(futures):
                result = future.result()
                if result:
                    accessible.add(result)

        return [r for r in regions if r in accessible]

    @staticmethod
    def get_accounts(region: str) -> dict[str, str]:
        """Get the accounts for a given region.

        Args:
            region (str): The region name

        Returns:
            dict[str, str]: A dictionary mapping account ids to account names
        """
        try:
            accounts_data = PlatformAPIHandler.make_request(region, ACCOUNTS_URL, "GET")
        except PlatformAPIError as exc:
            # The first call most commands make, so a refused key is explained here.
            status = getattr(exc.response, "status_code", None)
            hint = refused_key_hint(region) if status in (401, 403) else None
            if not hint:
                raise
            raise PlatformAPIError(f"{exc} {hint}", response=exc.response) from exc
        return PlatformAPIHandler._parse_accounts(accounts_data)

    @staticmethod
    def get_accounts_with_key(region: str, api_key: str) -> dict[str, str]:
        """Get the accounts for a region, authenticating with `api_key` directly.

        Unlike `get_accounts`, which always authenticates via the on-disk credential,
        this lets a caller verify that a *specific* key (e.g. one just created or
        reused, not necessarily the one saved to disk) actually works.

        Args:
            region (str): The region name.
            api_key (str): The API key to authenticate with.

        Returns:
            dict[str, str]: A dictionary mapping account ids to account names.
        """
        accounts_data = PlatformAPIHandler.make_request(
            region,
            ACCOUNTS_URL,
            "GET",
            headers={
                "X-API-KEY": api_key,
                "X-PolyAI-Correlation-Id": f"adk-{uuid.uuid4()}",
                **source_headers(),
                "Content-Type": "application/json",
            },
        )
        return PlatformAPIHandler._parse_accounts(accounts_data)

    @staticmethod
    def _parse_accounts(accounts_data: object) -> dict[str, str]:
        """Parse a raw accounts-list API response into an id-to-name mapping."""
        if not isinstance(accounts_data, list):
            raise ValueError("Expected a list of accounts")

        accounts = {}
        for account in accounts_data:
            if account.get("active", False) and account.get("id") and account.get("name"):
                accounts[account.get("id")] = account.get("name")

        return accounts

    @staticmethod
    def get_project(region: str, account_id: str, project_id: str) -> dict:
        """Get a specific project for a given account.

        Args:
            region (str): The region name
            account_id (str): The account ID
            project_id (str): The project ID

        Returns:
            dict: The project details
        """
        endpoint = PROJECT_URL.format(account_id=account_id, project_id=project_id)
        return PlatformAPIHandler.make_request(region, endpoint, "GET")

    @staticmethod
    def update_project(region: str, account_id: str, project_id: str, patch: dict) -> dict:
        """Update a project's name or project-level config.

        Config keys are merged into the project's existing config server-side.

        Args:
            region (str): The region name
            account_id (str): The account ID
            project_id (str): The project ID
            patch (dict): The fields to update, e.g. ``{"config": {"deployment_mode": "simple"}}``

        Returns:
            dict: The updated project details
        """
        endpoint = PROJECT_URL.format(account_id=account_id, project_id=project_id)
        return PlatformAPIHandler.make_request(region, endpoint, "PATCH", data=patch)

    @staticmethod
    def get_projects(region: str, account_id: str) -> dict[str, str]:
        """Get the projects for a given account.

        Args:
            region (str): The region name
            account_id (str): The account ID

        Returns:
            dict[str, str]: A dictionary mapping project IDs to project names
        """
        projects = {}
        endpoint = PROJECTS_URL.format(account_id=account_id)
        projects_data = PlatformAPIHandler.make_request(region, endpoint, "GET")
        projects_list = projects_data.get("projects", [])

        if not isinstance(projects_list, list):
            raise ValueError("Expected a list of projects")

        for project in projects_list:
            if project.get("id") and project.get("name"):
                projects[project.get("id")] = project.get("name")

        return projects

    @staticmethod
    def create_project(
        region: str,
        account_id: str,
        project_name: str,
        project_id: str = None,
        greeting: str = "Hello, how can I help you?",
        voice_id: ty.Optional[str] = None,
    ) -> dict[str, str]:
        """Create a new project (agent) via the Agents API.

        Args:
            region (str): The region name
            account_id (str): The account ID
            project_name (str): The display name for the new project
            project_id (str | None): Optional slug/ID for the project.
                When omitted the platform generates one automatically.
            greeting (str): The initial greeting message for the agent.
            voice_id (str | None): The voice ID to use. Defaults to the
                region-specific voice ID.

        Returns:
            dict[str, str]: A dictionary with the created project's 'id' and 'name'
        """
        if not voice_id:
            voice_id = DEFAULT_VOICE_IDS.get(region, DEFAULT_VOICE_ID_FALLBACK)

        endpoint = f"/v1/accounts/{account_id}/agents"
        data = {
            "name": project_name,
            "responseSettings": {
                "greeting": greeting,
            },
            "voiceSettings": {
                "voiceId": voice_id,
            },
        }
        if project_id:
            data["agentId"] = project_id

        result = PlatformAPIHandler.make_request(
            region,
            endpoint,
            "POST",
            data=data,
        )
        return {"id": result.get("agentId"), "name": result.get("agentName")}

    @staticmethod
    def list_agents(region: str, account_id: str) -> list[dict[str, ty.Any]]:
        """List agents for an account via the public Agents API.

        Args:
            region (str): The region name
            account_id (str): The account ID

        Returns:
            list[dict[str, Any]]: Raw agent records from the API.
        """
        endpoint = LIST_AGENTS_URL.format(account_id=account_id)
        agents_data = PlatformAPIHandler.make_request(region, endpoint, "GET")
        agents_list = (
            agents_data if isinstance(agents_data, list) else agents_data.get("agents", [])
        )

        if not isinstance(agents_list, list):
            raise ValueError("Expected a list of agents")

        return agents_list

    @staticmethod
    def get_agents(region: str, account_id: str) -> dict[str, str]:
        """Get agents for an account via the public Agents API.

        Args:
            region (str): The region name
            account_id (str): The account ID

        Returns:
            dict[str, str]: A dictionary mapping agent IDs (slugs) to agent names
        """
        agents = {}
        for agent in PlatformAPIHandler.list_agents(region, account_id):
            if agent.get("agentId") and agent.get("agentName"):
                agents[agent["agentId"]] = agent["agentName"]
        return agents

    @staticmethod
    def delete_project(region: str, project_id: str) -> None:
        """Delete a project (agent) via the Agents API.

        Args:
            region (str): The region name
            project_id (str): The project ID (slug) to delete
        """
        endpoint = DELETE_AGENT_URL.format(project_id=project_id)
        PlatformAPIHandler.make_request(region, endpoint, "DELETE")

    @staticmethod
    def duplicate_project(
        region: str,
        project_id: str,
        new_name: str,
        new_id: str | None = None,
    ) -> dict[str, str]:
        """Duplicate a project (agent) via the Agents API.

        Args:
            region (str): The region name
            project_id (str): The project ID (slug) to duplicate
            new_name (str): The display name for the new project
            new_id (str | None): Optional slug/ID for the new project.
                When omitted the platform generates one automatically.

        Returns:
            dict[str, str]: A dictionary with the new project's 'id' and 'name'
        """
        endpoint = DUPLICATE_AGENT_URL.format(project_id=project_id)
        data: dict[str, str] = {"newAgentName": new_name}
        if new_id:
            data["newAgentId"] = new_id

        result = PlatformAPIHandler.make_request(region, endpoint, "POST", data=data)
        return {"id": result.get("agentId"), "name": result.get("agentName")}

    @staticmethod
    def get_deployments(
        region: str, account_id: str, project_id: str, client_env: str = "sandbox"
    ) -> list[dict[str, ty.Any]]:
        """Get the deployments for a given project and client environment.

        Args:
            region (str): The region name
            account_id (str): The account ID
            project_id (str): The project ID
            client_env (str): The client environment (sandbox, pre-release, live)
                defaults to sandbox

        Returns:
            list[dict[str, Any]]: A list of deployment records from the API
        """
        endpoint = DEPLOYMENTS_URL.format(account_id=account_id, project_id=project_id)

        deployments_data = PlatformAPIHandler.make_request(
            region,
            endpoint,
            "GET",
            data=None,
            params={"client_env": client_env},
        )
        deployments_list = deployments_data.get("deployments", [])

        return deployments_list

    @staticmethod
    def get_active_deployments(
        region: str, account_id: str, project_id: str
    ) -> dict[str, dict[str, str]]:
        """Get the active deployments for a given project.
        Args:
            region (str): The region name
            account_id (str): The account ID
            project_id (str): The project ID
        Returns:
            dict[str, dict[str, str]]: A dictionary mapping environments to deployment info
        """
        endpoint = ACTIVE_DEPLOYMENTS_URL.format(account_id=account_id, project_id=project_id)

        deployments_data = PlatformAPIHandler.make_request(region, endpoint, "GET")

        return deployments_data

    @staticmethod
    def create_chat(
        region: str,
        account_id: str,
        project_id: str,
        environment: str = "sandbox",
        variant_id: ty.Optional[str] = None,
        channel: str = "chat.polyai",
        input_lang: ty.Optional[str] = None,
        output_lang: ty.Optional[str] = None,
        sip_headers: ty.Optional[dict[str, str]] = None,
    ) -> dict:
        """Create a new chat conversation.

        Args:
            region: The region name
            account_id: The account ID
            project_id: The project ID
            environment: The environment to chat against (sandbox, pre-release, live)
            variant_id: Optional variant ID (e.g. 'Voice')
            channel: The channel identifier (e.g. 'chat.polyai', 'webchat.polyai')
            input_lang: Optional language code of the input message, e.g. "en-GB" or "fr-FR"
            output_lang: Optional language code for the agent's response,
            sip_headers: Optional simulated SIP headers exposed through conv.sip_headers

        Returns:
            dict: The API response containing the conversation ID
        """
        endpoint = CHAT_URL.format(account_id=account_id, project_id=project_id)
        data = {
            "client_env": environment,
            "channel": channel,
        }
        if variant_id:
            data["variant_id"] = variant_id
        if input_lang:
            data["asr_lang_code"] = input_lang
        if output_lang:
            data["tts_lang_code"] = output_lang
        if sip_headers:
            data["sip_headers"] = sip_headers
        return PlatformAPIHandler.make_request(region, endpoint, "POST", data=data)

    @staticmethod
    def send_chat_message(
        region: str,
        account_id: str,
        project_id: str,
        conversation_id: str,
        text: str,
        environment: str = "sandbox",
        input_lang: str = None,
        output_lang: str = None,
    ) -> dict:
        """Send a message to an existing chat conversation.

        Args:
            region: The region name
            account_id: The account ID
            project_id: The project ID
            conversation_id: The conversation ID
            text: The user message text
            environment: The environment (sandbox, pre-release, live)
            input_lang: Optional language code of the input message, e.g. "en-GB" or "fr-FR"
            output_lang: Optional language code for the agent's response, e.g. "en-

        Returns:
            dict: The API response containing the assistant's reply
        """
        endpoint = CHAT_CONVERSATION_URL.format(
            account_id=account_id,
            project_id=project_id,
            conversation_id=conversation_id,
        )
        data = {"message": text, "client_env": environment}
        if input_lang:
            data["asr_lang_code"] = input_lang
        if output_lang:
            data["tts_lang_code"] = output_lang
        return PlatformAPIHandler.make_request(region, endpoint, "POST", data=data)

    @staticmethod
    def end_chat(
        region: str,
        account_id: str,
        project_id: str,
        conversation_id: str,
        environment: str = "sandbox",
    ) -> dict:
        """End a chat conversation.

        Args:
            region: The region name
            account_id: The account ID
            project_id: The project ID
            conversation_id: The conversation ID
            environment: The environment (sandbox, pre-release, live)

        Returns:
            dict: The API response
        """
        endpoint = CHAT_END_URL.format(
            account_id=account_id,
            project_id=project_id,
            conversation_id=conversation_id,
        )
        return PlatformAPIHandler.make_request(
            region,
            endpoint,
            "POST",
            data={"client_env": environment},
        )

    @staticmethod
    def create_draft_chat(
        region: str,
        account_id: str,
        project_id: str,
        artifact_version: str,
        lambda_deployment_version: str,
        channel: str = "chat.polyai",
        variant_id: ty.Optional[str] = None,
        input_lang: ty.Optional[str] = None,
        output_lang: ty.Optional[str] = None,
        sip_headers: ty.Optional[dict[str, str]] = None,
    ) -> dict:
        """Create a new chat conversation against a branch deployment.

        Args:
            region: The region name
            account_id: The account ID
            project_id: The project ID
            artifact_version: Branch artifact version from sourcerer
            lambda_deployment_version: Branch lambda version from sourcerer
            channel: The channel identifier (e.g. 'chat.polyai', 'webchat.polyai')
            variant_id: Optional variant ID (e.g. 'Voice')
            input_lang: Optional language code of the input message, e.g. "en-GB" or "fr-FR"
            output_lang: Optional language code for the agent's response, e.g. "en-
            sip_headers: Optional simulated SIP headers exposed through conv.sip_headers

        Returns:
            dict: The API response containing the conversation ID
        """
        endpoint = DRAFT_CHAT_URL.format(account_id=account_id, project_id=project_id)
        data = {
            "artifact_version": artifact_version,
            "lambda_deployment_version": lambda_deployment_version,
            "channel": channel,
        }
        if variant_id:
            data["variant_id"] = variant_id
        if input_lang:
            data["asr_lang_code"] = input_lang
        if output_lang:
            data["tts_lang_code"] = output_lang
        if sip_headers:
            data["sip_headers"] = sip_headers
        return PlatformAPIHandler.make_request(region, endpoint, "POST", data=data)

    @staticmethod
    def send_draft_chat_message(
        region: str,
        account_id: str,
        project_id: str,
        conversation_id: str,
        text: str,
        input_lang: str = None,
        output_lang: str = None,
    ) -> dict:
        """Send a message to an existing draft chat conversation.

        Args:
            region: The region name
            account_id: The account ID
            project_id: The project ID
            conversation_id: The conversation ID
            text: The user message text
            input_lang: Optional language code of the input message, e.g. "en-GB" or "fr-FR"
            output_lang: Optional language code for the agent's response, e.g. "en-

        Returns:
            dict: The API response containing the assistant's reply
        """
        endpoint = DRAFT_CHAT_CONVERSATION_URL.format(
            account_id=account_id,
            project_id=project_id,
            conversation_id=conversation_id,
        )
        data = {"message": text}
        if input_lang:
            data["asr_lang_code"] = input_lang
        if output_lang:
            data["tts_lang_code"] = output_lang
        return PlatformAPIHandler.make_request(region, endpoint, "POST", data=data)

    @staticmethod
    def promote_deployment(
        region: str,
        project_id: str,
        deployment_id: str,
        target_env: str,
        message: str,
    ) -> dict:
        """Promote a deployment to the next environment.

        Args:
            region: The region name
            project_id: The project ID
            deployment_id: The deployment ID
            target_env: The target environment to promote to (pre-release or live)
            message: Message to include with the promotion

        Returns:
            dict: The API response
        """
        endpoint = PROMOTE_URL.format(project_id=project_id, deployment_id=deployment_id)
        body = {
            "targetEnvironment": target_env,
            "deploymentMessage": message,
        }
        return PlatformAPIHandler.make_request(region, endpoint, "POST", data=body)

    @staticmethod
    def rollback_deployment(
        region: str,
        project_id: str,
        deployment_id: str,
        message: str,
    ) -> dict:
        """Rollback sandbox to a previous deployment.

        Args:
            region: The region name
            project_id: The project ID
            deployment_id: The deployment ID
            message: Message to include with the rollback

        Returns:
            dict: The API response
        """
        endpoint = ROLLBACK_URL.format(project_id=project_id, deployment_id=deployment_id)
        body = {"deploymentMessage": message}
        return PlatformAPIHandler.make_request(region, endpoint, "POST", data=body)

    @staticmethod
    def create_experiment(
        region: str,
        account_id: str,
        project_id: str,
        name: str,
        branch_id: str,
        traffic_percentage: int,
    ) -> dict:
        """Create a new experiment.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID.
            name: Display name for the experiment.
            branch_id: ID of the top-level branch to test as the variant.
            traffic_percentage: Percentage of traffic routed to the variant (1-99).

        Returns:
            dict: The created experiment record.
        """
        endpoint = EXPERIMENTS_URL.format(account_id=account_id, project_id=project_id)
        data = {
            "name": name,
            "versions": [{"branch_id": branch_id, "traffic_percentage": traffic_percentage}],
        }
        response = PlatformAPIHandler.make_request(region, endpoint, "POST", data=data)
        return camel_to_snake_keys(response)

    @staticmethod
    def list_experiments(
        region: str,
        account_id: str,
        project_id: str,
        limit: ty.Optional[int] = None,
        offset: ty.Optional[int] = None,
        status: ty.Optional[str] = None,
    ) -> dict:
        """List experiments for a project.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID.
            limit: Maximum number of experiments to return.
            offset: Number of experiments to skip before collecting results.
            status: ``"running"`` to list only experiments that have not ended.

        Returns:
            dict: Response containing an ``experiments`` list.
        """
        endpoint = EXPERIMENTS_URL.format(account_id=account_id, project_id=project_id)
        params = {}
        if limit is not None:
            params["limit"] = limit
        if offset is not None:
            params["offset"] = offset
        if status is not None:
            params["status"] = status
        response = PlatformAPIHandler.make_request(region, endpoint, "GET", params=params)
        return camel_to_snake_keys(response)

    @staticmethod
    def get_experiment(
        region: str,
        account_id: str,
        project_id: str,
        experiment_id: str,
    ) -> dict:
        """Get a single experiment by ID.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID.
            experiment_id: The experiment ID.

        Returns:
            dict: The experiment record.
        """
        endpoint = EXPERIMENT_URL.format(
            account_id=account_id, project_id=project_id, experiment_id=experiment_id
        )
        response = PlatformAPIHandler.make_request(region, endpoint, "GET")
        return camel_to_snake_keys(response)

    @staticmethod
    def end_experiment(
        region: str,
        account_id: str,
        project_id: str,
        experiment_id: str,
        chosen_branch_id: str,
        acknowledge_active_experiment: bool = False,
    ) -> dict:
        """End an experiment and choose a winning branch.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID.
            experiment_id: The experiment ID.
            chosen_branch_id: ID of the branch to keep (control or variant).
            acknowledge_active_experiment: Allow a variant win, which deploys to live,
                while other experiments are running.

        Returns:
            dict: The ended experiment record.
        """
        endpoint = EXPERIMENT_END_URL.format(
            account_id=account_id, project_id=project_id, experiment_id=experiment_id
        )
        data = {
            "winning_branch_id": chosen_branch_id,
            "acknowledge_active_experiment": acknowledge_active_experiment,
        }
        response = PlatformAPIHandler.make_request(region, endpoint, "POST", data=data)
        return camel_to_snake_keys(response)

    @staticmethod
    def update_experiment(
        region: str,
        account_id: str,
        project_id: str,
        experiment_id: str,
        name: ty.Optional[str] = None,
        branch_id: ty.Optional[str] = None,
        traffic_percentage: ty.Optional[int] = None,
    ) -> dict:
        """Update the name and/or traffic split for an experiment.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID.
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
        endpoint = EXPERIMENT_URL.format(
            account_id=account_id, project_id=project_id, experiment_id=experiment_id
        )
        data = {}
        if name is not None:
            data["name"] = name
        if traffic_percentage is not None:
            data["versions"] = [{"branch_id": branch_id, "traffic_percentage": traffic_percentage}]
        response = PlatformAPIHandler.make_request(region, endpoint, "PATCH", data=data)
        return camel_to_snake_keys(response)

    @staticmethod
    def _jwt_headers(jwt_token: str, source: str = "adk") -> dict[str, str]:
        """Build the header set for a JWT-authenticated Jupiter API call.

        Args:
            jwt_token: A valid JWT access token.
            source: Value for the ``X-Poly-Source`` header, used to distinguish
                which command/flow a call originated from.

        Returns:
            dict[str, str]: Headers for a Bearer-authenticated request.
        """
        return {
            "Authorization": f"Bearer {jwt_token}",
            "Content-Type": "application/json",
            "X-PolyAI-Correlation-Id": f"adk-{uuid.uuid4()}",
            **source_headers(source),
        }

    @staticmethod
    def authorise(region: str, jwt_token: str) -> dict:
        """Authorise the user via JWT, creating their account if needed.

        Args:
            region: The region name.
            jwt_token: A valid JWT access token.

        Returns:
            dict: The user record.
        """
        return PlatformAPIHandler.make_request(
            region,
            "/jupiter/v1/authorise",
            "GET",
            headers=PlatformAPIHandler._jwt_headers(jwt_token),
        )

    @staticmethod
    def get_pats_internal(region: str, jwt_token: str) -> list[dict]:
        """Get all Personal Access Tokens for the authenticated user.

        Args:
            region: The region name.
            jwt_token: A valid JWT access token.

        Returns:
            list[dict]: List of PAT records.
        """
        return PlatformAPIHandler.make_request(
            region,
            "/jupiter/v2/pats",
            "GET",
            headers=PlatformAPIHandler._jwt_headers(jwt_token),
        )

    @staticmethod
    def create_pat_internal(region: str, jwt_token: str, name: str) -> str:
        """Create a Personal Access Token using a JWT for authentication.

        Args:
            region: The region name.
            jwt_token: A valid JWT access token.
            name: A label for the PAT.

        Returns:
            str: The PAT token.
        """
        response = PlatformAPIHandler.make_request(
            region,
            "/jupiter/v2/pats",
            "POST",
            data={"name": name},
            headers=PlatformAPIHandler._jwt_headers(jwt_token),
        )
        return response.get("key")

    @staticmethod
    def get_accounts_internal(region: str, jwt_token: str, source: str = "adk") -> list[dict]:
        """Get the accounts visible to the authenticated user, via JWT auth.

        Unlike ``get_accounts`` (API-key auth, filtered to a name mapping),
        this returns the raw account records for a JWT-authenticated caller.

        Args:
            region: The region name.
            jwt_token: A valid JWT access token.
            source: Value for the ``X-Poly-Source`` header.

        Returns:
            list[dict]: The raw list of account records.
        """
        return PlatformAPIHandler.make_request(
            region,
            "/jupiter/v2/accounts",
            "GET",
            headers=PlatformAPIHandler._jwt_headers(jwt_token, source=source),
        )

    @staticmethod
    def create_account_api_key_internal(
        region: str,
        jwt_token: str,
        account_id: str,
        name: str,
        source: str = "adk",
        api_groups: list[str] | None = None,
        expires_at: datetime | None = None,
    ) -> dict:
        """Create an account-scoped API key, via JWT auth.

        Args:
            region: The region name.
            jwt_token: A valid JWT access token.
            account_id: The account ID to scope the key to.
            name: A label for the API key.
            source: Value for the ``X-Poly-Source`` header.
            api_groups: API groups to limit the key to (``"models"``, ``"data"``). Omitted
                from the request when None, which gives a key for every API.
            expires_at: When the key expires. Omitted from the request when None, which
                gives a key that never expires.

        Returns:
            dict: The full API key record, including the secret under ``key``.
        """
        body: dict[str, ty.Any] = {"name": name}
        if api_groups is not None:
            body["api_groups"] = api_groups
        if expires_at is not None:
            body["expires_at"] = expires_at.isoformat()
        return PlatformAPIHandler.make_request(
            region,
            f"/jupiter/v2/accounts/{account_id}/api-keys",
            "POST",
            data=body,
            headers=PlatformAPIHandler._jwt_headers(jwt_token, source=source),
        )

    @staticmethod
    def list_account_api_keys_internal(
        region: str, jwt_token: str, account_id: str, source: str = "adk"
    ) -> list[dict]:
        """List an account's API keys, via JWT auth.

        The records carry no secret, only ``key_prefix`` and ``key_suffix``.

        Args:
            region: The region name.
            jwt_token: A valid JWT access token.
            account_id: The account ID whose keys to list.
            source: Value for the ``X-Poly-Source`` header.

        Returns:
            list[dict]: The API key records.
        """
        return PlatformAPIHandler.make_request(
            region,
            f"/jupiter/v2/accounts/{account_id}/api-keys",
            "GET",
            headers=PlatformAPIHandler._jwt_headers(jwt_token, source=source),
        )

    @staticmethod
    def realtime_probe_internal(
        region: str,
        jwt_token: str,
        account_id: str,
        api_key: str,
        source: str = "adk",
        timeout: float = REALTIME_PROBE_TIMEOUT_SECONDS,
    ) -> dict[str, ty.Any]:
        """Run one Dialog-RSN-1 turn on `api_key`, via JWT auth, and return the reply.

        The platform sends a fixed message on the key and streams the answer as
        server-sent events (``session``, ``transcript.delta``, ``audio.delta``,
        ``done``, ``error``). The audio is ignored; the transcript is joined into
        the reply. The key goes in the request body only and is never logged.

        Args:
            region: The region name.
            jwt_token: A valid JWT access token for a user of the account.
            account_id: The account the key belongs to.
            api_key: The account API key to make the turn on.
            source: Value for the ``X-Poly-Source`` header.
            timeout: Seconds the whole turn may take.

        Returns:
            dict: ``outcome`` (``success``, or the probe's error code: ``invalid_key``,
                ``timeout``, ``unavailable``, ``model_error``), ``reply`` (the
                transcript, possibly partial) and ``first_token_ms`` (or None).

        Raises:
            PlatformAPIError: The platform refused the request (a key that isn't
                an active key of the account, or a turn already running).
            requests.Timeout: The turn did not end within `timeout`.
            requests.RequestException: The stream broke before the turn ended.
        """
        import requests

        url = PlatformAPIHandler.get_base_url(region) + REALTIME_PROBE_URL.format(
            account_id=account_id
        )
        logger.info(f"Making POST request to {url}")
        deadline = time.monotonic() + timeout
        reply: list[str] = []

        with requests.post(
            url,
            headers=PlatformAPIHandler._jwt_headers(jwt_token, source=source),
            data=json.dumps({"api_key": api_key}),
            stream=True,
            timeout=(REALTIME_PROBE_CONNECT_TIMEOUT_SECONDS, timeout),
            allow_redirects=False,
        ) as response:
            _raise_for_status(response)
            for line in response.iter_lines(decode_unicode=True):
                if time.monotonic() > deadline:
                    raise requests.Timeout("The model turn did not finish in time.")
                if not line or not line.startswith("data:"):
                    continue
                try:
                    event = json.loads(line[len("data:") :].strip())
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                kind = event.get("event")
                if kind == "transcript.delta":
                    reply.append(str(event.get("text") or ""))
                elif kind in ("done", "error"):
                    code = event.get("code")
                    outcome = (
                        "success"
                        if kind == "done"
                        else code
                        if code in REALTIME_PROBE_ERROR_CODES
                        else "model_error"
                    )
                    first_token_ms = event.get("first_token_ms") if kind == "done" else None
                    return {
                        "outcome": outcome,
                        "reply": "".join(reply).strip(),
                        "first_token_ms": first_token_ms
                        if isinstance(first_token_ms, int)
                        else None,
                    }
        raise requests.ConnectionError("The model turn ended before it finished.")

    @staticmethod
    def list_conversations(
        region: str,
        project_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """List conversations for a project.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            limit: Max number of conversations to return.
            offset: Number of conversations to skip.

        Returns:
            dict: The API response with conversations, count, limit, offset.
        """
        endpoint = CONVERSATIONS_URL.format(project_id=project_id)
        return PlatformAPIHandler.make_request(
            region, endpoint, "GET", params={"limit": limit, "offset": offset}
        )

    @staticmethod
    def get_conversation(
        region: str,
        project_id: str,
        conversation_id: str,
    ) -> dict:
        """Get a conversation by ID.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            conversation_id: The conversation ID.

        Returns:
            dict: The conversation detail response.
        """
        endpoint = CONVERSATION_URL.format(project_id=project_id, conversation_id=conversation_id)
        return PlatformAPIHandler.make_request(region, endpoint, "GET")

    @staticmethod
    def get_conversation_audio(
        region: str,
        project_id: str,
        conversation_id: str,
        direction: str = "combined",
        redacted: bool = False,
    ) -> bytes:
        """Get audio recording for a conversation.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            conversation_id: The conversation ID.
            direction: Audio direction — combined, user, or agent.
            redacted: Whether to return redacted audio.

        Returns:
            bytes: The raw WAV audio data.
        """
        import requests

        endpoint = CONVERSATION_AUDIO_URL.format(
            project_id=project_id, conversation_id=conversation_id
        )
        url = PlatformAPIHandler.get_base_url(region) + endpoint
        correlation_id = f"adk-{uuid.uuid4()}"
        headers = {
            "X-API-KEY": retrieve_api_key(region),
            "X-PolyAI-Correlation-Id": correlation_id,
            **source_headers(),
        }
        if email := os.environ.get("ADK_COMMAND_USER_OVERRIDE"):
            headers["X-PolyAI-Email"] = email
        params = {"direction": direction, "redacted": str(redacted).lower()}

        logger.info(f"Making GET request to {url}")
        try:
            response = requests.get(url, headers=headers, params=params, allow_redirects=False)
        except requests.RequestException as e:
            raise PlatformAPIError(str(e)) from e

        logger.debug(
            f"Request/response url={url!r}"
            f" status_code={response.status_code!r} content_length={len(response.content)}"
        )

        _raise_for_status(response)

        return response.content

    @staticmethod
    def list_audio_cache(
        region: str,
        project_id: str,
        limit: int = 50,
        offset: int = 0,
        sort: ty.Optional[str] = None,
    ) -> dict:
        """List cached TTS audio entries for an agent.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            limit: Max entries to return (1-200).
            offset: Pagination offset.
            sort: Optional sort expression, e.g. "hit_count:desc".

        Returns:
            dict: The API response with entries and total_count.
        """
        endpoint = AUDIO_CACHE_URL.format(project_id=project_id)
        params: dict = {"limit": limit, "offset": offset}
        if sort:
            params["sort"] = sort
        return PlatformAPIHandler.make_request(region, endpoint, "GET", params=params)

    @staticmethod
    def get_audio_cache_file(region: str, project_id: str, entry_id: str) -> bytes:
        """Download the cached audio file for an audio cache entry.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            entry_id: The audio cache entry ID.

        Returns:
            bytes: The raw WAV audio data.
        """
        import requests

        endpoint = AUDIO_CACHE_FILE_URL.format(project_id=project_id, entry_id=entry_id)
        url = PlatformAPIHandler.get_base_url(region) + endpoint
        correlation_id = f"adk-{uuid.uuid4()}"
        headers = {
            "X-API-KEY": retrieve_api_key(region),
            "X-PolyAI-Correlation-Id": correlation_id,
            **source_headers(),
        }
        if email := os.environ.get("ADK_COMMAND_USER_OVERRIDE"):
            headers["X-PolyAI-Email"] = email

        logger.info(f"Making GET request to {url}")
        try:
            response = requests.get(url, headers=headers, allow_redirects=False)
        except requests.RequestException as e:
            raise PlatformAPIError(str(e)) from e

        logger.debug(
            f"Request/response url={url!r}"
            f" status_code={response.status_code!r} content_length={len(response.content)}"
        )

        _raise_for_status(response)

        return response.content

    @staticmethod
    def update_audio_cache_file(
        region: str,
        project_id: str,
        entry_id: str,
        audio_bytes: bytes,
        filename: ty.Optional[str] = None,
    ) -> None:
        """Replace the audio file for an existing cache entry.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            entry_id: The audio cache entry ID.
            audio_bytes: Raw WAV audio bytes (max 6MB).
            filename: Optional filename, sent via the X-Filename header.
        """
        import requests

        endpoint = AUDIO_CACHE_FILE_URL.format(project_id=project_id, entry_id=entry_id)
        url = PlatformAPIHandler.get_base_url(region) + endpoint
        correlation_id = f"adk-{uuid.uuid4()}"
        headers = {
            "X-API-KEY": retrieve_api_key(region),
            "X-PolyAI-Correlation-Id": correlation_id,
            **source_headers(),
            "Content-Type": "audio/wav",
        }
        if email := os.environ.get("ADK_COMMAND_USER_OVERRIDE"):
            headers["X-PolyAI-Email"] = email
        if filename:
            headers["X-Filename"] = filename

        logger.info(f"Making PATCH request to {url}")
        try:
            response = requests.request(
                method="PATCH", url=url, headers=headers, data=audio_bytes, allow_redirects=False
            )
        except requests.RequestException as e:
            raise PlatformAPIError(str(e)) from e

        logger.debug(
            f"Request/response url={url!r}"
            f" status_code={response.status_code!r} response={response.text!r}"
        )

        _raise_for_status(response)

    @staticmethod
    def update_audio_cache_details(
        region: str,
        project_id: str,
        entry_id: str,
        audio_bytes: bytes,
        settings: dict,
        filename: str = "audio.wav",
    ) -> None:
        """Replace both the audio file and voice tuning settings for a cache entry.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            entry_id: The audio cache entry ID.
            audio_bytes: Raw WAV audio bytes (max 6MB).
            settings: Dict with "text" and "config" keys (voice tuning settings).
            filename: Filename to use for the multipart file part.
        """
        import requests

        endpoint = AUDIO_CACHE_DETAILS_URL.format(project_id=project_id, entry_id=entry_id)
        url = PlatformAPIHandler.get_base_url(region) + endpoint
        correlation_id = f"adk-{uuid.uuid4()}"
        headers = {
            "X-API-KEY": retrieve_api_key(region),
            "X-PolyAI-Correlation-Id": correlation_id,
            **source_headers(),
        }
        if email := os.environ.get("ADK_COMMAND_USER_OVERRIDE"):
            headers["X-PolyAI-Email"] = email

        logger.info(f"Making PUT request to {url}")
        try:
            response = requests.request(
                method="PUT",
                url=url,
                headers=headers,
                files={"file": (filename, audio_bytes, "audio/wav")},
                data={"settings": json.dumps(settings)},
                allow_redirects=False,
            )
        except requests.RequestException as e:
            raise PlatformAPIError(str(e)) from e

        logger.debug(
            f"Request/response url={url!r}"
            f" status_code={response.status_code!r} response={response.text!r}"
        )

        _raise_for_status(response)

    @staticmethod
    def delete_audio_cache_entry(region: str, project_id: str, entry_id: str) -> dict:
        """Delete a cached audio entry and its associated audio file.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            entry_id: The audio cache entry ID.

        Returns:
            dict: The API response, e.g. {"success": True}.
        """
        endpoint = AUDIO_CACHE_ENTRY_URL.format(project_id=project_id, entry_id=entry_id)
        return PlatformAPIHandler.make_request(region, endpoint, "DELETE")

    @staticmethod
    def bulk_delete_audio_cache(region: str, project_id: str, ids: list[str]) -> dict:
        """Delete multiple audio cache entries by ID in a single request.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            ids: List of audio cache entry IDs to delete (max 20).

        Returns:
            dict: The API response with "deleted" and "failed" ID lists.
        """
        endpoint = AUDIO_CACHE_BULK_DELETE_URL.format(project_id=project_id)
        return PlatformAPIHandler.make_request(region, endpoint, "POST", data={"ids": ids})

    @staticmethod
    def synthesize_audio_cache(
        region: str,
        project_id: str,
        entry_id: str,
        text: str,
        config: dict,
        language: ty.Optional[str] = None,
    ) -> bytes:
        """Generate a TTS audio preview using an existing cache entry's voice config.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            entry_id: The audio cache entry ID whose voice/provider config to use.
            text: Text to synthesize.
            config: Provider-specific voice tuning settings.
            language: Optional BCP-47 language tag, e.g. "en-US".

        Returns:
            bytes: The raw WAV audio data (preview only, not saved to cache).
        """
        import requests

        endpoint = AUDIO_CACHE_SYNTHESIZE_URL.format(project_id=project_id, entry_id=entry_id)
        url = PlatformAPIHandler.get_base_url(region) + endpoint
        correlation_id = f"adk-{uuid.uuid4()}"
        headers = {
            "X-API-KEY": retrieve_api_key(region),
            "X-PolyAI-Correlation-Id": correlation_id,
            **source_headers(),
            "Content-Type": "application/json",
        }
        if email := os.environ.get("ADK_COMMAND_USER_OVERRIDE"):
            headers["X-PolyAI-Email"] = email
        body: dict = {"text": text, "config": config}
        if language:
            body["language"] = language

        logger.info(f"Making POST request to {url}")
        try:
            response = requests.request(
                method="POST",
                url=url,
                headers=headers,
                data=json.dumps(body),
                allow_redirects=False,
            )
        except requests.RequestException as e:
            raise PlatformAPIError(str(e)) from e

        logger.debug(
            f"Request/response url={url!r}"
            f" status_code={response.status_code!r} content_length={len(response.content)}"
        )

        _raise_for_status(response)

        return response.content

    @staticmethod
    def list_test_runs(
        region: str,
        project_id: str,
        limit: int = 100,
        offset: int = 0,
        test_set_id: ty.Optional[str] = None,
        branch_id: ty.Optional[str] = None,
    ) -> dict:
        """List test runs for a project.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            limit: Max number of test runs to return.
            offset: Number of test runs to skip.
            test_set_id: Optional filter by test set ID.
            branch_id: Optional filter by branch ID.

        Returns:
            dict: The API response with test runs.
        """
        endpoint = TEST_RUNS_URL.format(project_id=project_id)
        params: dict[str, ty.Any] = {"limit": limit, "offset": offset}
        if test_set_id:
            params["testSetId"] = test_set_id
        if branch_id:
            params["branchId"] = branch_id
        return PlatformAPIHandler.make_request(region, endpoint, "GET", params=params)

    @staticmethod
    def get_test_run(
        region: str,
        project_id: str,
        test_run_id: str,
    ) -> dict:
        """Get a single test run by ID, including nested test history.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            test_run_id: The test run ID.

        Returns:
            dict: The test run detail response.
        """
        endpoint = TEST_RUN_URL.format(project_id=project_id, test_run_id=test_run_id)
        return PlatformAPIHandler.make_request(region, endpoint, "GET")

    @staticmethod
    def list_test_history(
        region: str,
        project_id: str,
        limit: int = 100,
        offset: int = 0,
        test_case_id: ty.Optional[str] = None,
        branch_id: ty.Optional[str] = None,
    ) -> dict:
        """List test execution history for a project.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            limit: Max number of history entries to return.
            offset: Number of history entries to skip.
            test_case_id: Optional filter by test case ID.
            branch_id: Optional filter by branch ID.

        Returns:
            dict: The API response with test history.
        """
        endpoint = TEST_HISTORY_URL.format(project_id=project_id)
        params: dict[str, ty.Any] = {"limit": limit, "offset": offset}
        if test_case_id:
            params["testCaseId"] = test_case_id
        if branch_id:
            params["branchId"] = branch_id
        return PlatformAPIHandler.make_request(region, endpoint, "GET", params=params)

    @staticmethod
    def trigger_test_run(
        region: str,
        project_id: str,
        test_case_ids: list[str],
        branch_id: str,
        name: str | None = None,
    ) -> dict:
        """Trigger a test run for a project.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            test_case_ids: List of test case IDs to run.
            branch_id: The branch ID to run tests against.
            name: Optional name for the run.

        Returns:
            dict: The created test run response.
        """
        endpoint = TRIGGER_TEST_RUN_URL.format(project_id=project_id)
        data: dict = {
            "branchId": branch_id,
            "select": {"mode": "testIds", "testIds": test_case_ids},
        }
        if name:
            data["name"] = name
        return PlatformAPIHandler.make_request(region, endpoint, "POST", data=data)

    @staticmethod
    def export_custom_metrics(region: str, account_id: str, project_id: str) -> dict:
        """Export all custom metrics for a project as a YAML-parsed dict.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID.

        Returns:
            dict: Mapping of metric name to metric definition.
        """
        endpoint = CUSTOM_METRICS_EXPORT_URL.format(account_id=account_id, project_id=project_id)
        return PlatformAPIHandler.make_request(region, endpoint, "GET", response_format="yaml")

    @staticmethod
    def get_custom_metrics(region: str, account_id: str, project_id: str) -> list[dict]:
        """List all custom metrics for a project.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID.

        Returns:
            list[dict]: List of custom metric records.
        """
        endpoint = CUSTOM_METRICS_URL.format(account_id=account_id, project_id=project_id)
        result = PlatformAPIHandler.make_request(region, endpoint, "GET")
        if isinstance(result, list):
            return result
        return result.get("metrics", result.get("data", []))

    @staticmethod
    def create_custom_metric(region: str, account_id: str, project_id: str, data: dict) -> dict:
        """Create a new custom metric.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID.
            data: Metric payload — name, type, description, expected_values, api.

        Returns:
            dict: The created metric record.
        """
        endpoint = CUSTOM_METRICS_URL.format(account_id=account_id, project_id=project_id)
        return PlatformAPIHandler.make_request(region, endpoint, "POST", data=data)

    @staticmethod
    def update_custom_metric(
        region: str,
        account_id: str,
        project_id: str,
        metric_name: str,
        data: dict,
    ) -> dict:
        """Update an existing custom metric.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID.
            metric_name: Name of the metric to update.
            data: Fields to update — description, expected_values, active, api.

        Returns:
            dict: The updated metric record.
        """
        endpoint = CUSTOM_METRIC_URL.format(
            account_id=account_id, project_id=project_id, metric_name=metric_name
        )
        return PlatformAPIHandler.make_request(region, endpoint, "PATCH", data=data)

    @staticmethod
    def import_custom_metrics(
        region: str,
        account_id: str,
        project_id: str,
        yaml_content: str,
        dry_run: bool = False,
    ) -> dict:
        """Bulk-import custom metrics from YAML content.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID.
            yaml_content: Raw YAML string with metric definitions.
            dry_run: If True, preview changes without applying.

        Returns:
            dict: Import result with metadata.created and metadata.ignored.
        """
        endpoint = CUSTOM_METRICS_IMPORT_URL.format(account_id=account_id, project_id=project_id)
        params = {"type": "yaml", "dry_run": str(dry_run).lower()}
        files = {
            "yaml": (
                "metrics.yaml",
                io.BytesIO(yaml_content.encode("utf-8")),
                "application/x-yaml",
            )
        }
        return PlatformAPIHandler.make_request(region, endpoint, "POST", params=params, files=files)

    @staticmethod
    def preview_metrics_import(
        region: str,
        account_id: str,
        project_id: str,
        local_metric_names: set[str],
    ) -> dict[str, list[str]]:
        """Compare local metric names against remote to preview an import.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID.
            local_metric_names: Set of metric names from the local YAML file.

        Returns:
            dict with keys ``would_create``, ``would_skip``, and ``remote_only``,
            each a sorted list of metric names.
        """
        remote_metrics = PlatformAPIHandler.get_custom_metrics(region, account_id, project_id)
        remote_names = {m["name"] for m in remote_metrics if "name" in m}

        return {
            "would_create": sorted(local_metric_names - remote_names),
            "would_skip": sorted(local_metric_names & remote_names),
            "remote_only": sorted(remote_names - local_metric_names),
        }

    def list_rtc_configs(
        region: str,
        project_id: str,
    ) -> dict:
        """List all RTC config pages for a project.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).

        Returns:
            dict: The API response with all RTC configs.
        """
        endpoint = RTC_CONFIGS_URL.format(project_id=project_id)
        return PlatformAPIHandler.make_request(region, endpoint, "GET")

    @staticmethod
    def get_rtc_config(
        region: str,
        project_id: str,
        client_env: str,
    ) -> dict:
        """Get RTC config for a specific environment.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            client_env: The environment (sandbox, pre-release, live).

        Returns:
            dict: The RTC config with schema, variables, clientEnv, lastUpdated.
        """
        endpoint = RTC_CONFIG_URL.format(project_id=project_id, client_env=client_env)
        return PlatformAPIHandler.make_request(region, endpoint, "GET")

    @staticmethod
    def put_rtc_schema(
        region: str,
        project_id: str,
        client_env: str,
        schema: dict,
    ) -> dict:
        """Update the RTC schema for an environment.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            client_env: The environment (sandbox, pre-release, live).
            schema: The JSON Schema Draft 7 object.

        Returns:
            dict: The updated RTC config.
        """
        endpoint = RTC_SCHEMA_URL.format(project_id=project_id, client_env=client_env)
        data = {"schema": schema}
        return PlatformAPIHandler.make_request(region, endpoint, "PUT", data=data)

    @staticmethod
    def patch_rtc_variables(
        region: str,
        project_id: str,
        client_env: str,
        variables: dict,
    ) -> dict:
        """Update the RTC variables (data) for an environment.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            client_env: The environment (sandbox, pre-release, live).
            variables: The config variables object.

        Returns:
            dict: The updated RTC config.
        """
        endpoint = RTC_VARIABLES_URL.format(project_id=project_id, client_env=client_env)
        data = {"variables": variables}
        return PlatformAPIHandler.make_request(region, endpoint, "PATCH", data=data)

    @staticmethod
    def list_functions(region: str, project_id: str, branch_id: str) -> list[dict]:
        """List a branch's active functions.

        Not exposed as its own CLI command — used internally to resolve a
        function name to its ID (e.g. for ``poly functions execute``).

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            branch_id: The branch ID.

        Returns:
            list[dict]: The branch's active functions, each with "id" and "name".
        """
        endpoint = FUNCTIONS_URL.format(project_id=project_id, branch_id=branch_id)
        return PlatformAPIHandler.make_request(region, endpoint, "GET")

    @staticmethod
    def execute_function(
        region: str,
        project_id: str,
        branch_id: str,
        function_id: str,
        args: dict,
    ) -> dict:
        """Execute a function with the given arguments.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            branch_id: The branch ID.
            function_id: The function ID.
            args: The arguments to pass to the function.

        Returns:
            dict: {"body": ..., "logs": [...], "runtime": ...}.
        """
        endpoint = FUNCTION_EXECUTE_URL.format(
            project_id=project_id, branch_id=branch_id, function_id=function_id
        )
        return PlatformAPIHandler.make_request(region, endpoint, "POST", data={"args": args})

    @staticmethod
    def validate_functions(region: str, project_id: str, branch_id: str) -> dict:
        """Validate all functions on a branch for orphaned refs and syntax errors.

        Args:
            region: The region name.
            project_id: The project ID (agent ID).
            branch_id: The branch ID.

        Returns:
            dict: {"valid": bool, "issues": [...]}.
        """
        endpoint = FUNCTIONS_VALIDATE_URL.format(project_id=project_id, branch_id=branch_id)
        return PlatformAPIHandler.make_request(region, endpoint, "POST")

    @staticmethod
    def validate_outbound_campaign(
        region: str, account_id: str, project_id: str, branch_id: str, campaign_id: str
    ) -> dict:
        """Validate a campaign as it is on `branch_id`.

        Args:
            region: The region name.
            account_id: The account ID.
            project_id: The project ID (agent ID).
            branch_id: The branch ID.
            campaign_id: The campaign ID.

        Returns:
            dict: {"valid": bool, "errors": [...], "warnings": [...]}.
        """
        endpoint = OUTBOUND_CAMPAIGN_URL.format(
            account_id=account_id,
            project_id=project_id,
            branch_id=quote(branch_id, safe=""),
            path=f"{quote(campaign_id, safe='')}/validate",
        )
        return PlatformAPIHandler.make_request(
            region, endpoint, "POST", timeout=OUTBOUND_CAMPAIGN_REQUEST_TIMEOUT
        )

    @staticmethod
    def dry_run_outbound_campaign(
        region: str,
        account_id: str,
        project_id: str,
        branch_id: str,
        campaign_id: str,
        body: dict,
    ) -> dict:
        """Dry-run a campaign on `branch_id`. Nothing is sent or stored."""
        endpoint = OUTBOUND_CAMPAIGN_URL.format(
            account_id=account_id,
            project_id=project_id,
            branch_id=quote(branch_id, safe=""),
            path=f"{quote(campaign_id, safe='')}/dry-run",
        )
        return PlatformAPIHandler.make_request(
            region, endpoint, "POST", data=body, timeout=OUTBOUND_CAMPAIGN_REQUEST_TIMEOUT
        )

    @staticmethod
    def start_outbound_campaign_test_step(
        region: str, account_id: str, project_id: str, campaign_id: str, body: dict
    ) -> dict:
        """Start a real test step of the live campaign, on main."""
        endpoint = OUTBOUND_CAMPAIGN_URL.format(
            account_id=account_id,
            project_id=project_id,
            branch_id="main",
            path=f"{quote(campaign_id, safe='')}/test-steps",
        )
        return PlatformAPIHandler.make_request(
            region, endpoint, "POST", data=body, timeout=OUTBOUND_CAMPAIGN_TEST_START_TIMEOUT
        )

    @staticmethod
    def get_outbound_campaign_test_step(
        region: str, account_id: str, project_id: str, campaign_id: str, step_id: str
    ) -> dict:
        """Read a test step of the live campaign, on main."""
        endpoint = OUTBOUND_CAMPAIGN_URL.format(
            account_id=account_id,
            project_id=project_id,
            branch_id="main",
            path=f"{quote(campaign_id, safe='')}/test-steps/{quote(step_id, safe='')}",
        )
        return PlatformAPIHandler.make_request(
            region, endpoint, "GET", timeout=OUTBOUND_CAMPAIGN_REQUEST_TIMEOUT
        )

    @staticmethod
    def get_available_metrics(region: str, project_id: ty.Optional[str] = None) -> dict:
        """List the metrics that can be queried for an account or project.

        Built-in metrics such as ``poly_score_v2`` are included alongside custom
        ones, so this is the set a ``query`` may name.

        Args:
            region: The region name.
            project_id: Optional project ID to scope the catalog to.

        Returns:
            dict: ``{"metrics": [{name, description, type, values}], "total": int}``.
        """
        params = {"project_id": project_id} if project_id else None
        return PlatformAPIHandler.make_request(region, DATA_METRICS_URL, "GET", params=params)

    @staticmethod
    def query_metric(region: str, body: dict) -> dict:
        """Aggregate one metric over a window, optionally bucketed and grouped.

        Args:
            region: The region name.
            body: The aggregate request body (metric, aggs, window, group_by,
                filters, having, cohort restrictors, sort, pagination).

        Returns:
            dict: ``{"columns": [...], "rows": [[...]], "limit": int, "offset": int}``.
        """
        return PlatformAPIHandler.make_request(
            region, DATA_METRICS_AGGREGATE_URL, "POST", data=body
        )

    @staticmethod
    def search_conversations(region: str, body: dict) -> dict:
        """Search conversations by metric filters, channel, environment and time.

        Args:
            region: The region name.
            body: The search request body.

        Returns:
            dict: ``{"conversations": [...], "total": int, "limit": int, "offset": int}``.
        """
        return PlatformAPIHandler.make_request(
            region, DATA_CONVERSATIONS_SEARCH_URL, "POST", data=body
        )

    @staticmethod
    def search_transcripts(region: str, params: dict) -> dict:
        """Full-text search over transcript turns with surrounding context.

        Args:
            region: The region name.
            params: Query parameters: ``q`` (required), ``project_id``, ``from``,
                ``to``, ``context_turns``, ``limit``, ``offset``.

        Returns:
            dict: ``{"results": [...], "total": int, "limit": int, "offset": int}``.
        """
        return PlatformAPIHandler.make_request(
            region, DATA_TRANSCRIPTS_SEARCH_URL, "GET", params=params
        )

    @staticmethod
    def get_transcript(region: str, conversation_id: str, project_id: str) -> dict:
        """Fetch every turn of one conversation, in order.

        Args:
            region: The region name.
            conversation_id: The conversation ID.
            project_id: The project the conversation belongs to.

        Returns:
            dict: ``{"conversation_id", "project_id", "turns": [...], "total_turns"}``.
        """
        endpoint = DATA_TRANSCRIPT_URL.format(conversation_id=conversation_id)
        return PlatformAPIHandler.make_request(
            region, endpoint, "GET", params={"project_id": project_id}
        )

    @staticmethod
    def get_llm_models(region: str) -> list[dict]:
        """Get the list of available LLM models.

        Args:
            region: The region name.

        Returns:
            list[dict]: The available LLM models.
        """
        endpoint = LLM_MODELS_API
        return PlatformAPIHandler.make_request(region, endpoint, "GET")

    @staticmethod
    def get_asr_models(region: str) -> list[dict]:
        """Get the list of available ASR models.

        Args:
            region: The region name.

        Returns:
            list[dict]: The available ASR models.
        """
        endpoint = ASR_MODELS_API
        return PlatformAPIHandler.make_request(region, endpoint, "GET")
