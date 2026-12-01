# Calling Assist – Spec

Status 2026-12-01: released in 0.3.0 as a proof of concept: the green path only (step 1), who may call
(step 2) and ringing with a greeting (step 3), tested against a FRITZ!Box played over UDP on localhost
(`tests/ha/test_line.py`). Tried against a real FRITZ!Box on 2026-11-30 ([how to try it](../line-test.md)): registered
and renewed, a call from inside the house taken with PCMA, three turns with the conversation agent, ended by the
caller; then steps 2 and 3: a call from outside with an allowed number greeted by its name, one from inside greeted
without, a withheld number refused. 2026-12-01: calling out (step 6) released in 0.4.0, tested against the played
box only. 2026-12-01: the error paths that left the line dead (step 4) and those of the protocol (step 8) released in
0.5.0, with what trying them on a real FRITZ!Box found: tried there a refused registration and its repair, a second
call while one is on the line (busy), holding and taking back from a FRITZ!Fon, calls out said and hung up, with a
conversation, and taken by a mailbox; found there and built: the time granted read from another binding (decision
26), the message of a call out said first, 1.5 s after it is answered (decisions 27 to 30), holding (decisions 31
and 32), a restart of Home Assistant that ended nothing (decision 33; tried on the played box only).
2026-12-01, for 0.6.0 (not released): the end of a call as an event, and the action answering when dialed (step 10).
Scenarios: [line.feature](line.feature).

## Goal

Call Mira from a phone: in the car through its hands-free set, from a mobile on the way, from a FRITZ!Fon at home.
"Hey Siri, ruf Mira an", and the car's microphone, speaker and echo cancellation do the rest, as on any call.

The integration registers at the FRITZ!Box as an IP phone with its own extension. A call to that extension (or to a
number the box routes to it) is answered by an Assist satellite of this integration: it runs the satellite's Assist
pipeline on the caller's voice and speaks the answer into the call, again and again until the caller hangs up.

## Decided

