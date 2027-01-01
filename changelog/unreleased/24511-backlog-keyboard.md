---
type: fix
scope: frontend
issue: 24511
---
In the Company OS backlog a work item can be opened from the keyboard: its title is a button, and closing the panel returns focus to it.
Each row has buttons to move the item up or down. On a filtered list they move it past the neighbouring row shown, as dragging does.
A new order the server refuses, by button or by drag, is now reported and rolled back, and no second move starts while one is being saved.
