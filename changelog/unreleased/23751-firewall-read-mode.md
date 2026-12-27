---
type: fix
scope: security
issue: 23751
---
The content firewall now rates text a model only reads (web pages, retrieved documents, tool output) without treating a single `;`, `&`, `<`, `>`, `|` or backtick as dangerous. In its place it names the forms those characters used to catch: tool calls written into outside text, downloads that are run, pipes into a shell or interpreter, writes into startup and system files, forged markers, and script. A pipe into a shell from a command it cannot tell apart from a word (`string | sh`) is not held unless it stands in a shell code block or after a `$ ` prompt. Text that may run as a command is checked as before. In text that is only read, `&&`, `||` and `${` do not count either; `${IFS`, `$(`, `>>` and `<<` still do.
