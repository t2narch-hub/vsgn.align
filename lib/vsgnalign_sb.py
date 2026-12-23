# -*- coding: utf-8 -*-
"""
vsgnalign_sb.py - SB Manager (section box manager) of the Vsgn-Utility extension.
Author: Tu Thanh Nhan

Modeless window: it stays open while you keep modeling in Revit. Every action
that reads or changes the model runs through an ExternalEvent (valid API context).

Saved section boxes are 3D views filed in the Project Browser by the
browser-organization parameters:
    level 1 (e.g. OSPL_1 View Folder) = chosen folder, e.g. "C. Working - Vincent"
    level 2 (e.g. OSPL_2 View Group)  = "3D view draft"
    level 3 (e.g. OSPL_3 View Type)   = zone, e.g. "Zone 1"
A small thumbnail of each saved view is cached in %APPDATA%\\pyRevit\\VsgnAlign.

Compatible with Revit 2017 - 2026 (IronPython 2.7 and CPython 3 engines).
"""

import hashlib
import json
import os
import re
import shutil
import tempfile

from Autodesk.Revit.DB import (
    FilteredElementCollector, View, View3D, ViewDuplicateOption, Transaction,
    TransactionGroup, BoundingBoxXYZ, XYZ, StorageType, ElementId, ImageExportOptions, ExportRange, ZoomFitType,
    FitDirectionType, ImageFileType, ImageResolution,
)
from Autodesk.Revit.UI import IExternalEventHandler, ExternalEvent, TaskDialogResult
from Autodesk.Revit.UI.Events import TaskDialogShowingEventArgs

from pyrevit import HOST_APP, revit, forms, script

from System import Uri, UriKind
from System.Collections.Generic import List
from System.Windows import (FontWeights, DragDrop, DragDropEffects, DataFormats,
                            SystemParameters, FrameworkContentElement)
from System.Windows.Controls import TreeViewItem
from System.Windows.Input import MouseButtonState
from System.Windows.Media import Visual, VisualTreeHelper

NO_DROP = getattr(DragDropEffects, "None")   # 'None' is a keyword in Python 3
from System.Windows.Media.Imaging import BitmapImage, BitmapCacheOption, BitmapCreateOptions

__author__ = "Tu Thanh Nhan"

TITLE = "Vsgn-Utility - SB Manager"
CONFIG_SECTION = "VsgnAlign"
DEFAULT_GROUP = "3D view draft"
NO_ZONE = "(No zone)"
KEYWORDS = ("view folder", "view group", "view type")   # name fallbacks per level
THUMB_PX = 640
THUMB_MARGIN = 0.10       # thumbnail = section box + 10% on each side
DRAG_PREFIX = u"vsgnsb|"

_WINDOW = None   # the single open SB Manager window


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _id_str(eid):
    try:
        return str(eid.Value)          # Revit 2024+
    except Exception:
        return str(eid.IntegerValue)


def _natural(text):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text or "")]


def _pval(view, pname):
    """Text value of a view parameter; None when the view has no such parameter."""
    if not pname:
        return None
    p = view.LookupParameter(pname)
    if p is None:
        return None
    try:
        if p.StorageType == StorageType.String:
            return p.AsString() or ""
        return p.AsValueString() or ""
    except Exception:
        return ""


def _pset(view, pname, value):
    p = view.LookupParameter(pname)
    if p is None:
        raise Exception("parameter '{}' not found on the view".format(pname))
    if p.IsReadOnly:
        raise Exception("parameter '{}' is read-only (view template?)".format(pname))
    p.Set(value)


def _string_params(view):
    names = set()
    for p in view.Parameters:
        try:
            if p.StorageType == StorageType.String and not p.IsReadOnly:
                names.add(p.Definition.Name)
        except Exception:
            pass
    return sorted(names, key=_natural)


def _browser_params(doc, view):
    names = []
    try:
        from Autodesk.Revit.DB import BrowserOrganization
        org = BrowserOrganization.GetCurrentBrowserOrganizationForViews(doc)
        for fi in org.GetFolderItems(view.Id):
            pe = doc.GetElement(fi.ElementId)
            if pe is not None and pe.Name:
                names.append(pe.Name)
    except Exception:
        pass
    return names


def _all_views(doc):
    return [v for v in FilteredElementCollector(doc).OfClass(View).ToElements()
            if not v.IsTemplate]


def _cfg_get(cfg, key, default):
    try:
        value = cfg.get_option(key, default)
    except Exception:
        return default
    return default if value is None else value


def _cfg_set(cfg, key, value):
    try:
        setattr(cfg, key, value)
        script.save_config()
    except Exception:
        pass


def _load_json(value, default):
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value) if value else default
    except Exception:
        return default


def _safe(text):
    return re.sub(r"[^A-Za-z0-9_-]", "_", text or "doc")


