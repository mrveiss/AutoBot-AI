---
type: fix
scope: ui
issue: 14778
---
Error messages, required marks and dangerous menu items are readable in every theme of both apps: they use the design's error text colour (7:1 or better) instead of the status red, which had 3.8:1 on a white card. The edge of an invalid field uses the design's alert colour. In right-to-left languages the shared components follow the reading direction: a switch keeps its thumb inside the track, a popover reads right to left, a drawer slides out on its own side, and table headings, field marks, pagination and the column menu start at the right. The ember theme's quiet text is dark enough to read, and the admin console defines the width of the section navigation. Tests check every shared component against the colours of both apps in all their themes (#14779).
