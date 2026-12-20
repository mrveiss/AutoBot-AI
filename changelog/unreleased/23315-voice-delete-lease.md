---
type: fixed
scope: voice
issue: 23315
---
Deleting a custom voice while a synthesis is rendering with it is now refused with a coded `409 voice.in_use` instead of succeeding and breaking the rest of the stream; the voice is released when the render completes, fails or is cancelled.
