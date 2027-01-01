---
type: fix
scope: frontend
issue: 24517
---
On the Company OS Kanban and sprint boards a card can be opened from the keyboard: its title is a link, and closing the panel returns focus to it.
Each card has a menu that moves it to another column, with the same refusals as dragging, and the move is announced.
The sprint board now says why a move was refused, and starts no second move of a card while one is being saved.
