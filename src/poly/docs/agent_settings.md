# Agent Settings

## Overview

Agent settings define the agent's identity and behavioral rules. They live in `agent_settings/` and consist of two resources: the persona and the rules.

## File structure
```
agent_settings/
├── persona.txt                # The agent's identity
├── rules.txt
└── experimental_config.json   # See experimental_config docs
```

## Persona (`persona.txt`)

Free-text description of who the agent is, and the single field that defines the agent's identity. This is what the **Role** field in Dialog Studio edits.

### Supported references
- `{{attr:attribute_name}}` — variant attributes
- `{{vrbl:variable_name}}` — variables

These let the persona vary per variant or per call. Behavioral references such as `{{fn:...}}` and `{{ho:...}}` belong in `rules.txt`.

### Example
```text
You are a calm and polite concierge for {{vrbl:hotel_name}}. Keep answers short.
```

## Rules (`rules.txt`)

Plain-text behavioral instructions the agent follows on every turn. This is a key file for shaping agent behavior.

### Supported references
- `{{fn:function_name}}` - global functions
- `{{twilio_sms:template_name}}` - SMS templates
- `{{ho:handoff_name}}` - handoffs
- `{{attr:attribute_name}}` - variant attributes
- `{{vrbl:variable_name}}` - variables
- `{{tn:translation_key}}` - translations

### Example
```text
Be helpful and professional at all times.
Use {{fn:validate_email}} when the user provides an email address.
For complex issues, use {{ho:escalation_handoff}} to transfer to a specialist.
Send confirmation via {{twilio_sms:confirmation_template}} after booking.
```

### Best practices
- Keep rules concise and actionable.
- Use references (`{{fn:...}}`, `{{attr:...}}`) instead of hard-coding values.
- Avoid encoding branching logic here; use flows/functions for conditional behavior.
