---
type: fix
scope: terminal
issue: 24519
---
Tab completion in the terminal passes the typed word to the completion as an argument, so quotes and special characters complete correctly. The service manager helper passes a service name with such characters as one name.
