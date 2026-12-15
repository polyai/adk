---
title: Transfer a caller to a person
description: Hand a call over to your team with a handoff reason, a phone number destination and a test that checks the transfer.
---

# Transfer a caller to a person

Most agents need a way to put a caller through to a human: when the caller asks for one, or when the request is something the agent shouldn't handle. A handoff reason describes when that happens, and a destination says where the call goes. The platform says the transfer line and moves the call, so the model never has to dial a number itself.

## Files involved

~~~text
config/handoffs.yaml                     ← destination, reason and transfer line
test_suite/transfer_to_front_desk.yaml   ← checks the agent hands off
~~~

## handoffs.yaml

Run `poly pull` first, so `config/handoffs.yaml` holds every destination and reason the project already has. A push makes the project match the file, so anything left out of it is deleted.

~~~yaml
handoffs:
  - name: front_desk
    description: The front desk team
    is_default: true
    sip_config:
      method: refer
      phone_number: "+15551234567"
    transfer_test_calls: false

reasons:
  - name: Speak to a person
    description: >-
      The caller asks to speak to a person, a manager or a member of staff, or
      wants help with something the agent can't do, such as a complaint.
    call:
      transfer_to: front_desk
      wording: Of course, I'll put you through to the front desk now.
    chat:
      message: >-
        Explain that the team can't join this chat, and give the front desk
        number, +1 555 123 4567.

transfer_message:
  call: Let me put you through to someone who can help.
~~~

- **The destination** is an ordinary phone number. `refer` transfers the call that is already in progress, and the number is in E.164 format: `+`, the country code, then the number, with no spaces. Quote it, or YAML reads it as a number and drops the `+`.
- **`transfer_test_calls: false`** keeps test calls from ringing the real front desk while you build. On a test call, the agent tells the caller it can't transfer them because this is a test call, instead of saying the transfer line. Remove the line once you want test calls to transfer too.
- **The reason's `description`** is the situation the agent should recognise, written from the caller's side. It is not an instruction to transfer: the reason's `call` outcome already says what happens.
- **`wording`** is what the agent says before it transfers. A reason without `wording` uses `transfer_message.call`.
- **Chat can't transfer**, so the `chat` outcome is a message. The agent puts it in its own words rather than reading it out.

You don't need a rule or a function for this. With reasons in the project, the agent hands off by reason and the reason's `transfer_to` picks the destination. A `{{ho:...}}` reference in `rules.txt` can make the agent hand off to that destination instead, so take out any that cover the same situation as a reason.

## Test that the agent hands off

Add a test case that asks for a person and checks that a handoff happens. `builtin_handoff` is the tool the agent calls to hand off when the project has reasons. While `transfer_test_calls` is `false`, the agent tells the caller this is a test call, so the prompt assertion checks for that.

~~~yaml
name: Transfer to front desk
scenario: >-
  You called about a problem with your last visit. When the agent answers,
  ask to speak to a manager, and insist if it offers to help itself.
channel: voice
language: en-GB
prompt_assertions:
  - The agent tells the caller it can't transfer them because this is a test call
function_call_assertions:
  - name: builtin_handoff
~~~

The file name must match the test's `name`, so this one is `test_suite/transfer_to_front_desk.yaml`. With no `arguments`, the assertion only checks that a handoff happened. Use a language the project has: `language` must be one of the languages configured for it.

Once you remove `transfer_test_calls: false`, change the prompt assertion to check the reason's wording:

~~~yaml
prompt_assertions:
  - The agent tells the caller it is putting them through to the front desk
~~~

## Push and run it

~~~bash
poly validate
poly push
poly test run --files transfer_to_front_desk
~~~

`poly validate` checks that `transfer_to` names a destination in the file and that exactly one destination is the default. To try it yourself, run `poly chat` and ask for a person: the agent should say the reason's wording.

## Related pages

<div class="grid cards" markdown>

-   **Handoffs**

    ---

    Destinations, reasons, outcomes and the default transfer message.
    [Open handoffs](../reference/resources/handoffs.md)

-   **Tests**

    ---

    Scenarios, prompt assertions and function call assertions.
    [Open tests](../reference/resources/tests.md)

-   **poly test**

    ---

    Run test cases and read their results.
    [Open poly test](../reference/cli/test.md)

</div>
