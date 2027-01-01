---
type: fix
scope: telegram
issue: 24134
---
Saving the Telegram settings in webhook mode without an address is refused. It was reported as a success before, and the bot then received no messages.
