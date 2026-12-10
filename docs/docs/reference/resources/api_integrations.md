---
title: API integrations
description: Define external HTTP APIs in a project and call them from functions and flows without writing custom request code.
---

# API integrations

<p class="lead">
API integrations declare an external HTTP API in YAML, so functions and flows can call it as <code>conv.api.&lt;name&gt;.&lt;operation&gt;(...)</code> instead of hand-rolling request code.
</p>

## Location

~~~text
config/api_integrations.yaml
~~~

All integrations for the project live in this one file, listed under the `api_integrations` key. The file is optional — omit it if the project makes no external HTTP calls.

## What an API integration contains

<div class="grid cards" markdown>

-   **Identity**

    ---

    A name (the runtime namespace) and an optional description.

-   **Environments**

    ---

    Separate base URL and auth type per `sandbox`, `pre-release`, and `live`.

-   **Operations**

    ---

    The HTTP endpoints exposed as callable methods.

</div>

### Fields

| Field | Required | Description |
|---|---|---|
| `name` | Yes | Identifier for the API. Becomes the runtime namespace: `conv.api.<name>`, or `conv.connectors.<name>` for an MCP integration. At least 2 characters, matching `^[a-z_][a-z0-9_]*$` — lowercase letters, digits, and underscores, starting with a letter or underscore. |
| `description` | No | Free-text note on what the API is used for. |
| `kind` | No | `mcp` for an integration whose operations are an MCP server's tools — see [MCP integrations](#mcp-integrations). Left out for an HTTP API. Can change once every operation in the file fits the new kind. |
| `environments` | Yes | Per-environment base URL and auth type — see below. |
| `operations` | No | List of HTTP operations this API exposes — see below. |

### Environments

Each integration configures `sandbox`, `pre-release`, and `live` separately. `sandbox` is what your branches call when you chat with or test them, `pre-release` is staging, and `live` is what callers reach. A branch can call a test API while live calls production, without any change to your code:

| Field | Description |
|---|---|
| `base_url` | Base URL for that environment, e.g. `https://api.example.com`. May be left empty if the environment isn't wired up yet. |
| `auth_type` | One of `none`, `basic`, `apiKey`, `oauth2`, `oauth2_client_credentials`, `jwt_client_assertion`. |

