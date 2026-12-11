---
title: Build a restaurant booking agent
description: A complete walkthrough building a voice agent that takes table reservations — covering flows, entities, functions, and topics.
---

# Build a restaurant booking agent

<p class="lead">
This tutorial builds a complete voice agent for a restaurant. By the end you will have a working agent that greets callers, collects a reservation, and confirms the details.
</p>

You will use the ADK to define the agent, test it on a branch, and merge it to live.

## What you will build

The agent handles calls to **Maison**, a fictional restaurant. When a caller asks to make a reservation, the agent:

1. Enters a booking flow and collects the caller's name, party size, and preferred date and time
2. Confirms the booking back to the caller
3. Records that the booking is confirmed on the conversation state

## What you will learn

This tutorial covers:

- creating a new project and pulling it down locally
- working on a branch
- defining entities for structured data collection
- building a multi-step flow with default steps and a function step
- writing a start function and a booking function
- triggering a flow from a topic
- tuning speech recognition with keyphrase boosting and transcript corrections
- adjusting spoken output with pronunciation rules
- previewing changes with `poly status` and `poly diff`
- pushing and testing with `poly chat`

## Prerequisites

- the ADK installed and you're signed in — see [Getting started](../get-started/get-started.md) if you haven't already

## Part 1 — Set up the project

### Create the project

~~~bash
mkdir maison && cd maison
poly project create --name Maison
~~~

