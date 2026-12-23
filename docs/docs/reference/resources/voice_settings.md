---
title: Voice settings
description: Configure how the agent behaves on the voice channel, including greetings, style guidance, disclaimers, filler phrases and background ambience.
---

# Voice settings

<p class="lead">
Voice settings configure how the agent behaves on the voice channel.
They are defined in <code>voice/configuration.yaml</code>.
</p>

Voice settings control what the agent says at the start of a call and how it should sound throughout the conversation.

## Location

~~~text
voice/
├── configuration.yaml
└── safety_filters.yaml       # Optional
~~~

Dialog Studio creates the greeting, style prompt, disclaimer message and safety filters with the project. `poly push` updates them but can't create or delete them.

## What voice settings control

<div class="grid cards" markdown>

-   **Language model**

    ---

    The model that runs the agent on calls.

-   **Greeting**

    ---

    The first message the agent speaks when a call starts.

-   **Style prompt**

    ---

    Channel-specific instructions that shape how the agent speaks.

-   **Disclaimer message**

    ---

    An optional message played before the greeting, such as a recording notice.

-   **Filler phrases**

    ---

    Phrases the agent says while the caller waits on a slow turn.

-   **Background ambience**

    ---

    Background sound played under the agent's speech.

-   **Safety filters**

    ---

    Optional voice-channel content safety filter overrides.

</div>

## Language model

The model that runs the agent on the voice channel, set in `llm`.

### Fields

