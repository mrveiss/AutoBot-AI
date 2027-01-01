---
type: fix
scope: slm
issue: 14570
---
The SLM no longer changes its code checkout while a playbook is using it. Before, every playbook run first reset the one shared checkout, so an automatic service restart during a deployment could swap the roles and templates under the running deployment.

A run now syncs the code only when no other run uses it. Otherwise it goes ahead on the code that is there, and its output names the commit it used and says that it was not synced first. A self-update, a rollback and a code pull wait for the current runs to end, for at most `SLM_CODE_TREE_UPDATE_WAIT_S` seconds (default 900). New runs wait behind them for at most `SLM_CODE_TREE_READER_WAIT_S` seconds (default 180). A run that gives up says which run was in its way. An automatic restart waits only a few seconds, and one that could not start is not counted as a failed attempt.

The fleet update is now refused when the code could not be synced, also when it is started for single nodes or from the infrastructure page. The same lock covers `install.sh` on an existing install and playbooks started by hand that sync the code themselves.

Cancelling a run on the infrastructure page now stops the playbook (#23955). An installation of missing roles that has already begun still finishes, because stopping it halfway could leave a node broken. Before, the page said cancelled while the playbook went on changing nodes.
