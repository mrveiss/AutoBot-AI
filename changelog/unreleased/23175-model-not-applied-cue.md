---
type: fixed
scope: chat
issue: 23175
---
When the model list fails to load, the chat composer now shows a visible, localized note under the model picker saying the chosen model is not applied, so a message is no longer sent on the default model without warning. Focusing the picker retries the list; repeated focus joins the fetch already running, and the note stays until a fetch succeeds.
