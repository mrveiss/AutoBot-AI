---
type: fixed
scope: voice-ui
issue: 23312
---
Every microphone capture now asks the browser for echo cancellation, noise suppression and automatic gain control, so the assistant's own voice from loudspeakers is no longer picked up as yours and no longer triggers barge-in. A new switch in the voice settings, "Clean up microphone audio", turns them off for headsets and studio microphones. What the browser actually applied is logged once per session.
