---
title: Speech recognition
description: Configure how the agent processes spoken input on the voice channel.
---

# Speech recognition

<p class="lead">
Speech recognition resources control how the agent processes user speech input on the voice channel.
</p>

These resources live under `voice/speech_recognition/` and are used to tune how the agent listens, recognizes, and post-processes spoken input.

!!! note "ASR settings are platform-provisioned — update only"
    `asr_settings.yaml` is pulled for every project with a voice channel. It can be updated with `poly push` but not created or deleted. See the [equivalent note on agent settings](./agent_settings.md) for details.

!!! info "Modular mode only"
    Keyphrase boosting and transcript corrections only apply in modular mode, where separate components handle speech recognition and language processing. Projects in speech-native mode, such as Dialog-RSN-1, don't use them.

## Location

~~~text
voice/speech_recognition/
├── asr_settings.yaml
├── keyphrase_boosting.yaml
└── transcript_corrections.yaml
~~~

All three files are voice-specific. Only `asr_settings.yaml` is the core settings file; the others are optional.

## What speech recognition controls

<div class="grid cards" markdown>

-   **ASR settings**

    ---

    Configure turn-taking: speech end delay and barge-in.

-   **Keyphrase boosting**

    ---

    Bias recognition toward specific words or phrases.

-   **Transcript corrections**

    ---

    Apply regex-based corrections after speech recognition.

</div>

## ASR settings

ASR settings are defined in:

~~~text
voice/speech_recognition/asr_settings.yaml
~~~

They hold the voice channel's speech recognition model and turn-taking settings, and apply to the whole voice channel. Individual flow steps can override barge-in, ASR provider, VAD, and LLM settings for a single turn — see [ASR override](./flows.md#asr-override) and [barge-in](./flows.md#barge-in) in the flows reference.

`asr_model` is optional: left out, the voice channel uses Auto, and removing it resets it on the next push. Give the model's `name`, as [`poly library asr`](../cli/library.md#poly-library-asr) lists it. `poly pull` writes the `provider` and `model` IDs Dialog Studio stores, instead of a name, when there's no saved list for the region, the list doesn't have the model, or more than one model in the list has its name. The IDs keep working.

`speech_end_delay_ms` is optional: left out, it uses the platform default, and removing it resets it on the next push.

`barge_in` is always in the file, and can't be removed: set `enabled: false` to turn barge-in off. Older projects that set barge-in with Dialog Studio's earlier ASR setting pull `enabled` from that setting, and the first change you push to `barge_in` stores the whole section.

### Fields

| Field | Description |
|---|---|
| `asr_model` | The voice channel's speech recognition model, by `name`. |
| `speech_end_delay_ms` | How long the caller must be silent, in milliseconds, before the agent treats their turn as finished. |
| `barge_in` | Whether the caller can interrupt the agent: `enabled`, `allow_on_first_turn` and `max_per_call`. |

### Example

~~~yaml
asr_model:
  name: Deepgram Nova 3

speech_end_delay_ms: 800

barge_in:
  enabled: true
  allow_on_first_turn: false
  max_per_call: 5
~~~

!!! note "Projects with a managed voice configuration"
    If PolyAI manages your project's voice configuration, `speech_end_delay_ms` is overwritten at runtime. It's still pulled and pushed, but has no effect. You can check on your project's **Voice › Model** page in Dialog Studio, which shows a **Best defaults** tag when the configuration is managed.

## Keyphrase boosting

Keyphrase boosting is defined in:

~~~text
voice/speech_recognition/keyphrase_boosting.yaml
~~~

It biases the recognizer toward specific words or phrases, which is useful for:

- brand names
- product names
- specialist terminology
- domain-specific jargon

### Structure

A `keyphrases` list where each entry includes:

| Field | Required | Description |
|---|---|---|
| `keyphrase` | Yes | The word or phrase to boost |
| `level` | No | Boost strength: `default`, `boosted`, or `maximum`. Default: `default`. |

