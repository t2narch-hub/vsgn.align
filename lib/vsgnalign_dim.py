# -*- coding: utf-8 -*-
"""
vsgnalign_dim.py - Auto Dim of the Vsgn-Align pyRevit extension.
Author: Tu Thanh Nhan

Select walls / floors / roofs / ceilings / foundations in a plan view, run Auto Dim:
  * edge dims  : the length of every outer edge of the element (walls: exterior
                 face + free ends; interior wall faces are skipped)
  * grid dims  : for every grid direction that is parallel to an edge of the
                 element (orthogonal or skewed grids), one dimension from the
                 nearest grid to the nearest face / corner of the element

Everything is computed in plan (XY). Compatible with Revit 2017 - 2026
(IronPython 2.7 and CPython 3 engines). One Undo step.
"""

import math

from Autodesk.Revit.DB import (
    XYZ, Line, Options, Solid, GeometryInstance, PlanarFace, ReferenceArray, Reference,
    Transaction, SubTransaction, Wall, Grid, FilteredElementCollector, ViewType,
    HostObjectUtils, ShellLayerType, ElementId,
)
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from Autodesk.Revit.Exceptions import OperationCanceledException

from pyrevit import revit, forms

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


def _interior_faces(doc, element):
    """Stable ids of the interior side faces of a wall (skipped: 'outer face' rule)."""
    out = set()
    if isinstance(element, Wall):
        try:
            for r in HostObjectUtils.GetSideFaces(element, ShellLayerType.Interior):
                s = _stable(doc, r)
                if s:
                    out.add(s)
        except Exception:
            pass
    return out


def element_segments(doc, view, element):
    opt = Options()
    opt.ComputeReferences = True
    opt.View = view
    geom = element.get_Geometry(opt)
    if geom is None:
        return []
    skip = _interior_faces(doc, element)
    segs = []
    for solid, tf in _solids(geom):
        to_model = (lambda q: tf.OfPoint(q)) if tf is not None else (lambda q: q)
        for face in solid.Faces:
            if not isinstance(face, PlanarFace) or face.Reference is None:
                continue
            fn = face.FaceNormal if tf is None else tf.OfVector(face.FaceNormal)
            if abs(fn.Z) > 1e-6:
                continue  # not vertical: top / bottom / sloped face
            if _stable(doc, face.Reference) in skip:
                continue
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
def _make_dim(doc, view, refs, p0, p1):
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
        dim = doc.Create.NewDimension(view, Line.CreateBound(a, b), arr)
        doc.Regenerate()
        value = dim.Value
        if value is not None and value < POS_TOL:
            raise Exception("zero-length dimension")
        st.Commit()
        return dim
    except Exception:
        if st.HasStarted() and not st.HasEnded():
            st.RollBack()
        return None


def dim_edges(doc, view, segs):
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
        if _make_dim(doc, view, [r0, r1], p0, p1) is not None:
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


def dim_grids(doc, view, segs):
    """For every grid direction parallel to an edge: one dim from the nearest grid
    to the nearest face (parallel to the grid) or corner of the element."""
    made, failed = 0, 0
    grids = _grids_in_view(doc, view)
    if not grids:
        return 0, 0, True
    off = GRID_OFFSET_MM * MM * _scale(view)
    corners = []
    for s in segs:
        corners.extend((p, ref) for _, p, ref in s.corners if ref is not None)
    all_pts = [s.point(s.smin) for s in segs] + [s.point(s.smax) for s in segs]

    directions = []
    for g, gdir, _ in grids:
        if any(_parallel(gdir, s.t) for s in segs) and not any(_parallel(gdir, d) for d in directions):
            directions.append(gdir)

    for gdir in directions:
        n = _perp(gdir)
        lines = [(g, _dot(p0, n)) for g, d, p0 in grids if _parallel(d, gdir)]
        # element features measured across the grids (along n)
        feats = [(_dot(s.point((s.smin + s.smax) / 2.0), n), s.ref, "face",
                  _dot(s.point((s.smin + s.smax) / 2.0), gdir))
                 for s in segs if _parallel(s.n, n)]
        feats += [(_dot(p, n), ref, "corner", _dot(p, gdir)) for p, ref in corners]
        if not feats:
            continue
        best = None
        for g, gpos in lines:
            for fpos, fref, kind, _ in feats:
                dist = abs(fpos - gpos)
                rank = (dist + (0 if kind == "face" else POS_TOL * 0.5))
                if best is None or rank < best[0]:
                    best = (rank, dist, g, gpos, fpos, fref)
        _, dist, g, gpos, fpos, fref = best
        if dist < POS_TOL:
            continue  # the element sits on the grid: nothing to dimension
        # place the dim line outside the element, on its side along the grid
        along = [_dot(p, gdir) for p in all_pts]
        gline = max(along) + off
        p0 = (n[0] * gpos + gdir[0] * gline, n[1] * gpos + gdir[1] * gline)
        p1 = (n[0] * fpos + gdir[0] * gline, n[1] * fpos + gdir[1] * gline)
        if _make_dim(doc, view, [Reference(g), fref], p0, p1) is not None:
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

    edge_made = edge_failed = grid_made = grid_failed = 0
    no_grid = False
    t = Transaction(doc, "Vsgn-Align - Auto Dim")
    t.Start()
    try:
        for e in elements:
            segs = element_segments(doc, view, e)
            if not segs:
                continue
            m, f = dim_edges(doc, view, segs)
            edge_made += m
            edge_failed += f
            m, f, ng = dim_grids(doc, view, segs)
            grid_made += m
            grid_failed += f
            no_grid = no_grid or ng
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
