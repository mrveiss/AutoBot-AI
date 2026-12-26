---
type: fix
scope: slm-ui
issue: 22340
---
The last white panels of the admin console (cache, web research and the two policy settings pages, the Agents page, the agent process, config history and org chart tabs, and the Grafana panel) use the theme's surface colour, and the stylesheet override that repainted `bg-white` in the dark and contrast themes is gone. Switch thumbs and radio dots use that colour as well, as in the design, and four switches that were hard to see when off have a stronger track. A test refuses a new white surface there. The commit check for plural texts now knows the admin console's own texts (#19313), which showed two calls: the service count in the orchestration view passes its count, and an NPU node card shows its maximum concurrency again (a `|` in the text cut it off). A node service list without a selected node says so in the chosen language (#22149).