This creates a new project in Dialog Studio and initializes it locally in one step — see [Getting started](../get-started/get-started.md#step-3-create-or-connect-a-project) for how project creation works in general, and [`poly project`](../reference/cli/project.md) for the full set of flags.

~~~text
Initializing project <account_id>/<project_id>...
✓ Project initialized at /Users/yourname/maison/<account_id>/<project_id>
~~~

~~~bash
cd <account_id>/<project_id>
~~~

The project starts with just the base agent settings and voice configuration — see [Working locally](../development/working-locally.md#what-a-local-project-contains) for what a full project structure looks like. Resources like `config/entities.yaml`, `flows/`, and `topics/` don't exist yet; you'll create them as you go.

### Create a working branch

~~~bash
poly branch create booking-flow
~~~

You are now on the `booking-flow` branch — pushes go here instead of `main`, leaving it untouched until you merge. See [Branches, push, and pull](../development/branches-push-pull.md) for why this matters. `poly status` shows your current branch at any time.

## Part 2 — Define the agent

### Persona

Open `agent_settings/persona.txt` and describe who the agent is. This is the free-text field Dialog Studio shows as **Role**:

~~~text
You are the reservations agent for Maison, an upscale French restaurant.
You are polite, calm, and warm.
~~~

The persona says who the agent is; instructions about what it should do go in `rules.txt` below. The persona accepts `{{attr:...}}` and `{{vrbl:...}}` references, so it can vary per [variant](../reference/resources/variants.md) or per call, but not behavioral references such as `{{fn:...}}` or `{{ho:...}}`.

### Rules

Open `agent_settings/rules.txt`. Rules give the agent standing instructions that apply across every turn. Add the following:

~~~text
When a caller wants to make a reservation, use {{fn:start_booking_flow}} to begin the booking process.
Never tell the caller their reservation is confirmed until the booking flow has completed.
Today is {{vrbl:current_date}}.
~~~

`{{fn:start_booking_flow}}` references a global function you will define later. The model uses these references to understand when to call them. `{{fn:...}}` only reaches functions in the top-level `functions/` directory; function steps inside a flow run when the flow reaches them.

## Part 3 — Define the entities

Entities are the structured data values the agent can collect from a caller. Create `config/entities.yaml`:

~~~yaml
entities:
  - name: customer_name
    description: The caller's full name for the reservation
    entity_type: name_config
    config: {}

  - name: party_size
    description: Number of guests for the reservation, between 1 and 20
    entity_type: numeric
    config:
      has_decimal: false
      has_range: true
      min: 1
      max: 20

  - name: reservation_date
    description: The date the caller wants to dine, such as "Friday" or "the 15th"
    entity_type: date
    config:
      relative_date: true

  - name: reservation_time
    description: The time the caller wants to dine, such as "7pm" or "half past seven"
    entity_type: time
    config:
      enabled: true
      start_time: "12:00"
      end_time: "22:00"
~~~

These four entities will be collected across the steps of the booking flow.

## Part 4 — Build the booking flow

Flows live under `flows/`. Each flow gets its own directory. The directory name must be the snake_case version of the flow's `name` field — so a flow named `Booking Flow` must live in `flows/booking_flow/`.

Create the directory structure:

~~~bash
mkdir -p flows/booking_flow/steps
mkdir -p flows/booking_flow/function_steps
~~~

### Flow configuration

Create `flows/booking_flow/flow_config.yaml`:

~~~yaml
name: Booking Flow
description: Collects reservation details and confirms a table booking
start_step: Collect Name
~~~

### Step 1 — Collect name

Create `flows/booking_flow/steps/collect_name.yaml`:

~~~yaml
step_type: default_step
name: Collect Name
prompt: |
  ## Collect the caller's name

  Ask the caller for the name the reservation should be under. Be warm and conversational.
  Do not repeat the question if the caller has already given a name.

  Collected so far: {{entity:customer_name}}
conditions:
  - name: has_name
    condition_type: step_condition
    description: Caller has provided their name
    required_entities:
      - customer_name
    child_step: Collect Party Size
extracted_entities:
  - customer_name
~~~

`extracted_entities` lists the entities this step collects. The platform also uses it to tune speech recognition for that kind of input, such as names, numbers, dates, and times.

### Step 2 — Collect party size

Create `flows/booking_flow/steps/collect_party_size.yaml`:

~~~yaml
step_type: default_step
name: Collect Party Size
prompt: |
  ## Collect party size

  Ask how many guests will be dining. The restaurant accepts between 1 and 20 guests.
  If the caller gives a number outside that range, explain politely and ask again.

  Name on reservation: {{entity:customer_name}}
  Party size so far: {{entity:party_size}}
conditions:
  - name: has_party_size
    condition_type: step_condition
    description: Caller has given a valid party size
    required_entities:
      - customer_name
      - party_size
    child_step: Collect Date
extracted_entities:
  - party_size
~~~

### Step 3 — Collect date and time

Create `flows/booking_flow/steps/collect_date.yaml`:

~~~yaml
step_type: default_step
name: Collect Date
prompt: |
  ## Collect reservation date and time

  Ask the caller when they would like to dine. Collect both the date and the time.
  Maison is open for lunch from noon and for dinner until 10pm.

  Party: {{entity:customer_name}}, {{entity:party_size}} guests
  Date collected: {{entity:reservation_date}}
  Time collected: {{entity:reservation_time}}
conditions:
  - name: has_date_and_time
    condition_type: step_condition
    description: Caller has given both date and time
    required_entities:
      - customer_name
      - party_size
      - reservation_date
      - reservation_time
    child_step: confirm_booking
extracted_entities:
  - reservation_date
  - reservation_time
~~~

`child_step: confirm_booking` uses the Python filename (without `.py`) rather than a step name — that is the convention for pointing to a function step.

### Step 4 — Confirm booking (function step)

Function steps are deterministic Python. They run without model interpretation. Create `flows/booking_flow/function_steps/confirm_booking.py`:

~~~python
from _gen import *  # <AUTO GENERATED>


def confirm_booking(conv: Conversation, flow: Flow):
    """Confirm the reservation and store the details."""
    name = conv.entities.customer_name.value if conv.entities.customer_name else "Guest"
    size = conv.entities.party_size.value if conv.entities.party_size else "?"
    date = conv.entities.reservation_date.value if conv.entities.reservation_date else "?"
    time = conv.entities.reservation_time.value if conv.entities.reservation_time else "?"

    # Store the confirmed details in conversation state
    conv.state.booking_confirmed = True

    # Exit the flow and return a context string for the model
    conv.exit_flow()
    return f"Booking confirmed: table for {size} under {name} on {date} at {time}."
~~~

After this function runs, the model receives the returned context string and uses it to continue the conversation.

## Part 5 — Add a global function to enter the flow

Global functions live in the top-level `functions/` directory. Create `functions/start_booking_flow.py`:

~~~python
from _gen import *  # <AUTO GENERATED>


@func_description("Start the table reservation process for Maison restaurant")
def start_booking_flow(conv: Conversation):
    """Enter the booking flow."""
    conv.goto_flow("Booking Flow")
~~~

This is what `{{fn:start_booking_flow}}` in your rules resolves to. When the model decides to call it, the agent enters the booking flow at its start step.

## Part 6 — Add a start function

The start function runs once at the beginning of every call, before the first user input. Use it to initialize state. The date entity accepts relative dates such as "this Saturday", so the start function also stores today's date, which `rules.txt` gives the agent as `{{vrbl:current_date}}`.

Create or update `functions/start_function.py`:

~~~python
from zoneinfo import ZoneInfo

from _gen import *  # <AUTO GENERATED>


def start_function(conv: Conversation):
    """Initialize conversation state at call start."""
    now = conv.clock.now().astimezone(ZoneInfo("Europe/Paris"))  # the restaurant's timezone
    conv.state.current_date = now.strftime("%A %d %B %Y")
    conv.state.booking_confirmed = False
~~~

## Part 7 — Add a topic

Topics tell the agent what kinds of caller utterances map to which actions. Create `topics/make_a_reservation.yaml`:

~~~yaml
name: Make a Reservation
enabled: true
content: The caller wants to make a table reservation at Maison restaurant.
example_queries:
  - I'd like to book a table
  - Can I make a reservation?
  - Do you have any tables available on Saturday?
  - I want to reserve a table for four
actions: Use {{fn:start_booking_flow}} to begin collecting the reservation details.
~~~

The model uses `content` and `example_queries` to understand when this topic applies, and `actions` to know what to do.

## Part 8 — Tune speech recognition

Voice agents listen on a noisy channel, and domain-specific vocabulary is usually the first thing ASR gets wrong. The ADK exposes two speech-recognition resources that do not require any code: **keyphrase boosting** and **transcript corrections**. Both live under `voice/speech_recognition/`.

### Keyphrase boosting

Create `voice/speech_recognition/keyphrase_boosting.yaml`:

~~~yaml
keyphrases:
  - keyphrase: Maison
    level: maximum
~~~

The recognizer biases toward these phrases when it is uncertain. Boost names and uncommon words the recognizer might miss, such as the restaurant's name, rather than everyday words.

### Transcript corrections

Use corrections for names the recognizer keeps getting wrong. Spoken dates and times don't need them, because the date and time entities already understand them. Create `voice/speech_recognition/transcript_corrections.yaml`:

~~~yaml
corrections:
  - name: Restaurant name
    description: Fix common mis-hearings of Maison
    regular_expressions:
      - regular_expression: \b(may son|mason)\b
        replacement: Maison
        replacement_type: full
~~~

These rules are applied after the recognizer returns text but before the model sees it. They only touch the transcript — the caller's audio is unaffected.

See the [speech recognition reference](../reference/resources/speech_recognition.md) for the full field list, interaction styles, and barge-in settings.

## Part 9 — Adjust how the agent speaks

Response control sits on the other side of the conversation: it shapes what the agent says before TTS. For a French-brand restaurant, the most common issue is pronunciation. Create `voice/response_control/pronunciations.yaml`:

~~~yaml
pronunciations:
  - regex: "\\bMaison\\b"
    replacement: May-zon
    case_sensitive: false
    description: Ensure the restaurant name is spoken in the intended French style
~~~

You can add entries for any word or phrase the TTS mispronounces. See the [response control reference](../reference/resources/response_control.md) for the full field list, including phrase filtering.

## Part 10 — Review your changes

~~~bash
poly status
~~~

~~~text
╭─────────────── Project Status ────────────────╮
│ Region          <region>                      │
│ Workspace       <workspace> (<account_id>)    │
│ Project         Maison (<project_id>)         │
│ Last Pulled     2026-04-21T09:15:00           │
│ Current Branch  booking-flow                  │
╰───────────────────────────────────────────────╯
~~~

~~~text

New files:
  /Users/yourname/maison/<account_id>/<project_id>/config/entities.yaml
  /Users/yourname/maison/<account_id>/<project_id>/flows/booking_flow/flow_config.yaml
  /Users/yourname/maison/<account_id>/<project_id>/flows/booking_flow/steps/collect_name.yaml
  /Users/yourname/maison/<account_id>/<project_id>/flows/booking_flow/steps/collect_party_size.yaml
  /Users/yourname/maison/<account_id>/<project_id>/flows/booking_flow/steps/collect_date.yaml
  /Users/yourname/maison/<account_id>/<project_id>/flows/booking_flow/function_steps/confirm_booking.py
  /Users/yourname/maison/<account_id>/<project_id>/functions/start_booking_flow.py
  /Users/yourname/maison/<account_id>/<project_id>/functions/start_function.py
  /Users/yourname/maison/<account_id>/<project_id>/topics/make_a_reservation.yaml
  /Users/yourname/maison/<account_id>/<project_id>/voice/speech_recognition/keyphrase_boosting.yaml
  /Users/yourname/maison/<account_id>/<project_id>/voice/speech_recognition/transcript_corrections.yaml
  /Users/yourname/maison/<account_id>/<project_id>/voice/response_control/pronunciations.yaml
  /Users/yourname/maison/<account_id>/<project_id>/variables/booking_confirmed
  /Users/yourname/maison/<account_id>/<project_id>/variables/current_date
~~~

The last two entries are not files. They are the `conv.state.*` names the ADK found in your function code, which `poly status` lists as new variables. There is nothing on disk to create or manage for them.

Run `poly diff` to see the exact content difference for any file, then check the project before you push:

~~~bash
poly validate
~~~

Fix anything it reports. `poly push` runs the same checks and stops if they fail.

## Part 11 — Push to Dialog Studio

~~~bash
poly validate
poly push
~~~

~~~text
Pushing local changes for <account_id>/<project_id>...
Pushed <account_id>/<project_id> to Dialog Studio.
~~~

Your changes are now pushed to the `booking-flow` branch. Live still runs `main` and is unaffected.

## Part 12 — Test on the branch

`poly chat` defaults to `--environment branch`, which chats against your current branch's last pushed state — exactly what you just pushed, without touching `main`:

~~~bash
poly chat
~~~

~~~text
Starting chat for <account_id>/<project_id> (booking-flow)...
Type your message. Press Ctrl+C to exit.

Agent: Welcome to Maison. How can I help you today?

You: I'd like to book a table for this Saturday

Agent: Of course! I'd be happy to help with that. Could I take the name for the reservation?

You: It's under Sarah Chen

Agent: Thank you, Sarah. And how many guests will be dining?

You: Just two of us

Agent: Perfect. And what time were you thinking for Saturday?

You: Around 7:30 in the evening

Agent: Wonderful. Your table for 2 under Sarah Chen this Saturday at 7:30pm is confirmed. We look forward to welcoming you to Maison on Saturday. Is there anything else I can help you with?
~~~

These `poly chat` flags help while you iterate:

- `--state` shows the state variables that changed on each turn, so you can check values are being set
- `--functions` shows which functions the model called each turn
- `--flows` shows the active flow and step each turn; `--metadata` turns on all three
- `--push` pushes your latest changes before the session starts. Like `poly push`, it can stop on [merge conflicts](../development/branches-push-pull.md#resolving-conflicts) if the branch has changed.

Keep editing, pushing, and chatting against the branch until you're happy with the behavior. Only merge once it works the way you want.

## Part 13 — Merge to main

Merging into `main` deploys the agent to live, so callers reach it straight away. Only merge once you have tested the branch and are happy with it. `poly branch merge` asks you to confirm before it deploys.

Merge from the CLI with `poly branch merge '<commit message>'` (run from the `booking-flow` branch), or open the project in Dialog Studio, switch to the `booking-flow` branch, and click **Publish**:

~~~bash
poly branch merge 'Add restaurant booking flow'
~~~

See [`poly branch merge`](../reference/cli/branch.md#poly-branch-merge) for the full conflict-resolution flow, including `--interactive` and `--resolutions`.

## Part 14 — After the merge

`poly branch merge` switches you back to `main` locally and pulls the merged state automatically — there's no separate `poly branch switch` or `poly pull` needed.

To confirm the merge deployed to live:

~~~bash
poly deployments list
~~~

Then chat against live to see the merged agent in action:

~~~bash
poly chat --environment live
~~~

If something is wrong, roll live back to an earlier version. Take its version hash from `poly deployments list`, and check what the rollback would revert with `--dry-run` before you run it:

~~~bash
poly deployments rollback --to <version_hash> --dry-run
poly deployments rollback --to <version_hash>
~~~

A rollback sets `main` to that version too. See [environments and deployment](../development/environments-and-deployment.md#see-what-is-deployed-and-roll-back).

## What to explore next

This tutorial covered a single flow with four steps. From here you can extend the agent in several directions.

**Phone calls**: Connect a phone number in Dialog Studio under **Integrations › Telephony** and set its environment to Live to call the agent. See [telephony](https://docs.poly.ai/integrations/voice/introduction){ target="_blank" rel="noopener" } for the ways to add a number, and [manage numbers](https://docs.poly.ai/integrations/voice/manage-numbers){ target="_blank" rel="noopener" } for choosing which environment it reaches.

**Multi-location support with variants**: If Maison has multiple locations, use `config/variant_attributes.yaml` to define per-location phone numbers, opening hours, and capacity limits. The agent reads the right values for each location at runtime using `{{attr:...}}` in prompts and `conv.variant.attribute_name` in code, after checking that `conv.variant` is set.

**Handling cancellations**: Add a second topic and flow for callers who want to cancel or modify a reservation. The flow structure is similar — collect a name or reference, confirm the record, then update state.

**Your booking system**: Declare your reservation system's API in `config/api_integrations.yaml`, then call it from `confirm_booking.py` with `conv.api.<integration>.<operation>(...)`. Function steps run deterministically and can store results in `conv.state` for the model to reference. See [API integrations](../reference/resources/api_integrations.md).

**Failed bookings**: When the booking can't be made, have `confirm_booking.py` say so instead of confirming: ask for a different time if the slot is taken, or hand the call to a person if the booking system is down.

**Call handoffs**: Define where calls can be transferred, and the reasons for transferring, in `config/handoffs.yaml`. The agent hands off when one of the reasons applies. See the [handoffs reference](../reference/resources/handoffs.md).

## Related pages

<div class="grid cards" markdown>

-   **Build an agent with the ADK**

    ---

    The general CLI and AI-agent workflows this tutorial applies to a concrete example.
    [Open the workflow tutorial](./build-an-agent.md)

-   **Flows**

    ---

    Full reference for flow configuration, step types, and conditions.
    [Open flows](../reference/resources/flows.md)

-   **Entities**

    ---

    All entity types and their configuration fields.
    [Open entities](../reference/resources/entities.md)

-   **Functions**

    ---

    How global functions, transition functions, and function steps differ.
    [Open functions](../reference/resources/functions.md)

-   **Topics**

    ---

    How topics connect caller intent to agent actions.
    [Open topics](../reference/resources/topics.md)

-   **Speech recognition**

    ---

    Keyphrase boosting, transcript corrections, and ASR settings.
    [Open speech recognition](../reference/resources/speech_recognition.md)

-   **Response control**

    ---

    Pronunciations and phrase filtering for spoken output.
    [Open response control](../reference/resources/response_control.md)

-   **Variants**

    ---

    Per-location configuration without duplicating your project.
    [Open variants](../reference/resources/variants.md)

</div>
