---
type: fix
scope: backend
issue: 24391
---
The file server connector names each subfolder it has no right to read as a warning in the result of the run, where it passed over them without a word. The run is still a success, and files stored from such a folder earlier stay. A base folder that cannot be listed, and a share that does not answer, make the run incomplete, so that the next one asks again.
