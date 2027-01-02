---
type: fix
scope: frontend
issue: 22311
---
Chat Desktop controls now act only on the desktop the viewer shows: if the desktop moves to another machine, the next control is refused and the page asks you to reconnect. A chat's own host (#22312) now appears and connects in that chat's Desktop and terminal, and is dropped when you switch to another chat. The agent's desktop tools and the desktop page use one control lock, and a tool refuses when the lock can't be read. Taking control needs the desktop control right.
