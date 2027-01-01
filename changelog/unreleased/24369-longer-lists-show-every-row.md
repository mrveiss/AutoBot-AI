---
type: fix
scope: frontend
issue: 24369
---
The participant list in the chat's collaboration panel shows every participant, also when they arrive after the list was opened; it drew only the first rows. The other virtual lists (code findings, credentials, functions nothing calls) now measure their own size whenever it changes, not only when the window is resized, and go back to the top when a filter removes most entries. The code findings table no longer spaces its rows wrongly once scrolled, and the list of functions nothing calls no longer shows blank space in place of its later rows.
