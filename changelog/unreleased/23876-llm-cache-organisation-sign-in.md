---
type: fix
scope: llm
issue: 23876
---
A cached AI reply made with one organisation's provider sign-in is no longer given to another organisation, or to one that uses the shared API key. Users of one organisation still share replies, and installations without provider sign-in are unchanged.
