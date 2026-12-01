# The phone line: calling Assist, and Assist calling

Mira FRITZ!Box can register at the FRITZ!Box as an IP phone of its own. Then you can call your Assist from any phone,
and Assist can call someone of your phone book. It works with any conversation agent that can start a conversation
(the Home Assistant agent cannot); [Mira](https://github.com/miraassist/mira) is one. The rules behind it, each with
its reason, are in [spec/line.md](spec/line.md); how to try it step by step is in [line-test.md](line-test.md).

## Setting it up

1. In the FRITZ!Box: Telephony → Telephony Devices → Configure New Device → Telephone → LAN/WLAN (IP phone). Note the
   user name and the password you give it. For calls from outside, give it an incoming number; for calling out, an
   outgoing number ("Ausgehende Anrufe").
2. In Home Assistant: Settings → Devices & services → Mira FRITZ!Box → Configure: the IP phone's user name and
   password, and the numbers allowed to call from outside (one per line).
3. The new device **Phone for Assist** → its select **Assistant**: the Assist pipeline that answers.

Home Assistant must run in the host network (as Home Assistant OS does): the box has to reach the line's ports. If the
box refuses the user name or the password, a repair in Settings → System → Repairs asks for them again.

## Calling Assist

- **Who gets through**: every phone in the house, and from outside only the numbers allowed in Configure. Anyone else,
  a withheld number too, hears busy.
- **It rings briefly**, then Assist greets you ("Hallo Anna, was kann ich für dich tun?", with the name from the
  box's phone book when you call from outside). After every answer a short tone says it listens again.
- **Only you hang up.** Assist never ends the call because it has nothing more to say.
- **Holding** (on a FRITZ!Fon): while held, Assist does not listen; when you take the call back it says "Da bist du ja
  wieder." and listens.
- One call at a time: a second caller hears busy.

## Assist calling someone: `mira_fritz.call`

| Field | |
|---|---|
| `number` | A number of a contact in the phone books chosen in Configure; any other number is refused before anything is dialed. |
| `message` | What is said when they answer, word for word: who calls and why ("Hallo Anna, hier ist Mira. Das Paket ist da."). It is said 1.5 s after they pick up, and repeated briefly on a mailbox. |
| `conversation` | Off (default): after the message and one answer to what is heard, the line hangs up. On: the call goes on until they hang up. |

The action answers as soon as the call is dialed, without waiting for anyone to pick up:

```yaml
result: dialing
call_id: 3f9c2a7e5b6d4e1f8a0b9c8d7e6f5a4b
conversation_id: 01JDXYZ...   # the conversation the message started; every turn of the call belongs to it
```

or `result: line_busy` when a call is already on the line (then nothing is dialed). How the call ends comes as an
event.

## The end of a call: `call_ended`

The device **Phone for Assist** has an event entity **Calls** (in an English Home Assistant
`event.phone_for_assist_calls`). Every call, dialed or taken, ends with exactly one event `call_ended`:

| Data | |
|---|---|
| `call_id` | The id the action answered with; for a call taken, a new one. |
| `direction` | `out` (dialed) or `in` (taken). |
| `reason` | Why it ended, see below. |
| `seconds` | How long it was answered, in whole seconds; 0 when nobody answered. |

| `reason` | |
|---|---|
| `not_reached` | Nobody answered: refused, busy, no answer within 30 s, or the line stopped while it rang. |
| `hung_up` | The other side hung up. |
| `silence` | Nobody said anything after the message, and the line hung up. |
| `done` | The line hung up after its answer, `conversation` off. |
| `failed` | The conversation failed (the error is in the log). |
| `stopped` | The integration was reloaded or Home Assistant stopped during the call. |

The event never holds a number or a name, as it goes into the logbook. To know whom you called, keep the `call_id`.

An example: call someone, and tell the house when it is over.

```yaml
actions:
  - action: mira_fritz.call
    data:
      number: "0171 1234567"
      message: "Hallo Anna, hier ist Mira. Im Keller ist Wasser."
    response_variable: call
  - if: "{{ call.result == 'dialing' }}"
    then:
      # One call at a time on the line: the next call_ended is this call's.
      - wait_for_trigger:
          - trigger: state
            entity_id: event.phone_for_assist_calls
        timeout: "00:15:00"
      - action: notify.notify
        data:
          message: >-
            Call {{ 'not reached' if state_attr('event.phone_for_assist_calls', 'reason') == 'not_reached'
            else 'over: ' ~ state_attr('event.phone_for_assist_calls', 'reason') }}
```

## Limits

- G.711 only (8 kHz): it sounds like a phone.
- While Assist speaks, it does not hear you (no barge-in).
- Assist cannot hang up by itself; whoever is on the phone does.
- A mailbox answering a call with `conversation` on: after the message the line listens on until the mailbox hangs up.
