# -*- coding: utf-8 -*-
"""
vsgnalign_view.py - View tools of the Vsgn-Utility pyRevit extension.
Author: Tu Thanh Nhan

  Crop          : crop the active view tightly around the selected elements
  Uncrop        : restore the crop state the view had before Crop
  Quick Arrange : on a sheet, select viewport(s) -> grids / levels switch to 2D
                  and their ends are placed a fixed distance outside the crop region

Compatible with Revit 2017 - 2026 (IronPython 2.7 and CPython 3 engines).
"""

import json

from Autodesk.Revit.DB import (
    XYZ, Line, CurveLoop, BoundingBoxXYZ, Transaction, Viewport, View, ViewSheet,
    ViewType, ElementType, Grid, Level, DatumEnds, DatumExtentType,
    FilteredElementCollector,
)
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from Autodesk.Revit.Exceptions import OperationCanceledException

from pyrevit import revit, forms, script

__author__ = "Tu Thanh Nhan"

TITLE = "Vsgn-Utility"
MM_TO_FT = 1.0 / 304.8
EPS = 1e-9
CONFIG_SECTION = "VsgnAlign"
CROP_MARGIN_MM = 5.0        # paper margin around the selection for Crop
ARRANGE_DEFAULT_MM = 10.0   # default paper distance for Quick Arrange

NO_CROP_TYPES = ("DrawingSheet", "Schedule", "PanelSchedule", "ColumnSchedule",
                 "Legend", "DraftingView", "ProjectBrowser", "SystemBrowser",
                 "Report", "Internal", "Undefined", "CostReport",
                 "LoadsReport", "PresureLossReport", "Rendering", "Walkthrough")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _scale(view):
    try:
        return max(int(view.Scale), 1)
    except Exception:
        return 1


def _can_crop(view):
    if view is None or view.IsTemplate:
        return False
    if str(view.ViewType) in NO_CROP_TYPES:
        return False
    try:
        return view.CropBox is not None
    except Exception:
        return False


def _cfg():
    return script.get_config(CONFIG_SECTION)


def _get_saved(cfg, key):
    """Saved value or "" - never raises when the option does not exist yet."""
    try:
        value = cfg.get_option(key, "")
    except Exception:
        return ""
    return value or ""


def _crop_key(view):
    return "crop_" + view.UniqueId.replace("-", "_")


def _xyz(p):
    return [p.X, p.Y, p.Z]


def _pt(a):
    return XYZ(a[0], a[1], a[2])


class _ElementFilter(ISelectionFilter):
    __namespace__ = "VsgnAlignView"  # required by pythonnet 3 (CPython engine)

    def AllowElement(self, e):
        if e is None or isinstance(e, View) or isinstance(e, ElementType):
            return False
        return e.Category is not None

    def AllowReference(self, reference, position):
        return False


class _ViewportFilter(ISelectionFilter):
    __namespace__ = "VsgnAlignViewport"

    def AllowElement(self, e):
        return isinstance(e, Viewport)

    def AllowReference(self, reference, position):
        return False


# --------------------------------------------------------------------------
# Crop / Uncrop
# --------------------------------------------------------------------------
def _save_crop_state(view):
    """Remember the crop state before the first Crop (kept until Uncrop)."""
    cfg = _cfg()
    key = _crop_key(view)
    if _get_saved(cfg, key):
        return  # already saved by an earlier Crop: keep the original state
    box = view.CropBox
    state = {
        "active": bool(view.CropBoxActive),
        "visible": bool(view.CropBoxVisible),
        "min": _xyz(box.Min),
        "max": _xyz(box.Max),
        "shape": None,
    }
    try:
        mgr = view.GetCropRegionShapeManager()
        if mgr.ShapeSet:
            loops = mgr.GetCropShape()
            if loops is not None and loops.Count > 0:
                pts = []
                for c in loops[0]:
                    pts.append(_xyz(c.GetEndPoint(0)))
                state["shape"] = pts
    except Exception:
        pass
    setattr(cfg, key, json.dumps(state))
    script.save_config()


