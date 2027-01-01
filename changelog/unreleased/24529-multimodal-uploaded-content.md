---
type: fix
scope: backend
issue: 24529
---
Combining several uploaded files works on the uploaded content. Media content given as text must be valid base64, otherwise the request is refused with a reason.
