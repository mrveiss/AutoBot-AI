---
type: chore
scope: testing
issue: 24445
---
Tests no longer patch or ask for names and addresses that are gone, and unused test helpers are removed. Tests that checked a copy of the code written in the test itself now run the real code. The agent usage tests now check what is recorded, and two live probes have a test that fails when a route they ask for moves.
