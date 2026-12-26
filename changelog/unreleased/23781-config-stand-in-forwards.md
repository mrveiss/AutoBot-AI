---
type: fix
scope: backend
issue: 23781
---
A module that imported `config_manager` while the configuration manager was still being built now reads and writes the real configuration once it is built. Before that, `set`, `set_nested`, `save_config_async`, `set_config_value_async` and attribute assignment raise `ConfigNotReadyError` instead of being dropped; a name the stand-in does not answer raises `AttributeError`. `get_config_manager()` called again by the thread that is building no longer hangs. Loggers created during the build get the configured level, format and log file when it finishes.
