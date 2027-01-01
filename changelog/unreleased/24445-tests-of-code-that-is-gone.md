---
type: chore
scope: testing
issue: 24445
---
Tests no longer patch or ask for names and addresses that are gone, and unused test helpers are removed. The agent usage tests now check what is recorded, and two live probes have a test that fails when a route they ask for moves.
