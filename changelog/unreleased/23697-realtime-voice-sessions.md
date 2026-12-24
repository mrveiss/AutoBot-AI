---
type: fix
scope: voice
issue: 23697
---
Realtime voice: the browser and server now use the same handshake format, the provider call follows its current interface, and the assistant's audio is played. Each session is stored with its user: users list and change only their own sessions, and administrators can list all of them. Sessions recorded earlier have no user and are listed for administrators only; while such a session has not ended and is not older than an abandoned call, any signed-in user who knows its id can still change it. The provider's address must use HTTPS: with another address the provider is listed as not configured, realtime voice is refused and the key is not sent. A failed tool listing now shows a notice instead of looking like "no tools", and a call ended while it was still connecting no longer carries on.
