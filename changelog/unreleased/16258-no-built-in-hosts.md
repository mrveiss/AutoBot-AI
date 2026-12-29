---
type: security
scope: frontend
issue: 16258
---
The web client contains no server address except one an operator sets on purpose (the API address, the browser panel's start page, or the user app's host for the admin console's links); terminal hosts come from the backend and the architecture diagram shows names only. Builds also blank variables named like a password, secret, token, credential or API key. Provider sign-in now returns to the address of the page you are using.
