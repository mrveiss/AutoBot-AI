---
type: feat
scope: ui
issue: 14780
---
The kit gains BaseTree and BaseTimeline. BaseTree is an expandable tree with the WAI-ARIA tree keyboard model (arrows, Home/End, Enter/Space, roving tabindex), v-model:expanded and v-model:selected, and node, label, icon, actions and empty slots. BaseTimeline is a vertical event list rendered as an ordered list with `<time datetime>`, status tones, optional grouping and a details toggle button with aria-expanded. The sandbox file tree, the feature flag change history, the SLM org chart and the SLM config revision list now use them, which removes the sandbox tree's hardcoded Collapse, Expand and tree-name strings in favour of translated keys.
