---
type: fix
scope: ci
issue: 14932
---
Backend integration and distributed tests now get the real Redis client in a run that opts into live services, such as the marker test run. A client bound when a module is imported, as in the hardware metrics monitor, is still the stand-in.
