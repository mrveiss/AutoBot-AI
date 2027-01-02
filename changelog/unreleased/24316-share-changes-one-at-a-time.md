---
type: fix
scope: knowledge
issue: 24316
---
Two changes to who may read a knowledge entry no longer undo each other: the second one is refused with a reason and the current lists. Sharing a chat's facts follows the same permission as sharing one entry. A revert keeps the entry's current state marks. Changing an entry's visibility, listing one's own entries and listing entries shared with oneself now work. The orphan repair for knowledge entries gets its knowledge base. A tag rename, delete or merge that could change nothing answers with the reason. One's own and shared entries are paged as one list, with the total.
