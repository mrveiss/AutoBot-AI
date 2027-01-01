---
type: feat
scope: company-os
issue: 15764
---
A contact or agent card made from now on records the signed-in user who made it, and reads of the card return that user's id (#15764). The shared contact directory returns none. A company project can name a manager, a lead and members, people or agents (#15766). A contact card can be edited by its creator, the creator's managers two levels up over line management and live projects, company owners and admins, and holders of a contact grant on its project (#15765, #15767). Contact cards made before this change have no creator, so owners and admins edit them. A project's lead, status, archive, restore and removal now need an owner or admin; members can still change the rest. The agent list asks for access to the company, like the other company reads.