### Example

~~~yaml
keyphrases:
  - keyphrase: PolyAI
    level: maximum
  - keyphrase: reservation
    level: boosted
  - keyphrase: check-in
    level: default
~~~

## Transcript corrections

Transcript corrections are defined in:

~~~text
voice/speech_recognition/transcript_corrections.yaml
~~~

These rules post-process ASR output to fix common misrecognitions.

They are especially useful for:

- email domains
- repeated digits
- domain-specific phrases
- spoken forms that should be normalized into machine-friendly text

### Structure

A `corrections` list where each entry includes:

| Field | Required | Description |
|---|---|---|
| `name` | Yes | Identifier for the correction group |
| `description` | No | Explains what the correction fixes |
| `regular_expressions` | Yes | Regex rules used for correction |

Each regex rule can include:

| Field | Required | Description |
|---|---|---|
| `regular_expression` | Yes | Pattern to match |
| `replacement` | Yes | Replacement text (supports capture groups like `\1`) |
| `replacement_type` | No | `full` or `partial` / `substring`. Default: `full`. |

### Example

~~~yaml
corrections:
  - name: Email domain fix
    description: Correct common email domain misrecognitions
    regular_expressions:
      - regular_expression: at gmail dot com
        replacement: "@gmail.com"
        replacement_type: full
      - regular_expression: at hotmail dot com
        replacement: "@hotmail.com"
        replacement_type: full

  - name: Number normalization
    description: Normalize spoken numbers to digits
    regular_expressions:
      - regular_expression: \bdouble (\d)\b
        replacement: \1\1
        replacement_type: partial
~~~

## Validation

- `asr_model` takes either a `name` or the model's `provider` and `model`, not both. A `name` must be in the region's list, which [`poly library asr`](../cli/library.md#poly-library-asr) shows, and only one model in the list may have it. With no saved list, `poly validate` and `poly push` refuse the name and say to run `poly library refresh`. A `provider` and `model` that aren't in the list only warn.
- `asr_model` and `speech_end_delay_ms` can't be set while the voice channel's [language model](./voice_settings.md#language-model) is end to end, since neither applies then. Remove them, or choose a language model that isn't end to end.
- `speech_end_delay_ms` must be a whole number between 200 and 1500.
- `barge_in` can't be removed; set `enabled: false` instead.
- `barge_in.max_per_call` can't be negative.
- Keys inside a section must be ones listed above, so a misspelt key is an error rather than being ignored.
- Each keyphrase must be non-empty, with a `level` of `default`, `boosted`, or `maximum`.
- Keyphrases must be unique once trimmed and lowercased — Dialog Studio treats `Infusion Sets` and `infusion sets` as the same phrase, and rejects a project that keeps both.
- Each transcript correction needs a unique `name` and at least one regex rule, and every rule needs a `regular_expression`.
- `replacement_type` must be one of `full`, `partial`, or `substring`.

## Best practices

- use `keyphrase_boosting` for terms the recognizer is likely to miss
- keep boosted keyphrases focused and specific
- keep each keyphrase unique after trimming and lowercasing
- use transcript corrections for common, repeated recognition errors
- avoid overly broad regex rules that may alter normal input unexpectedly
- change `speech_end_delay_ms` in small steps: lower values respond faster but cut off callers who pause mid-sentence
- leave `speech_end_delay_ms` out unless you need a value other than the platform default

!!! tip "Use the lightest possible intervention"

    Start with the default settings, then add boosting or transcript corrections only where recognition problems are actually recurring.

## Related pages

<div class="grid cards" markdown>

-   **Voice settings**

    ---

    See how speech recognition fits into the wider voice-channel configuration.
    [Open voice settings](./voice_settings.md)

-   **Response control**

    ---

    Configure what happens to output before it is spoken.
    [Open response control](./response_control.md)

</div>