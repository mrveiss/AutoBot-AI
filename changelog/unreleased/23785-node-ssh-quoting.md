---
type: security
scope: slm
issue: 23785
---
A node command sent over SSH is now quoted, so the node runs exactly the words that were checked: shell operators, substitutions and file name patterns no longer take effect. A standalone operator (`&&`, `||`, `|`, `;`, `&`, a redirection), quoted or not, is refused on local and remote nodes with "send one command only, no shell runs". Globs, `~`, `$VAR`, `$(...)` and operators glued to a word reach the program as text, so `find /var/log -name "*.log"` gets its pattern unexpanded, as intended. A command holding a NUL byte is refused, and `/var/log/auth.log` and its rotations can no longer be read. An executable given with a path is accepted only from `/bin`, `/usr/bin`, `/sbin` or `/usr/sbin`.
