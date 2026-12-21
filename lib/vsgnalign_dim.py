# -*- coding: utf-8 -*-
"""
vsgnalign_dim.py - Auto Dim of the Vsgn-Align pyRevit extension.
Author: Tu Thanh Nhan

Select walls / floors / roofs / ceilings / foundations in a plan view, run Auto Dim:
  * edge dims  : the length of every edge on the OUTER outline of the selection
                 (faces that look into a courtyard / the inside of a ring of walls
                 are skipped; faces in open notches are kept)
  * grid dims  : for every grid direction parallel to an edge (orthogonal or
                 skewed grids), one dimension string from the nearest grid to
                 every corner of the outer outline (falls back to one dimension
                 per corner when Revit refuses the string)
The dimension type is chosen before the dimensions are created.

Everything is computed in plan (XY). Compatible with Revit 2017 - 2026
(IronPython 2.7 and CPython 3 engines). One Undo step.
"""

import math

from Autodesk.Revit.DB import (
    XYZ, Line, Options, Solid, GeometryInstance, PlanarFace, ReferenceArray, Reference,
    Transaction, SubTransaction, Wall, Grid, FilteredElementCollector, ViewType,
    ElementId,
)
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from Autodesk.Revit.Exceptions import OperationCanceledException

from pyrevit import revit, forms, script

__author__ = "Tu Thanh Nhan"

TITLE = "Vsgn-Align - Auto Dim"
MM = 1.0 / 304.8
EDGE_OFFSET_MM = 8.0      # paper distance from the element to its edge dims
GRID_OFFSET_MM = 16.0     # paper distance from the element to its grid dims
MIN_EDGE_MM = 50.0        # model length: shorter edges are not dimensioned
PAR_TOL = 1e-3            # direction tolerance (sin of angle)
POS_TOL = 1.0 * MM        # 1 mm in model

PLAN_TYPES = ("FloorPlan", "CeilingPlan", "EngineeringPlan", "AreaPlan")


# --------------------------------------------------------------------------
# 2D helpers (plan = XY)
# --------------------------------------------------------------------------
def _v2(p):
    return (p.X, p.Y)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _norm(a):
    length = math.hypot(a[0], a[1])
    return (a[0] / length, a[1] / length) if length > 1e-12 else None


def _perp(a):
    return (-a[1], a[0])


def _parallel(a, b):
    return abs(a[0] * b[1] - a[1] * b[0]) < PAR_TOL


def _same_dir(a, b):
    return _parallel(a, b) and _dot(a, b) > 0


def _scale(view):
    try:
        return max(int(view.Scale), 1)
    except Exception:
        return 1


# --------------------------------------------------------------------------
# Element geometry -> vertical faces seen in plan
# --------------------------------------------------------------------------
class Seg(object):
    """A vertical planar face seen in plan: a straight segment of the outline."""

    def __init__(self, ref, n, t, d, smin, smax, corners):
        self.ref = ref            # Reference of the face
        self.n = n                # outward normal (2D, unit)
        self.t = t                # direction along the face (2D, unit)
        self.d = d                # offset: n . p
        self.smin = smin          # extent along t
        self.smax = smax
        self.corners = corners    # [(s, point2d, edge reference)] vertical edges

    @property
    def length(self):
        return self.smax - self.smin

    def point(self, s):
        return (self.n[0] * self.d + self.t[0] * s, self.n[1] * self.d + self.t[1] * s)


def _solids(geom, tf=None):
    """(solid, transform to model coordinates or None)."""
    for g in geom:
        if isinstance(g, Solid):
            if g.Faces.Size > 0:
                yield g, tf
        elif isinstance(g, GeometryInstance):
            # family geometry: references come from the symbol geometry,
            # its points are in family coordinates -> keep the transform
            try:
                inner = g.Transform if tf is None else tf.Multiply(g.Transform)
                for item in _solids(g.GetSymbolGeometry(), inner):
                    yield item
            except Exception:
                pass


def _stable(doc, ref):
    try:
        return ref.ConvertToStableRepresentation(doc)
    except Exception:
        return None


