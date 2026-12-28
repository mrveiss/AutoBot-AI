---
type: fix
scope: backend
issue: 17274
---
Knowledge cognifiers read model replies with the shared JSON parser, so a reply with a raw line break inside a text value, a trailing comma, an unquoted key or an escaped single quote is now read; before, the extraction failed, and a summary could be stored as the raw reply text. The shared parser prefers a json code block and no longer returns a code block found inside a text value as the whole reply. A reply that is readable JSON but not a list of items is no longer taken as "nothing found": a single item, an empty object and an object holding one list are read, and any other shape counts as unreadable. One unreadable single-chunk entity, relationship, event or fact reply fails that document's run, and nothing from it is stored. A failed run now answers with the stage that failed instead of the internal error text. Research steps no longer fail when the model answers with a list instead of an object.
