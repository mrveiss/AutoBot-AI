---
type: fix
scope: frontend
issue: 24014
---
Code analysis: the values in the charts, the menus of the charts and the coloured labels can be read in every theme, and the charts take over a change of theme without a reload (the import tree and the call graph when they are drawn again). The import graph is visible, the rows of the findings table keep their height in a long list, the health gauge is drawn whole, and the buttons look like those of the design. The role menu of the participant list is no longer covered by the next person. The screen has one main button in each area, "Index Now" is the primary button instead of a green one, most cards have the design's corner radius (10px, also the two other places that used the card radius), and the progress bars are in the design's bar colour.
