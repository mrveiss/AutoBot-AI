---
type: feat
scope: frontend
issue: 14783
---
The shared UI kit has its own Storybook (`npm run storybook:kit` in `autobot-frontend`) with a toolbar switch between the main app's and the SLM's token values and between left-to-right and right-to-left. All three Storybooks share one base configuration, every component the kit exports has a story, the SLM components that moved onto the kit modal have stories, and CI builds all three.
