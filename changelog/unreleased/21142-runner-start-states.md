---
type: fix
scope: frontend
issue: 21142
---
The workflow runner shows a workflow that has not been started as pending instead of with a spinner. After the server accepts a start whose status cannot be read, Cancel is offered and Start is not, the notice is about the workflow that was started, and Refresh re-reads the selected workflow as well as the list.
Run again is treated like Start: one notice, and no second Start for an accepted one.
A completed or cancelled workflow no longer offers Pause or Cancel.
After an accepted pause, resume or cancel the runner shows the new state at once, also when the status cannot be read.
When a start gets no answer, the runner asks the workflow whether it started and reports that.
