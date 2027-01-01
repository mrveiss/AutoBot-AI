---
type: fix
scope: pricing
issue: 16326
---
A realtime voice session's cost now prices text, audio and cached tokens each at their own rate from the pricing store. When a kind of usage has no price, the cost is shown as unknown rather than guessed, and the session is ended because the cost limit cannot be checked. A call is not started for a model with no known price.
