---
type: fix
scope: backend
issue: 24524
---
Code intelligence: the security, performance and Redis analyzers judge the syntax tree instead of text, so most false findings are gone. The Redis analysis now reports a synchronous client called directly inside an async function. A matching `# nosec` or `# noqa` comment is respected and the summary states `suppressed_findings`. The `quadratic_complexity` and `repeated_file_open` performance rules are removed. Each summary also states `files_not_analysed`, the files no rule could read.
