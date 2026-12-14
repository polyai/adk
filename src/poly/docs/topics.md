# Topics

## Overview

Topics are the agent's knowledge base, queried via RAG (retrieval-augmented generation). When a user's input matches a topic, the agent retrieves the topic's content and follows its actions.

## Location

`topics/`. One file per topic: `topics/{topic_name}.yaml`.

File names are cleaned to lowercase snake_case. For example, a topic named `"Opening Hours & Locations"` is stored as `topics/opening_hours_locations.yaml`.

## Structure

Each topic has five fields, plus optional tags:

- **name** (string): The display name of the topic. This is the canonical name — the filename is derived from it (cleaned to lowercase snake_case).
- **enabled** (bool): Whether the topic is active. Default: `true`.
- **tags** (optional list of strings): Labels for grouping and filtering topics in Dialog Studio. See Tags below.
- **example_queries**: List of example user inputs that should trigger this topic.
- **content**: Factual information retrieved via RAG. It may use `{{attr:...}}`, `{{tn:...}}` and `{{vrbl:...}}` references, but nothing that triggers behaviour.
- **actions**: Behavioral instructions for the agent when the topic is triggered. This is where you reference functions, SMS templates and handoffs.

## Example
```yaml
name: Opening Hours & Locations
enabled: true
tags:
  - hours
  - locations
example_queries:
  - What are your opening hours?
  - When are you open?
  - Are you open on weekends?
  - What time do you close?
content: |-
  The office is open Monday to Friday from 9am to 5pm.
  Weekend hours are Saturday 10am to 2pm. Closed on Sundays.
actions: |-
  Tell the user the opening hours from the content above.

  ## If the user asks about a specific location
  Check the location using {{attr:office_location}} and provide the hours for that location.

  ## If the user wants to speak to someone
  Use {{fn:transfer_to_agent}} to connect them with a representative.
```

## Naming and filenames

- The `name` field in the YAML is the canonical topic name and can contain spaces, punctuation, and mixed case (e.g. `"Opening Hours & Locations"`).
- The filename is cleaned to lowercase snake_case (e.g. `opening_hours_locations.yaml`).
- The filename must match the cleaned version of `name` — a mismatch raises a validation error on `pull` or `push`.
- `name` cannot start with `Guardrail - `, which is reserved for guardrails.

## Example queries
- Maximum **20 queries**.
- An example query cannot be empty or contain `|`.
- Cover different ways a user might ask about the same thing.
- Don't try to cover every minor variation - the model generalizes.

## Tags
- Optional labels for grouping and filtering topics in Dialog Studio. They don't change how the agent behaves.
- `pull` writes `tags` only for topics that have tags.
- A topic file without a `tags` key has no tags, so deleting the key clears them on `push`.
- Each tag must be non-empty and unique within the topic. Tags are case-sensitive.

## Content
- Factual information only. This is what gets retrieved via RAG.
- `{{attr:...}}`, `{{tn:...}}` and `{{vrbl:...}}` references are fine: they just substitute a value.
- Don't trigger behaviour from content: no `{{fn:...}}`, `{{twilio_sms:...}}` or `{{ho:...}}`.
- `{{ft:...}}` and `{{entity:...}}` are refused anywhere in a topic (content or actions).
- Use multi-line (`|-`) for longer content.

## Actions
- Behavioral instructions: what to say, when to call functions, how to branch.
- References you can use in actions:
  - `{{fn:function_name}}` - call a global function
  - `{{fn:function_name}}('arg')` - call with an argument
  - `{{attr:attribute_name}}` - variant attribute
  - `{{twilio_sms:template_name}}` - SMS template
  - `{{ho:handoff_name}}` - handoff
  - `{{tn:translation_key}}` - translation
  - `{{vrbl:variable}}` - state variable
- **Branching**: Use markdown headers (`##`, `###`) for conditional sections.
- Keep actions clear and scannable; avoid one long paragraph with mixed conditions.

## Best practices
- Don't prompt the model to `"Say: '...'"` (hurts multilingual support); use `"Tell the user that ..."`.
- Prefer structured actions with `## Conditional Branch` sections over a single dense paragraph.
- Keep content and actions separate - content is facts, actions is behavior.
- One topic per subject area. If a topic is getting too large, split it.
- Disable topics with `enabled: false` rather than deleting them during development.
