---
type: fix
scope: frontend
issue: 24230
---
A first visit to the app, the sign-in page included, now stays in the browser's language instead of switching to English. Nothing is stored until a language is chosen, and resetting preferences returns to the browser's language. A browser that already has English stored from an earlier visit keeps it; choose the language under Settings.

The newest language request now wins when several overlap, and a language whose file cannot be loaded is neither shown nor stored. On a first visit the detected language can be picked in Settings to keep it.
