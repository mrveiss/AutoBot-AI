---
type: feat
scope: backend
issue: 24516
---
Each request to an external speech provider, recognition or output, now leaves a usage record. The cost view shows requests, amounts and failures per provider and model. No price is known for speech, so the cost is shown as unknown, not as zero. Speech is not part of the language-model totals or of budgets.
