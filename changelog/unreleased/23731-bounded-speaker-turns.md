---
type: fix
scope: transcriber
issue: 23731
---
A very long speaker turn is no longer read into memory at once: it is copied block by block and transcribed in pieces cut at quiet points. Deepgram and AssemblyAI are sent a recording from disk, and Vosk takes a long one in pieces.
A recording sent to Deepgram or AssemblyAI has no total time limit any more: sending it may not stall, and the wait for the answer grows with its length. After a timeout on the whole file the same audio is not sent a second time. A run that recognised less than half of the speech no longer replaces an earlier transcript.
A turn longer than 30 seconds is judged in stretches, so a change of language inside it is heard, and a recording without speaker turns is cut at quiet points.
