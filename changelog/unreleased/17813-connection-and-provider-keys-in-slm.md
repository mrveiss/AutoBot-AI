---
type: feat
scope: slm
issue: 17813
---
The desktop connection settings and the provider key status moved from the main app's preferences to the SLM, under Settings > Desktop Connection and Provider Keys. The connection reachability test stays in the preferences for everyone. The key status reads both the system vault (a new administrator-only SLM route answers name and stored yes/no for the LLM provider key names) and the file store; a key is called missing only when both were read and neither holds it. A scheduler list asked for before a change no longer replaces the change. Provider accounts and the superadmin shared-token revoke stay in the preferences: an SLM session cannot use their routes yet.
