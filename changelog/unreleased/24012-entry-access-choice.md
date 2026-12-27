---
type: fix
scope: knowledge
issue: 24012
---
The access level and the visibility chosen when adding a knowledge entry are stored with it; before, both choices were dropped. Two choices that contradict each other, such as "General" with "Private", are refused with the reason, also when an entry's visibility is changed later. Adding a text or a page that is already stored says so instead of reporting it as added.
