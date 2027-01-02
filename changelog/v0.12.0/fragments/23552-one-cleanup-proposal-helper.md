---
type: refactor
scope: backend
issue: 23552
---
The stale-category-id sweep now files its cleanup proposals through the shared proposal helper, like the other proposers. At most one duplicate-secret proposal per group and one stale-id proposal per identical batch can be pending, enforced by the database; the upgrade leaves any existing duplicates untouched, and proposals older than those stay outside the database's check. Resubmitting a proposal while another pending one covers the same target now answers 409 and leaves both as they were, except for a proposal older than such duplicates, which the database does not check; this also covers the older proposal kinds that already had a one-pending index, where it was a server error.
