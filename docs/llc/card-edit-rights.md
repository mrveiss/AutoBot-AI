---
tags:
  - llc
  - api
  - security
aliases:
  - Who may edit a card
  - Project grants
status: current
---

# Who may edit a contact card

`PATCH /api/llc/contacts/{company_id}/{contact_id}` asks one check, `may_edit_card`
(`autobot-backend/llc/services/card_authz.py`). Contact reads carry its answer as `can_edit`.

Allowed:

1. a platform administrator, or an owner or admin of the company;
2. the person who created the card;
3. the creator's managers, two levels up, over line management and live projects together;
4. a holder of a `contact.write` grant on the card's project.

A card with no recorded creator (made before creators were recorded) is for rule 1 only.

## Managers

- Level one: the creator's line manager, the manager of each project the creator is a member of, and the lead of each
  project the creator manages.
- Level two: the line manager of each level-one person or agent, and the lead above a level-one project manager.
- The walk does not continue from a project lead into that person's own line.
- A project never gives someone authority over a person above them in line management.
- Someone who left the company counts for nothing, and nothing is reached through them.
- A completed, cancelled or archived project gives nothing.
- When a card's creator leaves the company, their managers lose the right with them: the card is then for a platform
  administrator, an owner or admin, and a holder of a grant on its project.

The actor is the signed-in person; an agent acting for a person is checked as that person.

## Projects

Owners and admins set a project's manager, lead and members
(`/api/llc/projects/{project_id}/team`) and its grants (`/api/llc/projects/{project_id}/grants`). Because the lead,
status and lifecycle of a project decide rights, changing them through the project routes needs an owner or admin
too. Members may still change the rest of a project.

A new contact is filed into a project with `project_id` on create, by an owner, an admin or a holder of that
project's `contact.write` grant.

## When a grant ends and comes back

- A grant gives nothing while its project is completed, cancelled or archived. The grant itself stays: restoring or
  reopening the project brings it back. This is intended.
- Removing a person's membership of the company revokes their grants there, and each revocation is recorded. Rejoining
  restores none; an owner or admin issues them again.
- An owner or admin revokes a grant over the grants route.

## What else a departure leaves behind

Removing a membership ends grants only. The person's project manager, lead and member places, their reporting lines and
the cards they created are kept. They count for nothing while the person is outside the company, and take effect again
if the person rejoins, also as a plain member.

Deactivating or deleting an account removes no membership and ends no grant. The account cannot sign in and its earlier
tokens are void, so the person cannot use any of these rights. Reactivating the account brings them back.

## Who holds a membership

Editing needs a membership in the company (a platform administrator excepted). Creating a company writes one for its
creator, and an owner or admin adds the others. Signing up or creating a user account writes none.

A card gets its project when it is created. A card with no project is outside every grant.
