---
type: chore
scope: frontend
issue: 22026
---
The shared UI kit tests also run in three fixed random orders, blocking, and print each pass's slowest tests, so an order-dependent or near-timeout test fails replayably instead of flaking.
