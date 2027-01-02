---
type: fix
scope: company-os
issue: 12695
---
Deleting a goal, portfolio or program that still has something in it is refused, and the answer says what is inside and how many; before, deleting a goal removed every goal below it, and the programs or projects of the others were left without a parent. Deleting a sprint, or disposing of a project, releases the boards that belonged to it, and such a board shows no items instead of the whole company's. A board is created only for a sprint or project of the same company, a program moves only into a portfolio of its own company, and a board name cannot be blank.