def element_segments(doc, view, element):
    opt = Options()
    opt.ComputeReferences = True
    opt.View = view
    geom = element.get_Geometry(opt)
    if geom is None:
        return []
    segs = []
    for solid, tf in _solids(geom):
        to_model = (lambda q: tf.OfPoint(q)) if tf is not None else (lambda q: q)
        for face in solid.Faces:
            if not isinstance(face, PlanarFace) or face.Reference is None:
                continue
            fn = face.FaceNormal if tf is None else tf.OfVector(face.FaceNormal)
            if abs(fn.Z) > 1e-6:
                continue  # not vertical: top / bottom / sloped face
            n = _norm((fn.X, fn.Y))
            t = _perp(n)
            pts, corners = [], []
            for loop in face.EdgeLoops:
                for edge in loop:
                    c = edge.AsCurve()
                    for k in (0, 1):
                        pts.append(_v2(to_model(c.GetEndPoint(k))))
                    if isinstance(c, Line) and abs(c.Direction.Z) > 0.999:
                        p = _v2(to_model(c.GetEndPoint(0)))
                        corners.append((_dot(p, t), p, edge.Reference))
            if not pts:
                continue
            ss = [_dot(p, t) for p in pts]
            d = sum(_dot(p, n) for p in pts) / len(pts)
            segs.append(Seg(face.Reference, n, t, d, min(ss), max(ss), corners))
    return merge_collinear(segs)


def merge_collinear(segs):
    """Joined walls split one outer edge into several faces in the same plane:
    merge them into one segment (first face keeps the reference)."""
    out = []
    for seg in sorted(segs, key=lambda s: s.smin):
        for m in out:
            if (_same_dir(m.n, seg.n) and abs(m.d - seg.d) < POS_TOL
                    and seg.smin <= m.smax + POS_TOL and seg.smax >= m.smin - POS_TOL):
                m.smin = min(m.smin, seg.smin)
                m.smax = max(m.smax, seg.smax)
                m.corners = m.corners + seg.corners
                break
        else:
            out.append(seg)
    return out


# --------------------------------------------------------------------------
# Outer outline: a face is outer when, standing just outside it, one can see
# out to infinity in at least one direction without crossing any selected face.
# Faces into a courtyard (ring of walls) are blocked in every direction; faces
# in an open notch still see out through the opening.
# --------------------------------------------------------------------------
_RAY_DIRS = [(math.cos(math.radians(a)), math.sin(math.radians(a)))
             for a in [k * 5.0 + 1.7 for k in range(72)]]


def _ray_blocked(p, d, segs):
    for s in segs:
        a = s.point(s.smin)
        b = s.point(s.smax)
        e = (b[0] - a[0], b[1] - a[1])
        den = d[0] * e[1] - d[1] * e[0]
        if abs(den) < 1e-12:
            continue
        w = (a[0] - p[0], a[1] - p[1])
        t = (w[0] * e[1] - w[1] * e[0]) / den      # along the ray
        u = (w[0] * d[1] - w[1] * d[0]) / den      # along the segment
        if t > 1e-9 and -1e-9 <= u <= 1.0 + 1e-9:
            return True
    return False


def outer_segments(segs):
    eps = 20.0 * MM
    out = []
    for s in segs:
        mid = s.point((s.smin + s.smax) / 2.0)
        p = (mid[0] + s.n[0] * eps, mid[1] + s.n[1] * eps)
        for d in _RAY_DIRS:
            if _dot(d, s.n) <= 0:
                continue          # looking back through the face itself
            if not _ray_blocked(p, d, segs):
                out.append(s)
                break
    return out


# --------------------------------------------------------------------------
# References at the two ends of an edge
# --------------------------------------------------------------------------
def _end_reference(seg, s_end, all_segs):
    """Reference that marks the end of seg at s_end.
    1) a neighbouring face perpendicular to seg (always dimensionable),
    2) else the vertical edge at that corner (angled corners)."""
    corner = seg.point(s_end)
    for other in all_segs:
        if other is seg or not _parallel(other.n, seg.t):
            continue
        if abs(_dot(corner, other.n) - other.d) < POS_TOL:
            s = _dot(corner, other.t)
            if other.smin - POS_TOL <= s <= other.smax + POS_TOL:
                return other.ref
    best = None
    for s, p, ref in seg.corners:
        if ref is not None and abs(s - s_end) < POS_TOL:
            best = ref
            break
    return best


# --------------------------------------------------------------------------
# Dimension creation
# --------------------------------------------------------------------------
def _make_dim(doc, view, refs, p0, p1, dim_type=None):
    """Create a linear dimension; returns the dimension or None (never raises)."""
    arr = ReferenceArray()
    for r in refs:
        arr.Append(r)
    z = 0.0
    try:
        z = view.GenLevel.Elevation if view.GenLevel is not None else 0.0
    except Exception:
        pass
    a = XYZ(p0[0], p0[1], z)
    b = XYZ(p1[0], p1[1], z)
    if a.DistanceTo(b) < 1e-6:
        return None
    st = SubTransaction(doc)
    st.Start()
    try:
        line = Line.CreateBound(a, b)
        if dim_type is not None:
            dim = doc.Create.NewDimension(view, line, arr, dim_type)
        else:
            dim = doc.Create.NewDimension(view, line, arr)
        doc.Regenerate()
        value = dim.Value
        if value is not None and value < POS_TOL:
            raise Exception("zero-length dimension")
        try:   # dimension string: no zero segment allowed either
            for seg in dim.Segments:
                if seg.Value is not None and seg.Value < POS_TOL:
                    raise Exception("zero-length segment")
        except AttributeError:
            pass
        st.Commit()
        return dim
    except Exception:
        if st.HasStarted() and not st.HasEnded():
            st.RollBack()
        return None


