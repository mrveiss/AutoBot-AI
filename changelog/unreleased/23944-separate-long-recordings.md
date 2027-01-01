---
type: feat
scope: backend
issue: 23944
---
A recording too long to separate into speakers in one run with the memory available is now separated in windows, and the speakers of the windows are matched by voice; the page says so. A recording that fits is separated as before, however long. A requested number of speakers holds for the whole recording. New settings: `AUTOBOT_TRANSCRIBER_SEPARATION_WINDOW_SECONDS`, `AUTOBOT_TRANSCRIBER_SEPARATION_OVERLAP_SECONDS`, `AUTOBOT_TRANSCRIBER_SEPARATION_LINK_DISTANCE` (its default is not measured). How each transcript version was separated is stored with it.
