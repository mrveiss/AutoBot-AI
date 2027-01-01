---
type: security
scope: security
issue: 23752
---
Every way that hands on text from an MCP server uses the same content check: the tool bridges, a server's error messages, prompts, resource notifications, the voice bridge, a skill's own server, and the names, descriptions and parameter schemas of an external server's tools. A withheld result is replaced by the withheld notice, is marked as not successful, and says when the call already ran. A listed tool, resource or prompt that does not pass is left out, and the others stay. The check runs off the event loop and reads up to `AUTOBOT_MCP_SCREEN_MAX_CHARS` characters; longer text is withheld with a notice that names the size and the limit. Images, audio and blobs in their own fields are not read as text, are capped by `AUTOBOT_MCP_BINARY_MAX_CHARS`, and are replaced by a short note before a model reads the result. The logs of these paths name sizes and kinds of failure, not the text. Scripts, build files, CI files, diffs and logs that AutoBot's own file and git tools read come back as they are; text in them that addresses the model is withheld.
The MCP client takes only the reply that carries the id of its request, and an external stdio server's reply line has a fixed limit.