def _selection_box_local(doc, view, elements, transform):
    """Bounding box of the elements in the crop box coordinate system."""
    inv = transform.Inverse
    xs, ys = [], []
    for e in elements:
        bb = None
        try:
            bb = e.get_BoundingBox(view)
        except Exception:
            pass
        if bb is None:
            try:
                bb = e.get_BoundingBox(None)
            except Exception:
                bb = None
        if bb is None:
            continue
        t = bb.Transform
        for x in (bb.Min.X, bb.Max.X):
            for y in (bb.Min.Y, bb.Max.Y):
                for z in (bb.Min.Z, bb.Max.Z):
                    p = XYZ(x, y, z)
                    if t is not None:
                        p = t.OfPoint(p)
                    q = inv.OfPoint(p)
                    xs.append(q.X)
                    ys.append(q.Y)
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def crop():
    uidoc = revit.uidoc
    doc = revit.doc
    view = doc.ActiveView
    if not _can_crop(view):
        forms.alert("Crop works in plans, sections, elevations, callouts and 3D views.\n"
                    "Open such a view first.", title=TITLE)
        return

    elements = [doc.GetElement(i) for i in uidoc.Selection.GetElementIds()]
    elements = [e for e in elements if e is not None and _ElementFilter().AllowElement(e)]
    if not elements:
        try:
            refs = uidoc.Selection.PickObjects(
                ObjectType.Element, _ElementFilter(),
                "Select elements to crop around, then click Finish")
        except OperationCanceledException:
            return
        elements = [doc.GetElement(r) for r in refs if doc.GetElement(r) is not None]
    if not elements:
        return

    old = view.CropBox
    box = _selection_box_local(doc, view, elements, old.Transform)
    if box is None:
        forms.alert("Could not read the size of the selected elements.", title=TITLE)
        return
    m = CROP_MARGIN_MM * MM_TO_FT * _scale(view)
    minx, miny, maxx, maxy = box

    t = Transaction(doc, "Vsgn-Utility - Crop")
    t.Start()
    try:
        _save_crop_state(view)
        try:
            mgr = view.GetCropRegionShapeManager()
            if mgr.ShapeSet:
                mgr.RemoveCropRegionShape()
        except Exception:
            pass
        nb = BoundingBoxXYZ()
        nb.Transform = old.Transform
        nb.Min = XYZ(minx - m, miny - m, old.Min.Z)
        nb.Max = XYZ(maxx + m, maxy + m, old.Max.Z)
        view.CropBox = nb
        view.CropBoxActive = True
        view.CropBoxVisible = True
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert("Crop failed:\n{}".format(ex), title=TITLE)
        return


def uncrop():
    uidoc = revit.uidoc
    doc = revit.doc
    view = doc.ActiveView
    if not _can_crop(view):
        forms.alert("Open the view you cropped first.", title=TITLE)
        return
    cfg = _cfg()
    key = _crop_key(view)
    raw = _get_saved(cfg, key)

    t = Transaction(doc, "Vsgn-Utility - Uncrop")
    t.Start()
    try:
        if raw:
            state = json.loads(raw)
            old = view.CropBox
            nb = BoundingBoxXYZ()
            nb.Transform = old.Transform
            nb.Min = _pt(state["min"])
            nb.Max = _pt(state["max"])
            try:
                mgr = view.GetCropRegionShapeManager()
                if mgr.ShapeSet:
                    mgr.RemoveCropRegionShape()
            except Exception:
                pass
            view.CropBox = nb
            shape = state.get("shape")
            if shape and len(shape) >= 3:
                try:
                    loop = CurveLoop()
                    pts = [_pt(p) for p in shape]
                    for k in range(len(pts)):
                        loop.Append(Line.CreateBound(pts[k], pts[(k + 1) % len(pts)]))
                    view.GetCropRegionShapeManager().SetCropShape(loop)
                except Exception:
                    pass
            view.CropBoxActive = bool(state["active"])
            view.CropBoxVisible = bool(state["visible"])
        else:
            view.CropBoxActive = False
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert("Uncrop failed:\n{}".format(ex), title=TITLE)
        return
    if raw:
        try:
            cfg.remove_option(key)
        except Exception:
            setattr(cfg, key, "")
        script.save_config()


# --------------------------------------------------------------------------
# Quick Arrange (grids / levels around the crop region)
# --------------------------------------------------------------------------
def _crop_rect(view, right, up):
    box = view.CropBox
    t = box.Transform
    xs, ys = [], []
    for x in (box.Min.X, box.Max.X):
        for y in (box.Min.Y, box.Max.Y):
            p = t.OfPoint(XYZ(x, y, box.Min.Z))
            xs.append(p.DotProduct(right))
            ys.append(p.DotProduct(up))
    return (min(xs), min(ys), max(xs), max(ys))


def _clip(p0, d, rect):
    """Liang-Barsky clip of the infinite 2D line p0 + d*t with rect.
    Returns (t_enter, t_exit) or None."""
    x0, y0 = p0
    dx, dy = d
    xmin, ymin, xmax, ymax = rect
    t0, t1 = -1e30, 1e30
    for p, q in ((-dx, x0 - xmin), (dx, xmax - x0), (-dy, y0 - ymin), (dy, ymax - y0)):
        if abs(p) < EPS:
            if q < 0:
                return None
            continue
        r = q / p
        if p < 0:
            t0 = max(t0, r)
        else:
            t1 = min(t1, r)
    if t0 >= t1:
        return None
    return (t0, t1)


