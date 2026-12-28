# Workflows Guide

Workflows let you automate sequences of tasks so they run without manual
intervention. This guide explains how to create, run, and monitor workflows
in AutoBot.

## What is a Workflow?

A workflow is a series of steps that AutoBot performs in order. Each step can
be an AI task, a data operation, a notification, or any other action. For
example, a workflow might:

1. Check a website for new data every hour.
2. Summarize the new data using AI.
3. Save the summary to the knowledge base.
4. Send a notification that the summary is ready.

Once you set up a workflow, it runs automatically on the schedule you define.

## Before You Start: Create a Company

Workflows live inside a **Company OS** company. If you have no company yet, opening
Automation sends you to the Company OS company selector instead of the workflow builder.

To create one:

1. Click **Company OS** in the navigation bar. The selector shows "No companies yet."
2. Click **Create a company**.
3. In the wizard, choose **Start from Scratch** or **Use a Template** and follow the steps.

Once a company exists, Automation opens that company's workflow builder.

## Accessing Workflows

Open **Automation**, or navigate to `/automation`. The link sits in the navigation overflow
menu and is hidden in Minimal UI mode; switch to the full interface to see it. The sidebar
on the left provides access to:

- **Overview** -- a dashboard showing all your workflows and their statuses.
- **Visual Builder** -- a drag-and-drop editor for creating workflows.
- **Templates** -- pre-built workflow patterns you can start from.
- **Browser Automation** -- control browser workers for web-based tasks.

<!-- Screenshot: Workflow Automation view with sidebar -->

## Creating a Workflow

### Using a Template

1. Click **Templates** in the sidebar.
2. Browse the available templates. Each one shows a description and the
   steps it includes.
3. Click a template to preview it.
4. Click **Use Template** (or similar) to create a new workflow based on it.
5. Customize the steps to match your needs, then save.

### Using the Visual Builder

1. Click **Visual Builder** in the sidebar.
2. The canvas opens with a blank workspace.
3. **Add a step:** Drag a block from the palette on the side, or click the
   **Add Step** button.
4. **Configure each step:** Click a block on the canvas to open its settings.
   Fill in the required fields (for example, the URL for a web request, or the
   prompt for an AI task).
5. **Connect steps:** Drag a line from one block's output to another block's
   input to define the order.
6. **Save:** Click **Save** to store the workflow.

<!-- Screenshot: Visual Builder canvas with connected blocks -->

### Step Types

Common step types include:

| Step Type         | Description                                                    |
|-------------------|----------------------------------------------------------------|
| AI Task           | Send a prompt to an AI agent and use its response              |
| Web Request       | Fetch data from a URL                                          |
| Knowledge Query   | Search or update the knowledge base                            |
| Notification      | Send an alert via email, webhook, or in-app message            |
| Condition         | Branch the workflow based on a yes/no check                    |
| Delay             | Wait for a specified time before continuing                    |
| Distributed Shell | Run one read-only command on several fleet nodes at once  |

## Running a Workflow

1. Open the workflow you want to run from the **Overview** page.
2. Click **Run** (or **Execute**) to start it immediately.
3. The workflow status will change to **Running**.
4. Each step shows its status as it completes: **Pending**, **Running**,
   **Completed**, or **Failed**.

### Scheduling a Workflow

To run a workflow on a recurring schedule:

1. Open the workflow's settings.
2. Look for the **Schedule** section.
3. Choose the frequency (for example, every hour, daily, or weekly).
4. Save. The workflow will run automatically at the times you configured.

## Monitoring Workflows

The **Overview** page shows all workflows and their current status:

| Status    | Meaning                                |
|-----------|----------------------------------------|
| Idle      | Not currently running                  |
| Running   | Executing steps right now              |
| Completed | Finished successfully                  |
| Failed    | One or more steps encountered an error |

Click a workflow to see detailed logs for each step, including input, output,
and any error messages.

<!-- Screenshot: Workflow overview with status indicators -->

## Browser Automation

AutoBot can control a web browser to automate tasks on websites. Access this
feature at `/automation/browser-automation`.

1. Open **Browser Automation** in the sidebar.
2. Configure a browser session: provide the target URL and any login
   credentials if needed.
3. Define actions such as clicking buttons, filling forms, or extracting data.
4. Run the session. AutoBot will execute the actions in a real browser and
   return the results.

<!-- Screenshot: Browser Automation session view -->

## Approval Gates

Some workflows include an **approval gate** -- a step that pauses the workflow
and asks you (or another user) to approve before continuing. When a workflow
reaches an approval gate:

1. You receive a notification.
2. Open the workflow to review what has happened so far.
3. Click **Approve** to continue or **Reject** to stop the workflow.

## Tips

- Start with a template and modify it rather than building from scratch.
- Use the **Condition** step to handle different outcomes (for example, only
  send a notification if new data was found).
- Check the Overview page regularly to catch failed workflows early.
- Use descriptive names for your workflows so they are easy to find later.

## Monitor a Linux Service

AutoBot can alert you the moment a systemd service on any managed node
changes state.  The SLM HealthCollector polls every node's systemd unit list
and publishes a Redis pub/sub event whenever a service transitions between
states (for example, `running` to `failed`).

### How it works

