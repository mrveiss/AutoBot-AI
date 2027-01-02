---
type: fix
scope: redis
issue: 24624
---
A quiet Redis subscription stays connected, and all subscribers wait for messages through one helper. A subscription that gets no answer is connected again, and a renewed subscription reloads or clears once where that applies. A channel or agent event trigger now waits without holding up the server. Outbound sync reads the channel name as text.
