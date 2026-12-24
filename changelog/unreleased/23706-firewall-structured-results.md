---
type: fix
scope: security
issue: 23706
---
When the content firewall rates a tool, MCP or resource result as medium risk, the cleaned copy is now what travels on. Before, structured results (objects and lists) continued unchanged. They now keep their shape with the text inside them cleaned, and are replaced by cleaned text or a withheld notice when that cannot be done safely. Citations returned with a quarantined knowledge context are scrubbed too, and web pages saved to the knowledge base are checked first: a high-risk page is not stored and a medium-risk page is stored only in its cleaned form.
