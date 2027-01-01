---
type: fix
scope: backend
issue: 17629
---
Each log record is written once. A script the backend imports configured the root logger, so the error log held a second, bare copy of every record; `setup_logging()` now owns the root console, and records of third-party loggers are written once in the project's format. Celery no longer takes over the root logger or redirects stdout, so the project's lines of its worker and beat use the same format, with INFO in the info log and warnings in the error log.
