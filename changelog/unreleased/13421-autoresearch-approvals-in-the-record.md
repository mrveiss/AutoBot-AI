---
type: change
scope: backend
issue: 13421
---
Autoresearch experiment approvals are rows of the one approval record: they appear in the Approvals inbox for
administrators, carry the decider, and expire with the run's wait
(`AUTOBOT_AUTORESEARCH_APPROVAL_WAIT_SECONDS`, default 60). The `/autoresearch/approvals` addresses answer
from the same rows and follow the record's rules for deciding. The record stores the context and description of
a sourced approval with credentials masked, and its live event for these rows carries the id and the status. A
run whose read of its row fails tries again until the deadline, and a cancelled wait withdraws its request. The
Experiment Dashboard says why a decision was not taken, and the card can be used again.
