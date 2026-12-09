---
title: Chat settings
description: Configure how the agent behaves on the web chat channel.
---

# Chat settings

<p class="lead">
Chat settings configure how the agent behaves on the web chat channel.
They are defined in <code>chat/configuration.yaml</code>.
</p>

!!! note "Platform-provisioned — update only"
    Chat settings are created automatically when a project is created. They can be updated with `poly push` but not created from scratch. See the [equivalent note on agent settings](./agent_settings.md) for details.

## Location

~~~text
chat/
├── configuration.yaml
└── safety_filters.yaml       # Optional
~~~

## What chat settings control

<div class="grid cards" markdown>

-   **Language model**

    ---

    The model that runs the agent in web chat.

-   **Greeting**

    ---

    The first message the agent sends when a chat session starts.

-   **Style prompt**

    ---

    Channel-specific instructions that shape how the agent writes in chat.

-   **Safety filters**

    ---

    Optional chat-channel content safety filter overrides.

</div>

## Language model

The model that runs the agent in web chat, set in `llm`.

### Fields

| Field | Description |
|---|---|
| `name` | Model to use, by the name [`poly library llm`](../cli/library.md#poly-library-llm) lists. It must be one that works in web chat |

### Example

~~~yaml
llm:
  name: GPT-4.1 mini
~~~

`poly pull` writes the `model_id` Dialog Studio stores, instead of a name, when there's no saved list for the region, the list doesn't have the model, or more than one model in the list has its name. The ID keeps working.

## Greeting

The greeting is the first message the agent sends when a chat session starts.

### Fields

| Field | Required | Description |
|---|---|---|
| `welcome_message` | No | Text of the greeting. Can be empty. Supports [`{{attr:...}}`](./variants.md), [`{{vrbl:...}}`](./variables.md), and [`{{tn:...}}`](./translations.md) references. |
| `language_code` | Yes | BCP-47 language code, for example `en-GB` or `en-US`. |

### Example

~~~yaml
greeting:
  welcome_message: Hi there! How can I help you today?
  language_code: en-GB
~~~

!!! info "A start function utterance replaces the greeting"

    If [`start_function.py`](./functions.md#start-function) produces an utterance on the first turn (via `conv.say()` or a returned string), it replaces `welcome_message` — the configured greeting is not sent, and no error is raised.

## Style prompt

The style prompt contains channel-specific instructions that shape how the agent writes.

Use this for chat-specific guidance such as:

- keeping responses concise
- using bullet points for lists
- adjusting formatting for readability

This is separate from the agent's broader persona. Use it to control how the agent communicates specifically in web chat.

### Fields

| Field | Required | Description |
|---|---|---|
| `prompt` | No | Free-text style instructions. Resource references are not allowed. |

### Example

~~~yaml
style_prompt:
  prompt: You are a helpful and professional web chat assistant. Keep responses concise and use formatting where appropriate.
~~~

!!! tip "Keep chat guidance channel-specific"

    Use the style prompt for instructions that only apply to chat, such as formatting, brevity, or written tone. Use agent settings for broader identity and behavioral guidance.

## Safety filters

`chat/safety_filters.yaml` is an optional file that overrides the project-level safety filter settings for the chat channel. When present, it takes precedence over `agent_settings/safety_filters.yaml` for chat interactions.

See the [Safety filters reference](./safety_filters.md) for the full schema, field descriptions, and examples.

## Validation

- Chat language model, greeting, style prompt, and safety filters are validated as a set: if any one of `chat/configuration.yaml`'s `llm`, `greeting` or `style_prompt` sections or `chat/safety_filters.yaml` is present locally, the others must be present as well. `poly push` fails with a "Webchat config resources must all be present together" error if one is missing.
- `llm` takes either a `name` or a `model_id`, not both. A `name` must be in the region's list, which [`poly library llm`](../cli/library.md#poly-library-llm) shows, and only one model in the list may have it. With no saved list, `poly validate` and `poly push` refuse the name and say to run `poly library refresh`. A `model_id` that isn't in the list only warns.
- `llm` can't be removed once it exists; set the model the channel should use instead.
- The model must work in web chat: `poly library llm` shows which do.

## Full example

~~~yaml
llm:
  name: GPT-4.1 mini
greeting:
  welcome_message: Hi! How can I help you today?
  language_code: en-GB
style_prompt:
  prompt: You are a helpful and professional web chat assistant. Keep responses concise.
~~~

## Related pages

<div class="grid cards" markdown>

-   **Safety filters**

    ---

    Configure content safety filtering at the project and channel level.
    [Open safety filters](./safety_filters.md)

-   **Agent settings**

    ---

    Define the agent's overall identity, role, and rules.
    [Open agent settings](./agent_settings.md)

-   **Voice settings**

    ---

    Configure the equivalent behavior for the voice channel.
    [Open voice settings](./voice_settings.md)

</div>