def dim_edges(doc, view, segs, dim_type=None):
    """Length of every outer edge, placed outside the element."""
    made, failed = 0, 0
    off = EDGE_OFFSET_MM * MM * _scale(view)
    for seg in segs:
        if seg.length < MIN_EDGE_MM * MM:
            continue
        r0 = _end_reference(seg, seg.smin, segs)
        r1 = _end_reference(seg, seg.smax, segs)
        if r0 is None or r1 is None:
            failed += 1
            continue
        base = seg.d + off
        p0 = (seg.n[0] * base + seg.t[0] * seg.smin, seg.n[1] * base + seg.t[1] * seg.smin)
        p1 = (seg.n[0] * base + seg.t[0] * seg.smax, seg.n[1] * base + seg.t[1] * seg.smax)
        if _make_dim(doc, view, [r0, r1], p0, p1, dim_type) is not None:
            made += 1
        else:
            failed += 1
    return made, failed


def _grids_in_view(doc, view):
    out = []
    for g in FilteredElementCollector(doc, view.Id).OfClass(Grid).ToElements():
        try:
            c = g.Curve
        except Exception:
            continue
        if not isinstance(c, Line):
            continue  # arc / multi-segment grid
        d = _norm(_v2(c.Direction))
        if d is not None:
            out.append((g, d, _v2(c.GetEndPoint(0))))
    return out


def _features_across(segs, n):
    """Points of the outer outline measured along n (across the grids):
    faces parallel to the grids (face reference) and corners (vertex reference).
    Returns [(position, reference, position along the grid)] without duplicates."""
    gdir = _perp(n)
    feats = []
    for s in segs:
        if _parallel(s.n, n):
            mid = s.point((s.smin + s.smax) / 2.0)
            feats.append((_dot(mid, n), s.ref, _dot(mid, gdir), 0))
    for s in segs:
        for _, p, ref in s.corners:
            if ref is not None:
                feats.append((_dot(p, n), ref, _dot(p, gdir), 1))
    feats.sort(key=lambda f: (f[0], f[3]))   # faces first at equal position
    out = []
    for f in feats:
        if out and abs(f[0] - out[-1][0]) < POS_TOL:
            continue
        out.append(f)
    return out


def dim_grids(doc, view, segs, dim_type=None):
    """For every grid direction parallel to an edge: a dimension string from the
    nearest grid through every corner / face of the outer outline. When Revit
    refuses the string, one dimension per point."""
    made, failed = 0, 0
    grids = _grids_in_view(doc, view)
    if not grids:
        return 0, 0, True
    off = GRID_OFFSET_MM * MM * _scale(view)
    all_pts = [s.point(s.smin) for s in segs] + [s.point(s.smax) for s in segs]

    directions = []
    for g, gdir, _ in grids:
        if any(_parallel(gdir, s.t) for s in segs) and not any(_parallel(gdir, d) for d in directions):
            directions.append(gdir)

    for gdir in directions:
        n = _perp(gdir)
        lines = [(g, _dot(p0, n)) for g, d, p0 in grids if _parallel(d, gdir)]
        feats = _features_across(segs, n)
        if not feats:
            continue
        # nearest grid to the outline
        best = min(lines, key=lambda gl: min(abs(f[0] - gl[1]) for f in feats))
        grid, gpos = best
        points = [f for f in feats if abs(f[0] - gpos) >= POS_TOL]
        if not points:
            continue
        along = [_dot(p, gdir) for p in all_pts]
        gline = max(along) + off
        lo = min([gpos] + [f[0] for f in points])
        hi = max([gpos] + [f[0] for f in points])
        p0 = (n[0] * lo + gdir[0] * gline, n[1] * lo + gdir[1] * gline)
        p1 = (n[0] * hi + gdir[0] * gline, n[1] * hi + gdir[1] * gline)
        refs = [Reference(grid)] + [f[1] for f in points]
        if _make_dim(doc, view, refs, p0, p1, dim_type) is not None:
            made += 1
            continue
        # fallback: one dimension grid -> point, stacked outwards
        step = off * 0.5
        for k, f in enumerate(points):
            gl = gline + step * k
            a = (n[0] * gpos + gdir[0] * gl, n[1] * gpos + gdir[1] * gl)
            b = (n[0] * f[0] + gdir[0] * gl, n[1] * f[0] + gdir[1] * gl)
            if _make_dim(doc, view, [Reference(grid), f[1]], a, b, dim_type) is not None:
                made += 1
            else:
                failed += 1
    return made, failed, False


