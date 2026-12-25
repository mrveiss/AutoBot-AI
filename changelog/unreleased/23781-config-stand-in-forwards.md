---
type: fix
scope: backend
issue: 23781
---
A module that imported `config_manager` while the configuration manager was still being built now reads and writes the real configuration once it is built. A write made before that raises `ConfigNotReadyError` and is no longer dropped. Loggers created during the build get the configured level, format and log file when it finishes.
