---
type: feat
scope: transcriber
issue: 23665
---
A recording is now transcribed speaker turn by speaker turn, each in its own language, with overlapping speech marked and word times kept (#23662, #23663). When the language of a turn is in doubt or cannot be told, that turn is transcribed on this machine. An outside provider you chose still receives the whole recording in three cases: it names the speakers itself, the speakers could not be separated, or `AUTOBOT_TRANSCRIBER_SEGMENTATION` is set to `whole_file`. If it fails on a single turn, the rest of the recording is transcribed on this machine.

A recording can be processed again without a new upload, for example after a failure. Each run is a new version next to the earlier ones, so corrections already made are kept, and a run that is still queued can be cancelled (#23666).

Summaries read the whole transcript instead of its first 30,000 characters (#23676).

An existing transcriber database outside the data directory is only moved after a person approves the proposal (#23459, #23526).