# --------------------------------------------------------------------------
# Command
# --------------------------------------------------------------------------
class _DimFilter(ISelectionFilter):
    __namespace__ = "VsgnAlignDim"  # required by pythonnet 3 (CPython engine)

    def AllowElement(self, e):
        return _dimmable(e)

    def AllowReference(self, reference, position):
        return False


def _dimmable(e):
    if e is None or e.Category is None:
        return False
    try:
        cat = e.Category.Id
        ids = []
        from Autodesk.Revit.DB import BuiltInCategory
        for name in ("OST_Walls", "OST_Floors", "OST_Roofs", "OST_Ceilings",
                     "OST_StructuralFoundation", "OST_StructuralFraming",
                     "OST_StructuralColumns", "OST_Columns", "OST_GenericModel"):
            bic = getattr(BuiltInCategory, name, None)
            if bic is not None:
                ids.append(ElementId(bic))
        return any(cat == i for i in ids)
    except Exception:
        return False


def _type_name(t):
    try:
        from Autodesk.Revit.DB import BuiltInParameter
        p = t.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        if p is not None and p.AsString():
            return p.AsString()
    except Exception:
        pass
    try:
        return t.Name
    except Exception:
        return "Dimension type"


def _choose_dim_type(doc):
    """Ask for the linear dimension type; remembers the last choice.
    Returns (DimensionType or None for the default, cancelled)."""
    from Autodesk.Revit.DB import DimensionType, DimensionStyleType
    types = []
    for t in FilteredElementCollector(doc).OfClass(DimensionType).ToElements():
        try:
            if t.StyleType in (DimensionStyleType.Linear, DimensionStyleType.Aligned):
                types.append(t)
        except Exception:
            pass
    if not types:
        return None, False
    by_name = {}
    for t in types:
        by_name.setdefault(_type_name(t), t)
    names = sorted(by_name, key=lambda x: x.lower())
    cfg = script.get_config("VsgnAlign")
    try:
        last = cfg.get_option("autodim_type", "")
    except Exception:
        last = ""
    if last in names:
        names.remove(last)
        names.insert(0, last)
    choice = forms.SelectFromList.show(
        names, title=TITLE + " - Dimension type", button_name="Create dimensions",
        multiselect=False)
    if not choice:
        return None, True
    try:
        cfg.autodim_type = choice
        script.save_config()
    except Exception:
        pass
    return by_name[choice], False


def auto_dim():
    uidoc = revit.uidoc
    doc = revit.doc
    view = doc.ActiveView
    if str(view.ViewType) not in PLAN_TYPES:
        forms.alert("Auto Dim works in plan views (floor / ceiling / structural plan).",
                    title=TITLE)
        return
    elements = [doc.GetElement(i) for i in uidoc.Selection.GetElementIds()]
    elements = [e for e in elements if _dimmable(e)]
    if not elements:
        try:
            refs = uidoc.Selection.PickObjects(
                ObjectType.Element, _DimFilter(),
                "Select walls / floors / foundations to dimension, then click Finish")
        except OperationCanceledException:
            return
        elements = [doc.GetElement(r) for r in refs]
    if not elements:
        return

    dim_type, cancelled = _choose_dim_type(doc)
    if cancelled:
        return

    # all selected elements together: the outer outline of the whole group
    segs = []
    for e in elements:
        segs.extend(element_segments(doc, view, e))
    outer = outer_segments(segs)
    if not outer:
        forms.alert("No outer edge found on the selected elements.", title=TITLE)
        return

    t = Transaction(doc, "Vsgn-Align - Auto Dim")
    t.Start()
    try:
        edge_made, edge_failed = dim_edges(doc, view, outer, dim_type)
        grid_made, grid_failed, no_grid = dim_grids(doc, view, outer, dim_type)
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert("Auto Dim failed:\n{}".format(ex), title=TITLE)
        return

    lines = ["Created {} edge dimension(s) and {} grid dimension(s) for {} element(s)."
             .format(edge_made, grid_made, len(elements))]
    if edge_failed or grid_failed:
        lines.append("Skipped {} dimension(s) Revit could not create (usually angled "
                     "corners).".format(edge_failed + grid_failed))
    if no_grid:
        lines.append("No straight grid is visible in this view.")
    forms.alert("\n".join(lines), title=TITLE, warn_icon=bool(edge_failed or grid_failed))
