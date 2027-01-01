---
type: feat
scope: company-os
issue: 15764
---
A contact or agent card made from now on records the signed-in user who made it, and reads of the card return that user's id (#15764). The shared contact directory returns none. Cards made before have no creator, and no one is treated as their creator. A company project can name a manager, a lead and members, people or agents, over the new `/api/llc/projects/{project_id}/team` routes; owners and admins of the company change them, and line management stays as it was (#15766). The agent list asks for access to the company, like the other company reads.
