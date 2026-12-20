---
type: security
scope: voice
issue: 22284
---
Tool results in a realtime voice session now reach the voice model framed as data, the same way chat tool results are. A web page, mail or document that a tool read can no longer pass an instruction to the model as ordinary text, or forge the end of the frame. Error messages from a failed tool are framed the same way.
