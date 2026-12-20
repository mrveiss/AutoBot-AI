---
type: fix
scope: frontend
issue: 23467
---
Numeric frontend settings now have to be whole numbers. A value such as `10seconds` or `30s` used to be read as 10 or 30; it now falls back to the default, like any other invalid value.
