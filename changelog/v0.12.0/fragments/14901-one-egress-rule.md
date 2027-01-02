---
type: refactor
scope: integrations
issue: 14901
---
Every channel that sends a message to a person now says what kind of recipient it has, and one place decides how much of it goes into the audit record and the log. A send without a recipient is recorded as such instead of with an empty name.
