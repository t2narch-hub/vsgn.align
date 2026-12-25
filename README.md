# Vsgn-Utility – pyRevit extension

*Formerly Vsgn-Align (repository `vsgn.align`, install name `VsgnAlign`). To move an old install:*

```bat
pyrevit extensions delete VsgnAlign
pyrevit extend ui VsgnUtility https://github.com/t2narch-hub/vsgn.utility.git
```

**Author:** Tu Thanh Nhan  
**Version:** 1.132

Align, distribute, stack, untangle and arrange model elements, tags, text notes,
spot elevations and viewports in Revit.

* Revit **2017 → 2026**, including Revit 2025/2026 (.NET 8) – requires **pyRevit 5.x** or newer.
* Works with both the IronPython 2.7 (default) and CPython 3 engines.
* No administrator rights needed: pyRevit installs per user and the extension loads from GitHub.
* Every command is a single Undo step.

## Commands (tab **Vsgn-Utility**)

| Panel | Column 1 | Column 2 | Column 3 |
|---|---|---|---|
| Align | Align Left | Align Top | Distribute Horizontal |
| | Align Center | Align Middle | Distribute Vertical |
| | Align Right | Align Bottom | Stack Vertical |

| Panel | Column 1 | Column 2 | Column 3 |
|---|---|---|---|
| Tags | Untangle Vertical | Settings |
| | Untangle V + Left | About |
| | Untangle V + Right | Help (opens this page) |

* **Untangle**: reorder tags / spot elevations so their leaders do not cross, then space the texts.
  *+ Left / Right* lines the texts up on their left / right edges, *+ Top / Bottom* on the top / bottom of the letters.
* **Arrange**: place tags around the view crop region (Left & Right / Top & Bottom / All sides).
* **Settings**: gap between texts in % of the text height (default 15%), saved per user.
* **About**: Vsgn-Utility version, author and Revit version (include it when reporting problems).

| Panel | Command | Description |
|---|---|---|
| View | Crop | Fit the crop region of the active view around the selected elements (5 mm paper margin) |
| View | Uncrop | Restore the crop state the view had before Crop (or turn the crop off) |
| View | SB Manager | Save the active section box as a 3D view in a zone (Project Browser: folder > "3D view draft" > zone); apply / open / update / rename / delete saved boxes. Modeless window with thumbnails |
| Manage | Name Manager | Review and batch-rename Views (View Name, Title on Sheet), View Templates, Sheets (Sheet Number, Sheet Name), Families and Types. Find & Replace, Prefix/Suffix, letter case or typing in the grid; empty names, refused characters and duplicates flagged before applying; one transaction. Double-click opens a view/sheet or selects placed elements. Modeless window |
| View | Quick Arrange | Select view(s) on a sheet: grids / levels switch to 2D and their ends are set a given distance (mm on paper) outside the crop region |

| Panel | Command | Description |
|---|---|---|
| Dim | Auto Dim | In a plan view, after choosing a linear dimension type: every main corner of the outer outline (openings between wall ends bridged) to the nearest grid of the 2 main grid directions, next to the corner, corners on one line joined into one string; plus the length of every edge between main corners |

Select elements first and click a command, or click a command, pick elements and press **Finish**.

Notes:
* Tags and text notes are measured **without their leaders**, so the text itself is aligned.
* Tags move through *TagHeadPosition*; leader elbows move with the text, attached or free leader ends stay.
* Stack Vertical and Untangle never overlap texts; the gap is 15% of the text height
  (type *Text Size* x view scale, or the measured height for tags). Vertically the gap is
  measured between the visible letters: 2 mm text -> 0.3 mm on paper. Sizes are re-measured
  after each move and corrected automatically.
* **Spot elevations / coordinates / slopes**: only the text moves; the leader elbow keeps its
  horizontal position and the shoulder stretches. The measured point never moves. Requires Revit 2021 or newer.
* Pinned and grouped elements are skipped.
* Works in plans, sections, elevations, drafting views, sheets (viewports) and 3D views.

## Install

```bat
pyrevit extend ui VsgnUtility https://github.com/t2narch-hub/vsgn.utility.git
```

Then click **pyRevit ▸ Reload** in Revit.

## Update

Click **pyRevit ▸ Update**, or run `pyrevit extensions update VsgnUtility`.

## Uninstall

```bat
pyrevit extensions delete VsgnUtility
```

## Changelog

