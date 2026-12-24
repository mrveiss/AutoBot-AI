---
type: security
scope: slm
issue: 23785
---
A node command sent over SSH is now quoted, so the node runs exactly the words that were checked: shell operators, substitutions and file name patterns no longer take effect. A pattern such as `find /var/log -name "*.log"` reaches `find` unexpanded, as intended, and a command that relied on the node's shell (pipes, `&&`, globs, `~`) now passes those characters to the program as text. An executable given with a path is accepted only from `/bin`, `/usr/bin`, `/sbin` or `/usr/sbin`.
