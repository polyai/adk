# Speech Recognition

## Overview

Speech recognition resources control how the agent processes user speech input on the voice channel. They live under `voice/speech_recognition/`.

```
voice/speech_recognition/
├── asr_settings.yaml               # ASR model and turn-taking: speech end delay, barge-in
├── keyphrase_boosting.yaml         # Optional - bias ASR toward specific words
└── transcript_corrections.yaml     # Optional - regex corrections on ASR output
```

## ASR Settings (`asr_settings.yaml`)

The voice channel's ASR model and turn-taking. Update only: the file can't be created or deleted.

`asr_model` is optional: left out, the voice channel uses Auto, and removing it resets it on the
next push. Give the model's `name`, as `poly library asr` lists it. A model is pulled as the
`provider` and `model` Dialog Studio stores when there's no saved list, the list doesn't have it,
or more than one model has its name.

`speech_end_delay_ms` is optional: left out, it uses the platform default, and removing it
resets it on the next push.

`barge_in` is always in the file, and can't be removed: set `enabled: false` to turn barge-in
off. Older projects that set barge-in with Dialog Studio's earlier ASR setting pull `enabled`
from that setting, and the first change pushed to `barge_in` stores the whole section.

### Fields
- **asr_model**: The voice channel's speech recognition model.
  - **name** (str) The model's name, as `poly library asr` lists it
- **speech_end_delay_ms** (int): Silence, in milliseconds, before the caller's turn is treated as finished. 200–1500.
- **barge_in**: Whether the caller can interrupt the agent.
  - **enabled** (bool), **allow_on_first_turn** (bool), **max_per_call** (int, 0 or more).

Keys inside a section are checked, so a misspelt key is an error.

An `asr_model` name not in the region's list fails `poly validate`. `asr_model` and
`speech_end_delay_ms` can't be set while the voice channel's language model is end to end, since
neither applies then.

If PolyAI manages the project's voice configuration, `speech_end_delay_ms` is overwritten at
runtime. You can check on the project's **Voice › Model** page in Dialog Studio, which shows a
**Best defaults** tag when it's managed.

### Example
```yaml
asr_model:
  name: Deepgram Nova 3
speech_end_delay_ms: 800
barge_in:
  enabled: true
  allow_on_first_turn: false
  max_per_call: 5
```

These apply to the whole voice channel. Individual flow steps can override barge-in, ASR
provider, VAD and LLM settings for a single turn — see [step settings](flows.md#step-settings).

## Keyphrase Boosting (`keyphrase_boosting.yaml`)

Bias the speech recognizer toward specific words or phrases (brand names, product names, jargon). Improves recognition accuracy for domain-specific terms.

### Structure
A `keyphrases` list where each entry has:
- **keyphrase** (required): The word or phrase to boost.
- **level**: Boost strength - `default`, `boosted`, or `maximum`. Default: `default`.

### Example
```yaml
keyphrases:
  - keyphrase: PolyAI
    level: maximum
  - keyphrase: reservation
    level: boosted
  - keyphrase: check-in
    level: default
```

## Transcript Corrections (`transcript_corrections.yaml`)

Post-process ASR output with regex rules to fix common misrecognitions. Useful for email domains, spelled-out values, and domain-specific terms.

### Structure
A `corrections` list where each entry has:
- **name** (required): Identifier for the correction group.
- **description**: What this correction fixes.
- **regular_expressions**: List of regex rules, each with:
  - **regular_expression** (required): Regex pattern to match.
  - **replacement** (optional, default `""`): Replacement string (supports capture groups like `\1`).
  - **replacement_type**: `full` (replace entire match, default) or `partial`/`substring` (replace within context).

### Example
```yaml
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
```
