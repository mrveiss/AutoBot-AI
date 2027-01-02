---
type: fix
scope: frontend
issue: 24005
---
A label, icon or colour looked up by a value from the server now falls back to its default also when that value is a name every object has, such as "constructor". The same holds in both apps and the shared kit for error codes, states, role, variable, plugin and collection names, stored preferences and key presses.
