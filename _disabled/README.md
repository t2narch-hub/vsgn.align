# Hidden ribbon buttons

pyRevit only loads bundles inside `VsgnAlign.tab`, so the buttons in this folder do not
show on the ribbon. To bring one back, move its folder back to where it was:

| Folder | Original place |
|---|---|
| `VsgnUntangleHorizontal.stack` (Untangle Horizontal, H + Top, H + Bottom) | `VsgnAlign.tab/Tags.panel/` and add `VsgnUntangleHorizontal` to that panel's `bundle.yaml` layout |
| `VsgnArrange.pushbutton` (Arrange) | `VsgnAlign.tab/Tags.panel/VsgnTools.stack/` and add it to that stack's `bundle.yaml` layout (max 3 buttons per stack) |

The code they call (`vsgnalign_core.untangle`, `vsgnalign_core.arrange`) is still in `lib/`.
