# Voice Settings

## Overview

Voice settings configure the agent's behavior on the voice (phone call) channel. They are defined in `voice/configuration.yaml`.

## Location
`voice/configuration.yaml`

## Language model

The model that runs the agent on calls, in `llm`.

### Fields
- **name** (str): The model's name, as `poly library llm` lists it. Only one model in the list may
  have it. A model is pulled as the `model_id` Dialog Studio stores when there's no saved list,
  the list doesn't have it, or more than one model has its name.

### Example
```yaml
llm:
  name: PolyAI Raven 3.5
```

A name not in the region's list fails `poly validate`. An end-to-end model handles speech itself,
so the ASR model and speech end delay in `asr_settings.yaml` can't be set with one.

## Greeting

The first message the agent speaks when a call starts.

### Fields
- **welcome_message**: Text of the greeting. Can be empty. Supports `{{attr:...}}`, `{{vrbl:...}}` and `{{tn:...}}` references.
- **language_code** (optional, default `en-GB`): BCP-47 language code (e.g. `en-GB`, `en-US`). Can't be empty when set.
- **mode** (optional): `utterance` says `welcome_message` word for word; `prompt` has the agent write the greeting from `prompt` when the call starts, after the start function runs, with `welcome_message` as the fallback if generation fails or is too slow. Left out, the greeting is said word for word.
- **prompt** (required when `mode` is `prompt`): instructions for the generated greeting. Same references as `welcome_message`. The greeting is written from these instructions alone, without the agent's rules, topics, flows or functions, so include everything it needs (usually via variables the start function sets). The caller isn't verified yet, so pass only what's fine to say out loud.

### Example
```yaml
greeting:
  welcome_message: Hello! Welcome to our service. How can I assist you today?
  language_code: en-GB
```

Generated greeting:
```yaml
greeting:
  welcome_message: Thanks for calling. How can I help?
  language_code: en-GB
  mode: prompt
  prompt: Greet the caller. Their first name is {{vrbl:first_name}} (may be empty). Ask how you can help.
```

## Style Prompt

Channel-specific instructions that shape how the agent speaks. Separate from the persona - use this for voice-specific guidance (e.g. phrasing, verbosity, tone of speech).

### Fields
- **prompt**: Free-text style instructions. No resource references allowed.

### Example
```yaml
style_prompt:
  prompt: You are a helpful and professional customer service assistant. Use natural, conversational phrasing.
```

## Disclaimer Message

An optional disclaimer played at the start of a voice call before the greeting (e.g. "This call may be recorded").

### Fields
- **message**: Disclaimer text. Supports `{{attr:...}}`, `{{vrbl:...}}` and `{{tn:...}}` references.
- **enabled**: Boolean to toggle the disclaimer on/off.
- **language_code** (optional, default `en-GB`): BCP-47 language code.

### Example
```yaml
disclaimer_messages:
  message: This conversation may be recorded for quality assurance.
  enabled: true
  language_code: en-GB
```

## Filler Phrases

Phrases the agent says while the caller waits on a slow turn. Optional; removing the section
resets them to the platform default, which is off.

### Fields
- **enabled** (bool)
- **phrases** (list of strings): at least one when enabled.
- **randomize** (bool): pick phrases in random order.
- **initial_interval_seconds** (float, at least 0.5): wait before the first phrase.
- **interval_seconds** (float, at least 1): wait between phrases.

### Example
```yaml
filler_phrases:
  enabled: true
  phrases:
    - One moment...
    - Just a second...
  randomize: true
  initial_interval_seconds: 2.5
  interval_seconds: 5
```

## Background Ambience

Background sound played under the agent's speech. The section appears once ambience has been set.
To turn it off, set `enabled: false`; the section can't be removed.

### Fields
- **enabled** (bool)
- **preset**: `office-ambiance`, `restaurant-ambiance` or `whitenoise-subtle`. An unknown preset
  is a warning, not an error.
- **loudness** (dB, -70 to -20): Dialog Studio shows -70 as volume 0 and -20 as volume 100.

### Example
```yaml
background_ambience:
  enabled: false
  preset: office-ambiance
  loudness: -50
```

Keys inside `filler_phrases` and `background_ambience` are checked, so a misspelt key is an
error.

## Full `voice/configuration.yaml` example
```yaml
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
```

## Related voice resources
- [Speech Recognition](speech_recognition.md) - turn-taking (speech end delay, barge-in), keyphrase boosting, transcript corrections
- [Response Control](response_control.md) - pronunciations, phrase filters
