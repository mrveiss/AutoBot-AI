---
type: fix
scope: frontend
issue: 22311
---
Chat Desktop controls now act only on the desktop the viewer shows: if the desktop moves to another machine, the next control is refused and the page asks you to reconnect. A chat's own host (#22312) now appears and connects in that chat's Desktop and terminal, and is dropped when you switch to another chat. The control lock follows the same rule as opening the desktop.
