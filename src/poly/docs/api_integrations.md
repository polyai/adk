# API Integrations

## Purpose

API integrations let you define external HTTP APIs in your project and call them from [functions](functions.md) and [flows](flows.md) without writing custom request code. Use them when your agent needs to:

- Fetch or send data to an external system (CRM, ticketing, booking, payments)
- Call internal services with a shared, inspectable definition
- Avoid maintaining custom HTTP logic inside function code

## Location

`config/api_integrations.yaml`. Integrations are listed under the `api_integrations` key.

## Structure

Each API integration has:

- **name**: Identifier for the API, unique within the file. Becomes the namespace at runtime: `conv.api.<name>`, or `conv.connectors.<name>` for an MCP integration. At least 2 characters: lowercase letters, digits and underscores, starting with a letter or underscore.
- **description**: Optional description of what the API is used for.
- **kind**: Optional. `mcp` for an integration whose operations are an MCP server's tools (see [MCP integrations](#mcp-integrations)); left out for an HTTP API. To change it on an existing integration, rewrite or remove its operations to fit the new kind in the same push: `poly push` deletes the old operations and creates the file's, and the integration keeps its credentials.
- **environments**: Per-environment config (see below).
- **operations**: List of HTTP operations (method, name, resource path).

## Environments

Each integration supports separate configuration for:

- **sandbox**: what your branches call when you chat with or test them
- **pre_release**: staging
- **live**: what callers reach

Per environment you set:

- **base_url**: Base URL for that environment (e.g. `https://website.com`).
- **auth_type**: Authentication type (`none`, `basic`, `apiKey`, `oauth2`, `oauth2_client_credentials` or `jwt_client_assertion`).

This lets a branch call a test API while live calls production, without changing code.

## Operations

Each operation is one HTTP endpoint. You define:

- **name**: Operation name, unique within the integration; used at runtime as `conv.api.<api_name>.<operation_name>(...)`, or `conv.connectors.<api_name>.<operation_name>(...)` on an MCP integration. Lowercase letters, digits and underscores, starting with a letter or underscore.
- **description**: Optional note on what the operation does (up to 1000 characters).
- **method**: HTTP method (e.g. `GET`, `POST`, `PUT`, `DELETE`).
- **resource**: Path template (e.g. `/tickets/{id}`). Path variables are exposed as arguments when calling the operation.
- **headers**: Optional mapping of header name to value, sent on every call to the operation (up to 50). `Authorization` and `Host` come from the environment config and can't be set here. Quote a value YAML would otherwise read as a number, date, list or mapping (`X-Version: '1.10'`).
- **request_query_schema**: Optional JSON Schema (2020-12) for the query parameters, written as a YAML mapping.
- **request_body_schema**: Optional JSON Schema for the request body. Not allowed on `GET` or `DELETE`.
- **response_schemas**: Optional mapping from a response key to a JSON Schema for that response body. Keys are a status code (`'200'`), a status class (`'4XX'`) or `default`. An unquoted `200:` is read as the text `'200'`, and `poly pull` writes status keys quoted.
- **schema_source**: Where the schemas came from: `observed`, `openapi` or `default`. Hand-written schemas are `manual`, the default, which the file never spells out: a schema without the key is pushed as `manual`, and `poly pull` omits the key for one. The label is pushed as the file has it, so after editing a schema by hand, delete `schema_source` to mark it `manual`.

The optional fields are omitted from the file when empty, and removing one from the file clears it in Dialog Studio on the next push.

Schemas are nested YAML, not JSON strings, so quote values YAML would otherwise type for you (`type: "null"`, a `pattern` or `const` that looks like a date or number). Each schema must pass the JSON Schema 2020-12 meta-schema, nest objects and arrays at most 64 levels deep and stay under 64 KB as compact JSON. A `pattern` is a JavaScript regular expression, which Dialog Studio checks on push.

## MCP integrations

An integration with `kind: mcp` points at an MCP server that speaks Streamable HTTP. Each environment's `base_url` is the server's URL, and `auth_type` works as it does for an HTTP API. Its operations are the server's tools, written with the same fields:

- **method**: Always `POST`.
- **resource**: The tool's name, as the server lists it. Each tool appears in one operation only.
- **request_body_schema**: The tool's input schema.
- **response_schemas**: The tool's output schema, under `default` only.
- **request_query_schema**: Not allowed.
- **mcp_annotations**: Optional. The tool's annotations as the server lists them, such as `title` (text) and `readOnlyHint`, `destructiveHint`, `idempotentHint` and `openWorldHint` (`true` or `false`), at most 4096 characters as JSON. Only an MCP integration's operations have them.

Call a tool with `conv.connectors.<api_name>.<operation_name>(...)`, passing the tool's arguments as keyword arguments; positional arguments are refused. It returns an `McpToolResult`: `.text` (the text content), `.structured` (the structured content), `.is_error` (the tool reported a failure) and `.raise_for_error()`. A JSON-RPC error from the server raises `McpError`. MCP integrations aren't available on `conv.api`.

```yaml
api_integrations:
  - name: weather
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
        method: POST
        resource: get-forecast
        request_body_schema:
          type: object
          properties:
            city:
              type: string
        mcp_annotations:
          readOnlyHint: true
```

```python
result = conv.connectors.weather.get_forecast(city="Paris")
return {"content": result.text}
```

An MCP integration is for functions and flows to call a server's tools. A server in `config/mcp.yaml` ([MCP servers](mcp.md)) instead gives its tools to the agent's model, which chooses when to call them during a conversation. Use an MCP integration when your code should call the tools, and `config/mcp.yaml` when the model should.

## Usage

- **In functions and flows**: Call an operation with `conv.api.<api_name>.<operation_name>(...)`. Path variables can be positional or keyword arguments.
- **Return value**: Calls return a `requests.Response`-like object — use `response.status_code`, `response.text`, `response.json()` as usual.
- **Query, body, headers**: Operations accept keyword arguments for `params`, `json`, `headers`, etc., similar to a standard HTTP client.
- **Authentication**: Configured at the API level per environment; credentials are managed by Dialog Studio and are not stored in the YAML or embedded in flows and functions.

## Example

```yaml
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
```

In a function you might call:

```python
response = conv.api.salesforce.get_contact("123")
data = response.json()
return {"content": f"Status: {data.get('status', 'unknown')}."}
```

```python
response = conv.api.salesforce.update_contact(
    params={"id": "123"},
    json={"phone_number": "456"}
)
```

## Testing with mocked responses

A conversation that branches on an operation's response (e.g. slot negotiation, availability checks) needs that response to be deterministic to test reliably. Test cases can mock an operation's response per test — see [Tests: API mocks](tests.md#api-mocks).