---
type: fix
scope: chat
issue: 24007
---
Tool-call tags, square or angle, now end where their params object ends, so params are no longer shown or read aloud when they hold a line break, a bracket or a `>`, also while the reply streams. A reply with very many repeated tags no longer slows the chat down. The plugins page lists refused plugins with their reasons when the backend reports them.
