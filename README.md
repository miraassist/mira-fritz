# Mira FRITZ!Box

A Home Assistant integration for what a FRITZ!Box knows about the phone: its phone book, its answering machines and
who called.

- New messages and missed calls as sensors and events, for a dashboard, an automation or a voice satellite.
- Every message playable on any media player, a voice satellite too.
- Actions to list messages and calls, mark them as heard or seen, delete messages and read the phone book.
- Call Assist from a phone, and let Assist call you: the integration registers at the box as an IP phone, answers
  calls from the house and from allowed numbers with an Assist pipeline, calls someone of the phone book with
  `mira_fritz.call`, and tells the end of every call as an event `call_ended`, for automations
  ([docs/phone-line.md](docs/phone-line.md)).

It is made for [Mira](https://github.com/miraassist/mira), a voice assistant on Home Assistant, and works without
her.

**Status:** released ([docs/spec/fritz.md](docs/spec/fritz.md)); calling Assist is a proof of concept
([docs/spec/line.md](docs/spec/line.md)).

Not affiliated with AVM. FRITZ!Box is a trademark of AVM GmbH.

## License

Apache 2.0