Credentials themselves are managed by Dialog Studio, not stored in the YAML — see [Usage](#usage) below.

### Operations

Each entry is one HTTP endpoint:

| Field | Description |
|---|---|
| `name` | Operation name. Called at runtime as `conv.api.<api_name>.<name>(...)`, or `conv.connectors.<api_name>.<name>(...)` on an MCP integration. Must match `^[a-z_][a-z0-9_]*$`. |
| `description` | Optional note on what the operation does, up to 1000 characters. |
| `method` | One of `GET`, `POST`, `PATCH`, `PUT`, `DELETE`. |
| `resource` | Path template, e.g. `/tickets/{id}`. Path variables become call arguments. |
| `headers` | Optional mapping of header name to value, sent on every call to the operation. Up to 50 headers. `Authorization` and `Host` come from the environment config and can't be set here. |
| `request_query_schema` | Optional [JSON Schema](https://json-schema.org/draft/2020-12){ target="_blank" rel="noopener" } for the query parameters, written as a YAML mapping. |
| `request_body_schema` | Optional JSON Schema for the request body. Not allowed on `GET` or `DELETE`. |
| `response_schemas` | Optional mapping from a response key to a JSON Schema for that response body. Keys are a status code (`'200'`), a status class (`'4XX'`) or `default`. An unquoted `200:` is read as the text `'200'`, and `poly pull` writes status keys quoted. |
| `schema_source` | Where the schemas came from: `observed`, `openapi` or `default`. Hand-written schemas are `manual`, the default, which the file never spells out: a schema without the key is pushed as `manual`, and `poly pull` omits the key for one. The label is pushed as the file has it, so after editing a schema by hand, delete `schema_source` to mark it `manual`. |

The optional fields are omitted from the file when empty, and removing one from the file clears it in Dialog Studio on the next push.

Schemas are nested YAML, not JSON strings, so quote values YAML would otherwise type for you: `type: "null"`, a `pattern` or `const` that looks like a date or a number. Schemas written in Dialog Studio or imported from an OpenAPI document pull down unchanged and push back as they were.

### MCP integrations

An integration with `kind: mcp` points at an [MCP](https://modelcontextprotocol.io){ target="_blank" rel="noopener" } server that speaks Streamable HTTP. Each environment's `base_url` is the server's URL, and `auth_type` works as it does for an HTTP API. Its operations are the server's tools, written with the same fields:

| Field | On an MCP integration |
|---|---|
| `method` | Always `POST`. |
| `resource` | The tool's name, as the server lists it. |
| `request_body_schema` | The tool's input schema. |
| `response_schemas` | The tool's output schema, under `default` only. |
| `request_query_schema` | Not allowed. |
| `mcp_annotations` | Optional. The tool's annotations as the server lists them, such as `title`, `readOnlyHint` and `destructiveHint`. Only an MCP integration's operations have them. |

~~~yaml
api_integrations:
  - name: weather
    description: Forecasts from the weather MCP server
    kind: mcp
    environments:
      sandbox:
        base_url: https://mcp.weather.example.com/mcp
        auth_type: apiKey
      pre-release:
        base_url: https://mcp.weather.example.com/mcp
        auth_type: apiKey
      live:
        base_url: https://mcp.weather.example.com/mcp
        auth_type: apiKey
    operations:
      - name: get_forecast
        description: Forecast for a city
        method: POST
        resource: get-forecast
        request_body_schema:
          type: object
          required: [city]
          properties:
            city:
              type: string
        response_schemas:
          default:
            type: object
            properties:
              summary:
                type: string
        mcp_annotations:
          title: Get forecast
          readOnlyHint: true
~~~

An MCP integration is for functions and flows to call a server's tools. A server in [`config/mcp.yaml`](./mcp.md) instead gives its tools to the agent's model, which chooses when to call them during a conversation. Use an MCP integration when your code should call the tools, and `config/mcp.yaml` when the model should.

### Example

~~~yaml
api_integrations:
  - name: salesforce
    description: CRM and contact lookup
    environments:
      sandbox:
        base_url: https://sandbox-api.salesforce.com
        auth_type: oauth2
      pre-release:
        base_url: https://staging-api.salesforce.com
        auth_type: oauth2
      live:
        base_url: https://api.salesforce.com
        auth_type: oauth2
    operations:
      - name: get_contact
        method: GET
        resource: /contacts/{contact_id}
      - name: update_contact
        description: Change a contact's phone number
        method: PATCH
        resource: /contacts/{contact_id}
        headers:
          Content-Type: application/json
        request_body_schema:
          type: object
          required: [phone_number]
          properties:
            phone_number:
              type: string
        response_schemas:
          '200':
            type: object
            properties:
              id:
                type: string
              phone_number:
                type: string
          default:
            type: object
            properties:
              error:
                type: string
~~~

## Usage

- **Calling an operation** — `conv.api.<api_name>.<operation_name>(...)` from a function or flow. Path variables can be passed positionally or as keyword arguments.
- **Return value** — a `requests.Response`-like object; use `.status_code`, `.text`, and `.json()` as normal.
- **Extra request data** — pass `params`, `json`, `headers`, etc. as keyword arguments, same as a standard HTTP client.
- **Authentication** — configured per environment at the API level; credentials are managed by Dialog Studio and never appear in the YAML or in function/flow code.
- **Calling an MCP tool** — `conv.connectors.<api_name>.<operation_name>(...)`. Every keyword argument is one of the tool's arguments, and positional arguments are refused. It returns an `McpToolResult`: `.text` (the text content), `.structured` (the structured content), `.is_error` (the tool reported a failure) and `.raise_for_error()`. A JSON-RPC error from the server raises `McpError`. MCP integrations aren't available on `conv.api`.

~~~python
response = conv.api.salesforce.get_contact("123")
data = response.json()
return {"content": f"Status: {data.get('status', 'unknown')}."}
~~~

~~~python
response = conv.api.salesforce.update_contact(
    params={"id": "123"},
    json={"phone_number": "456"},
)
~~~

~~~python
result = conv.connectors.weather.get_forecast(city="Paris")
if result.is_error:
    return {"content": "The forecast isn't available right now."}
return {"content": result.text}
~~~

## Validation

- `name` is required, at least 2 characters, and must match `^[a-z_][a-z0-9_]*$`.
- Each integration `name` must be unique.
- Each environment's `base_url` must be a valid `http(s)://` URL, or empty.
- `base_url` cannot be empty when `auth_type` is not `none`.
- `auth_type` must be one of `none`, `basic`, `apiKey`, `oauth2`, `oauth2_client_credentials`,
  `jwt_client_assertion`.
- Every operation needs a `name` matching `^[a-z_][a-z0-9_]*$`, a `method` from the supported set, and a `resource` path matching a valid URL-path pattern (optionally with `{param}` placeholders). On an MCP integration, `resource` is a tool name instead.
- Each operation `name` must be unique within its integration.
- An operation's `description` is at most 1000 characters.
- Header names are HTTP tokens (letters, digits and ``!#$%&'*+-^_`|~``), unique ignoring case, and never `Authorization` or `Host`. Values are text, so quote one YAML would otherwise read as a number, date, list or mapping (`X-Version: '1.10'`); `true` and `false` are sent as written. Values are ASCII with no line breaks or control characters, don't start or end with a space, and are at most 4096 characters. An operation has at most 50 headers.
- Each schema is a mapping that passes the JSON Schema 2020-12 meta-schema, nests objects and arrays at most 64 levels deep, and is at most 64 KB as compact JSON. A `$schema` keyword, if present, must be `https://json-schema.org/draft/2020-12/schema`.
- `request_body_schema` is not allowed on `GET` or `DELETE` operations.
- `response_schemas` keys match `^([1-5]\d{2}|[1-5]XX|default)$`.
- `schema_source` is one of `default`, `manual`, `observed`, `openapi`.
- `kind` is `mcp`, or left out for an HTTP API. To change it on an existing integration, change `kind` and rewrite or remove its operations to fit the new kind in the same push. `poly push` deletes the old operations and creates the file's, and the integration keeps its credentials.
- On an MCP integration, every operation's `method` is `POST`, each tool appears in one operation only, there is no `request_query_schema`, and `response_schemas` has only `default`.
- `mcp_annotations` is only allowed on an MCP integration's operations. It's a mapping whose `title` is text and whose `readOnlyHint`, `destructiveHint`, `idempotentHint` and `openWorldHint` are `true` or `false`, at most 4096 characters as JSON.
- `$ref`, `$id` and `$schema` values must be valid URIs. The ADK does not check this locally; Dialog Studio refuses them on push.
- A `pattern` must compile as a JavaScript regular expression with the `u` flag. Dialog Studio checks this on push; `poly validate` does not, since Python's regex syntax differs.

## Best practices

- name operations for what they do (`get_contact`, not `op1`)
- check `response.status_code` before trusting `response.json()` — a failed call still returns a response object
- keep credentials in Dialog Studio's managed auth, never hard-coded in a function

## Related pages

<div class="grid cards" markdown>

-   **Functions**

    ---

    Call API integrations from global functions, lifecycle hooks, and function steps.
    [Open functions](./functions.md)

-   **Flows**

    ---

    Call API integrations from advanced-step and transition-function prompts.
    [Open flows](./flows.md)

-   **Tests**

    ---

    Mock an operation's response with `api_mocks` so a conversation that branches on it can be tested deterministically.
    [Open tests](./tests.md)

</div>
