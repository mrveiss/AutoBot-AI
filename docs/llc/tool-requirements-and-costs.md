---
tags:
  - llc
  - api
aliases:
  - Role tools
  - Tool cost
status: current
---

# Role tools and tool cost

## What a workflow needs

The process is the one place that declares tools. `required_tools` on a process is a list of action keys,
`<tool>` or `<tool>:<action>`, and every tool in it must be registered. An owner or admin sets it through the
process create and update routes under `/api/llc/company-os`.

| `required_tools` | Meaning |
|---|---|
| left out or `null` | nobody has declared the tools |
| `[]` | declared: the process needs none |
| `["crm", "mail:send"]` | needs `crm` and `mail` |

A workflow needs what the processes in its graph need, and what the meta skills it calls need. Validating a graph
warns when the workflow's owner role does not carry one of those tools, whether the graph's own process needs it or
a meta skill the graph calls, however deep. Nothing is blocked. An action key has one colon at most.

## What a role lacks

`GET /api/llc/tools/{company_id}/shortfall` lists every workflow each role is in charge of, attached to the role
or owned by it.

| `state` | Meaning |
|---|---|
| `ok` | every step declares its tools and the role carries them all |
| `missing` | `missing` names tools the role does not carry; `measured: false` says there may be more |
| `not_measured` | the workflow cannot be resolved, has no process step, or a step declares nothing |

`GET /api/llc/tools/{company_id}/{tool_name}/usage` lists the roles that carry a tool and the workflows
they run or own.
`required_by` names the (role, workflow) pairs that would be left short if the tool were detached;
`not_measured` names pairs that cannot be cleared either way.

## What a tool costs

A price belongs to the company, not to a role. It is set with `PUT /api/llc/tools/{company_id}/{tool_name}` by an
owner or admin:

```json
{"cost": {"amount": "12.50", "currency": "EUR", "period": "seat_month", "seats": 4}, "renewal_date": "2027-03-01"}
```

- `period` is `month`, `year`, `seat_month` or `seat_year`; `seats` goes with the per-seat periods.
- A field left out keeps its value; `null` clears it.
- A per-seat price without `seats` has no monthly figure: it counts as not recorded, not as zero.
- Every set, change and removal is in the activity log, with the price before and after.

## The operation total

`GET /api/llc/costs/step-rollup` returns the buckets it always did, whose `per_month` counts labour only
(`bucket_basis`), and `totals`:

| Part | Counts |
|---|---|
| `totals.labour` | every process step once; `not_recorded` is the number of steps without a figure |
| `totals.tools` | every tool a role carries or the company has priced, once; `items` lists them |
| `totals.total` | the two added per currency; `missing` names the half with something not recorded |

Money in `totals` and `tool_cost` has two decimal places, halves rounded up. It is rounded after summing, so a total
can differ by a cent from the sum of the rounded lines. A yearly price counts as a twelfth per month. The buckets'
`per_month` (labour) is not rounded.

`coverage` is `complete`, `partial`, `not_recorded` or `nothing_to_cost`. Currencies are never added together, and
`per_currency` is empty when nothing is recorded. A `by_tool` bucket also carries the tool's own cost in
`tool_cost`.

## On screen

A tool logo is loaded only when its address is on our own origin, so no other server learns who looked.

| Screen | What it shows |
|---|---|
| Roles, tools of a role | each tool opens the tool's own view; under the tools, each workflow that is `missing` tools or `not measured` |
| Organization chart, canvas | tool nodes carry address, logo and tags, and open the tool's own view; process nodes say `missing: …`, `not measured`, "checking tools" or "tools not checked" |
| Tool view (drawer) | registry details, address, logo, price, renewal date, the roles that carry the tool, the workflows those roles run or own; owners and admins set the price and renewal date |
| Cost dashboard | labour, tools and total, which half is not recorded, and each tool's own cost |
| Handbook, a process page | the declared tools; owners and admins choose "not declared", "needs no tools" or a list of registered tools |

Only `ok` is silent: a read that failed or has not answered says so, with a Retry where there is room for one.

Detaching a tool, on either screen, asks first when a workflow of that role needs it, when a workflow of the role does not
declare all its tools, or when the usage cannot be read.

## Not built yet

- No screen sets a tool's address or logo.
- The process page chooses whole tools; a `<tool>:<action>` entry that is already declared is kept, but none can be added
  there.
- Workflows are named by id on the shortfall, detach and tool views.
