---
type: security
scope: security
issue: 23752
---
Text from an MCP server is now checked by the content firewall on every path that returns it: the tool bridges, a server's error messages, prompts, resource notifications, the in-process voice bridge and the names, descriptions and parameter schemas of an external server's tools. A withheld result is replaced by the withheld notice and marked as not successful, and says when the call already ran. A tool whose definition does not pass is left out. The check runs off the event loop and reads up to `AUTOBOT_MCP_SCREEN_MAX_CHARS` characters; longer text is withheld with a notice that names the size and the limit. Images, audio and blobs in their own fields are not read as text, are capped by `AUTOBOT_MCP_BINARY_MAX_CHARS`, and are replaced by a short note before a model reads the result. Unchecked server text is no longer written to the logs of these paths.
The MCP client takes only the reply that carries the id of its request, and an external stdio server's reply line has a fixed limit.
