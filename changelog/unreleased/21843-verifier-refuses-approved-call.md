---
type: fix
scope: backend
issue: 21843
pr: 0
---
A chat command the person approved that the adversarial verifier still flags now ends as a stated refusal with the verifier's reason, not a second silent hold, and a blank verifier reply no longer leaves an empty reason.
