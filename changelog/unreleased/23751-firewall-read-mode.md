---
type: fix
scope: security
issue: 23751
---
The content firewall now rates text a model only reads (web pages, retrieved documents, tool output) without treating a single `;`, `&`, `<`, `>`, `|` or backtick as dangerous. Injection attempts and dangerous commands are still stopped, and text that may run as a command is checked as before. Two-character operators such as `&&` and `||` still count in both modes.
