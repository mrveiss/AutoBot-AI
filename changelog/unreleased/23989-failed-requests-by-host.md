---
type: security
scope: logging
issue: 23989
---
A failed outgoing request is logged with its host, the kind of error and the fixed name of the reason, such as ECONNREFUSED, and no longer with the error's own text, which could quote an address with a token in it. The Telegram settings no longer call a bot token invalid when Telegram is only busy or can't be reached. The log of a sent e-mail shortens the recipient's address, as the log of a failed one did already.
