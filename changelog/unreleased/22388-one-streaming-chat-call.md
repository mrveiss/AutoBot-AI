---
type: refactor
scope: frontend
issue: 22388
---
The frontend now has one streaming chat call, on `POST /api/chat/stream` with the route's declared request body. The chat repository hands its streaming method to it instead of posting a different body to another route.
