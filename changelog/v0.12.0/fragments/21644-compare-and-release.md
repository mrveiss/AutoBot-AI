---
type: refactor
scope: backend
issue: 21644
---
A person's work-item claim release and a chat session's ownership-claim release go through `delete_if_holder`; the ownership claim is no longer deleted without comparing its holder.