* **1.132** – New **Name Manager** (panel Manage): review and batch-rename Views (View Name, Title on Sheet), View Templates, Sheets (Sheet Number, Sheet Name), Families and Types with Find & Replace, Prefix/Suffix, letter case or direct typing; invalid characters and duplicate names are flagged before applying; one transaction, one Ctrl+Z.
* **1.131** – Untangle Vertical (+ Left / Right): keeps the order you gave the texts unless another order has fewer crossings; leader elbows (text notes, spot shoulders) on each side are put on one vertical line so stacked leaders run parallel instead of crossing.
* **1.130** – Repository renamed to `vsgn.utility`, install name `VsgnUtility`, tab folder `VsgnUtility.tab`. Saved settings, zones and thumbnails are kept.
* **1.129** – Renamed Vsgn-Align to Vsgn-Utility (tab, windows, Undo names, About). Install name `VsgnAlign`, repository and saved settings are unchanged.
* **1.128** – Auto Dim: main corners only (wall ends at openings skipped), corner -> grid dims next to each corner, joined into a string when on the same line; every edge length between main corners. Help is a regular button.
* **1.127** – Auto Dim in rows: per side, row I = string through every corner + grids between, row II = outermost corners + grids (or nearest grid). Replaces the separate corner dims that overlapped.
* **1.126** – Auto Dim lists only Linear dimension types (the snap distance was read from a same-named Aligned type) and reports the snap distance used. Untangle Horizontal and Arrange hidden (moved to `_disabled/`); Settings / About / Help on the 3-row grid.
* **1.125** – Auto Dim: dimension layers follow the chosen type's Dimension Line Snap Distance (edge dims 1x, grid dims 2x).
* **1.124** – Auto Dim: the nearest grid is chosen from the grid as drawn in the view (2D extents / scope box); grids drawn only in another zone are skipped.
* **1.123** – Auto Dim: one side per wall (the outside), no wall-end thickness dims, outer corners only, grid dims 16 mm outside the corner, equal distances once.
* **1.122** – Auto Dim: every outer corner is dimensioned to the nearest grid of the 2 main grid directions, dimension line through the corner (replaces the long strings).
* **1.121** – Auto Dim: only the outer outline of the whole selection is dimensioned; grid dims are strings through every corner; dimension type chosen before dimensioning.
* **1.120** – New Dim panel: Auto Dim (outer edge lengths + nearest grid in every parallel direction).
* **1.119** – SB Manager: the saved state (section box + orientation) is stored in each saved view; when a saved view is re-opened, changes that were not saved with Update are dropped.
* **1.118** – SB Manager: thumbnails are no longer re-created when a view is selected; only Save, Update and Refresh Thumbnail create them. Thumbnails from older versions are reused.
* **1.117** – SB Manager: empty zones and thumbnails are kept per Revit file (cloud model GUID / central path / file path) instead of per project.
* **1.116** – SB Manager: works when opened from a sheet or any non-3D view (parameters read from a 3D view).
* **1.115** – SB Manager: double-click opens the view zoomed to its section box; Delete works on the active view (switches away first); Open View button replaced by Duplicate (with Detailing).
* **1.114** – SB Manager: thumbnail cropped around the section box (+10%), larger image; 'resources not up to date' dialog auto-continued during thumbnail export; Move View to Zone button and drag & drop.
* **1.113** – SB Manager: modeless window (keep modeling while it is open), thumbnail preview, current view follows the active view.
* **1.112** – New SB Manager (section box manager by zone).
* **1.111** – Fix Crop error 'Parameter does not exist in config file' on the first Crop of a view.
* **1.110** – New View panel: Crop, Uncrop, Quick Arrange (grids / levels to 2D around the crop region).
* **1.109** – Untangle: a leader running through or close beside the end of another text now counts as a crossing (long texts were partly ignored).
* **1.108** – Spot elevations: alignment uses the text, not the shoulder. Leader elbows (spot shoulders, text note leaders) keep their horizontal position when the text moves; the horizontal segment stretches instead.
* **1.107** – Align Left / Right and Untangle V + Left / Right also apply Revit's Align Text Left / Right to text notes, so the lines inside multi-line notes line up too.
* **1.106** – Text notes: Untangle support, size taken from the text itself (multi-line safe, leaders ignored), arrow points stay when the text moves.
* **1.105** – Untangle checks the real leader shape (point -> elbow/shoulder -> text) and picks the order with the fewest leader crossings.
* **1.104** – Tags panel as a 3 x 3 grid, new Settings button (gap %), renamed button folders to avoid duplicate buttons.
* **1.103** – New: Untangle V + Left/Right, Untangle H + Top/Bottom. Gap = 15% of the text height. About shows the version correctly (version stored in vsgnalign_core.py and extension.json).
* **1.102** – Vertical gap measured between the visible letters, not the Revit text box (2 mm text -> 0.2 mm gap on paper).
* **1.101** – Stack Vertical / Untangle: no overlapping texts, gap = 10% of the text height, re-measure and correct after moving.
* **1.100** – First versioned release: align, distribute, stack (0.2 mm), untangle (0.2 mm), arrange; spot elevation support.

Versioning: each release adds 0.001; after 1.199 the next release is 2.000.

## Credits

Developed by **Tu Thanh Nhan**.


Feature set inspired by the Align add-in by Simon Moreau (BIM 42), original code by
Deyan Nenov. This pyRevit version is a full rewrite in Python.
