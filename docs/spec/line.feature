Feature: Calling Assist (docs/spec/line.md)

  @step1
  Scenario: LN-01 The line registers at the box
    Given the IP phone's user and password in the options
    When the integration starts
    Then it sends REGISTER, answers the box's digest challenge and is registered

  @step1
  Scenario: LN-02 A call is taken and answered with a codec of the offer
    Given the line is registered
    When the box sends an INVITE offering PCMA
    Then the line answers 200 OK with PCMA and its RTP port

  @step1
  Scenario: LN-03 A turn: the caller speaks, Mira answers into the call
    Given a call is taken
    When the caller speaks
    Then the audio goes into the satellite's pipeline at 16 kHz
    And the answer is sent back as PCMA

  @step1
  Scenario: LN-04 Hanging up ends the conversation
    Given a call is taken
    When the box sends BYE
    Then the line answers 200 OK and the conversation ends

  @step2
  Scenario: LN-05 A phone in the house may always call
    Given the line is registered and no number is allowed
    When the box sends an INVITE from **610
    Then the line answers 200 OK

  @step2
  Scenario: LN-06 An allowed number may call, in any of its forms
    Given the line is registered and 0171 1234567 is allowed, written as +49 171 1234567
    When the box sends an INVITE from 01711234567
    Then the line answers 200 OK

  @step2
  Scenario: LN-07 Anyone else hears busy
    Given the line is registered and 0171 1234567 is allowed
    When the box sends an INVITE from another number, or from anonymous
    Then the line answers 486 Busy Here and takes no call

  @step2
  Scenario: LN-08 The allowed numbers are set in the options
    Given the IP phone's user and password in the options
    When the numbers allowed to call are saved in the options, one per line
    Then the line starts with them

  @step3
  Scenario: LN-09 It rings until the greeting is ready
    Given the line is registered
    When the box sends an INVITE of an allowed caller
    Then the line answers 180 Ringing
    And it answers 200 OK only when the greeting is ready

  @step3
  Scenario: LN-10 The greeting names a caller from outside
    Given the box names a caller from outside "Stefan" (its phone book's name)
    When the greeting is made in the pipeline's language
    Then it is "Hallo Stefan, was kann ich für dich tun?"
    And a phone in the house or a withheld number is greeted without a name

  @step3
  Scenario: LN-11 The greeting is spoken first, then the line listens
    Given a call is taken after its greeting was made with Home Assistant's start of a conversation
    Then the greeting is played into the call instead of the tone
    And then the line listens to the caller


  @step6
  Scenario: LN-12 Only someone of the phone book is called
    Given the line is registered and the chosen phone books
    When mira_fritz.call names a number of no contact in them
    Then the action fails without dialing, and its error names no number

  @step6
  Scenario: LN-14 Said and hung up
    Given a call out answered, with conversation false
    When the answer of the first turn has been sent
    Then the line sends BYE and the action answers result "answered"

  @step6
  Scenario: LN-15 Not answered within 30 s
    Given a call out that rings
    When no final answer comes within 30 s
    Then the line sends CANCEL and the action answers result "not_reached"

  @step6
  Scenario: LN-16 Busy is as not answered
    Given a call out
    When the box answers the INVITE with 486 Busy Here
    Then the action answers result "not_reached"

  @step6
  Scenario: LN-17 The line is in use
    Given a call on the line
    When mira_fritz.call is called
    Then nothing is dialed and the action answers result "line_busy"

  @step4
  Scenario: LN-21 A REGISTER without an answer is sent again
    Given the box does not answer the first REGISTER
    When T1 has passed
    Then the line sends the REGISTER again and is registered by its answer

  @step4
  Scenario: LN-22 The box gone, and back
    Given the box answers no REGISTER
    When 64·T1 have passed
    Then the line is not registered
    And when the box shows it is back, the line registers again

  @step4
  Scenario: LN-23 A refused registration is a repair
    Given the box refuses the IP phone's user and password
    When the line registers
    Then Home Assistant shows the repair "line_refused"
    And its fix saves a new user and password in the options
    And the repair goes when the line is registered

  @step4
  Scenario: LN-24 A taken call's 200 OK is sent again until the ACK
    Given a call that rings and is taken
    When the box's ACK does not come
    Then the line sends its 200 OK again, and the ACK that comes then takes the call

  @step4
  Scenario: LN-25 No ACK at all gives the call up
    Given a call taken
    When no ACK comes within 64·T1
    Then the line sends BYE and is free again

  @step4
  Scenario: LN-26 A greeting that fails refuses the call
    Given making the greeting raises an error
    When a call rings
    Then the line answers 503 Service Unavailable and is free again

  @step4
  Scenario: LN-27 A conversation that fails hangs up
    Given a call taken
    When a turn raises an error
    Then the line sends BYE and is free again

  @step8
  Scenario: LN-28 A second call while one rings is busy
    Given a call that rings
    When the box sends another INVITE
    Then the line answers it 486 Busy Here

  @step8
  Scenario: LN-29 A call cancelled while it rings is not taken
    Given a call that rings while its greeting is made
    When the box sends CANCEL
    Then the line answers the CANCEL 200 and the INVITE 487 Request Terminated
    And the greeting is stopped and the line is free again

  @step8
  Scenario: LN-30 A re-INVITE moves the call's audio
    Given a call on the line
    When the box sends a re-INVITE offering PCMU at another port
    Then the line answers 200 OK with PCMU and sends its audio there
    And an offer with neither PCMA nor PCMU is answered 488 and changes nothing

  @step8
  Scenario: LN-31 A call out's 200 OK again is acknowledged again
    Given a call out that was answered
    When the box sends its 200 OK again
    Then the line sends ACK again

  @step8
  Scenario: LN-32 Unloading while dialing cancels the call out
    Given a call out that rings
    When the line is stopped
    Then it sends CANCEL and the call out is not reached

  @step4
  Scenario: LN-33 The time granted is that of the line's own binding
    Given the box still holds an older binding of the IP phone at another port
    When it answers the line's REGISTER with 200 OK listing both, the older one first
    Then the line takes the time of the binding with its own address and port

  @step6
  Scenario: LN-34 A call out says its message first, then listens
    Given the line is registered and a number of the phone book
    When mira_fritz.call is called with a message
    Then the message is made by the satellite's start of a conversation before anything is dialed
    And its extra system prompt names the callee and the message
    And when the box answers the INVITE with 200 OK, the line sends ACK, says the message 1.5 s later and then listens

  @step6
  Scenario: LN-35 Nothing heard after the message hangs up
    Given a call out answered, with conversation true
    When the first turn after the message ends without an answer
    Then the line sends BYE

  @step6
  Scenario: LN-36 An assistant that cannot start a conversation calls no one
    Given the satellite's pipeline uses Home Assistant's built-in agent
    When mira_fritz.call is called
    Then the action fails and nothing is dialed

  @step8
  Scenario: LN-37 Held, the line stops listening; taken back, it listens again
    Given a call on the line, the line listening
    When the box sends a re-INVITE with a=sendonly
    Then the turn being heard ends without an answer and no new turn starts
    And when the box sends a re-INVITE with a=sendrecv, the line says "There you are again." and listens again

  @step8
  Scenario: LN-38 Home Assistant stopping cancels a call out
    Given a call out that rings
    When Home Assistant stops
    Then the line sends CANCEL and the call out is not reached

  @step8
  Scenario: LN-39 Stopping hangs up a call on the line
    Given a call on the line
    When the line is stopped
    Then it sends BYE to the other side

  @step8
  Scenario: LN-40 Stopping refuses a call that rings
    Given a call that rings while its greeting is made
    When the line is stopped
    Then it answers the INVITE 503 Service Unavailable

  @step10
  Scenario: LN-41 The response comes when dialed and names the call and its conversation
    Given the line is registered and a number of the phone book
    When mira_fritz.call is called
    Then it answers once the INVITE is sent, before the callee answers
    And the response has result "dialing", a call_id of 32 hex digits and the conversation_id of the message

  @step10
  Scenario: LN-42 The callee hangs up: one call_ended, without number or name
    Given a call out answered
    When the box sends BYE
    Then the entity "Calls" of the line's device fires call_ended once, with the response's call_id, direction "out", reason "hung_up" and seconds
    And its data hold no number and no name

  @step10
  Scenario: LN-43 The line's own hang-ups name their reason
    Given a call out answered
    When the line hangs up after nothing was said, or after its answer without a conversation
    Then call_ended comes with reason "silence", or "done"

  @step10
  Scenario: LN-44 A call taken ends with its own call_id
    Given a call taken from inside the house
    When the caller hangs up, or the conversation fails
    Then call_ended comes with direction "in", a new call_id, and reason "hung_up", or "failed"

  @step10
  Scenario: LN-45 Stopping ends a call with reason stopped
    Given a call on the line
    When the integration is unloaded
    Then call_ended comes with reason "stopped" before the entity is gone

  @step10
  Scenario: LN-46 A call out not reached ends with not_reached
    Given a call out
    When the box answers the INVITE with 486 Busy Here
    Then call_ended comes once, with reason "not_reached" and seconds 0