1. The SLM agent running on each node calls `HealthCollector.discover_all_services()`
   on every health-check cycle.
2. When a service's state changes from the previous cycle, the agent publishes
   to the Redis channel:

   ```text
   autobot:services:{service_name}:state_change
   ```

   The message payload includes the service name, the originating hostname,
   the previous and new state, and any recent journal error context.

3. A workflow subscribed to that channel receives the event and can dispatch
   notifications, log the incident, or trigger a remediation workflow.

### Using the built-in template

A ready-made template is provided at
`autobot-backend/workflow_templates/service_health_monitor.yaml`.

To use it:

1. Click **Templates** in the Workflow Automation sidebar.
2. Select **Service Health Monitor**.
3. Click **Use Template**.
4. Optionally restrict the trigger channel to a specific service
   (change `autobot:services:*:state_change` to
   `autobot:services:my-service:state_change`).
5. Configure at least one notification channel (in-app, email, Slack, or
   webhook) in the **Send service-failure notification** step.
6. Save and enable the workflow.

### Notification event type

The `SERVICE_FAILED` notification event type is available in
`NotificationEvent.SERVICE_FAILED` (`"service_failed"`).  The default
message template is:

```text
Service '{service}' on '{hostname}' transitioned {prev_state} -> {new_state}. {error_context}
```

You can override this template in the workflow's notification step
configuration using Python `string.Template` syntax.

### Developer reference

- See `docs/examples/service_failure_monitoring.py` for a standalone Python
  script that subscribes to the state-change channel and sends notifications.
- The `HealthCollector` class lives in
  `autobot-slm-backend/slm/agent/health_collector.py`.
- `NotificationEvent.SERVICE_FAILED` and its default template are defined in
  `autobot-backend/services/notification_service.py`.

## Parallel Fleet Execution

The `distributed_shell` step type lets a single workflow node run one command
on multiple fleet machines at the same time.  All target nodes execute
the command concurrently via `asyncio.gather`; the step succeeds only when
every node returns exit code 0.

### How it works

1. The DAG executor calls `POST /api/nodes/{node_id}/execute` on the SLM
   backend for each node in the `nodes` list simultaneously.
2. Each call is validated server-side against a rule for each program before
   the command is run (see [Security](#security)).
3. Per-node results (exit code, stdout, stderr, duration) are collected and
   stored in the step output.
4. If any node fails the whole step is marked failed and the per-node details
   show which nodes returned a non-zero exit code.

### Step configuration

```json
{
  "id": "my-fleet-step",
  "type": "distributed_shell",
  "data": {
    "nodes":    ["node-001", "node-002", "node-003"],
    "script":   "systemctl is-active autobot-agent",
    "timeout":  120
  }
}
```

| Field      | Type               | Default  | Description                              |
|------------|--------------------|----------|------------------------------------------|
| `nodes`    | list of node IDs   | required | Fleet nodes to target                    |
| `script`   | string             | required | One read-only diagnostic command, run without a shell |
| `timeout`  | integer (seconds)  | 300      | Per-node execution timeout (1–3600)      |

### Step output shape

```json
{
  "success": true,
  "node_id": "my-fleet-step",
  "total_duration_ms": 843,
  "failed_nodes": [],
  "node_results": [
    {
      "node_id": "node-001",
      "exit_code": 0,
      "stdout": "active\n",
      "stderr": "",
      "duration_ms": 312,
      "success": true
    }
  ]
}
```

### Required environment variables

| Variable | Purpose |
| --- | --- |
| `SLM_URL` | Base URL of the SLM backend (e.g. `https://slm.example.com`) |
| `SLM_AUTH_TOKEN` | JWT token used to authenticate with the SLM execute endpoint |

### Security

The SLM runs one command per node, and no shell interprets it. A script that needs a shell is refused before
it is sent.
The route runs read-only diagnostics. Each program it runs has a rule for its subcommands and options,
and a word without a rule is refused: `systemctl` (status and list verbs), `journalctl`, `service NAME status`,
`ping`, `ss`, `netstat`, `ip` (show, list, get), `ps`, `top`, `uptime`, `free`, `df`, `du`, `lsof`, `ls`, `cat`,
`head`, `tail`, `stat`, `file`, `dpkg` and `rpm` (package queries), `autobot-status`, `autobot-health`.
`curl`, `wget`, `git`, `find`, `apt`, `yum`, `dnf`, `nmap` and `htop` are not run.
`ping` needs `-c` (at most 100). `ps` takes BSD words (`ps aux`) or dash options (`ps -ef`), not both, and not full format with a column list.
Only the first 8 MiB of each output stream is kept.
`cat`, `head` and `tail` take absolute paths; links are followed on the node, and restricted paths and secret
files are not read. The rules are in `autobot-slm-backend/services/node_command_rules.py`.

For a complete runnable example see
[`docs/examples/parallel_fleet_workflow.py`](../../examples/parallel_fleet_workflow.py).

## Related Guides

- [Working with Agents](working-with-agents.md) -- agents power many workflow
  steps
- [Knowledge Management](knowledge-management.md) -- workflows can read from
  and write to the knowledge base
- [Chat Interface](chat-interface.md) -- you can trigger workflows from the
  chat
