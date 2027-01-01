---
type: fix
scope: voice
issue: 20976
---
Wake word settings (the words, their configuration and the on/off switch) are now saved and shared by every backend worker, so they survive a restart. Saving the whole configuration checks the words like adding or removing one does, and punctuation no longer hides a two-word phrase. While the saved settings cannot be read, wake word requests are refused with an error.
