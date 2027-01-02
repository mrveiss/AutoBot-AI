---
type: security
scope: company-os
issue: 15989
---
Company OS services no longer have an optional company. Reading, changing, moving, checking out or releasing a work item, walking a goal's parents, revoking an agent's API key and releasing a workspace all fail when the caller names no company, instead of working on any company's data. Saving a work product to a project's knowledge always checks the project's company first. An agent's run diary is no longer written for a work item whose company is not known, and it compares the item's company with the agent's own. A work product is saved only for its own company, a held work item no longer names its holder to another company, and a related work item of another company shows its id only.
