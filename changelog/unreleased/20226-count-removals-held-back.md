---
type: fix
scope: company-os
issue: 20226
---
Attachment file removals that wait because the attachment volume is not mounted are now counted. The sweep reports them as `held_back` and logs a warning with the number. Before, they were neither removed nor stuck, so every count was zero.