| # | Date | Question | Decision |
|---|---|---|---|
| 1 | 2026-11-30 | Where the SIP client lives | Here, in Mira FRITZ!Box: it is an IP phone at the box. Home Assistant's own `voip` registers at no registrar and speaks only Opus, which the FRITZ!Box does not offer (AVM, knowledge base 1008); VoIP Stack (HACS) is a whole PBX for one feature |
| 2 | 2026-11-30 | What the first version covers | The green path only, as a proof of concept: register, take one call, talk, hang up. Every error path below is open |
| 3 | 2026-11-30 | Codecs | G.711 A-law and µ-law (PCMA, PCMU), which every FRITZ!Box offers. G.722 later, if the sound asks for it |
| 4 | 2026-11-30 | What the caller is to Home Assistant | An Assist satellite with a device of its own ("Phone line") and the usual pipeline select, so the conversation agent learns the asking device as from any satellite |
| 5 | 2026-11-30 | When the call ends | Only the caller hangs up. After every answer the line listens again, also when the conversation agent says `continue_conversation: false`: Mira does not hang up because she has nothing more to say. There is no hanging up by voice (decision 15) |
| 6 | 2026-11-30 | Who may call | By the caller's number: the box names it in the `From` of its `INVITE` (seen on a real box 2026-11-30: `**610` from inside, the number in national form from outside, `anonymous` when withheld; no `P-Asserted-Identity`). Inside the house always; from outside only a number of the options' list, which is empty at first, so the line is reachable only from inside until someone adds a number. Every other call hears busy. The number is as reliable as on any phone, not proof against spoofing; a PIN by touch tones is a step of its own (step 7) |
| 7 | 2026-11-30 | How a call is taken | As a person does: it rings, and who answers speaks first. The line answers the `INVITE` with `180 Ringing` and takes the call (`200 OK`) when the greeting is ready, the signal; no number of rings is counted. The greeting comes from Home Assistant's own start of a conversation (`async_internal_start_conversation`), so it is made with the pipeline's TTS and is in the conversation agent's chat log: "Hallo, was kann ich für dich tun?" in the pipeline's language (German or English), from outside with the name the box's phone book gives the caller ("Hallo Stefan, …"); inside the house without a name, as the box names the phone there. Where Home Assistant cannot start a conversation (its built-in agent), the call is taken without a greeting, with the tone |
| 8 | 2026-12-01 | Whom the line may call | Only people in the box's phone book: a number of a contact in the phone books chosen in the options. Any other number is refused before anything is dialed. A call costs money and rings real people |
| 9 | 2026-12-01 | When a call out gives up | After 30 s without being answered. While it rings the box sends nothing more that would end it (the callee's network may ring for minutes), so a time is the only end here: the protocol's own `CANCEL` after 30 s, a safety net, not a coordination |
| 10 | 2026-12-01 | Busy | As not answered: a refusal by the box or the callee (`486`, `603`, any other final answer that is not `200`) ends the call out the same way as the 30 s, with the same result |
| 11 | 2026-12-01 | A mailbox answers | Not recognized by the integration: a mailbox takes the call with `200 OK` like a person, and nothing in SIP tells them apart. The line listens first after being answered (see Calling out), so the conversation agent hears in the first turn whether a person or a mailbox speaks, and decides what to say. **Replaced** by decision 27 (2026-12-01) |
| 12 | 2026-12-01 | When `mira_fritz.call` answers | When the call is answered (`answered`) or has failed (`not_reached`, `line_busy`), not at its end: the conversation then runs on in the background. Mira learns at once whether she got through. **Replaced** by decision 39 (2026-12-01) |
| 13 | 2026-12-01 | The callee says nothing after answering | The line hangs up: when the first turn ends without speech (the pipeline's voice detection gives up, an error event of the pipeline), it sends `BYE`, and nothing is said. **Replaced** by decision 29 (2026-12-01) |
| 14 | 2026-12-01 | What `message` is | The reason for the call, for the conversation agent, not a text to read out: it gets it as the extra system prompt of the first turn and words the greeting and the message itself, or what to leave on a mailbox. **Replaced** by decision 28 (2026-12-01) |
| 15 | 2026-12-01 | Hanging up by voice | None, no tool for it: whoever wants to end a phone call hangs up, nobody asks to be hung up on. The person on the phone hangs up (decision 5); the line hangs up only by fixed rules with a signal: a call out without a conversation when its answer has been sent, and a callee who says nothing after answering (decision 13). A call left open with nobody on it is an error path (step 9) |
| 16 | 2026-12-01 | Lost packets of the line's own SIP | Sent again as SIP over UDP wants (RFC 3261): a `REGISTER` after T1 = 0.5 s, then twice as long, at most T2 = 4 s apart, until it is answered (Timer E), and a taken call's `200 OK` the same way until the `ACK` comes (Timer G). These are the protocol's timers, as the refresh and the media clock: no coordination of our own |
| 17 | 2026-12-01 | The box does not answer the registration | After 64·T1 = 32 s without an answer (Timer F) the line counts as not registered, with a warning in the log, and registers again when the box shows it is back: the call monitor connects again, or a read of the box succeeds. No asking of its own |
| 18 | 2026-12-01 | The box refuses the registration | A repair in Home Assistant (German and English) that names the IP phone's user name and password; its fix asks for both and saves them in the options, which reloads the line. It goes when the line is registered. No new attempt with the same user and password |
| 19 | 2026-12-01 | No `ACK` for a call taken | After 64·T1 = 32 s (Timer H) the line gives the call up: `BYE`, its audio port closed, an error in the log. The line is free again |
| 20 | 2026-12-01 | An unexpected error while a call is taken or held | Making the greeting fails (any error but Home Assistant refusing to start a conversation): the call is refused with `503 Service Unavailable`, as a call without speech would be useless. The conversation fails (an error raised by the pipeline or the line): the line hangs up (`BYE`). Each with the error and its trace in the log; whatever fails, the call's audio port and its place on the line are freed, so the line never stays busy |
| 21 | 2026-12-01 | A second call while one rings | Busy (`486`), as while a call is on the line: one call at a time counts from the first `INVITE` on |
| 22 | 2026-12-01 | The caller hangs up while it rings (`CANCEL`) | As the protocol wants: `200` to the `CANCEL`, `487 Request Terminated` to the `INVITE`; the greeting is stopped, the call is not taken, its place and port are freed. Once the `200 OK` is out, a `CANCEL` changes nothing (the call is then ended by `BYE`) |
| 23 | 2026-12-01 | A re-`INVITE` in a call (the box changes where the audio goes or its codec, as when holding) | `200 OK` with the line's SDP; an offer with PCMA or PCMU sets the call's address, port and codec (an address `0.0.0.0`, on hold, keeps the old one); an offer with neither: `488`, and the call goes on as it was. Holding itself: decision 31 |
| 24 | 2026-12-01 | A call out's `200 OK` comes again (the line's `ACK` was lost) | The `ACK` is sent again, for every `200 OK` of that `INVITE` |
| 25 | 2026-12-01 | Unloading while dialing | `CANCEL` at once, and the call out ends as `not_reached`; the callee's phone stops ringing |
| 26 | 2026-12-01 | The time a registration is granted | The box's `200 OK` lists every binding of the IP phone, each in a `Contact` with its `expires` (seen on a real box 2026-12-01: after Home Assistant restarted, the binding of the old process at another port, until it ran out; read as ours, each refresh halved the time down to 0 s and a burst of `REGISTER`s). The line's time is the `expires` of the `Contact` with its own address and port (RFC 3261, 10.2.4); without one the `Expires` header, else the time it asked for |
| 27 | 2026-12-01 | Who speaks first on a call out | The line, as a caller does: tried on a real box, the callee who answered waited for the caller, and the line, listening first, heard nothing. `message` is said as soon as the call is answered, then the line listens. Its audio is made before dialing by Home Assistant's own start of a conversation, so it is in the conversation agent's chat log, and with it the extra system prompt "You called <name> and said: …". A mailbox plays its greeting over the message: what the line hears then is the greeting's end, and the prompt asks the conversation agent to say the message again, briefly, when it hears a mailbox. An assistant that cannot start a conversation (Home Assistant's built-in agent) fails the action with Home Assistant's error, before anything is dialed; a call that comes in while the message is made is taken, and the call out answers `line_busy` |
| 28 | 2026-12-01 | What `message` is | The words said when the callee answers, as they are: who calls and why, written by whoever calls the action (Mira, in her own words) |
| 29 | 2026-12-01 | The callee says nothing after the message | The line hangs up: when the first turn after the message ends without speech (the pipeline's voice detection gives up), it sends `BYE`; the message was said |
| 30 | 2026-12-01 | When the message starts | 1.5 s after the box's `200 OK`, a time, as no signal exists: said at once, its first words were lost on a mobile (2026-12-01), and the mobile network's audio comes already while it rings (measured: the first packet 22 s, the first sound 15 s before the `200 OK`), so neither marks the moment the callee can hear. Somewhat more than the 1 s a person takes to say "Hallo?", so nothing is missed |
| 31 | 2026-12-01 | The call is held | The line stops listening while it is held, and starts a turn when it is taken back. A FRITZ!Fon holding the call (seen 2026-12-01) sends a re-`INVITE` with `a=sendonly` and plays the box's announcement ("Ihre Verbindung wird gehalten") into the call, which the conversation agent answered turn after turn, and the caller's first words after taking it back went into a turn begun on hold; taking it back is a re-`INVITE` with `a=sendrecv`. Held is `sendonly`, `inactive` or the address `0.0.0.0`; then the turn being heard ends without an answer (its pipeline stopped), an answer being spoken is finished, and the next turn, with the tone, starts with the re-`INVITE` that takes it back. Holding on a mobile is the mobile network's and never reaches the line |
| 32 | 2026-12-01 | What the caller hears when taking a held call back | A sentence, as the greeting: "Da bist du ja wieder." ("There you are again."), in the pipeline's language, then the line listens. Tried with the tone alone (2026-12-01), the caller was unsure whether the line listened at all: a phone has no light to show it. The sentence is made while the call is held, with the pipeline's TTS as Home Assistant makes an announcement's, so it is there at once; it is not in the conversation agent's chat log, as it is no answer. Where it cannot be made (Home Assistant's error), the tone, as for the greeting |
| 33 | 2026-12-01 | The line stops (unloaded, or Home Assistant stopping) | It ends what it holds while it can still send: a call out ringing gets `CANCEL` (decision 25), a call on the line `BYE`, a call ringing in `503 Service Unavailable`; then it closes. It stops on Home Assistant's stop event too, as Home Assistant unloads no integration when it stops: tried on a real box (2026-12-01), a restart while a call out rang sent nothing, and the callee's phone rang on until the mailbox took it |
| 34 | 2026-12-01 | Mira must know when a call is over (request of the Mira service, `docs/requests/call-ended.md`: urgent calls go to one person after the other) | The end of every call that was answered or taken is an event `call_ended` of an event entity of the line's device, exactly once per call, whatever ends it; and the response of `mira_fritz.call` names the call and its conversation. Signals, not a fixed wait on Mira's side |
| 35 | 2026-12-01 | What names a call | A `call_id` of its own, random, new for every call (32 hex digits), not SIP's `Call-ID`, which holds the line's address and would put it in the logbook |
| 36 | 2026-12-01 | A call out not reached, the line busy | No event: the action's result already says it ended (`not_reached`, `line_busy`); no ids in the response then, the fields are absent. **Replaced** by decision 39 (2026-12-01) |
| 37 | 2026-12-01 | Which entity, and how Mira finds it | An event entity "Calls" (German "Anrufe") at the device "Phone for Assist", unique id `<entry_id>_line-calls`; Mira finds it in the entity registry by platform `mira_fritz` and that unique id, not by its entity id, which Home Assistant makes from the names and the user may change (default in an English Home Assistant: `event.phone_for_assist_calls`) |
| 38 | 2026-12-01 | The end when the line stops | The line stops before the entity is removed (on unloading) and on Home Assistant's stop event (decision 33), and the event is fired then, before the line closes: Home Assistant records it; whether a client on the websocket still gets it depends on its connection, which may be gone while Home Assistant stops |
| 39 | 2026-12-01 | When `mira_fritz.call` answers (the maintainer, on the request; replaces decisions 12 and 36) | As soon as the call is dialed, about a second after the action is called (the message is made first): `{"result": "dialing", "call_id", "conversation_id"}`. Waiting until the callee answers or the call fails could take up to 30 s, so long Mira's tool call would hang; with the `call_id` and the event that is no longer needed. Every call dialed ends with exactly one `call_ended`, a call not reached too (reason `not_reached`, `seconds` 0); Mira waits for that one signal whatever happens. `line_busy` and the action's errors (a number not in the phone book, an assistant that cannot start a conversation) still come in the response at once, and nothing is dialed then. This differs from the request (which asked for the response when answered): the Mira service follows this spec |

## Setting up (step 1)

1. FRITZ!Box → Telefonie → Telefoniegeräte → Neues Gerät einrichten → Telefon (mit und ohne Anrufbeantworter) →
   LAN/WLAN (IP-Telefon). The box gives it an internal number (`**62x`) and asks for a user name and a password.
2. Home Assistant → Mira FRITZ!Box → Configure: the IP phone's user name and password. The integration registers
   at the box; the box shows the IP phone as registered.
3. The device "Phone line" → the pipeline select: the pipeline with Mira.
4. Calls from outside: in the box, give the IP phone an incoming number (Telefonie → Rufbehandlung or the IP
   phone's "Ankommende Anrufe"), and in Configure the numbers allowed to call (step 2).

## What it does

- **Registering**: `REGISTER` over UDP to the box's port 5060, with digest authentication; again at half the time the
  box granted to the line's own binding (decision 26; the protocol's own refresh, not a coordination of anything).
- **Who may call** (step 2): the user part of the `INVITE`'s `From`. A number starting with `**` (a phone in the
  house) always may; any other only when it is on the list of the options ("Numbers allowed to call from outside", one
  per line). Both sides are compared in the box's form: digits only, `+49` and `0049` become `0`, another `+` becomes
  `00`. Any other caller, `anonymous` too, gets `486 Busy Here` and the log says only that a call was refused, never
  the number; a call while the line is busy the same, with "the line is busy". The `INVITE`'s identity headers are logged at debug level.
- **Ringing and greeting** (step 3): the `INVITE` of an allowed caller is answered with `180 Ringing`; meanwhile
  the satellite starts a conversation with the greeting, and the call is taken when its audio is ready.
- **A call**: then the line answers `200 OK` with an SDP answer with PCMA or PCMU, whichever the offer names first.
  The box's `ACK` starts the conversation.
- **The conversation**: the greeting first, and after each answer a short tone, say "speak now"; the caller's audio (8 kHz, decoded and doubled to 16 kHz)
  goes into the satellite's pipeline; Home Assistant's voice detection ends the sentence; the answer (TTS as WAV,
  16 kHz) is halved to 8 kHz, encoded and sent in 20 ms packets. When it has been sent, the next turn starts.
- **Hanging up**: the box's `BYE` ends the conversation and the running pipeline.
- **Real time**: RTP is sent at the pace of its own media clock, 20 ms per packet; that is the protocol, the only
  timing here.

## Calling out (step 6)

- **The action** `mira_fritz.call`, with a response: `number` (required; Mira finds it with `get_phonebook`, as for
  calls from a satellite), `message` (required: the words said when the callee answers, who calls and why;
  decision 28), `conversation` (optional, default false: say it and hang up; true: listen on as on a call taken).
  Home Assistant's `assist_satellite.announce` and `start_conversation` have no field for whom to call: the line
  does not offer them (its `supported_features` stay 0), so Mira never sends a satellite's announcement to it.
- **Before dialing**: the number, normalized as in Who may call, must be one of a contact in the chosen phone books
  (decision 8); else the action fails with an error that names no number. A call already on the line: the result
  is `line_busy`, nothing is dialed. Then the message is made: Home Assistant's start of a conversation with
  `message` as its start message and the prompt of decision 27 as its extra system prompt, without the
  pre-announcement sound; its error fails the action (decision 27).
- **Dialing**: `INVITE` to the box (`sip:<number>@<box>`), with an SDP offer of PCMA and PCMU; the box's digest
  challenge (`401` or `407`) is answered as for `REGISTER`. `180` or `183`: it rings. `200 OK`: answered; the line
  sends `ACK` and starts RTP with the codec of the answer. Any other final answer, or 30 s without `200 OK` (then
  `CANCEL`): not reached, `call_ended` with `not_reached` (decisions 9, 10 and 39).
- **Answered**: the line says the message 1.5 s after the `200 OK` (decision 30), then listens (decision 27). That first turn goes into the
  satellite's pipeline in the conversation the message started, so the conversation agent answers to what it heard,
  and says the message again when it hears a mailbox. With `conversation` false the line hangs up (`BYE`) when that
  answer has been sent; with true it listens on until the other side hangs up (decision 5). A mailbox ends the call
  itself when its recording time is up. Says the callee nothing after the message, the line hangs up (decision 29).
- **The response**, as soon as the call is dialed (decision 39): `result` `dialing` with `call_id` and
  `conversation_id`, or `line_busy`; how the call ends (answered and over, or `not_reached`) comes as `call_ended`
  (The end of a call). No number in the response or the event, and none in the log above debug level.
- **In the box**: the IP phone needs an outgoing number (Telefonie → Telefoniegeräte → the IP phone → "Ausgehende
  Anrufe"); without one the box refuses the `INVITE`, which ends as `not_reached` with a warning in the log naming
  the box's answer.
- **Mira's side** (mira-app, checked against her phone spec `docs/spec/phone.md` before building): a tool or a way
  of delivery "call", for "ruf Stefan an und sag ihm …" and for urgent notifications; it reads the response.

## The end of a call (step 10)

For the Mira service (`docs/requests/call-ended.md`); decisions 34 to 39. **Differs from the request** in one point
(decision 39): the action answers as soon as the call is dialed, not when it is answered, and a call not reached ends
with a `call_ended` too. Mira does not use `mira_fritz.call` yet, so the changed result breaks nothing.

- **The response of `mira_fritz.call`** (decisions 34, 39): as soon as the call is dialed,
  `{"result": "dialing", "call_id": "<32 hex digits>", "conversation_id": "<id>"}`. `conversation_id` is the
  conversation Home Assistant's start of a conversation made for the call's message (decision 27); every later turn
  of the call goes to the conversation agent with it. With the line in use `{"result": "line_busy"}` only, nothing
  dialed and no event. Its errors as before (decisions 8, 27).
- **The event**: event type `call_ended` of the event entity "Calls" at the device "Phone for Assist" (unique id
  `<entry_id>_line-calls`, platform `mira_fritz`; decision 37). Fired exactly once for every call dialed (a call
  out, reached or not) and every call taken (a call in), never for a call in refused or cancelled while it rang.
- **Its data**: `call_id` (as in the response; for a call in the event is the only place it appears), `direction`
  (`out`, `in`), `reason`, `seconds` (whole seconds from answered or taken to the end; 0 for `not_reached`). No number
  and no name: they would end up in the logbook and the history.
- **The reasons**:

  | `reason` | When | Direction |
  |---|---|---|
  | `not_reached` | the call out was refused, busy, not answered within 30 s, or the line stopped while it rang | out |
  | `hung_up` | the other side hung up (`BYE` received) | out, in |
  | `silence` | the line hung up as nothing was said after the message (decision 29) | out |
  | `done` | the line hung up after its answer, `conversation` false | out |
  | `failed` | the conversation failed (decision 20), no `ACK` came (decision 19), or dialing failed | out, in |
  | `stopped` | the line stopped: unloaded, or Home Assistant stopping (decisions 33, 38) | out, in |

- **Order**: dialing starts in the same step of the event loop in which the action answers (the line is busy from
  then on), and its first answer from the box comes later: the end of a call comes after its response.
- **In the code**: every end of an answered or taken call goes through `Call.end()`; the reason is set where the end
  is decided (the `BYE` handler, `hang_up(call, reason)`, `stop()`), and the line's `on_ended` hook gives the data to
  the entity. A call out not reached (or failing while dialed) is told by the satellite, which knows its `call_id`.

## Error paths (step 4)

- **Sent again** (decision 16): every `REGISTER` and every `200 OK` to an `INVITE` are sent again after T1, 2·T1, …
  at most T2 apart until answered (`REGISTER`) or acknowledged (`ACK`).
- **Box gone** (decision 17): no answer to a `REGISTER` within 64·T1 → not registered (warning: "the FRITZ!Box does
  not answer the IP phone's registration"); the refresh stops. The call monitor's connection or a successful read
  of the box registers it again.
- **Refused** (decision 18): a final answer to `REGISTER` other than `200` after the digest (`401`, `403`, …) → the
  repair "line_refused" with a fix flow (user name, password → options → reload); a registration deletes it.
- **No `ACK`** (decision 19): after 64·T1 → `BYE`, the audio port closed, the call forgotten (error: "the FRITZ!Box
  never acknowledged a call taken").
- **Greeting fails** (decision 20) → `503 Service Unavailable`, the error with its trace, the call forgotten.
- **Conversation fails** (decision 20) → `BYE`, the error with its trace. For this the line can hang up a call it
  took, too: it keeps the dialog of each call (our `To` with its tag, their `From`, their `Contact`).

## More error paths (step 8)

- **Busy while it rings** (decision 21): the line is busy from the first `INVITE` (ringing, taken, or dialing).
- **`CANCEL` while it rings** (decision 22): the call being taken is stopped (its greeting with it), `487` answers the
  `INVITE`, `200` the `CANCEL`; the box's `ACK` to the `487` needs nothing.
- **Re-`INVITE`** (decision 23): an `INVITE` with our tag in its `To` in a call on the line; answered at once.
- **Held** (decision 31): a re-`INVITE` with `a=sendonly`, `a=inactive` or the address `0.0.0.0` holds the call, any
  other takes it back; the line stops listening while held, and a new turn starts when it is taken back, with
  "Da bist du ja wieder." (decision 32).
- **Lost `ACK` of a call out** (decision 24): a `200 OK` to the call out's `INVITE` after it was answered → `ACK` again.
- **Unloading while dialing** (decision 25): `stop()` sends the `CANCEL` before the line closes; `dial` then answers
  None.
- **Stopping** (decision 33): on unloading and on Home Assistant's `homeassistant_stop`, `stop()` answers a call ringing
  in `503`, cancels a call out ringing, hangs up a call on the line (`BYE`), then closes; a second `stop()` does
  nothing.

## State table

| Transition | Trigger | Signal | How the integration learns of it | Checked on a real box |
|---|---|---|---|---|
| Registered | start, options saved | `200 OK` to `REGISTER` | SIP response | yes, 2026-11-30 |
| Call comes in | someone dials the extension | `INVITE` | SIP request | yes, 2026-11-30 |
| Call refused | a caller not allowed | our `486 Busy Here` | the `INVITE`'s `From` | yes, 2026-11-30 |
| Call ringing | an allowed caller | our `180 Ringing` | the `INVITE`'s `From` | yes, 2026-11-30 |
| Greeting ready | the satellite's start of a conversation | its TTS audio is there | end of the TTS stream | yes, 2026-11-30 |
| Calling out (step 6) | `mira_fritz.call` | our `INVITE` | the action | yes, 2026-12-01 |
| Callee's phone rings | the box reaches the callee | `180` or `183` | SIP response | yes, 2026-12-01 |
| Message ready (step 6) | the satellite's start of a conversation | its TTS audio is there | end of the TTS stream | no |
| Callee answers | someone (or a mailbox) picks up | `200 OK` | SIP response | yes, 2026-12-01 |
| Not reached | busy, refused, or no answer | a final answer not `200`, or 30 s (then `CANCEL`) | SIP response, or the safety net | no |
| Line hangs up | the answer sent, `conversation` false | our `BYE` | end of sending | yes, 2026-12-01 |
| Call taken | our `200 OK` | `ACK` | SIP request | yes, 2026-11-30 |
| Turn ends | the pipeline's end | `RUN_END`, and the TTS sent | pipeline event, end of sending | yes, 2026-11-30 |
| Caller hangs up | red button | `BYE` | SIP request | yes, 2026-11-30 |
| Packet lost (step 4) | the network | no answer within T1, 2·T1, … | SIP's Timers E and G | no |
| Box gone (step 4) | the box restarts or is unreachable | no answer to `REGISTER` within 64·T1 | Timer F | no |
| Box back (step 4) | the box is reachable again | the call monitor connects, or a read succeeds | the monitor's connection, the coordinator | no |
| Registration refused (step 4) | wrong user or password | a final answer other than `200` after the digest | SIP response | yes, 2026-12-01 |
| No `ACK` (step 4) | the `ACK` is lost for good | none within 64·T1 | Timer H | no |
| Greeting fails (step 4) | the TTS or the agent fails | an error raised while it rings | the error | no |
| Second call (step 8) | someone calls while it rings | `INVITE` | SIP request | no |
| Hung up while ringing (step 8) | the caller's red button | `CANCEL` | SIP request | no |
| Re-`INVITE` (step 8) | the box changes the audio | `INVITE` with our tag | SIP request | yes, 2026-12-01 (holding) |
| Held (step 8) | hold on a FRITZ!Fon | re-`INVITE` with `a=sendonly` | SIP request | yes, 2026-12-01 |
| Taken back (step 8) | taking it back | re-`INVITE` with `a=sendrecv` | SIP request | yes, 2026-12-01 |
| Call out's `200 OK` again (step 8) | the line's `ACK` lost | `200 OK` again | SIP response | no |
| Unloading while dialing (step 8) | the entry is reloaded | `stop()` | the integration | no |
| Home Assistant stops (step 8) | a restart, an update | `homeassistant_stop` | Home Assistant's event | no |
| Conversation fails (step 4) | the pipeline or the line fails | an error raised in a turn | the error | no |
| A call ends (step 10) | any end of an answered or taken call | `Call.end()` with its reason | the line's `on_ended` | no |
| A call out hung up by the callee (step 10) | the callee's red button | `BYE`, then `call_ended` with `hung_up` | SIP request | no |
| A call out ends in silence (step 10) | the callee says nothing after the message | our `BYE`, then `call_ended` with `silence` | the first turn's end | no |

## Steps

1. **Proof of concept** (green path): registering, one call at a time, the conversation loop, hanging up; PCMA and
   PCMU; options for the IP phone's user and password (built, tests for codec and SIP).
2. **Who may call**: inside the house always, from outside only a number of the options' list; everyone else hears
   busy (built, tests for the comparison and the refusal).
3. **Ringing and greeting**: it rings until the greeting is ready, then the line greets, with the caller's name from
   outside (built, tests for the order of the answers, the text and the audio).
4. **Error paths that leave the line dead**: lost packets, the box gone and back, a refused registration with its
   repair, no `ACK`, a greeting or a conversation that fails, the time granted to the line's own binding (Error
   paths; built, tests for each).
5. **Who calls**: the caller's number to a person (the phone book), for the conversation agent.
6. **Calling out**: the action `mira_fritz.call`, so Mira can call someone of the phone book (built, tests for the
   phone book check, the digest, the message said first, hanging up after the answer or after silence, CANCEL, busy, a
   line in use and an assistant that cannot start a conversation).
7. **A PIN by touch tones**: a caller not on the list (or withheld) may type a PIN, as for the box's answering
   machine, before the line listens.
8. **More error paths of the protocol**: a second call while one rings, `CANCEL` while ringing, a re-`INVITE`,
   holding, a call out's `200 OK` again, unloading while dialing, Home Assistant stopping (More error paths; built,
   tests for each).
9. **Error paths of the conversation**: a call left open with nobody on it, a pipeline that fails at once, a TTS at
   another sample rate, an announcement or a media player asked of the line; each with its trace.
10. **The end of a call** (for the Mira service): the action answers when dialed and names the call and its
    conversation, and the end of every call dialed or taken is an event `call_ended` with its reason (The end of a
    call; built, tests for the response, each reason, once per call, no number; not tried on a real box yet).

## Open

- A mailbox on a call out with `conversation` true: after the message the line listens on, and the conversation agent
  answers the mailbox's menu ("Um die aufgezeichnete Nachricht zu senden, drücken Sie die Raute-Taste …", seen
  2026-12-01) until the mailbox hangs up. Harmless, as the message is recorded; there is no hanging up by voice
  (decision 15).
- Sound quality through a mobile network (8 kHz); G.722 for calls from FRITZ!Fons.
- Barge-in: the caller's audio while Mira speaks is dropped.
- Mira treats the line as one of her satellites (an `assist_satellite` with a device; checked against mira-app
  2026-11-30). What she sends to a satellite later fails at the line, which supports neither `announce` nor
  `start_conversation`: a reminder set during a call (step 9, as an error with a trace; with step 6 Mira can call the
  person instead, with `mira_fritz.call`, as the line offers no announcement), and playing a message from the answering machine during the call, which goes to the satellite's media
  player, which the line has not (step 9).
- More than one line (2026-11-30: kept at one for now): a second IP phone on another pipeline would need its own user,
  password and allowed numbers. Home Assistant's way are config subentries, one per line with its own device; a text
  entity at the device is ruled out, as it would put the numbers in a state.
- A pipeline that fails at once (no pipeline chosen, a refused one: `validation-error`, seen in a test 2026-11-30)
  starts the next turn at once: tone, error, tone, until the caller hangs up. Step 9 ends the call with a sentence
  or a trace instead.
- The loop is the integration's own (`LineSatellite._converse`): when to listen, and a greeting at the start.
  Whether to listen again after an answer is decided (decision 5).
