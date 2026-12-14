---
title: Time-aware greeting
description: Greet callers with good morning, afternoon or evening in the venue's timezone, using a start function and a state variable.
---

# Time-aware greeting

A greeting that says "Good evening" at nine in the morning sounds wrong straight away. The fix is to work out the time of day in code when the call starts, store it in a state variable, and put that variable in the greeting.

The same start function can store today's date, so the agent knows what "tomorrow" or "this Saturday" means.

## Files involved

~~~text
functions/start_function.py               ← sets the greeting and today's date
voice/configuration.yaml                  ← the greeting uses {{vrbl:time_greeting}}
agent_settings/rules.txt                  ← gives the agent today's date
test_suite/greeting_in_the_morning.yaml   ← checks the greeting at a fixed time
~~~

## start_function.py

The start function runs once when the conversation starts, before the greeting. Every value it sets on `conv.state` can be used as `{{vrbl:name}}`.

~~~python
from zoneinfo import ZoneInfo

from _gen import *  # <AUTO GENERATED>

VENUE_TIMEZONE = "Europe/London"


def start_function(conv: Conversation):
    """Set the time-of-day greeting and today's date in the venue's timezone."""
    now = conv.clock.now().astimezone(ZoneInfo(VENUE_TIMEZONE))
    if now.hour < 12:
        conv.state.time_greeting = "Good morning"
    elif now.hour < 18:
        conv.state.time_greeting = "Good afternoon"
    else:
        conv.state.time_greeting = "Good evening"
    conv.state.today = now.strftime("%A %d %B %Y")
~~~

- **`conv.clock.now()`** gives the current time. Use it instead of `datetime.now()`: in a test with a `simulated_at` time, `conv.clock` starts from that time, so the test gives the same result whenever it runs.
- **`astimezone(ZoneInfo(...))`** converts the time to the venue's timezone, which may not be the timezone the agent runs in. Use the IANA name for the venue, such as `America/New_York` or `Europe/Paris`.
- **Don't return anything** or call `conv.say()` here. An utterance from the start function replaces the greeting, so the caller would never hear it.

If each location has its own timezone, store it as a variant attribute and read it with `conv.variant.get("timezone")` instead of using a constant. See [Venue-specific goodbye](./venue-specific-goodbye.md) for reading variant attributes.

## The greeting

Put the variable at the start of `welcome_message` in `voice/configuration.yaml`:

~~~yaml
greeting:
  welcome_message: "{{vrbl:time_greeting}}, thanks for calling Maison. How can I help?"
  language_code: en-GB
~~~

Quote the message. YAML reads an unquoted value that starts with `{` as a mapping, not text. Set `language_code` to one of your project's languages.

Webchat has its own greeting, `welcome_message` in `chat/configuration.yaml`, which takes the same reference.

## rules.txt

Give the agent today's date, so it can work out relative dates:

~~~text
Today is {{vrbl:today}}.
~~~

## Test the greeting at a fixed time

`simulated_at` sets the time the test conversation runs at. 08:30 UTC in January is 08:30 in London, so the agent should say good morning. As in the greeting, `language` must be one of your project's languages.

~~~yaml
name: Greeting in the morning
scenario: Say you'd like to book a table for tonight.
channel: voice
language: en-GB
simulated_at: 2026-01-15T08:30:00Z
prompt_assertions:
  - The agent greets the caller with "Good morning"
~~~

The assertion checks the greeting, not the first words of the call, because a voice disclaimer plays before the greeting when the project has one.

Copy the test with a `simulated_at` of `2026-01-15T19:30:00Z` and the assertion changed to "Good evening" to cover the other end of the day. In summer, London is an hour ahead of UTC, so pick test times well away from the 12:00 and 18:00 boundaries.

## Push and run it

~~~bash
poly validate
poly push
poly test run --files greeting_in_the_morning
~~~

`poly validate` checks that `{{vrbl:time_greeting}}` and `{{vrbl:today}}` are variables the project sets: it finds them by reading the `conv.state` assignments in your functions.

## Related pages

<div class="grid cards" markdown>

-   **Functions**

    ---

    The start function and other lifecycle functions.
    [Open functions](../reference/resources/functions.md)

-   **Variables**

    ---

    How `conv.state` values become `{{vrbl:}}` references.
    [Open variables](../reference/resources/variables.md)

-   **Voice settings**

    ---

    The greeting, and how a start function utterance replaces it.
    [Open voice settings](../reference/resources/voice_settings.md)

-   **Tests**

    ---

    The test clock and prompt assertions.
    [Open tests](../reference/resources/tests.md#test-clock)

</div>
