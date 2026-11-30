# Calling Assist – Spec

Status 2026-11-30: proof of concept on the branch `poc/assist-line`, the green path only (step 1), tested against a
FRITZ!Box played over UDP on localhost (`tests/ha/test_line.py`); not tried against a real FRITZ!Box yet
([how to try it](../line-test.md)). Scenarios: [line.feature](line.feature).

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

## Setting up (step 1)

1. FRITZ!Box → Telefonie → Telefoniegeräte → Neues Gerät einrichten → Telefon (mit und ohne Anrufbeantworter) →
   LAN/WLAN (IP-Telefon). The box gives it an internal number (`**62x`) and asks for a user name and a password.
2. Home Assistant → Mira FRITZ!Box → Configure: the IP phone's user name and password. The integration registers
   at the box; the box shows the IP phone as registered.
3. The device "Phone line" → the pipeline select: the pipeline with Mira.
4. Calls from outside: in the box, give the IP phone an incoming number (Telefonie → Rufbehandlung or the IP
   phone's "Ankommende Anrufe").

## What it does

- **Registering**: `REGISTER` over UDP to the box's port 5060, with digest authentication; again at half the time the
  box granted (the protocol's own refresh, not a coordination of anything).
- **A call**: the box's `INVITE` is answered at once with `200 OK` and an SDP answer with PCMA or PCMU, whichever
  the offer names first. The box's `ACK` starts the conversation.
- **The conversation**: a short tone says "speak now"; the caller's audio (8 kHz, decoded and doubled to 16 kHz)
  goes into the satellite's pipeline; Home Assistant's voice detection ends the sentence; the answer (TTS as WAV,
  16 kHz) is halved to 8 kHz, encoded and sent in 20 ms packets. When it has been sent, the next turn starts.
- **Hanging up**: the box's `BYE` ends the conversation and the running pipeline.
- **Real time**: RTP is sent at the pace of its own media clock, 20 ms per packet; that is the protocol, the only
  timing here.

## State table

| Transition | Trigger | Signal | How the integration learns of it | Checked on a real box |
|---|---|---|---|---|
| Registered | start, options saved | `200 OK` to `REGISTER` | SIP response | no |
| Call comes in | someone dials the extension | `INVITE` | SIP request | no |
| Call taken | our `200 OK` | `ACK` | SIP request | no |
| Turn ends | the pipeline's end | `RUN_END`, and the TTS sent | pipeline event, end of sending | no |
| Caller hangs up | red button | `BYE` | SIP request | no |

## Steps

1. **Proof of concept** (green path): registering, one call at a time, the conversation loop, hanging up; PCMA and
   PCMU; options for the IP phone's user and password (built on the branch, tests for codec and SIP).
2. **Error paths**: every row above when it fails (refused login, box restarts, no common codec, `CANCEL` while
   answering, `BYE` while speaking, lost `ACK`, a second call), each with its trace.
3. **Who calls**: the caller's number to a person (the phone book), for the conversation agent.
4. **Calling out**: `start_conversation` and `announce`, so Mira can call a phone.

## Open

- Whether the box's `INVITE` reaches the integration in a Docker bridge network (it does on Home Assistant OS).
- Sound quality through a mobile network (8 kHz); G.722 for calls from FRITZ!Fons.
- Barge-in: the caller's audio while Mira speaks is dropped.
- A pipeline that fails at once (no pipeline chosen, a refused one: `validation-error`, seen in a test 2026-11-30)
  starts the next turn at once: tone, error, tone, until the caller hangs up. Step 2 ends the call with a sentence
  or a trace instead.
- The loop is the integration's own (`LineSatellite._converse`): when to listen, whether to listen again after an
  answer (today always; the conversation agent's `continue_conversation` could end the call), a greeting at the
  start, hanging up after a goodbye.
