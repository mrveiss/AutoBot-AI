---
type: refactor
scope: frontend
issue: 24451
---
The sign-in, monitoring, performance, security and tool pages of the admin app draw their icons, loading spinners and most "nothing here yet" blocks with the shared components. A few icons look a little different. The button that closes the file viewer now has a name, and loading spinners with no text beside them are announced to screen readers.
The browser tool's loading spinner is visible on light themes, and the fleet metrics and node grid no longer blank to a spinner on every refresh.
