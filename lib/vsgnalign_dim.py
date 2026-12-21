# -*- coding: utf-8 -*-
"""
vsgnalign_dim.py - Auto Dim of the Vsgn-Align pyRevit extension.
Author: Tu Thanh Nhan

Select walls / floors / roofs / ceilings / foundations in a plan view, run Auto Dim:
  * rows       : for each side (2 main grid directions x 2 sides), row I is one
                 dimension string through every outer corner of that side and the
                 grids between them, row II the 2 outermost corners + the grids
                 between them (or the nearest grid outside). Rows sit at 1 x and
                 2 x the type's Dimension Line Snap Distance.
  * angled edges (not parallel to a grid direction) keep a length dimension.
  Outer faces: of the two parallel faces of a wall only the more open one (the
  outside) is used; wall-end thickness faces and faces into a courtyard are
  skipped. Only grids drawn across the element (2D extents / scope box) are used.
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
EDGE_OFFSET_MM = 8.0      # fallback paper distance element -> edge dims (layer 1)
GRID_OFFSET_MM = 16.0     # fallback paper distance corner -> grid dims (layer 2)
# With a dimension type, the layers follow its "Dimension Line Snap Distance":
# layer 1 = 1 x snap, layer 2 = 2 x snap.
MAX_THICK_MM = 1500.0     # two opposite faces closer than this = one wall / slab edge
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
        self.owner = None         # element id (string)
        self.score = 0.0          # how open the face is to the outside (0..1)
        self.paired = False       # one side of a thickness pair (wall faces)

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
    segs = merge_collinear(segs)
    owner = str(element.Id)
    for sg in segs:
        sg.owner = owner
    return segs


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


def _openness(seg, segs):
    """Share of the outward directions in which the face sees out to infinity."""
    eps = 20.0 * MM
    mid = seg.point((seg.smin + seg.smax) / 2.0)
    p = (mid[0] + seg.n[0] * eps, mid[1] + seg.n[1] * eps)
    total = free = 0
    for d in _RAY_DIRS:
        if _dot(d, seg.n) <= 0.05:
            continue              # looking back along / through the face
        total += 1
        if not _ray_blocked(p, d, segs):
            free += 1
    return float(free) / total if total else 0.0


def _thickness_partner(a, b):
    """True when a and b are the two opposite faces of one wall / slab edge."""
    if a.owner != b.owner or not _same_dir(a.n, (-b.n[0], -b.n[1])):
        return False
    thick = abs(a.d + b.d)          # b.n = -a.n  ->  b.d = -(a.n . p)
    if not (POS_TOL < thick < MAX_THICK_MM * MM):
        return False
    lo, hi = max(a.smin, -b.smax), min(a.smax, -b.smin)   # b's extent seen along a.t
    return hi - lo > 0.3 * min(a.length, b.length)


def outer_segments(segs):
    """Split the faces into
      long  : the outer side of every wall (one face of each thickness pair, the
              more open one) and the outer faces of elements without pairs
              (floors...); these get edge dims and their corners grid dims
      ends  : wall ends / thickness faces that see outside; only used as
              references at the corners, never dimensioned themselves."""
    for sg in segs:
        sg.score = _openness(sg, segs)
        sg.paired = False
    dropped = set()
    owners_with_pairs = set()
    for i, a in enumerate(segs):
        for b in segs[i + 1:]:
            if _thickness_partner(a, b):
                owners_with_pairs.add(a.owner)
                a.paired = b.paired = True
                loser = b if a.score >= b.score else a
                dropped.add(id(loser))
    long_faces, ends = [], []
    for sg in segs:
        if id(sg) in dropped or sg.score <= 0.0:
            continue
        if sg.paired or sg.owner not in owners_with_pairs:
            long_faces.append(sg)
        else:
            ends.append(sg)
    return _absorb_collinear(long_faces, ends)


def _absorb_collinear(long_faces, ends):
    """Butt-joined walls: one outer edge = body of one wall + end of the other.
    Merge collinear touching faces (any element) into the outer face."""
    pool = long_faces + ends
    used = set()
    for a in long_faces:
        if id(a) in used:
            continue
        changed = True
        while changed:
            changed = False
            for b in pool:
                if b is a or id(b) in used:
                    continue
                if (_same_dir(a.n, b.n) and abs(a.d - b.d) < POS_TOL
                        and b.smin <= a.smax + POS_TOL and b.smax >= a.smin - POS_TOL):
                    a.smin = min(a.smin, b.smin)
                    a.smax = max(a.smax, b.smax)
                    a.corners = a.corners + b.corners
                    used.add(id(b))
                    changed = True
    return ([x for x in long_faces if id(x) not in used],
            [x for x in ends if id(x) not in used])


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


def dim_edges(doc, view, segs, dim_type=None, ref_segs=None, offset=None):
    """Length of every outer edge, placed outside the element."""
    made, failed = 0, 0
    off = offset if offset is not None else EDGE_OFFSET_MM * MM * _scale(view)
    ref_segs = segs + [r for r in (ref_segs or []) if r not in segs]
    for seg in segs:
        if seg.length < MIN_EDGE_MM * MM:
            continue
        r0 = _end_reference(seg, seg.smin, ref_segs)
        r1 = _end_reference(seg, seg.smax, ref_segs)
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


def _grid_curve_in_view(g, view):
    """The grid as it is drawn in this view (2D extents, scope box applied),
    falling back to the model curve."""
    try:
        from Autodesk.Revit.DB import DatumExtentType
        curves = g.GetCurvesInView(DatumExtentType.ViewSpecific, view)
        if curves is not None and curves.Count == 1:
            return curves[0]
    except Exception:
        pass
    try:
        return g.Curve
    except Exception:
        return None


def _grids_in_view(doc, view):
    """[(grid, direction, point, (smin, smax) visible extent along direction)]"""
    out = []
    for g in FilteredElementCollector(doc, view.Id).OfClass(Grid).ToElements():
        c = _grid_curve_in_view(g, view)
        if not isinstance(c, Line):
            continue  # arc / multi-segment grid
        d = _norm(_v2(c.Direction))
        if d is None:
            continue
        a, b = _v2(c.GetEndPoint(0)), _v2(c.GetEndPoint(1))
        sa, sb = _dot(a, d), _dot(b, d)
        out.append((g, d, a, (min(sa, sb), max(sa, sb))))
    return out


def _nearest_grid(p, lines, n, gdir):
    """Nearest grid to corner p among grids of one direction.
    Grids whose visible part runs past the corner come first (a grid drawn only
    in another zone is skipped); otherwise the grid whose end is nearest."""
    pos, along = _dot(p, n), _dot(p, gdir)
    covering = [gl for gl in lines if gl[2][0] - POS_TOL <= along <= gl[2][1] + POS_TOL]
    if covering:
        return min(covering, key=lambda gl: abs(pos - gl[1]))

    def gap(gl):
        lo, hi = gl[2]
        outside = lo - along if along < lo else along - hi
        return math.hypot(pos - gl[1], outside)
    return min(lines, key=gap)


def _main_directions(grids):
    """The 2 main grid directions: the one with the most grids, then among the
    others the one with the most grids (ties: the most perpendicular)."""
    groups = []
    for _, d, _, _ in grids:
        for gr in groups:
            if _parallel(gr[0], d):
                gr[1] += 1
                break
        else:
            groups.append([d, 1])
    if not groups:
        return []
    groups.sort(key=lambda gr: -gr[1])
    first = groups[0][0]
    others = [gr for gr in groups[1:]]
    if not others:
        return [first]
    second = max(others, key=lambda gr: (gr[1], abs(first[0] * gr[0][1] - first[1] * gr[0][0])))[0]
    return [first, second]


def _outer_corners(segs):
    """Corners of the outer outline, ordered around the outline (counter-clockwise
    around its centre), without duplicates: [(point2d, [segments meeting there])]."""
    corners = []
    for s in segs:
        for sv in (s.smin, s.smax):
            p = s.point(sv)
            for c in corners:
                if math.hypot(c[0][0] - p[0], c[0][1] - p[1]) < POS_TOL:
                    c[1].append(s)
                    break
            else:
                corners.append((p, [s]))
    if corners:
        cx = sum(c[0][0] for c in corners) / len(corners)
        cy = sum(c[0][1] for c in corners) / len(corners)
        corners.sort(key=lambda c: math.atan2(c[0][1] - cy, c[0][0] - cx))
    return corners


def _corner_reference(p, segs_here, n):
    """Reference of a corner measured along n: a face through the corner that is
    parallel to the grids (always dimensionable), else the vertical edge."""
    for s in segs_here:
        if _parallel(s.n, n):
            return s.ref
    for s in segs_here:
        for _, q, ref in s.corners:
            if ref is not None and math.hypot(q[0] - p[0], q[1] - p[1]) < POS_TOL:
                return ref
    return None


def _axes(grids, segs):
    """Dimension axes = the 2 main grid directions; without grids, the direction
    of the longest outer face and its perpendicular."""
    axes = _main_directions(grids) if grids else []
    if not axes and segs:
        t = max(segs, key=lambda sg: sg.length).t
        axes = [t, _perp(t)]
    return axes


def _side_corners(corners, gdir):
    """Split the corners between the two sides of an axis (+gdir / -gdir).
    A corner goes to every side its faces look at (also recessed corners of the
    outer outline); a corner looking at neither side goes to the side of its
    outward bisector."""
    sides = {1: [], -1: []}
    for p, here in corners:
        placed = False
        for sigma in (1, -1):
            side = (gdir[0] * sigma, gdir[1] * sigma)
            if any(_dot(sg.n, side) > 0.3 for sg in here):
                sides[sigma].append((p, here))
                placed = True
        if not placed:
            bis = (sum(sg.n[0] for sg in here), sum(sg.n[1] for sg in here))
            sides[1 if _dot(bis, gdir) >= 0 else -1].append((p, here))
    return sides


def _unique_items(items):
    """[(position, reference, is_grid)] sorted, one per position (grid wins)."""
    items = sorted(items, key=lambda it: (it[0], 0 if it[2] else 1))
    out = []
    for it in items:
        if out and abs(it[0] - out[-1][0]) < POS_TOL:
            continue
        out.append(it)
    return out


def _chain(doc, view, items, gdir, n, place, dim_type):
    """One dimension string through items at 'place' along gdir. If Revit refuses
    the string, its segments are created one by one on the same line."""
    if len(items) < 2:
        return 0, 0

    def pt(pos):
        return (n[0] * pos + gdir[0] * place, n[1] * pos + gdir[1] * place)
    if _make_dim(doc, view, [it[1] for it in items], pt(items[0][0]), pt(items[-1][0]),
                 dim_type) is not None:
        return 1, 0
    made = failed = 0
    for a, b in zip(items, items[1:]):
        if _make_dim(doc, view, [a[1], b[1]], pt(a[0]), pt(b[0]), dim_type) is not None:
            made += 1
        else:
            failed += 1
    return made, failed


def dim_chains(doc, view, segs, dim_type=None, layer=None):
    """For each side (2 main grid directions x 2 sides):
      row I  (1 x layer): every outer corner of that side + the grids between them
      row II (2 x layer): the 2 outermost corners + every grid between them
                          (or the nearest grid outside when none is between)
    Returns (made, failed, no_grid)."""
    layer = layer if layer is not None else EDGE_OFFSET_MM * MM * _scale(view)
    grids = _grids_in_view(doc, view)
    corners = _outer_corners(segs)
    if not corners:
        return 0, 0, not grids
    made = failed = 0
    for gdir in _axes(grids, segs):
        n = _perp(gdir)
        along_all = [_dot(p, gdir) for p, _ in corners]
        span = (min(along_all), max(along_all))
        lines = [(g, _dot(p0, n), (lo, hi) if _same_dir(d, gdir) else (-hi, -lo))
                 for g, d, p0, (lo, hi) in grids if _parallel(d, gdir)]
        # grids drawn across this element (a grid drawn only in another zone is skipped)
        near = [gl for gl in lines if gl[2][0] - POS_TOL <= span[1] and gl[2][1] + POS_TOL >= span[0]]
        for sigma, side in _side_corners(corners, gdir).items():
            pts = []
            for p, here in side:
                ref = _corner_reference(p, here, n)
                if ref is not None:
                    pts.append((_dot(p, n), ref, False))
                else:
                    failed += 1
            pts = _unique_items(pts)
            if not pts:
                continue
            lo, hi = pts[0][0], pts[-1][0]
            between = [(gpos, Reference(g), True) for g, gpos, _ in near
                       if lo + POS_TOL < gpos < hi - POS_TOL]
            edge = max(along_all) if sigma > 0 else min(along_all)
            # row I: every corner of the side + grids between
            row1 = _unique_items(pts + between)
            m, f = _chain(doc, view, row1, gdir, n, edge + sigma * layer, dim_type)
            made += m
            failed += f
            # row II: outermost corners + grids between (or nearest outside grid)
            ext = [pts[0], pts[-1]] if len(pts) > 1 else [pts[0]]
            grid_items = list(between)
            if not grid_items and lines:
                cand = []
                for e in ext:
                    pe = (n[0] * e[0] + gdir[0] * edge, n[1] * e[0] + gdir[1] * edge)
                    g, gpos, _ = _nearest_grid(pe, near or lines, n, gdir)
                    cand.append((abs(gpos - e[0]), gpos, g))
                dist, gpos, g = min(cand, key=lambda c: c[0])
                if dist >= POS_TOL:
                    grid_items = [(gpos, Reference(g), True)]
            row2 = _unique_items(ext + grid_items)
            if [round(it[0] / POS_TOL) for it in row2] == [round(it[0] / POS_TOL) for it in row1]:
                continue      # same as row I
            m, f = _chain(doc, view, row2, gdir, n, edge + sigma * 2 * layer, dim_type)
            made += m
            failed += f
    return made, failed, not grids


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


def _snap_distance(dim_type):
    """'Dimension Line Snap Distance' of the type, in paper feet (None if unset)."""
    if dim_type is None:
        return None
    p = None
    try:
        from Autodesk.Revit.DB import BuiltInParameter
        bip = getattr(BuiltInParameter, "DIM_STYLE_DIM_LINE_SNAP_DISTANCE", None)
        if bip is not None:
            p = dim_type.get_Parameter(bip)
    except Exception:
        p = None
    if p is None:
        try:
            p = dim_type.LookupParameter("Dimension Line Snap Distance")
        except Exception:
            p = None
    if p is None:
        try:
            for q in dim_type.Parameters:
                if "snap" in q.Definition.Name.lower():
                    p = q
                    break
        except Exception:
            p = None
    try:
        value = p.AsDouble() if p is not None and p.HasValue else 0.0
    except Exception:
        value = 0.0
    return value if value > 1e-9 else None


def _choose_dim_type(doc):
    """Ask for the linear dimension type; remembers the last choice.
    Returns (DimensionType or None for the default, cancelled)."""
    from Autodesk.Revit.DB import DimensionType, DimensionStyleType
    # Auto Dim creates LINEAR dimensions: list only Linear Dimension Style types.
    # (A Linear and an Aligned type often share the same name; mixing them made
    # the tool read the snap distance of the Aligned one.)
    types, aligned = [], []
    for t in FilteredElementCollector(doc).OfClass(DimensionType).ToElements():
        try:
            if t.StyleType == DimensionStyleType.Linear:
                types.append(t)
            elif t.StyleType == DimensionStyleType.Aligned:
                aligned.append(t)
        except Exception:
            pass
    if not types:
        types = aligned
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
    outer, ends = outer_segments(segs)
    if not outer:
        forms.alert("No outer edge found on the selected elements.", title=TITLE)
        return

    t = Transaction(doc, "Vsgn-Align - Auto Dim")
    t.Start()
    try:
        snap = _snap_distance(dim_type)
        layer = snap * _scale(view) if snap else None   # model distance per layer
        axes = _axes(_grids_in_view(doc, view), outer)
        angled = [sg for sg in outer if not any(_parallel(sg.t, a) for a in axes)]
        edge_made, edge_failed = dim_edges(doc, view, angled, dim_type, outer + ends,
                                           offset=layer)
        grid_made, grid_failed, no_grid = dim_chains(doc, view, outer, dim_type, layer)
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert("Auto Dim failed:\n{}".format(ex), title=TITLE)
        return

    lines = ["Created {} dimension string(s) (rows I / II per side) and {} angled-edge "
             "dimension(s) for {} element(s).".format(grid_made, edge_made, len(elements))]
    if snap:
        lines.append(u"Type '{}': Dimension Line Snap Distance {:g} mm -> layers "
                     u"{:g} mm / {:g} mm.".format(_type_name(dim_type), round(snap * 304.8, 2),
                                                 round(snap * 304.8, 2), round(2 * snap * 304.8, 2)))
    else:
        lines.append("The type has no Dimension Line Snap Distance: layers 8 mm / 16 mm.")
    if edge_failed or grid_failed:
        lines.append("Skipped {} dimension(s) Revit could not create (usually angled "
                     "corners).".format(edge_failed + grid_failed))
    if no_grid:
        lines.append("No straight grid is visible in this view.")
    forms.alert("\n".join(lines), title=TITLE, warn_icon=bool(edge_failed or grid_failed))
