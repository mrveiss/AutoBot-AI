---
type: feat
scope: transcriber
issue: 23665
---
A recording is now transcribed speaker turn by speaker turn, each in its own language, with overlapping speech marked and word times kept (#23662, #23663). When the language of a turn is in doubt it is worked out on this machine and never sent to an outside provider.

A recording can be processed again without a new upload, for example after a failure. Each run is a new version next to the earlier ones, so corrections already made are kept, and a run that is still queued can be cancelled (#23666). Segments can be edited, split, joined and given to another speaker, with search and a speaker filter (#23667). Videos play next to the transcript, which follows the words (#23668).

Named speakers can be linked across the recordings of a project (#23669), and names spoken by the chair are offered as suggestions; nothing is named without a click (#23672). Summaries read the whole transcript instead of its first 30,000 characters (#23676).

An existing transcriber database outside the data directory is only moved after a person approves the proposal (#23459, #23526).
