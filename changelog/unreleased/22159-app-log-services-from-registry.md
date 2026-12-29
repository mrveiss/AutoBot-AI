---
type: fix
scope: slm
issue: 22159
---
The application logs in the admin console now offer the services that are registered on the chosen node instead of a fixed list of five, so the logs of the AI stack, the NPU worker and the TTS worker can be opened, and the SLM backend's own log is found below the install root. A service without a log file to read is reported as such instead of as an empty log, entries show their date as well as their time, and critical entries can be filtered. The log directories, the number of lines read and the timeouts are `SLM_APP_LOG_DIRS`, `SLM_APP_LOG_TAIL_LINES`, `SLM_APP_LOG_TAIL_TIMEOUT_SECONDS` and `SLM_PROMETHEUS_TIMEOUT_SECONDS`.
