# Request from the Mira service: the end of a call as a signal

## Why

The Mira service will call people for urgent messages (a water leak, smoke) with `mira_fritz.call`
(miraassist/mira-app, `docs/spec/urgent-calls.md`). It calls the household's persons one after the other until one
says in the call that they take care of it. To move on to the next person, Mira must know when a call is over.
Today `mira_fritz.call` answers when the call is answered, and nothing reports its end, so Mira would wait a fixed
3 minutes after every answered call. Mira's rule is signals, not timing; this request is the signal.

## What to add

1. **A call id in the action's response.** `mira_fritz.call` answers
   `{"result": "answered", "call_id": "<id>", "conversation_id": "<id>"}`:
   - `call_id`: unique per call out, the same one the end event carries (2).
   - `conversation_id`: the id of the conversation the line started for the call (Home Assistant's start of a
     conversation, decision 27 of line.md), the one every later turn of this call carries to the conversation
     agent. Mira uses it to know that a turn belongs to her call. Both are absent with `not_reached` and
     `line_busy`, or set: either is fine, say which.
2. **The end of a call as an event, exactly once per call** that was answered or taken, whatever ends it:
   - the other side hangs up (`BYE` received),
   - the line hangs up after silence (decision 29) or after its answer with `conversation: false`,
   - the conversation fails (decision 20), no `ACK` (Timer H, decision 19),
   - the line stops: unloaded or Home Assistant stopping (decision 33). Fire it before the line is gone, as far as
     Home Assistant still delivers events then; say in the spec what happens when it cannot.
   A call out that was never answered (`not_reached`) needs no end event: its result already says it ended. Say so
   in the spec, or fire one with the reason `not_reached`; either is fine, Mira will handle both.
3. **The event's data**: `call_id`, `direction` (`out` or `in`), `reason` (`hung_up`, `silence`, `done` for the
   line's own hang-up after its answer, `failed`, `stopped`), `seconds` (from answered to the end). **No number and
   no name**: they would end up in Home Assistant's logbook and history; Mira knows whom she called by the
   `call_id`.
4. **Its form**: a new event type `call_ended` of an event entity of the line's device (Home Assistant's `event`
   platform, as the box's `new_message` and `missed_call` already are), so it shows in the logbook, automations
   can use it, and Mira subscribes to that one entity's state changes (filtered at the source). Name the entity id
   it gets by default.
5. **Order**: the event of a call comes after the action's response for that call. A call taken from outside gets
   its `call_id` with the event only (there is no response); that is enough.

## Compatibility

New fields only: an older Mira service ignores `call_id`, `conversation_id` and the event; Mira treats a response
without `call_id` as before (the fixed wait). Please raise the version as a minor step and name it in the release
notes, so Mira can say from which version on it waits for the end.

## Please also

- Rows in line.md's state table for the end of a call out (each reason that can be tried on a real box: hung up by
  the callee, silence), with "checked on a real box (date)".
- Not reached (`not_reached`) and the line busy (`line_busy`) are not checked on a real box yet (line.md's table):
  if it is easy while trying the above, check them too; Mira's spec relies on both.
- Tests for: one event per call, each reason, the data without a number, the response with both ids.
- The fake of the Mira service's test HA (miraassist/mira-app, `testenv/fritz_fake`) will copy the response and the
  event once you name the entity id and the fields; nothing to do there for you.