| Field | Description |
|---|---|
| `name` | Model to use, by the name [`poly library llm`](../cli/library.md#poly-library-llm) lists |

### Example

~~~yaml
llm:
  name: PolyAI Raven 3.5
~~~

`poly pull` writes the `model_id` Dialog Studio stores, instead of a name, when there's no saved list for the region, the list doesn't have the model, or more than one model in the list has its name. The ID keeps working.

An end-to-end model handles speech itself, so the voice channel's ASR model and speech end delay don't apply with one. See [speech recognition](./speech_recognition.md#asr-settings).

## Greeting

The greeting is the first message the agent speaks when a call starts.

### Fields

| Field | Required | Description |
|---|---|---|
| `welcome_message` | No | Text of the greeting. Can be empty. Supports [`{{attr:...}}`](./variants.md), [`{{vrbl:...}}`](./variables.md), and [`{{tn:...}}`](./translations.md) references. With `mode: prompt`, this is the fallback the agent says if it can't generate the greeting. |
| `language_code` | No | BCP-47 language code, for example `en-GB` or `en-US`. Defaults to `en-GB`. |
| `mode` | No | How the greeting is produced: `utterance` says `welcome_message` word for word, and `prompt` has the agent write the greeting from `prompt` when the call starts. Left out, the greeting is said word for word. |
| `prompt` | When `mode` is `prompt` | Instructions the agent follows to write the greeting. Supports the same references as `welcome_message`. Can't be empty when `mode` is `prompt`. |

### Example

~~~yaml
greeting:
  welcome_message: Hello! Welcome to our service. How can I assist you today?
  language_code: en-GB
~~~

### Generated greeting

With `mode: prompt`, the agent writes the greeting at the start of each call, after the start function runs, using the project's own model. The instructions can use any variable the start function sets, so the greeting can depend on who's calling. If the greeting isn't ready in time, or generation fails, the agent says `welcome_message` instead.

The greeting is written from `prompt` alone: it doesn't see the agent's rules, topics, flows or functions. Put everything the greeting needs into `prompt` and the variables it uses. The caller hasn't been verified yet when the greeting plays, so give it only what it's fine to say out loud.

~~~yaml
greeting:
  welcome_message: Thanks for calling. How can I help?
  language_code: en-GB
  mode: prompt
  prompt: >-
    Greet the caller. Their first name is {{vrbl:first_name}} and our records show
    {{vrbl:caller_context}} (either may be empty). If the records show an obvious reason
    they're calling, mention it briefly and ask if that's why. Otherwise ask how you can help.
~~~

!!! info "A start function utterance replaces the greeting"

    If [`start_function.py`](./functions.md#start-function) produces an utterance on the first turn (via `conv.say()` or a returned string), it replaces `welcome_message` — the configured greeting is not played, and no error is raised.

## Style prompt

The style prompt contains channel-specific instructions that shape how the agent speaks.

Use this for voice-specific guidance such as:

- phrasing
- verbosity
- spoken tone
- conversational pacing

This is separate from the agent's broader persona. Use it to shape how the agent should sound specifically on phone calls.

### Fields

| Field | Required | Description |
|---|---|---|
| `prompt` | No | Free-text style instructions. Resource references are not allowed. |

### Example

~~~yaml
style_prompt:
  prompt: You are a helpful and professional customer service assistant. Use natural, conversational phrasing.
~~~

## Disclaimer message

A disclaimer message is an optional notice played at the start of a call before the greeting.

Typical examples include:

- recording notices
- compliance messages
- service disclaimers

### Fields

| Field | Required | Description |
|---|---|---|
| `message` | No | Disclaimer text. Supports [`{{attr:...}}`](./variants.md), [`{{vrbl:...}}`](./variables.md), and [`{{tn:...}}`](./translations.md) references. |
| `enabled` | No | Whether the disclaimer is played. |
| `language_code` | No | BCP-47 language code for the disclaimer. Defaults to `en-GB`. |

### Example

~~~yaml
disclaimer_messages:
  message: This conversation may be recorded for quality assurance.
  enabled: true
  language_code: en-GB
~~~

## Filler phrases

Filler phrases are what the agent says while the caller waits on a slow turn, such as a long function call. The section is optional; removing it resets filler phrases to the platform default, which is off.

### Fields

| Field | Description |
|---|---|
| `enabled` | Whether filler phrases are played. |
| `phrases` | The phrases to say. |
| `randomize` | Whether to pick phrases in random order. |
| `initial_interval_seconds` | How long to wait before the first phrase. |
| `interval_seconds` | How long to wait between phrases. |

### Example

~~~yaml
filler_phrases:
  enabled: true
  phrases:
    - One moment...
    - Just a second...
  randomize: true
  initial_interval_seconds: 2.5
  interval_seconds: 5
~~~

## Background ambience

Background ambience is a sound played under the agent's speech, such as office noise. The section appears once ambience has been set. To turn it off, set `enabled: false`; the section can't be removed.

### Fields

| Field | Description |
|---|---|
| `enabled` | Whether ambience is played. |
| `preset` | One of `office-ambiance`, `restaurant-ambiance` or `whitenoise-subtle`. |
| `loudness` | Volume in dB. Dialog Studio shows -70 dB as volume 0 and -20 dB as volume 100. |

### Example

~~~yaml
background_ambience:
  enabled: false
  preset: office-ambiance
  loudness: -50
~~~

## Safety filters

`voice/safety_filters.yaml` is an optional file that overrides the project-level safety filter settings for the voice channel. When present, it takes precedence over `agent_settings/safety_filters.yaml` for voice interactions.

See the [Safety filters reference](./safety_filters.md) for the full schema, field descriptions, and examples.

## Full example

~~~yaml
llm:
  name: PolyAI Raven 3.5

greeting:
  welcome_message: Hello! Welcome to our service. Your account shows {{attr:member_status}}. How can I assist you today?
  language_code: en-GB

style_prompt:
  prompt: You are a helpful and professional customer service assistant.

disclaimer_messages:
  message: This conversation may be recorded for quality assurance.
  enabled: true
  language_code: en-GB

filler_phrases:
  enabled: true
  phrases:
    - One moment...
    - Just a second...
  randomize: true
  initial_interval_seconds: 2.5
  interval_seconds: 5

background_ambience:
  enabled: false
  preset: office-ambiance
  loudness: -50
~~~

## Validation

- `llm` takes either a `name` or a `model_id`, not both. A `name` must be in the region's list, which [`poly library llm`](../cli/library.md#poly-library-llm) shows, and only one model in the list may have it. With no saved list, `poly validate` and `poly push` refuse the name and say to run `poly library refresh`. A `model_id` that isn't in the list only warns.
- `llm` can't be removed once it exists; set the model the channel should use instead.
- `greeting.mode`, when set, must be `utterance` or `prompt`.
- `greeting.prompt` is required and must not be empty when `mode` is `prompt`. It is validated for the same [`{{attr:...}}`](./variants.md), [`{{vrbl:...}}`](./variables.md), and [`{{tn:...}}`](./translations.md) references as `welcome_message`.
- `filler_phrases.initial_interval_seconds` must be at least 0.5, and `interval_seconds` at least 1. An enabled `filler_phrases` needs at least one phrase.
- `background_ambience` can't be removed once it exists; set `enabled: false` instead.
- `background_ambience` needs a `preset`, and `loudness` must be between -70 and -20. A preset Dialog Studio doesn't know is a warning, not an error.
- Keys inside `filler_phrases` and `background_ambience` must be ones listed above, so a misspelt key is an error rather than being ignored.

## Related pages

<div class="grid cards" markdown>

-   **Safety filters**

    ---

    Configure content safety filtering at the project and channel level.
    [Open safety filters](./safety_filters.md)

-   **Speech recognition**

    ---

    Configure turn-taking, keyphrase boosting, and transcript corrections.
    [Open speech recognition](./speech_recognition.md)

-   **Response control**

    ---

    Configure pronunciations and phrase filtering before output is spoken.
    [Open response control](./response_control.md)

</div>
