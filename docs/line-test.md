# Trying the phone line on a real FRITZ!Box

How to try the proof of concept of [Calling Assist](spec/line.md) (branch `poc/assist-line`) against a real
FRITZ!Box. It covers only the green path; what to watch for is listed at the end.

## What you need

- A Home Assistant in the host network, such as Home Assistant OS. A Home Assistant in a Docker bridge network does
  not work: the line binds its SIP and RTP ports at random, and the box cannot reach them through the bridge.
- Mira FRITZ!Box already set up against the box.
- An Assist pipeline with the conversation agent to call (Mira, or any other).

## 1. An IP phone in the FRITZ!Box

1. FRITZ!Box → Telefonie → Telefoniegeräte → Neues Gerät einrichten.
2. Telefon (mit und ohne Anrufbeantworter) → LAN/WLAN (IP-Telefon).
3. Give it a name ("Assist") and note the user name and password the box asks for. The box shows the IP phone's
   internal number, `**62x`.
4. For a first try, no incoming number is needed: the phone is called by its internal number.

## 2. The branch in Home Assistant

1. Copy `custom_components/mira_fritz` of the branch into Home Assistant's `config/custom_components/`, replacing
   the installed one (Samba share, the SSH app, or `git clone -b poc/assist-line` and copy).
2. Turn on the debug log, in `configuration.yaml`:

   ```yaml
   logger:
     logs:
       custom_components.mira_fritz: debug
   ```

3. Restart Home Assistant.

## 3. Setting up the line

1. Settings → Devices & services → Mira FRITZ!Box → Configure.
2. Enter the IP phone's user name and password and, for calls from outside, the numbers allowed to call (one per
   line), save. The integration reloads.
3. In the log: `registered at the FRITZ!Box as IP phone <user> for <n> s`. In the box, Telefoniegeräte shows the
   IP phone as registered.
4. The new device "Phone for Assist" → its select "Assistant": choose the pipeline to call.

## 4. Calls to try

Each with what to note: whether it worked, what was heard, and the log lines.

| # | Call | Expected |
|---|---|---|
| 1 | From a FRITZ!Fon at home: dial `**62x` | It rings briefly, then "Hallo, was kann ich für dich tun?"; in the log `call taken (PCMA)` or `(PCMU)` |
| 2 | After the greeting, a question ("Wie spät ist es?") | The answer in the call; then the tone again |
| 3 | Several questions in a row | One answer each, without hanging up |
| 4 | Hang up while it speaks | In the log `the caller hung up`; the next call works |
| 5 | Say nothing after the tone | Assumption: Home Assistant's voice detection gives up, an error is logged, the tone comes again |
| 6 | From a mobile phone: give the IP phone an incoming number in the box, add the mobile's number in Configure, call it | As 1 to 3, greeted by the name in the box's phone book; note the sound |
| 6a | From a number not in Configure, and with the number withheld | Busy; in the log `a call refused` |
| 7 | In the car, through the hands-free set | As 6 |

## Where to look

- Home Assistant's log: the lines of `custom_components.mira_fritz.sip` and `.assist_satellite`.
- Settings → Voice assistants → the pipeline → Debug: each turn with what speech recognition heard and the answer.
- The conversation agent's own log (Mira's): one turn per question; the asking device should be "Phone for Assist".

## Known gaps of the proof of concept

- If the pipeline fails at once (none chosen, a refused one), tone and error repeat until you hang up.
- One call at a time; a second one gets "busy".
- Audio while it speaks is dropped (no barge-in).
- Nobody is told when registering fails, except one warning in the log.
- Who calls is not passed on.
