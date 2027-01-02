---
type: fix
scope: backend
issue: 17274
---
A model reply to a knowledge cognifier is read by its shape: a list, one item, an empty object or an object with exactly one list holds items, and any other shape, or an object with an error, counts as unreadable and never as "nothing found". An object with the fields of an item is one item, also when it holds a list of objects; any other object that holds one is read as that list. One unreadable single-chunk entity, relationship, event or fact reply fails that document's run, and nothing from it is stored. A failed run answers with the stage that failed; the server log has the cause. In the shared JSON parser, in a reply that starts as an object or array, a code block inside a text value is part of that value, and single-quoted text keeps its apostrophes and quotes. Research steps skip list entries that are not objects.
