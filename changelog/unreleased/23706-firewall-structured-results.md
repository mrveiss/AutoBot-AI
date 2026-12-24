---
type: fix
scope: security
issue: 23706
---
When the content firewall rates a tool, MCP or resource result as medium risk, the cleaned copy is now what travels on. Before, structured results (objects and lists) continued unchanged. They now keep their shape with the text inside them cleaned, and are replaced by cleaned text or a withheld notice when that cannot be done safely. A cleaned copy that is itself still flagged is withheld, for plain text too. Citations returned with a quarantined knowledge context are scrubbed, and a tool whose output cannot be inspected is reported as withheld and not run again.
