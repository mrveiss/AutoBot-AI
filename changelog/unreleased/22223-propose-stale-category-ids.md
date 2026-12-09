---
type: fix
scope: backend
issue: 22223
---
Category fact sets and quarantine indexes can still hold ids of facts deleted before #21984. A start-up sweep now lists the ids missing from both the Redis hash and the durable fact store and files them as a destructive-action proposal in the Approvals inbox (never an id whose durable row exists). Nothing is removed until a person approves; an approved proposal removes the ids from the two derived index keys only, with an attempt and an outcome audit row.
