---
title: Translations
description: Define localized text strings that an agent can use across its configured languages.
---

# Translations

<p class="lead">
Translations define localized text strings for your agent. Each translation has a key and a set of language-specific values, so the agent can respond in the user's configured language.
</p>

Translations are paired with [languages](./languages.md): every translation key must include an entry for the default language and for each additional language the project supports.

## Location

Translations are defined in:

~~~text
config/translations.yaml
~~~

Translations are listed under the `translations` key. The file is optional.

## What a translation contains

| Field | Description |
|---|---|
| `name` | Translation key identifier. Referenced as `{{tn:name}}` (see [Referencing translations](#referencing-translations)). |
| `translations` | Map of BCP 47 language codes to localized text strings. |

## Example

~~~yaml
translations:
  - name: greeting
    translations:
      en-GB: Hello, how can I help you?
      fr-FR: Bonjour, comment puis-je vous aider?
  - name: farewell
    translations:
      en-GB: Goodbye, have a nice day!
      fr-FR: Au revoir, bonne journée!
~~~

## Validation

- `name` is required and cannot be empty.
- Each translation must have at least one language entry, and a language key cannot be empty.
- If `agent_settings/languages.yaml` is present, every configured language (default + additional) must have an entry in each translation, and no entry may exist for a language that isn't configured. Missing or extra languages both cause a validation error.
- Each translation `name` must be unique.

## Removed languages

When a language is removed from a project in Agent Studio, its translation entries can remain stored on the platform. `poly pull` automatically drops those stale entries — only languages that are configured as the default or an additional language are written to `translations.yaml`. This prevents every subsequent `poly push` from failing with a `Translation for language not configured` error. The entries are not deleted from Agent Studio; they are simply left out of what the ADK pulls.

If the project has no language configuration, or the user lacks read access to languages, all entries are kept as-is, matching the behavior of `poly validate` (which skips the language check in the same circumstances).

## Referencing translations

Translations are referenced by name in rules, topics, greetings, disclaimers, SMS templates and function delay messages. Flow step prompts can't reference them.

~~~text
{{tn:greeting}}
~~~

At runtime, the platform resolves the reference to the localized string for the current conversation language. A key has the same value on voice and chat, so use separate keys when the two channels need different wording.

## Best practices

- use descriptive translation keys that indicate purpose (e.g. `greeting`, `error_not_found`, `confirmation_prompt`)
- ensure every configured language has an entry for every translation key before pushing
- keep translation values consistent in tone and meaning across languages
- prefer translation references over hard-coded strings in prompts when an agent supports more than one language

## Related pages

<div class="grid cards" markdown>

-   **Languages**

    ---

    Configure the default and additional languages that translations must cover.
    [Open languages](./languages.md)

-   **Agent settings**

    ---

    See how translations fit alongside other agent configuration.
    [Open agent settings](./agent_settings.md)

-   **SMS templates**

    ---

    Reusable SMS bodies, complementary to translations for channel-specific copy.
    [Open SMS templates](./sms.md)

</div>
