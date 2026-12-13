---
type: fix
scope: backend
issue: 21843
pr: 23108
---
A chat call the adversarial verifier flags now raises an approval card that shows the verifier's reason, and a yes on that card runs exactly that call once; a flag the person never saw gets a new card, a hard block stays refused, and a blank verifier reply no longer leaves an empty reason.
