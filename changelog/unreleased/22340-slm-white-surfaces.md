---
type: fix
scope: slm-ui
issue: 22340
---
The last white panels of the admin console (cache, web research and the two policy settings pages) use the theme's surface colour, and the stylesheet override that repainted `bg-white` in the dark and contrast themes is gone. A test refuses a new `bg-white` there; switch thumbs and radio dots stay white on purpose. The commit check for plural texts now knows the admin console's own texts (#19313), which showed two calls: the service count in the orchestration view passes its count, and an NPU node card shows its maximum concurrency again (a `|` in the text cut it off). A node service list without a selected node says so in the chosen language (#22149).
