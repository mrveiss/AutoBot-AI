---
type: fix
scope: knowledge
issue: 24003
---
The bulk delete route of knowledge maintenance failed for every request. It now asks for approval: with `confirm: true` it files a request naming the facts, and they are deleted only after an administrator approves it; without it nothing is deleted or filed. The request shows how many facts there are, per category, how many are someone else's or have no recorded owner, their oldest and newest creation date and the first ids, and no text or title. An approved delete removes nothing when a named fact's text has changed since it was last asked for; asking again says how many changed. The same applies to deleting selected facts, and a request filed before this change has to be filed again. Neither is filed on a server without a configured signing secret. A fact that could not be deleted keeps its collections and is listed on the approval.
