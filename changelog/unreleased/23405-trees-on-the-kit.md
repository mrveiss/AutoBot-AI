---
type: refactor
scope: frontend
issue: 23405
---
The chat folder tree, the goal tree and the sub-company tree now render through the kit `BaseTree`. They gain the tree keyboard model (arrows, Home and End, Enter and Space) and tree ARIA, and chats inside a folder can be opened from the keyboard. Folder rename and create now act on key press instead of key release, so pressing Enter on the Rename or New folder button no longer closes the field it has just opened. A folder with nothing in it no longer shows a chevron. In every tree of both apps the chevron is easier to hit, shortcuts with Alt, Ctrl or Meta are left to the browser, and a tree whose rows hold buttons can give a row its own spoken name; a chat folder is read out by its name and chat count. The coloured status dot of a company is now read out as its status.
