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