def _doc_uid(doc):
    """Key that is unique per Revit FILE (not per project): files made from the
    same template / split from the same model share ProjectInformation.UniqueId.
      cloud model (ACC / BIM 360 / Forma) -> model GUID
      workshared                         -> central model path
      other                              -> file path, else title"""
    key = None
    try:
        if doc.IsModelInCloud:
            key = "cloud:" + str(doc.GetCloudModelPath().GetModelGUID())
    except Exception:
        key = None
    if key is None:
        try:
            if doc.IsWorkshared:
                from Autodesk.Revit.DB import ModelPathUtils
                mp = doc.GetWorksharingCentralModelPath()
                if mp is not None:
                    key = "central:" + ModelPathUtils.ConvertModelPathToUserVisiblePath(mp).lower()
        except Exception:
            key = None
    if key is None:
        key = "file:" + (doc.PathName or doc.Title or "untitled").lower()
    return hashlib.md5(key.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------
# Thumbnails
# --------------------------------------------------------------------------
def _thumb_dir(doc_uid):
    base = os.environ.get("APPDATA") or tempfile.gettempdir()
    folder = os.path.join(base, "pyRevit", "VsgnAlign", "sb_thumbs", _safe(doc_uid))
    if not os.path.isdir(folder):
        os.makedirs(folder)
    return folder


def _thumb_path(doc_uid, view_uid):
    return os.path.join(_thumb_dir(doc_uid), _safe(view_uid) + ".png")


def _recover_thumb(doc_uid, view_uid):
    """Look for a thumbnail of this view saved by an older version (other cache
    folder) and copy it into the current folder. Returns the path or None."""
    target = _thumb_path(doc_uid, view_uid)
    root = os.path.dirname(_thumb_dir(doc_uid))
    name = _safe(view_uid) + ".png"
    try:
        for folder in os.listdir(root):
            old = os.path.join(root, folder, name)
            if old != target and os.path.isfile(old):
                shutil.copyfile(old, target)
                return target
    except Exception:
        pass
    return None


def _crop_to_section_box(view):
    """Crop the view to its section box (+ margin), seen from the view direction.
    Must run inside a transaction. Returns False when not possible."""
    if not isinstance(view, View3D) or not view.IsSectionBoxActive:
        return False
    try:
        if view.IsPerspective:
            return False
    except Exception:
        pass
    sb = view.GetSectionBox()
    crop = view.CropBox
    to_local = crop.Transform.Inverse
    xs, ys = [], []
    for x in (sb.Min.X, sb.Max.X):
        for y in (sb.Min.Y, sb.Max.Y):
            for z in (sb.Min.Z, sb.Max.Z):
                q = to_local.OfPoint(sb.Transform.OfPoint(XYZ(x, y, z)))
                xs.append(q.X)
                ys.append(q.Y)
    w = max(xs) - min(xs)
    h = max(ys) - min(ys)
    m = THUMB_MARGIN * max(w, h)
    nb = BoundingBoxXYZ()
    nb.Transform = crop.Transform
    nb.Min = XYZ(min(xs) - m, min(ys) - m, crop.Min.Z)
    nb.Max = XYZ(max(xs) + m, max(ys) + m, crop.Max.Z)
    view.CropBoxActive = True
    view.CropBoxVisible = False
    view.CropBox = nb
    return True


def _on_dialog(sender, args):
    """While a thumbnail is exported: answer 'Continue' on the
    'resources are not up to date' (keynote / assembly code) dialog."""
    try:
        if not isinstance(args, TaskDialogShowingEventArgs):
            return
        text = (args.Message or "").lower() + " " + (args.DialogId or "").lower()
        if "not up to date" in text or "resource" in text:
            args.OverrideResult(int(TaskDialogResult.CommandLink1))   # Continue
    except Exception:
        pass


def _make_thumb(uiapp, doc, view, doc_uid):
    """Export a PNG of the view cropped around its section box (API context only).
    The temporary crop is rolled back, nothing changes in the model."""
    tmp = tempfile.mkdtemp(prefix="vsgnsb_")
    group = TransactionGroup(doc, "Vsgn-Utility - Thumbnail")
    hooked = False
    try:
        try:
            uiapp.DialogBoxShowing += _on_dialog
            hooked = True
        except Exception:
            pass
        group.Start()
        t = Transaction(doc, "Vsgn-Utility - Thumbnail crop")
        t.Start()
        try:
            _crop_to_section_box(view)
            t.Commit()
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()

        opt = ImageExportOptions()
        opt.ExportRange = ExportRange.SetOfViews
        ids = List[ElementId]()
        ids.Add(view.Id)
        opt.SetViewsAndSheets(ids)
        opt.FilePath = os.path.join(tmp, "thumb")
        opt.ZoomType = ZoomFitType.FitToPage
        opt.FitDirection = FitDirectionType.Horizontal
        opt.PixelSize = THUMB_PX
        opt.HLRandWFViewsFileType = ImageFileType.PNG
        opt.ShadowViewsFileType = ImageFileType.PNG
        opt.ImageResolution = ImageResolution.DPI_150
        doc.ExportImage(opt)
        pngs = [f for f in os.listdir(tmp) if f.lower().endswith(".png")]
        if not pngs:
            return None
        target = _thumb_path(doc_uid, view.UniqueId)
        if os.path.exists(target):
            os.remove(target)
        shutil.move(os.path.join(tmp, pngs[0]), target)
        return target
    except Exception:
        return None
    finally:
        try:
            if group.HasStarted() and not group.HasEnded():
                group.RollBack()     # undo the temporary crop
        except Exception:
            pass
        if hooked:
            try:
                uiapp.DialogBoxShowing -= _on_dialog
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


def _section_box_corners(view):
    sb = view.GetSectionBox()
    return [sb.Transform.OfPoint(XYZ(x, y, z))
            for x in (sb.Min.X, sb.Max.X)
            for y in (sb.Min.Y, sb.Max.Y)
            for z in (sb.Min.Z, sb.Max.Z)]


def _zoom_to_section_box(uidoc, view):
    """Zoom the open view to its section box (+ margin, same framing as the
    thumbnail). Returns False when the view is not open yet."""
    if not isinstance(view, View3D) or not view.IsSectionBoxActive:
        return True   # nothing to zoom to
    uiview = None
    for uv in uidoc.GetOpenUIViews():
        if _id_str(uv.ViewId) == _id_str(view.Id):
            uiview = uv
            break
    if uiview is None:
        return False
    pts = _section_box_corners(view)
    o = XYZ(sum(p.X for p in pts) / 8.0, sum(p.Y for p in pts) / 8.0, sum(p.Z for p in pts) / 8.0)
    right = view.RightDirection.Normalize()
    up = view.UpDirection.Normalize()
    us = [p.Subtract(o).DotProduct(right) for p in pts]
    vs = [p.Subtract(o).DotProduct(up) for p in pts]
    m = THUMB_MARGIN * max(max(us) - min(us), max(vs) - min(vs))
    c1 = o.Add(right.Multiply(min(us) - m)).Add(up.Multiply(min(vs) - m))
    c2 = o.Add(right.Multiply(max(us) + m)).Add(up.Multiply(max(vs) + m))
    uiview.ZoomAndCenterRectangle(c1, c2)
    return True


# --------------------------------------------------------------------------
# Saved state (section box + orientation) stored IN the view (Extensible
# Storage). It travels with the Revit file and is the same for the whole team.
# --------------------------------------------------------------------------
SNAP_GUID = "6f1d2a4e-9b7c-4c1e-8a35-5e2b7c9d1a47"
SNAP_FIELD = "State"


def _snap_schema(create=True):
    from System import Guid, Type
    from Autodesk.Revit.DB.ExtensibleStorage import Schema, SchemaBuilder, AccessLevel
    guid = Guid(SNAP_GUID)
    sc = Schema.Lookup(guid)
    if sc is not None or not create:
        return sc
    b = SchemaBuilder(guid)
    b.SetSchemaName("VsgnAlignSectionBox")
    b.SetReadAccessLevel(AccessLevel.Public)
    b.SetWriteAccessLevel(AccessLevel.Public)
    b.AddSimpleField(SNAP_FIELD, Type.GetType("System.String"))
    return b.Finish()


def _xl(p):
    return [p.X, p.Y, p.Z]


def _lx(a):
    return XYZ(a[0], a[1], a[2])


def _view_state(view):
    t = view.GetSectionBox().Transform
    sb = view.GetSectionBox()
    o = view.GetOrientation()
    return {"o": _xl(t.Origin), "bx": _xl(t.BasisX), "by": _xl(t.BasisY), "bz": _xl(t.BasisZ),
            "min": _xl(sb.Min), "max": _xl(sb.Max),
            "eye": _xl(o.EyePosition), "up": _xl(o.UpDirection), "fwd": _xl(o.ForwardDirection)}


def _write_snapshot(view):
    """Store the current section box + orientation in the view (needs a transaction)."""
    from System import String
    from Autodesk.Revit.DB.ExtensibleStorage import Entity
    ent = Entity(_snap_schema())
    ent.Set[String](SNAP_FIELD, json.dumps(_view_state(view)))
    view.SetEntity(ent)


def _read_snapshot(view):
    try:
        from System import String
        sc = _snap_schema(create=False)
        if sc is None:
            return None
        ent = view.GetEntity(sc)
        if ent is None or not ent.IsValid():
            return None
        raw = ent.Get[String](SNAP_FIELD)
        return json.loads(raw) if raw else None
    except Exception:
        return None


def _same_state(a, b, tol=1e-6):
    try:
        for key in ("o", "bx", "by", "bz", "min", "max", "eye", "up", "fwd"):
            for x, y in zip(a[key], b[key]):
                if abs(x - y) > tol:
                    return False
        return True
    except Exception:
        return False


def _apply_state(view, st):
    """Put the saved section box + orientation back (needs a transaction)."""
    from Autodesk.Revit.DB import Transform, ViewOrientation3D
    t = Transform.Identity
    t.Origin = _lx(st["o"])
    t.BasisX = _lx(st["bx"])
    t.BasisY = _lx(st["by"])
    t.BasisZ = _lx(st["bz"])
    box = BoundingBoxXYZ()
    box.Transform = t
    box.Min = _lx(st["min"])
    box.Max = _lx(st["max"])
    view.SetSectionBox(box)
    view.IsSectionBoxActive = True
    try:
        if not view.IsLocked:
            view.SetOrientation(ViewOrientation3D(_lx(st["eye"]), _lx(st["up"]), _lx(st["fwd"])))
    except Exception:
        pass


def _item_from(src):
    """TreeViewItem that contains a WPF element (for mouse / drag events)."""
    obj = src
    while obj is not None and not isinstance(obj, TreeViewItem):
        if isinstance(obj, Visual):
            obj = VisualTreeHelper.GetParent(obj)
        elif isinstance(obj, FrameworkContentElement):
            obj = obj.Parent
        else:
            return None
    return obj


def _bitmap(path):
    bi = BitmapImage()
    bi.BeginInit()
    bi.UriSource = Uri(path, UriKind.Absolute)
    bi.CacheOption = BitmapCacheOption.OnLoad          # do not lock the file
    bi.CreateOptions = BitmapCreateOptions.IgnoreImageCache
    bi.EndInit()
    return bi


# --------------------------------------------------------------------------
# External event: runs queued jobs in Revit's API context
# --------------------------------------------------------------------------
class _JobHandler(IExternalEventHandler):
    __namespace__ = "VsgnAlignSB"   # required by pythonnet 3 (CPython engine)

    def __init__(self):
        self.jobs = []
        self.on_error = None

    def Execute(self, uiapp):
        jobs, self.jobs = self.jobs, []
        for job in jobs:
            try:
                job(uiapp)
            except Exception as ex:
                if self.on_error is not None:
                    try:
                        self.on_error(ex)
                    except Exception:
                        pass

    def GetName(self):
        return "Vsgn-Utility SB Manager"


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Vsgn-Utility - SB Manager" Width="760" Height="660"
        MinWidth="620" MinHeight="520" WindowStartupLocation="CenterScreen"
        ShowInTaskbar="False" FontSize="12" ResizeMode="CanResizeWithGrip">
  <Window.Resources>
    <Style TargetType="Button">
      <Setter Property="Margin" Value="3"/>
      <Setter Property="Padding" Value="6,4"/>
    </Style>
  </Window.Resources>
  <Grid Margin="10">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <Grid Grid.Row="0">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="130"/>
        <ColumnDefinition Width="*"/>
      </Grid.ColumnDefinitions>
      <Grid.RowDefinitions>
        <RowDefinition Height="Auto"/>
        <RowDefinition Height="Auto"/>
      </Grid.RowDefinitions>
      <TextBlock Grid.Row="0" Text="Folder (level 1):" VerticalAlignment="Center"/>
      <ComboBox Grid.Row="0" Grid.Column="1" x:Name="cb_folder" IsEditable="True" Margin="0,3"/>
      <TextBlock Grid.Row="1" Text="Group (level 2):" VerticalAlignment="Center"/>
      <TextBox Grid.Row="1" Grid.Column="1" x:Name="tb_group" Margin="0,3" Padding="2"/>
    </Grid>

    <Expander Grid.Row="1" Header="Browser parameters" Margin="0,4,0,4">
      <Grid Margin="4">
        <Grid.ColumnDefinitions>
          <ColumnDefinition Width="126"/>
          <ColumnDefinition Width="*"/>
        </Grid.ColumnDefinitions>
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        <TextBlock Grid.Row="0" Text="Level 1 (folder):" VerticalAlignment="Center"/>
        <ComboBox Grid.Row="0" Grid.Column="1" x:Name="cb_p1" Margin="0,2"/>
        <TextBlock Grid.Row="1" Text="Level 2 (group):" VerticalAlignment="Center"/>
        <ComboBox Grid.Row="1" Grid.Column="1" x:Name="cb_p2" Margin="0,2"/>
        <TextBlock Grid.Row="2" Text="Level 3 (zone):" VerticalAlignment="Center"/>
        <ComboBox Grid.Row="2" Grid.Column="1" x:Name="cb_p3" Margin="0,2"/>
      </Grid>
    </Expander>

    <DockPanel Grid.Row="2" Margin="0,0,0,4" LastChildFill="True">
      <Button DockPanel.Dock="Right" x:Name="btn_refresh" Content="Refresh" Margin="3,0,0,0"/>
      <TextBlock x:Name="lbl_current" VerticalAlignment="Center" FontWeight="Bold"
                 TextTrimming="CharacterEllipsis"/>
    </DockPanel>

    <Grid Grid.Row="3" Margin="0,0,0,6">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="8"/>
        <ColumnDefinition Width="300"/>
      </Grid.ColumnDefinitions>
      <TreeView Grid.Column="0" x:Name="tree" AllowDrop="True"/>
      <Border Grid.Column="2" BorderBrush="#FFB0B0B0" BorderThickness="1" Background="White">
        <Grid>
          <Grid.RowDefinitions>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
          </Grid.RowDefinitions>
          <Image x:Name="img_thumb" Stretch="Uniform" Margin="4"/>
          <TextBlock x:Name="lbl_thumb" Grid.Row="0" Text="Select a saved view"
                     HorizontalAlignment="Center" VerticalAlignment="Center"
                     Foreground="#FF909090" TextWrapping="Wrap" TextAlignment="Center"/>
          <Button Grid.Row="1" x:Name="btn_thumb" Content="Refresh Thumbnail" Margin="4"/>
        </Grid>
      </Border>
    </Grid>

    <Grid Grid.Row="4" Margin="0,0,0,4">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="80"/>
        <ColumnDefinition Width="*"/>
      </Grid.ColumnDefinitions>
      <TextBlock Text="View name:" VerticalAlignment="Center"/>
      <TextBox Grid.Column="1" x:Name="tb_name" Padding="2"/>
    </Grid>

    <GroupBox Grid.Row="5" Header="Zone" Margin="0,2">
      <UniformGrid Columns="4">
        <Button x:Name="btn_zone_new" Content="New Zone"/>
        <Button x:Name="btn_zone_rename" Content="Rename Zone"/>
        <Button x:Name="btn_zone_delete" Content="Delete Zone"/>
        <Button x:Name="btn_move" Content="Move View to Zone..."/>
      </UniformGrid>
    </GroupBox>

    <GroupBox Grid.Row="6" Header="Section box view" Margin="0,2">
      <UniformGrid Columns="3">
        <Button x:Name="btn_save" Content="Save Current SB" FontWeight="Bold"/>
        <Button x:Name="btn_apply" Content="Apply to Current View"/>
        <Button x:Name="btn_duplicate" Content="Duplicate (with Detailing)"/>
        <Button x:Name="btn_update" Content="Update from Current"/>
        <Button x:Name="btn_rename" Content="Rename View"/>
        <Button x:Name="btn_delete" Content="Delete View"/>
      </UniformGrid>
    </GroupBox>

    <TextBlock Grid.Row="7" x:Name="status" Margin="2,6,2,0" TextWrapping="Wrap"
               Foreground="#FF505050"/>
  </Grid>
</Window>
"""


class SBManager(forms.WPFWindow):
    def __init__(self, uiapp, handler, event):
        forms.WPFWindow.__init__(self, XAML, literal_string=True)
        self.uiapp = uiapp
        self.handler = handler
        self.event = event
        self.handler.on_error = lambda ex: self.say(u"Error: {}".format(ex))
        self.doc = uiapp.ActiveUIDocument.Document
        self.doc_uid = _doc_uid(self.doc)    # cached: no API calls from the UI thread
        self.active = uiapp.ActiveUIDocument.ActiveView
        self.cfg = script.get_config(CONFIG_SECTION)
        self._views = {}        # tag -> (ElementId, name, uniqueId)
        self._expanded = None
        self._loading = True

        self._init_params()
        self._init_folder()
        self.c("tb_group").Text = _cfg_get(self.cfg, "sb_group", DEFAULT_GROUP) or DEFAULT_GROUP

        for name, handler_fn in (
                ("btn_zone_new", self.on_zone_new), ("btn_zone_rename", self.on_zone_rename),
                ("btn_zone_delete", self.on_zone_delete), ("btn_save", self.on_save),
                ("btn_apply", self.on_apply), ("btn_duplicate", self.on_duplicate),
                ("btn_update", self.on_update), ("btn_rename", self.on_rename),
                ("btn_delete", self.on_delete), ("btn_refresh", self.on_refresh),
                ("btn_thumb", self.on_thumb), ("btn_move", self.on_move)):
            self.c(name).Click += handler_fn
        for name in ("cb_p1", "cb_p2", "cb_p3"):
            self.c(name).SelectionChanged += self.on_params_changed
        self.c("cb_folder").SelectionChanged += self.on_folder_changed
        self.c("cb_folder").LostFocus += self.on_folder_changed
        self.c("tb_group").LostFocus += self.on_folder_changed
        self.c("tree").SelectedItemChanged += self.on_tree_selected
        self.c("tree").MouseDoubleClick += self.on_open
        self.c("tree").PreviewMouseLeftButtonDown += self.on_mouse_down
        self.c("tree").PreviewMouseMove += self.on_mouse_move
        self.c("tree").DragOver += self.on_drag_over
        self.c("tree").Drop += self.on_drop
        self._drag_start = None
        self._drag_tag = None

        self._open_ids = self._open_view_ids()
        try:
            self.uiapp.ViewActivated += self.on_view_activated
        except Exception:
            pass
        self.Closed += self.on_closed

        self._loading = False
        self.refresh()   # constructed inside the command -> valid API context

    # ---------------------------------------------------------------- basics
    def c(self, name):
        return self.FindName(name)

    def say(self, text):
        self.c("status").Text = text

    def folder(self):
        return (self.c("cb_folder").Text or "").strip()

    def group(self):
        return (self.c("tb_group").Text or "").strip()

    def params(self):
        return tuple((self.c(n).SelectedItem or "") for n in ("cb_p1", "cb_p2", "cb_p3"))

    def post(self, job, message="Working..."):
        """Queue a job for Revit's API context."""
        self.say(message)
        self.handler.jobs.append(job)
        self.event.Raise()

    def post_later(self, job):
        """Queue a job from inside a running job; it runs at Revit's next idle,
        e.g. after a view switch has really happened."""
        self.handler.jobs.append(job)
        self.event.Raise()

    def zoom_when_open(self, tag, tries=4):
        """Zoom the saved view to its section box once Revit has opened it."""
        def job(uiapp):
            uidoc = self._context(uiapp)
            if uidoc is None:
                return
            v = self._view_of(tag)
            if v is None:
                return
            try:
                done = _zoom_to_section_box(uidoc, v)
            except Exception:
                done = True
            if not done and tries > 1:
                self.zoom_when_open(tag, tries - 1)
        self.post_later(job)

    def _context(self, uiapp):
        """(uidoc, active view) when the project of this window is active, else None."""
        uidoc = uiapp.ActiveUIDocument
        if uidoc is None or not uidoc.Document.Equals(self.doc):
            self.say("Switch back to the project this window was opened from.")
            return None
        self.active = uidoc.ActiveView
        return uidoc

    # ------------------------------------------------------------- settings
    def _reference_view(self):
        """3D view used to read the view parameters and the browser organization.
        The active view when it is a 3D view, otherwise (sheet, schedule, plan...)
        a 3D view that already has the saved level-1 parameter, else any 3D view."""
        if isinstance(self.active, View3D) and not self.active.IsTemplate:
            return self.active
        views = [v for v in FilteredElementCollector(self.doc).OfClass(View3D).ToElements()
                 if not v.IsTemplate]
        saved = _cfg_get(self.cfg, "sb_p1", "")
        folder = _cfg_get(self.cfg, "sb_folder", "")
        if saved:
            for v in views:          # best: a view already filed in the saved folder
                if folder and _pval(v, saved) == folder:
                    return v
            for v in views:
                if v.LookupParameter(saved) is not None:
                    return v
        return views[0] if views else self.active

    def _init_params(self):
        self.ref_view = self._reference_view()
        ref = self.ref_view
        names = _string_params(ref) if ref is not None else []
        detected = _browser_params(self.doc, ref) if ref is not None else []
        for level, cname in enumerate(("cb_p1", "cb_p2", "cb_p3")):
            cb = self.c(cname)
            for n in names:
                cb.Items.Add(n)
            saved = _cfg_get(self.cfg, "sb_p%d" % (level + 1), "")
            choice = saved if saved in names else ""
            if not choice and level < len(detected) and detected[level] in names:
                choice = detected[level]
            if not choice:
                for n in names:
                    if KEYWORDS[level] in n.lower():
                        choice = n
                        break
            if choice:
                cb.SelectedItem = choice

    def _init_folder(self):
        p1 = self.params()[0]
        values = set()
        if p1:
            for v in _all_views(self.doc):
                val = _pval(v, p1)
                if val:
                    values.add(val)
        cb = self.c("cb_folder")
        for val in sorted(values, key=_natural):
            cb.Items.Add(val)
        current = ""
        if p1 and isinstance(self.active, View3D):
            current = _pval(self.active, p1) or ""
        saved = _cfg_get(self.cfg, "sb_folder", "") or ""
        if not current and not saved and p1 and self.ref_view is not None:
            saved = _pval(self.ref_view, p1) or ""
        cb.Text = current or saved

    # ---------------------------------------------------------- zone storage
    def _zone_key(self):
        return u"{}||{}||{}".format(self.doc_uid, self.folder(), self.group())

    def _saved_zones(self):
        data = _load_json(_cfg_get(self.cfg, "sb_zones", ""), {})
        return list(data.get(self._zone_key(), []))

    def _store_zones(self, zones):
        data = _load_json(_cfg_get(self.cfg, "sb_zones", ""), {})
        data[self._zone_key()] = sorted(set(z for z in zones if z), key=_natural)
        _cfg_set(self.cfg, "sb_zones", json.dumps(data))

    # ------------------------------------------------- tree (API context only)
    def _views_by_zone(self):
        p1, p2, p3 = self.params()
        folder, group = self.folder(), self.group()
        zones = {}
        if not p1 or not p2 or not folder:
            return zones
        for v in FilteredElementCollector(self.doc).OfClass(View3D).ToElements():
            if v.IsTemplate:
                continue
            if _pval(v, p1) != folder or _pval(v, p2) != group:
                continue
            z = (_pval(v, p3) or "") if p3 else ""
            zones.setdefault(z, []).append(v)
        for z in self._saved_zones():
            zones.setdefault(z, [])
        return zones

    def refresh(self, select=None):
        tree = self.c("tree")
        if self._expanded is None:
            keep_all = True
            self._expanded = set()
        else:
            keep_all = False
            self._expanded = set(str(i.Tag) for i in tree.Items if i.IsExpanded)
        if select is None and tree.SelectedItem is not None:
            select = str(tree.SelectedItem.Tag)
        tree.Items.Clear()
        self._views = {}

        active_id = _id_str(self.active.Id) if self.active is not None else ""
        self.c("lbl_current").Text = u"Current view: {}".format(
            self.active.Name if self.active is not None else "-")

        p1, p2, p3 = self.params()
        if not p1 or not p2:
            self.say("Choose the browser parameters for level 1 and level 2 first.")
            return
        if not self.folder():
            self.say("Choose or type a level-1 folder, e.g. 'C. Working - Vincent'.")
            return

        zones = self._views_by_zone()
        if not zones:
            self.say("No saved section boxes yet. Create a section box in a 3D view, "
                     "click New Zone, then Save Current SB.")
        else:
            self.say("Ready.")
        for z in sorted(zones, key=lambda k: (k == "", _natural(k))):
            views = sorted(zones[z], key=lambda v: _natural(v.Name))
            node = TreeViewItem()
            node.Header = u"{}  ({})".format(z or NO_ZONE, len(views))
            node.Tag = u"zone|" + z
            node.IsExpanded = keep_all or (node.Tag in self._expanded)
            for v in views:
                leaf = TreeViewItem()
                leaf.Tag = u"view|" + _id_str(v.Id)
                leaf.Header = v.Name
                if _id_str(v.Id) == active_id:
                    leaf.FontWeight = FontWeights.Bold
                    leaf.Header = v.Name + u"   (current view)"
                self._views[leaf.Tag] = (v.Id, v.Name, v.UniqueId)
                node.Items.Add(leaf)
                if select == leaf.Tag:
                    node.IsExpanded = True
                    leaf.IsSelected = True
            tree.Items.Add(node)
            if select == node.Tag:
                node.IsSelected = True

    # --------------------------------------------------------------- selection
    def selected(self):
        """('zone', name) / ('view', tag, zone) / (None,)"""
        item = self.c("tree").SelectedItem
        if item is None:
            return (None,)
        tag = str(item.Tag)
        if tag.startswith("zone|"):
            return ("zone", tag[5:])
        if tag not in self._views:
            return (None,)
        parent = item.Parent
        zone = str(parent.Tag)[5:] if isinstance(parent, TreeViewItem) else ""
        return ("view", tag, zone)

    def selected_zone(self):
        sel = self.selected()
        if sel[0] == "zone":
            return sel[1]
        if sel[0] == "view":
            return sel[2]
        return None

    def _view_of(self, tag):
        """Element of a saved view (API context only); None if it was deleted."""
        info = self._views.get(tag)
        if info is None:
            return None
        v = self.doc.GetElement(info[0])
        return v if isinstance(v, View3D) else None

    # -------------------------------------------------------------- thumbnail
    def show_thumb(self, tag):
        img, lbl = self.c("img_thumb"), self.c("lbl_thumb")
        info = self._views.get(tag)
        if info is None:
            img.Source = None
            lbl.Text = "Select a saved view"
            return
        path = _thumb_path(self.doc_uid, info[2])
        if not os.path.exists(path):
            path = _recover_thumb(self.doc_uid, info[2])
        if path:
            try:
                img.Source = _bitmap(path)
                lbl.Text = ""
                return
            except Exception:
                pass
        # No automatic export: thumbnails are only (re)created on Save /
        # Update / Refresh Thumbnail, so browsing the list stays instant.
        img.Source = None
        lbl.Text = "No thumbnail yet\nClick Refresh Thumbnail to create it"

    def _job_thumb(self, uiapp, tag):
        if self._context(uiapp) is None:
            return
        v = self._view_of(tag)
        if v is None:
            self.refresh()
            return
        path = _make_thumb(uiapp, self.doc, v, self.doc_uid)
        sel = self.selected()
        if sel[0] == "view" and sel[1] == tag:
            if path:
                self.c("img_thumb").Source = _bitmap(path)
                self.c("lbl_thumb").Text = ""
            else:
                self.c("lbl_thumb").Text = "Thumbnail not available"
        self.say("Ready.")

    # -------------------------------------------------------------- naming
    def _names(self):
        return set(v.Name for v in _all_views(self.doc))

    def _unique(self, base):
        names = self._names()
        if base not in names:
            return base
        k = 2
        while u"{} ({})".format(base, k) in names:
            k += 1
        return u"{} ({})".format(base, k)

    def _suggest(self, zone):
        prefix = u"SB - {} - ".format(zone) if zone else u"SB - "
        used = set(info[1] for info in self._views.values())
        k = 1
        while u"{}{:02d}".format(prefix, k) in used:
            k += 1
        return u"{}{:02d}".format(prefix, k)

    # --------------------------------------------------------- transactions
    def _run(self, name, work):
        t = Transaction(self.doc, "Vsgn-Utility - " + name)
        t.Start()
        try:
            result = work()
            t.Commit()
            return True, result
        except Exception as ex:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            self.say(u"{} failed: {}".format(name, ex))
            return False, None

    def _active_3d_with_box(self):
        v = self.active
        if not isinstance(v, View3D) or v.IsTemplate:
            self.say("Activate a 3D view with a section box first.")
            return None
        if not v.IsSectionBoxActive:
            self.say("Turn on the section box of the active 3D view first.")
            return None
        return v

    # ------------------------------------------------------- Revit events
    def _open_view_ids(self):
        try:
            uidoc = self.uiapp.ActiveUIDocument
            if uidoc is None or not uidoc.Document.Equals(self.doc):
                return set()
            return set(_id_str(uv.ViewId) for uv in uidoc.GetOpenUIViews())
        except Exception:
            return set()

    def _restore_saved(self, view):
        """Put a saved view back to its stored state (API context, own transaction).
        Returns True when something was restored."""
        st = _read_snapshot(view)
        if st is None:
            return False
        try:
            if _same_state(st, _view_state(view)):
                return False
        except Exception:
            pass
        ok, _ = self._run("Restore Saved Section Box", lambda: _apply_state(view, st))
        return ok

    def _job_restore(self, uiapp, view_id):
        if self._context(uiapp) is None:
            return
        v = self.doc.GetElement(view_id)
        if isinstance(v, View3D) and self._restore_saved(v):
            self.say(u"'{}' re-opened: section box restored to its saved state.".format(v.Name))

    def on_view_activated(self, sender, args):
        try:
            if args.Document is None or not args.Document.Equals(self.doc):
                return
            self.active = args.CurrentActiveView
            was_open = self._open_ids
            self._open_ids = self._open_view_ids()
            cur = self.active
            if (isinstance(cur, View3D) and not cur.IsTemplate
                    and _id_str(cur.Id) not in was_open):
                # The view was just (re)opened, not only switched to: un-saved
                # section box changes from last time are dropped.
                vid = cur.Id
                self.post_later(lambda ua: self._job_restore(ua, vid))
            self.refresh()
        except Exception:
            pass

    def on_closed(self, sender, args):
        global _WINDOW
        try:
            self.uiapp.ViewActivated -= self.on_view_activated
        except Exception:
            pass
        try:
            self.event.Dispose()
        except Exception:
            pass
        _WINDOW = None

    # ---------------------------------------------------------- UI events
    def on_refresh(self, sender, args):
        def job(uiapp):
            if self._context(uiapp) is not None:
                self.refresh()
        self.post(job)

    def on_params_changed(self, sender, args):
        if self._loading:
            return
        for level, value in enumerate(self.params()):
            _cfg_set(self.cfg, "sb_p%d" % (level + 1), value)
        self.on_refresh(sender, args)

    def on_folder_changed(self, sender, args):
        if self._loading:
            return
        cb = self.c("cb_folder")
        if sender is cb and cb.SelectedItem is not None:
            cb.Text = str(cb.SelectedItem)   # SelectionChanged fires before Text updates
        _cfg_set(self.cfg, "sb_folder", self.folder())
        _cfg_set(self.cfg, "sb_group", self.group())
        self._expanded = None
        self.on_refresh(sender, args)

    def on_tree_selected(self, sender, args):
        sel = self.selected()
        if sel[0] == "view":
            self.c("tb_name").Text = self._views[sel[1]][1]
            self.show_thumb(sel[1])
        elif sel[0] == "zone":
            self.c("tb_name").Text = self._suggest(sel[1])
            self.show_thumb(None)
            self.say(u"Zone '{}': Save Current SB adds the active section box here."
                     .format(sel[1] or NO_ZONE))

    def on_thumb(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            self.say("Select a saved view first.")
            return
        tag = sel[1]
        self.c("lbl_thumb").Text = "Creating thumbnail..."
        self.post(lambda uiapp: self._job_thumb(uiapp, tag), "Creating thumbnail...")

    def on_zone_new(self, sender, args):
        count = len([i for i in self.c("tree").Items])
        name = forms.ask_for_string(prompt="New zone name:", title=TITLE,
                                    default="Zone {}".format(count + 1))
        if not name or not name.strip():
            return
        name = name.strip()
        self._store_zones(self._saved_zones() + [name])

        def job(uiapp):
            if self._context(uiapp) is None:
                return
            self.refresh(select=u"zone|" + name)
            self.c("tb_name").Text = self._suggest(name)
            self.say(u"Zone '{}' created. Click Save Current SB to add the active section box."
                     .format(name))
        self.post(job)

    def on_zone_rename(self, sender, args):
        zone = self.selected_zone()
        if not zone:
            self.say("Select a zone (not '(No zone)') to rename.")
            return
        new = forms.ask_for_string(prompt="Rename zone:", title=TITLE, default=zone)
        if not new or not new.strip() or new.strip() == zone:
            return
        new = new.strip()
        p3 = self.params()[2]

        def job(uiapp):
            if self._context(uiapp) is None:
                return
            views = self._views_by_zone().get(zone, [])
            if views and not p3:
                self.say("Choose the level-3 (zone) parameter first.")
                return

            def work():
                for v in views:
                    _pset(v, p3, new)
            ok, _ = self._run("Rename Zone", work)
            if ok:
                self._store_zones([z for z in self._saved_zones() if z != zone] + [new])
                self.refresh(select=u"zone|" + new)
                self.say(u"Zone renamed to '{}'.".format(new))
        self.post(job)

    def on_zone_delete(self, sender, args):
        zone = self.selected_zone()
        if zone is None:
            self.say("Select a zone to delete.")
            return
        count = sum(1 for info_tag in self._views
                    if self._zone_of_tag(info_tag) == zone)
        if count and not forms.alert(
                u"Delete zone '{}' and its {} 3D view(s)?".format(zone or NO_ZONE, count),
                title=TITLE, yes=True, no=True):
            return

        def job(uiapp):
            if self._context(uiapp) is None:
                return
            views = self._views_by_zone().get(zone, [])
            if self.active is not None and any(
                    _id_str(v.Id) == _id_str(self.active.Id) for v in views):
                self.say("This zone contains the active view. Open another view first.")
                return
            if views:
                ids = [v.Id for v in views]
                uids = [v.UniqueId for v in views]

                def work():
                    for i in ids:
                        self.doc.Delete(i)
                ok, _ = self._run("Delete Zone", work)
                if not ok:
                    return
                for u in uids:
                    self._remove_thumb(u)
            self._store_zones([z for z in self._saved_zones() if z != zone])
            self.refresh()
            self.show_thumb(None)
            self.say(u"Zone '{}' deleted.".format(zone or NO_ZONE))
        self.post(job)

    def _zone_of_tag(self, tag):
        for node in self.c("tree").Items:
            for leaf in node.Items:
                if str(leaf.Tag) == tag:
                    return str(node.Tag)[5:]
        return None

    def _remove_thumb(self, uid):
        try:
            path = _thumb_path(self.doc_uid, uid)
            if os.path.exists(path):
                os.remove(path)
        except Exception:
            pass

    def _zone_names(self):
        return [str(n.Tag)[5:] for n in self.c("tree").Items]

    def move_to_zone(self, tag, zone):
        """Set the zone parameter of a saved view (queued in API context)."""
        name = self._views[tag][1]

        def job(uiapp):
            if self._context(uiapp) is None:
                return
            p3 = self.params()[2]
            if not p3:
                self.say("Choose the level-3 (zone) parameter first.")
                return
            v = self._view_of(tag)
            if v is None:
                self.refresh()
                return

            def work():
                _pset(v, p3, zone)
            ok, _ = self._run("Move to Zone", work)
            if ok:
                if zone:
                    self._store_zones(self._saved_zones() + [zone])
                old = self._zone_of_tag(tag)
                if old:
                    self._store_zones(self._saved_zones() + [old])  # keep the old zone
                self.refresh(select=tag)
                self.say(u"Moved '{}' to {}.".format(name, zone or NO_ZONE))
        self.post(job, "Moving...")

    def on_move(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            self.say("Select a saved view first (or drag it onto a zone).")
            return
        tag, current = sel[1], sel[2]
        options = [z for z in self._zone_names() if z and z != current]
        if current:
            options.append(NO_ZONE)
        if not options:
            self.say("Create another zone first (New Zone).")
            return
        choice = forms.CommandSwitchWindow.show(
            options, message=u"Move '{}' to zone:".format(self._views[tag][1]))
        if not choice:
            return
        self.move_to_zone(tag, "" if choice == NO_ZONE else choice)

    def on_mouse_down(self, sender, args):
        item = _item_from(args.OriginalSource)
        if item is not None and str(item.Tag) in self._views:
            self._drag_start = args.GetPosition(self.c("tree"))
            self._drag_tag = str(item.Tag)
        else:
            self._drag_start = None
            self._drag_tag = None

    def on_mouse_move(self, sender, args):
        if self._drag_tag is None or args.LeftButton != MouseButtonState.Pressed:
            return
        pos = args.GetPosition(self.c("tree"))
        if (abs(pos.X - self._drag_start.X) < SystemParameters.MinimumHorizontalDragDistance and
                abs(pos.Y - self._drag_start.Y) < SystemParameters.MinimumVerticalDragDistance):
            return
        tag, self._drag_tag = self._drag_tag, None
        DragDrop.DoDragDrop(self.c("tree"), DRAG_PREFIX + tag, DragDropEffects.Move)

    def _drop_zone(self, args):
        """Zone under the mouse (zone row or one of its views), or None."""
        item = _item_from(args.OriginalSource)
        if item is None:
            return None
        tag = str(item.Tag)
        if tag.startswith("zone|"):
            return tag[5:]
        parent = item.Parent
        return str(parent.Tag)[5:] if isinstance(parent, TreeViewItem) else None

    def _drag_data(self, args):
        try:
            if args.Data.GetDataPresent(DataFormats.StringFormat):
                text = str(args.Data.GetData(DataFormats.StringFormat))
                if text.startswith(DRAG_PREFIX):
                    return text[len(DRAG_PREFIX):]
        except Exception:
            pass
        return None

    def on_drag_over(self, sender, args):
        tag = self._drag_data(args)
        zone = self._drop_zone(args)
        ok = tag in self._views and zone is not None and zone != self._zone_of_tag(tag)
        args.Effects = DragDropEffects.Move if ok else NO_DROP
        args.Handled = True

    def on_drop(self, sender, args):
        tag = self._drag_data(args)
        zone = self._drop_zone(args)
        args.Handled = True
        if tag not in self._views or zone is None or zone == self._zone_of_tag(tag):
            return
        self.move_to_zone(tag, zone)

    def on_save(self, sender, args):
        zone = self.selected_zone() or ""
        typed = (self.c("tb_name").Text or "").strip()
        sel = self.selected()
        if sel[0] == "view" and typed == self._views[sel[1]][1]:
            typed = ""   # name of the selected saved view -> make a new name

        def job(uiapp):
            if self._context(uiapp) is None:
                return
            src = self._active_3d_with_box()
            if src is None:
                return
            p1, p2, p3 = self.params()
            folder, group = self.folder(), self.group()
            if not p1 or not p2 or not folder:
                self.say("Choose the folder and the browser parameters first.")
                return
            if zone and not p3:
                self.say("Choose the level-3 (zone) parameter first.")
                return
            try:
                if not src.CanViewBeDuplicated(ViewDuplicateOption.Duplicate):
                    self.say("The active view cannot be duplicated.")
                    return
            except Exception:
                pass
            name = self._unique(typed or self._suggest(zone))
            warnings = []

            def work():
                nv = self.doc.GetElement(src.Duplicate(ViewDuplicateOption.Duplicate))
                nv.Name = name
                for pname, value in ((p1, folder), (p2, group), (p3, zone)):
                    if not pname:
                        continue
                    try:
                        _pset(nv, pname, value)
                    except Exception as ex:
                        warnings.append(str(ex))
                nv.SetSectionBox(src.GetSectionBox())
                nv.IsSectionBoxActive = True
                _write_snapshot(nv)
                return nv
            ok, nv = self._run("Save Section Box", work)
            if not ok:
                return
            if zone:
                self._store_zones(self._saved_zones() + [zone])
            _make_thumb(uiapp, self.doc, nv, self.doc_uid)
            self.refresh(select=u"view|" + _id_str(nv.Id))
            self.show_thumb(u"view|" + _id_str(nv.Id))
            msg = u"Saved '{}' in {}.".format(name, zone or NO_ZONE)
            if warnings:
                msg += u" Warning: " + "; ".join(warnings)
            self.say(msg)
        self.post(job, "Saving...")

    def on_apply(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            self.say("Select a saved view first.")
            return
        tag = sel[1]

        def job(uiapp):
            if self._context(uiapp) is None:
                return
            v = self.active
            if not isinstance(v, View3D) or v.IsTemplate:
                self.say("The active view must be a 3D view.")
                return
            stored = self._view_of(tag)
            if stored is None:
                self.refresh()
                self.say("The saved view no longer exists.")
                return

            def work():
                v.SetSectionBox(stored.GetSectionBox())
                v.IsSectionBoxActive = True
            ok, _ = self._run("Apply Section Box", work)
            if ok:
                try:
                    _zoom_to_section_box(uiapp.ActiveUIDocument, v)
                except Exception:
                    pass
                self.say(u"Section box of '{}' applied to '{}'.".format(stored.Name, v.Name))
        self.post(job)

    def on_open(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            if sender is not self.c("tree"):
                self.say("Select a saved view first.")
            return
        tag = sel[1]

        def job(uiapp):
            uidoc = self._context(uiapp)
            if uidoc is None:
                return
            v = self._view_of(tag)
            if v is None:
                self.refresh()
                self.say("The saved view no longer exists.")
                return
            self._restore_saved(v)     # back to the state saved in SB Manager
            if self.active is None or _id_str(self.active.Id) != _id_str(v.Id):
                uidoc.ActiveView = v   # ViewActivated refreshes the tree
            self.zoom_when_open(tag)
            self.say(u"Opened '{}'.".format(v.Name))
        self.post(job, "Opening...")

    def on_duplicate(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            self.say("Select a saved view to duplicate.")
            return
        tag = sel[1]
        src_name = self._views[tag][1]
        typed = (self.c("tb_name").Text or "").strip()
        if typed == src_name:
            typed = ""

        def job(uiapp):
            if self._context(uiapp) is None:
                return
            src = self._view_of(tag)
            if src is None:
                self.refresh()
                return
            try:
                if not src.CanViewBeDuplicated(ViewDuplicateOption.WithDetailing):
                    self.say("This view cannot be duplicated with detailing.")
                    return
            except Exception:
                pass
            p1, p2, p3 = self.params()
            values = [(pn, _pval(src, pn)) for pn in (p1, p2, p3) if pn]
            names = self._names()
            if typed:
                name = self._unique(typed)
            else:
                k = 1
                while u"{} Copy {}".format(src.Name, k) in names:
                    k += 1
                name = u"{} Copy {}".format(src.Name, k)

            def work():
                nv = self.doc.GetElement(src.Duplicate(ViewDuplicateOption.WithDetailing))
                nv.Name = name
                for pname, value in values:
                    try:
                        if value is not None:
                            _pset(nv, pname, value)
                    except Exception:
                        pass
                nv.SetSectionBox(src.GetSectionBox())
                nv.IsSectionBoxActive = src.IsSectionBoxActive
                try:
                    _write_snapshot(nv)
                except Exception:
                    pass
                return nv
            ok, nv = self._run("Duplicate View", work)
            if not ok:
                return
            try:   # same section box -> reuse the thumbnail
                old = _thumb_path(self.doc_uid, src.UniqueId)
                if os.path.exists(old):
                    shutil.copyfile(old, _thumb_path(self.doc_uid, nv.UniqueId))
            except Exception:
                pass
            new_tag = u"view|" + _id_str(nv.Id)
            self.refresh(select=new_tag)
            self.show_thumb(new_tag)
            self.say(u"Duplicated '{}' as '{}' (with detailing).".format(src.Name, name))
        self.post(job, "Duplicating...")

    def on_update(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            self.say("Select the saved view to update.")
            return
        tag = sel[1]
        name = self._views[tag][1]
        if not forms.alert(u"Save the section box of the active 3D view as the new saved "
                           u"state of '{}'?".format(name), title=TITLE, yes=True, no=True):
            return

        def job(uiapp):
            if self._context(uiapp) is None:
                return
            src = self._active_3d_with_box()
            if src is None:
                return
            target = self._view_of(tag)
            if target is None:
                self.refresh()
                self.say("The saved view no longer exists.")
                return
            same = _id_str(target.Id) == _id_str(src.Id)

            def work():
                if not same:
                    target.SetSectionBox(src.GetSectionBox())
                    target.IsSectionBoxActive = True
                    try:
                        if not target.IsLocked:
                            target.SetOrientation(src.GetOrientation())
                    except Exception:
                        pass
                _write_snapshot(target)   # this is now the saved state
            ok, _ = self._run("Update Section Box", work)
            if not ok:
                return
            _make_thumb(uiapp, self.doc, target, self.doc_uid)
            self.show_thumb(tag)
            self.say(u"'{}' updated - its current section box is now the saved state."
                     .format(target.Name))
        self.post(job, "Updating...")

    def on_rename(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            self.say("Select a saved view, type the new name, then click Rename View.")
            return
        tag = sel[1]
        new = (self.c("tb_name").Text or "").strip()
        if not new or new == self._views[tag][1]:
            self.say("Type a new name in 'View name' first.")
            return

        def job(uiapp):
            if self._context(uiapp) is None:
                return
            v = self._view_of(tag)
            if v is None:
                self.refresh()
                return
            if new in self._names():
                self.say(u"A view named '{}' already exists.".format(new))
                return

            def work():
                v.Name = new
            ok, _ = self._run("Rename View", work)
            if ok:
                self.refresh(select=tag)
                self.say(u"Renamed to '{}'.".format(new))
        self.post(job)

    def on_delete(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            self.say("Select a saved view to delete.")
            return
        tag, zone = sel[1], sel[2]
        name = self._views[tag][1]
        if not forms.alert(u"Delete the 3D view '{}'?".format(name),
                           title=TITLE, yes=True, no=True):
            return
        self.post(lambda uiapp: self._job_delete(uiapp, tag, zone, name, True), "Deleting...")

    def _fallback_view(self, uidoc, exclude_id):
        """Another view to activate before deleting the active one:
        another open view first, then another saved view, then any 3D view."""
        ex = _id_str(exclude_id)
        for uv in uidoc.GetOpenUIViews():
            if _id_str(uv.ViewId) != ex:
                v = self.doc.GetElement(uv.ViewId)
                if v is not None:
                    return v
        for t in self._views:
            if t != u"view|" + ex:
                v = self._view_of(t)
                if v is not None:
                    return v
        for v in FilteredElementCollector(self.doc).OfClass(View3D).ToElements():
            if not v.IsTemplate and _id_str(v.Id) != ex:
                return v
        return None

    def _job_delete(self, uiapp, tag, zone, name, may_switch):
        uidoc = self._context(uiapp)
        if uidoc is None:
            return
        v = self._view_of(tag)
        if v is None:
            self.refresh()
            self.say(u"'{}' no longer exists.".format(name))
            return
        if self.active is not None and _id_str(v.Id) == _id_str(self.active.Id):
            # Revit cannot delete the active view: switch away, then delete next idle
            other = self._fallback_view(uidoc, v.Id) if may_switch else None
            if other is None:
                self.say("Cannot delete the active view. Open another view first.")
                return
            uidoc.ActiveView = other
            self.say(u"Switching to '{}' before deleting...".format(other.Name))
            self.post_later(lambda ua: self._job_delete(ua, tag, zone, name, False))
            return
        vid, uid = v.Id, v.UniqueId

        def work():
            self.doc.Delete(vid)
        ok, _ = self._run("Delete View", work)
        if ok:
            self._remove_thumb(uid)
            if zone:
                self._store_zones(self._saved_zones() + [zone])  # keep the empty zone
            self.refresh(select=u"zone|" + zone)
            self.show_thumb(None)
            self.say(u"Deleted '{}'.".format(name))


def run():
    global _WINDOW
    doc = revit.doc
    if doc is None or doc.IsFamilyDocument:
        forms.alert("Open a project first.", title=TITLE)
        return
    if _WINDOW is not None:
        try:
            _WINDOW.Activate()
            return
        except Exception:
            _WINDOW = None
    handler = _JobHandler()
    event = ExternalEvent.Create(handler)   # must be created in API context
    _WINDOW = SBManager(HOST_APP.uiapp, handler, event)
    _WINDOW.show(modal=False)
