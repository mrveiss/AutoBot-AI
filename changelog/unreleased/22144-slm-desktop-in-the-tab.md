---
type: fix
scope: slm
issue: 22144
---
The SLM's noVNC tab shows the desktop again. It opens the SLM's own signed-in relay and draws the desktop in the page, instead of a client page that the SLM never had. "Connected" now means that the desktop answered, and a closed connection says what is wrong: the sign-in, the permission, a missing credential or a node that was not reached. The relay, and the main app's VNC proxy, now trust the fleet's own certificate authority. An authority that an update places or replaces is used without a restart. The toolbar under the desktop takes a screenshot, types, sends Ctrl+Alt+Del, pastes the clipboard and goes full screen through the desktop's own connection (#15534). The SLM frontend gets one new dependency, `@novnc/novnc`.
