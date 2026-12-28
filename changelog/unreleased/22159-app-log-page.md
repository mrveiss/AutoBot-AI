---
type: fix
scope: slm
issue: 22159
---
The application logs in the admin console now offer the services that are registered on the chosen node, so the logs of the AI stack, the NPU worker and the TTS worker can be opened. A service without a log file to read is reported as such instead of as an empty log, entries show their date as well as their time, and critical entries can be filtered.
