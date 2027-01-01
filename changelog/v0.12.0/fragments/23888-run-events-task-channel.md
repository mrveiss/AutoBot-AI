---
type: security
scope: backend
issue: 23888
---
An agent run's steering guidance, questions, answers, verifier verdicts, abstentions and belief-cache hits are published only to the run's own task channel; a run without a task id publishes none of them.
