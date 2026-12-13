---
type: fix
scope: backend
issue: 21843
pr: 23108
---
A chat call the adversarial verifier flags now raises the approval card with the verifier's redacted reason, and a yes on that card runs exactly that call once; the verifier is read once per call, a flag the person never saw ends the step refused with the reason (ask again, the card will show it), a hard block stays refused, and a blank verifier reply no longer leaves an empty reason. With the chat approval gate off, a flagged call never runs (fail-closed): it is refused with the reason.
