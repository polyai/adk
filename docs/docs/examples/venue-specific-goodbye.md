---
title: Venue-specific goodbye with clean hangup
description: End the call with a location-specific closing message, said by a function that also hangs up.
---

# Venue-specific goodbye with clean hangup

When the agent needs to say a specific goodbye and then hang up, a common mistake is relying on the model to say it. On each turn the model either speaks or calls a function, so it may say its own goodbye ("Thank you for calling, goodbye!") and end its turn without ever calling the function that hangs up, or the caller hears a closing line you didn't write.

The fix is to return the closing utterance directly from a function, combined with `hangup: True`. The function controls exactly what is said and when the call ends.

## The problem

~~~text
# In rules.txt — don't do this for goodbyes
Thank the caller and say goodbye, then use {{fn:hang_up_call}} to end the call.
~~~

Asked to say goodbye first, the model speaks and ends its turn, and the hang-up may never happen.

## The solution

Return the utterance and hangup from the function itself, and tell the model to call it without speaking first. The function says the closing message and ends the call in one step.

## Files involved

~~~text
functions/goodbye_and_hang_up.py        ← closing utterance + hangup
agent_settings/rules.txt                ← tells the model when to call it
config/variant_attributes.yaml          ← per-site closing messages (optional)
~~~

## goodbye_and_hang_up.py

~~~python
from _gen import *  # <AUTO GENERATED>

DEFAULT_CLOSING = "Thanks for calling. Goodbye!"


@func_description(
    "Call when the caller is ready to end the call. "
    "Speaks the closing message and hangs up."
)
def goodbye_and_hang_up(conv: Conversation):
    # A missing or blank closing_message falls back to the default.
    closing = (conv.variant.get("closing_message") if conv.variant else None) or DEFAULT_CLOSING
    return {
        "utterance": closing,
        "hangup": True,
    }
~~~

`conv.variant` holds the current variant's attributes as a dictionary that also allows attribute access, so `conv.variant.closing_message` reads the same value. It is `None` when the project has no variants, and `.get()` returns `None` for an attribute the project doesn't define, so the function falls back to the default in both cases.

## rules.txt

Add one line to `agent_settings/rules.txt`:

~~~text
# ENDING THE CALL: when the caller has nothing else, call {{fn:goodbye_and_hang_up}} without saying anything first.
~~~

"Without saying anything first" stops the model adding its own closing line, so the caller hears only the utterance the function returns.

## Variant attribute for site-specific closing messages

If different locations need different goodbyes, add a `closing_message` attribute to `config/variant_attributes.yaml`. All variants and attributes are defined in this single file.

~~~yaml
variants:
  - name: london
  - name: new_york
    is_default: true

attributes:
  - name: closing_message
    values:
      london: "Thanks for calling the London store. Goodbye!"
      new_york: "Thanks for calling the New York store. Have a great day!"
~~~

Every variant must have a value for every attribute. Leave it as an empty string for a variant with no custom closing, and the function uses the default.

## Testing variants

Use the `--variant` flag with `poly chat` to check that each variant produces the right closing message:

~~~bash
poly chat --variant london
poly chat --variant new_york
~~~

The agent should end each session with the closing message configured for that variant. If `conv.variant` is `None` (for example, if no variants are pushed yet), the function falls back to the default string.

`--variant` looks the name up in the last pushed state of your branch, so push any change to `variant_attributes.yaml` first, or use `poly chat --push --variant <name>`.

## Related pages

<div class="grid cards" markdown>

-   **Functions reference**

    ---

    Return values, utterance, hangup, and control flow.
    [Open functions](../reference/resources/functions.md)

-   **Variants**

    ---

    Per-site configuration using variant attributes.
    [Open variants](../reference/resources/variants.md)

-   **Return values reference (platform)**

    ---

    All supported return shapes — `utterance`, `hangup`, combined dicts, and transition objects.
    [Open return values reference](https://docs.poly.ai/tools/return-values){ target="_blank" rel="noopener" }

-   **Variant management (platform)**

    ---

    How variant attributes are defined, routed, and accessed via `conv.variant`.
    [Open variant management](https://docs.poly.ai/variant-management/introduction){ target="_blank" rel="noopener" }

</div>
