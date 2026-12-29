---
type: fix
scope: user-management
issue: 24103
---
Deleting an organization in the user administration does the same as deleting its company: it is refused while there are child companies, the agents stop, and the contacts and knowledge collections go. The agents of a deactivated organization start no new run until it is turned on again; a run already in progress goes on.
