---
type: feat
scope: transcriber
issue: 23663
---
With an external speech provider chosen, the languages of a recording are now judged on this server before anything is sent: the provider gets the whole recording only when it is in one decided language. A silent turn no longer decides a language, and text dropped as noise is counted on the recording and no longer written to the log.
