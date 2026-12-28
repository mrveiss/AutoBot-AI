---
type: refactor
scope: ui
issue: 18225
---
The command palette, the chat tool-approval dialog and the workflow save dialog now use the shared modal, so each traps focus, locks page scroll and returns focus when closed. The global shortcuts (command palette, new chat, switch chat) do nothing while a dialog is open. The overlay guard now counts every hand-made overlay in every spelling.