def _datums_in_view(doc, view):
    out = []
    for cls in (Grid, Level):
        try:
            out += list(FilteredElementCollector(doc, view.Id).OfClass(cls).ToElements())
        except Exception:
            pass
    return out


def _arrange_view(doc, view, dist_mm):
    """Returns (arranged, skipped, message or None)."""
    if not _can_crop(view):
        return 0, 0, "{}: this view type has no crop region.".format(view.Name)
    if not view.CropBoxActive:
        return 0, 0, "{}: crop region is off.".format(view.Name)
    right = view.RightDirection.Normalize()
    up = view.UpDirection.Normalize()
    off = dist_mm * MM_TO_FT * _scale(view)
    xmin, ymin, xmax, ymax = _crop_rect(view, right, up)
    rect = (xmin - off, ymin - off, xmax + off, ymax + off)

    done, skipped = 0, 0
    for d in _datums_in_view(doc, view):
        try:
            d.SetDatumExtentType(DatumEnds.End0, view, DatumExtentType.ViewSpecific)
            d.SetDatumExtentType(DatumEnds.End1, view, DatumExtentType.ViewSpecific)
            curves = d.GetCurvesInView(DatumExtentType.ViewSpecific, view)
            if curves is None or curves.Count != 1 or not isinstance(curves[0], Line):
                skipped += 1  # arc or multi-segment datum
                continue
            ln = curves[0]
            a = ln.GetEndPoint(0)
            b = ln.GetEndPoint(1)
            dv = b.Subtract(a)
            d2 = (dv.DotProduct(right), dv.DotProduct(up))
            if abs(d2[0]) < EPS and abs(d2[1]) < EPS:
                skipped += 1  # datum seen end-on
                continue
            span = _clip((a.DotProduct(right), a.DotProduct(up)), d2, rect)
            if span is None:
                skipped += 1  # datum does not cross the crop region
                continue
            p0 = a.Add(dv.Multiply(span[0]))
            p1 = a.Add(dv.Multiply(span[1]))
            d.SetCurveInView(DatumExtentType.ViewSpecific, view, Line.CreateBound(p0, p1))
            done += 1
        except Exception:
            skipped += 1
    msg = None
    try:
        if view.AnnotationCropActive:
            msg = ("{}: Annotation Crop is on - grid / level heads outside it "
                   "may be hidden.".format(view.Name))
    except Exception:
        pass
    return done, skipped, msg


def quick_arrange():
    uidoc = revit.uidoc
    doc = revit.doc
    active = doc.ActiveView

    views = []
    if isinstance(active, ViewSheet):
        vps = [doc.GetElement(i) for i in uidoc.Selection.GetElementIds()]
        vps = [v for v in vps if isinstance(v, Viewport)]
        if not vps:
            try:
                refs = uidoc.Selection.PickObjects(
                    ObjectType.Element, _ViewportFilter(),
                    "Select view(s) on the sheet, then click Finish")
            except OperationCanceledException:
                return
            vps = [doc.GetElement(r) for r in refs]
        views = [doc.GetElement(vp.ViewId) for vp in vps if vp is not None]
    else:
        views = [active]  # also works directly in a plan / section / elevation
    views = [v for v in views if v is not None]
    if not views:
        return

    cfg = _cfg()
    try:
        last = float(cfg.get_option("arrange_mm", ARRANGE_DEFAULT_MM))
    except Exception:
        last = ARRANGE_DEFAULT_MM
    answer = forms.ask_for_string(
        default="{:g}".format(last),
        prompt="Distance from the crop region to the grid / level ends\n"
               "(mm on paper, scaled by each view's scale):",
        title=TITLE + " - Quick Arrange")
    if answer is None:
        return
    try:
        dist = float(answer.replace(",", ".").strip())
    except Exception:
        forms.alert("Please enter a number, e.g. 10.", title=TITLE)
        return
    if dist < 0:
        forms.alert("Please enter a positive distance.", title=TITLE)
        return
    try:
        cfg.arrange_mm = dist
        script.save_config()
    except Exception:
        pass

    total, skipped, notes = 0, 0, []
    t = Transaction(doc, "Vsgn-Utility - Quick Arrange")
    t.Start()
    try:
        for v in views:
            n, s, msg = _arrange_view(doc, v, dist)
            total += n
            skipped += s
            if msg:
                notes.append(msg)
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert("Quick Arrange failed:\n{}".format(ex), title=TITLE)
        return

    lines = ["Arranged {} grid(s) / level(s) in {} view(s).".format(total, len(views))]
    if skipped:
        lines.append("Skipped {} (arc / multi-segment, outside the crop region, "
                     "or seen end-on).".format(skipped))
    lines += notes
    forms.alert("\n".join(lines), title=TITLE, warn_icon=bool(notes))
