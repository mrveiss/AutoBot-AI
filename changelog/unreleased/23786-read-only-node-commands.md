---
type: security
scope: slm
issue: 23786
---
The node execute route runs read-only diagnostics only. Each program has a rule for its subcommands and options, and a word without a rule is refused; curl, wget, git, find, apt, yum, dnf, nmap and htop are no longer run. cat, head and tail take absolute paths and read where the links lead. A distributed_shell workflow step whose script needs a shell is refused with a message before it is sent, and its language field is gone. ping needs a count, ps lists processes without their environment (also in the backend's read-only check), and the route keeps at most 8 MiB of each output stream.
