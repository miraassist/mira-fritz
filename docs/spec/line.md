# Calling Assist – Spec

Status 2026-11-30: released in 0.3.0 as a proof of concept: the green path only (step 1), who may call
(step 2) and ringing with a greeting (step 3), tested against a FRITZ!Box played over UDP on localhost
(`tests/ha/test_line.py`). Tried against a real FRITZ!Box on 2026-11-30 ([how to try it](../line-test.md)): registered
and renewed, a call from inside the house taken with PCMA, three turns with the conversation agent, ended by the
caller; then steps 2 and 3: a call from outside with an allowed number greeted by its name, one from inside greeted
without, a withheld number refused. Scenarios: [line.feature](line.feature).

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
| 5 | 2026-11-30 | When the call ends | Only the caller hangs up. After every answer the line listens again, also when the conversation agent says `continue_conversation: false`: Mira does not hang up because she has nothing more to say. Hanging up by voice is a step of its own (step 7) |
| 6 | 2026-11-30 | Who may call | By the caller's number: the box names it in the `From` of its `INVITE` (seen on a real box 2026-11-30: `**610` from inside, the number in national form from outside, `anonymous` when withheld; no `P-Asserted-Identity`). Inside the house always; from outside only a number of the options' list, which is empty at first, so the line is reachable only from inside until someone adds a number. Every other call hears busy. The number is as reliable as on any phone, not proof against spoofing; a PIN by touch tones is a step of its own (step 8) |
| 7 | 2026-11-30 | How a call is taken | As a person does: it rings, and who answers speaks first. The line answers the `INVITE` with `180 Ringing` and takes the call (`200 OK`) when the greeting is ready, the signal; no number of rings is counted. The greeting comes from Home Assistant's own start of a conversation (`async_internal_start_conversation`), so it is made with the pipeline's TTS and is in the conversation agent's chat log: "Hallo, was kann ich für dich tun?" in the pipeline's language (German or English), from outside with the name the box's phone book gives the caller ("Hallo Stefan, …"); inside the house without a name, as the box names the phone there. Where Home Assistant cannot start a conversation (its built-in agent), the call is taken without a greeting, with the tone |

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
  box granted (the protocol's own refresh, not a coordination of anything).
- **Who may call** (step 2): the user part of the `INVITE`'s `From`. A number starting with `**` (a phone in the
  house) always may; any other only when it is on the list of the options ("Numbers allowed to call from outside", one
  per line). Both sides are compared in the box's form: digits only, `+49` and `0049` become `0`, another `+` becomes
  `00`. Any other caller, `anonymous` too, gets `486 Busy Here` and the log says only that a call was refused, never
  the number. The `INVITE`'s identity headers are logged at debug level.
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

## State table

| Transition | Trigger | Signal | How the integration learns of it | Checked on a real box |
|---|---|---|---|---|
| Registered | start, options saved | `200 OK` to `REGISTER` | SIP response | yes, 2026-11-30 |
| Call comes in | someone dials the extension | `INVITE` | SIP request | yes, 2026-11-30 |
| Call refused | a caller not allowed | our `486 Busy Here` | the `INVITE`'s `From` | yes, 2026-11-30 |
| Call ringing | an allowed caller | our `180 Ringing` | the `INVITE`'s `From` | yes, 2026-11-30 |
| Greeting ready | the satellite's start of a conversation | its TTS audio is there | end of the TTS stream | yes, 2026-11-30 |
| Call taken | our `200 OK` | `ACK` | SIP request | yes, 2026-11-30 |
| Turn ends | the pipeline's end | `RUN_END`, and the TTS sent | pipeline event, end of sending | yes, 2026-11-30 |
| Caller hangs up | red button | `BYE` | SIP request | yes, 2026-11-30 |

## Steps

1. **Proof of concept** (green path): registering, one call at a time, the conversation loop, hanging up; PCMA and
   PCMU; options for the IP phone's user and password (built, tests for codec and SIP).
2. **Who may call**: inside the house always, from outside only a number of the options' list; everyone else hears
   busy (built, tests for the comparison and the refusal).
3. **Ringing and greeting**: it rings until the greeting is ready, then the line greets, with the caller's name from
   outside (built, tests for the order of the answers, the text and the audio).
4. **Error paths**: every row above when it fails (refused login, box restarts, no common codec, `CANCEL` while
   ringing, `BYE` while speaking, lost `ACK`, a second call), each with its trace.
5. **Who calls**: the caller's number to a person (the phone book), for the conversation agent.
6. **Calling out**: `start_conversation` and `announce`, so Mira can call a phone.
7. **Hanging up by voice**: an action of the line that ends the call (`BYE` from the integration), and a tool in Mira
   that calls it when the caller asks for it ("leg auf"), for a phone that cannot hang up by itself. Mira's side is
   checked against her phone spec (mira-app, `docs/spec/phone.md`).
8. **A PIN by touch tones**: a caller not on the list (or withheld) may type a PIN, as for the box's answering
   machine, before the line listens.

## Open

- Whether the box's `INVITE` reaches the integration in a Docker bridge network (it does on Home Assistant OS).
- Sound quality through a mobile network (8 kHz); G.722 for calls from FRITZ!Fons.
- Barge-in: the caller's audio while Mira speaks is dropped.
- Mira treats the line as one of her satellites (an `assist_satellite` with a device; checked against mira-app
  2026-11-30). What she sends to a satellite later fails at the line, which supports neither `announce` nor
  `start_conversation`: a reminder set during a call (step 4, as an error with a trace; step 6 when the line can call
  out), and playing a message from the answering machine during the call, which goes to the satellite's media
  player, which the line has not (step 4).
- More than one line (2026-11-30: kept at one for now): a second IP phone on another pipeline would need its own user,
  password and allowed numbers. Home Assistant's way are config subentries, one per line with its own device; a text
  entity at the device is ruled out, as it would put the numbers in a state.
- A caller who hangs up while it rings (`CANCEL`): the line still takes the call when the greeting is ready, and the
  box ends it at once. Step 4 answers the `CANCEL` as the protocol wants (`487`).
- A pipeline that fails at once (no pipeline chosen, a refused one: `validation-error`, seen in a test 2026-11-30)
  starts the next turn at once: tone, error, tone, until the caller hangs up. Step 4 ends the call with a sentence
  or a trace instead.
- The loop is the integration's own (`LineSatellite._converse`): when to listen, and a greeting at the start.
  Whether to listen again after an answer is decided (decision 5).
