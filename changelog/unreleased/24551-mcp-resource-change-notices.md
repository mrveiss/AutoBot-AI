---
type: fix
scope: backend
issue: 24551
breaking: false
---
A change to a followed file resource now reaches its subscribers, in every backend process, and the resource viewer offers to load the resource again. Subscribing to a resource's channel takes the same access as reading the resource, and a subscription is ended by its owner, through any process. Files are watched; git and knowledge resources have no change source yet.

A change is reported at least once, by whichever process is watching the file; another takes over if it stops, and watching ends when nobody follows the file any more.

Subscriptions are limited per caller.
