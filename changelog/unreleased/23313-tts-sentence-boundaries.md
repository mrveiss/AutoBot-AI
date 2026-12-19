---
type: fix
scope: frontend
issue: 23313
---
Spoken replies no longer pause in the middle of a phrase after an abbreviation such as "Mr.", "e.g.", "approx.", "z.B." or "piem.", or after an ellipsis that the sentence continues past. Chinese and Japanese replies, full-width punctuation, the Arabic question mark and the Urdu full stop now end a spoken sentence, so long CJK replies start speaking sooner. One rule table decides where a spoken sentence ends, and the streaming splitter and the opening fast start both use it.
