# -*- coding: utf-8 -*-
"""
vsgnalign_sb.py - SB Manager (section box manager) of the Vsgn-Align extension.
Author: Tu Thanh Nhan

Saves the section box of the active 3D view as a 3D view that is filed in the
Project Browser by the browser-organization parameters:
    level 1 (e.g. OSPL_1 View Folder) = chosen folder, e.g. "C. Working - Vincent"
    level 2 (e.g. OSPL_2 View Group)  = "3D view draft"
    level 3 (e.g. OSPL_3 View Type)   = zone, e.g. "Zone 1"
Saved boxes can be applied back to the working 3D view, opened, updated from the
current section box, renamed or deleted.

Compatible with Revit 2017 - 2026 (IronPython 2.7 and CPython 3 engines).
"""

import json
import re

from Autodesk.Revit.DB import (
    FilteredElementCollector, View, View3D, ViewDuplicateOption, Transaction,
    StorageType,
)

from pyrevit import revit, forms, script

from System.Windows import FontWeights
from System.Windows.Controls import TreeViewItem

__author__ = "Tu Thanh Nhan"

TITLE = "Vsgn-Align - SB Manager"
CONFIG_SECTION = "VsgnAlign"
DEFAULT_GROUP = "3D view draft"
NO_ZONE = "(No zone)"
KEYWORDS = ("view folder", "view group", "view type")   # name fallbacks per level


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
    """Parameter names used by the Project Browser organization for this view
    (level 1, 2, 3...). Empty list when it cannot be read."""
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


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Vsgn-Align - SB Manager" Width="540" Height="680"
        MinWidth="460" MinHeight="520" WindowStartupLocation="CenterScreen"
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
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <Grid Grid.Row="0">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="150"/>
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

    <Expander Grid.Row="1" Header="Browser parameters" Margin="0,4,0,6">
      <Grid Margin="4">
        <Grid.ColumnDefinitions>
          <ColumnDefinition Width="146"/>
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

    <TreeView Grid.Row="2" x:Name="tree" Margin="0,0,0,6"/>

    <Grid Grid.Row="3" Margin="0,0,0,4">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="80"/>
        <ColumnDefinition Width="*"/>
      </Grid.ColumnDefinitions>
      <TextBlock Text="View name:" VerticalAlignment="Center"/>
      <TextBox Grid.Column="1" x:Name="tb_name" Padding="2"/>
    </Grid>

    <GroupBox Grid.Row="4" Header="Zone" Margin="0,2">
      <UniformGrid Columns="3">
        <Button x:Name="btn_zone_new" Content="New Zone"/>
        <Button x:Name="btn_zone_rename" Content="Rename Zone"/>
        <Button x:Name="btn_zone_delete" Content="Delete Zone"/>
      </UniformGrid>
    </GroupBox>

    <GroupBox Grid.Row="5" Header="Section box view" Margin="0,2">
      <UniformGrid Columns="3">
        <Button x:Name="btn_save" Content="Save Current SB" FontWeight="Bold"/>
        <Button x:Name="btn_apply" Content="Apply to Current View"/>
        <Button x:Name="btn_open" Content="Open View"/>
        <Button x:Name="btn_update" Content="Update from Current"/>
        <Button x:Name="btn_rename" Content="Rename View"/>
        <Button x:Name="btn_delete" Content="Delete View"/>
      </UniformGrid>
    </GroupBox>

    <TextBlock Grid.Row="6" x:Name="status" Margin="2,6,2,0" TextWrapping="Wrap"
               Foreground="#FF505050"/>
  </Grid>
</Window>
"""


class SBManager(forms.WPFWindow):
    def __init__(self):
        forms.WPFWindow.__init__(self, XAML, literal_string=True)
        self.doc = revit.doc
        self.active = self.doc.ActiveView
        self.cfg = script.get_config(CONFIG_SECTION)
        self.open_view = None
        self._views = {}        # tag -> view
        self._expanded = None   # zone names expanded before a refresh
        self._loading = True

        self._init_params()
        self._init_folder()
        self.c("tb_group").Text = _cfg_get(self.cfg, "sb_group", DEFAULT_GROUP) or DEFAULT_GROUP

        for name, handler in (
                ("btn_zone_new", self.on_zone_new), ("btn_zone_rename", self.on_zone_rename),
                ("btn_zone_delete", self.on_zone_delete), ("btn_save", self.on_save),
                ("btn_apply", self.on_apply), ("btn_open", self.on_open),
                ("btn_update", self.on_update), ("btn_rename", self.on_rename),
                ("btn_delete", self.on_delete)):
            self.c(name).Click += handler
        for name in ("cb_p1", "cb_p2", "cb_p3"):
            self.c(name).SelectionChanged += self.on_params_changed
        self.c("cb_folder").SelectionChanged += self.on_folder_changed
        self.c("cb_folder").LostFocus += self.on_folder_changed
        self.c("tb_group").LostFocus += self.on_folder_changed
        self.c("tree").SelectedItemChanged += self.on_tree_selected
        self.c("tree").MouseDoubleClick += self.on_open

        self._loading = False
        self.refresh()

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

    def _init_params(self):
        names = _string_params(self.active) if self.active is not None else []
        detected = _browser_params(self.doc, self.active) if self.active is not None else []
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
        current = _pval(self.active, p1) if (p1 and self.active is not None) else ""
        cb.Text = current or _cfg_get(self.cfg, "sb_folder", "") or ""

    # ---------------------------------------------------------- zone storage
    def _zone_key(self):
        try:
            doc_id = self.doc.ProjectInformation.UniqueId
        except Exception:
            doc_id = self.doc.Title
        return "{}||{}||{}".format(doc_id, self.folder(), self.group())

    def _saved_zones(self):
        data = _load_json(_cfg_get(self.cfg, "sb_zones", ""), {})
        return list(data.get(self._zone_key(), []))

    def _store_zones(self, zones):
        data = _load_json(_cfg_get(self.cfg, "sb_zones", ""), {})
        data[self._zone_key()] = sorted(set(z for z in zones if z), key=_natural)
        _cfg_set(self.cfg, "sb_zones", json.dumps(data))

    # ----------------------------------------------------------------- tree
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
            self._expanded = set()
            keep_all = True
        else:
            keep_all = False
            self._expanded = set()
            for item in tree.Items:
                if item.IsExpanded:
                    self._expanded.add(str(item.Tag))
        tree.Items.Clear()
        self._views = {}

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
        for z in sorted(zones, key=lambda k: (k == "", _natural(k))):
            views = sorted(zones[z], key=lambda v: _natural(v.Name))
            node = TreeViewItem()
            node.Header = u"{}  ({})".format(z or NO_ZONE, len(views))
            node.Tag = u"zone|" + z
            node.IsExpanded = keep_all or (node.Tag in self._expanded) or (select == node.Tag)
            for v in views:
                leaf = TreeViewItem()
                leaf.Header = v.Name
                leaf.Tag = u"view|" + _id_str(v.Id)
                if self.active is not None and _id_str(v.Id) == _id_str(self.active.Id):
                    leaf.FontWeight = FontWeights.Bold
                    leaf.Header = v.Name + u"   (current view)"
                self._views[leaf.Tag] = v
                node.Items.Add(leaf)
                if select == leaf.Tag:
                    node.IsExpanded = True
                    leaf.IsSelected = True
            tree.Items.Add(node)
            if select == node.Tag:
                node.IsSelected = True

    def selected(self):
        """('zone', name) / ('view', view, zone) / (None,)"""
        item = self.c("tree").SelectedItem
        if item is None:
            return (None,)
        tag = str(item.Tag)
        if tag.startswith("zone|"):
            return ("zone", tag[5:])
        view = self._views.get(tag)
        if view is None:
            return (None,)
        zone = str(item.Parent.Tag)[5:] if item.Parent is not None else ""
        return ("view", view, zone)

    def selected_zone(self):
        sel = self.selected()
        if sel[0] == "zone":
            return sel[1]
        if sel[0] == "view":
            return sel[2]
        return None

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
        names = self._names()
        k = 1
        while u"{}{:02d}".format(prefix, k) in names:
            k += 1
        return u"{}{:02d}".format(prefix, k)

    # ---------------------------------------------------------- transactions
    def _run(self, name, work):
        t = Transaction(self.doc, "Vsgn-Align - " + name)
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
            self.say("Open a 3D view with a section box first (the window works on the active view).")
            return None
        if not v.IsSectionBoxActive:
            self.say("Turn on the section box of the active 3D view first.")
            return None
        return v

    # --------------------------------------------------------------- events
    def on_params_changed(self, sender, args):
        if self._loading:
            return
        for level, value in enumerate(self.params()):
            _cfg_set(self.cfg, "sb_p%d" % (level + 1), value)
        self.refresh()

    def on_folder_changed(self, sender, args):
        if self._loading:
            return
        # SelectionChanged fires before Text is updated
        cb = self.c("cb_folder")
        if sender is cb and cb.SelectedItem is not None:
            cb.Text = str(cb.SelectedItem)
        _cfg_set(self.cfg, "sb_folder", self.folder())
        _cfg_set(self.cfg, "sb_group", self.group())
        self._expanded = None
        self.refresh()

    def on_tree_selected(self, sender, args):
        sel = self.selected()
        if sel[0] == "view":
            self.c("tb_name").Text = sel[1].Name
            self.say(u"Selected view: {}".format(sel[1].Name))
        elif sel[0] == "zone":
            self.c("tb_name").Text = self._suggest(sel[1])
            self.say(u"Zone '{}': Save Current SB adds the active section box here."
                     .format(sel[1] or NO_ZONE))

    def on_zone_new(self, sender, args):
        name = forms.ask_for_string(prompt="New zone name:", title=TITLE,
                                    default="Zone {}".format(len(self._views_by_zone()) + 1))
        if not name or not name.strip():
            return
        name = name.strip()
        zones = self._saved_zones()
        zones.append(name)
        self._store_zones(zones)
        self.refresh(select=u"zone|" + name)
        self.c("tb_name").Text = self._suggest(name)
        self.say(u"Zone '{}' created. Click Save Current SB to add the active section box."
                 .format(name))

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
        views = self._views_by_zone().get(zone, [])
        if views and not p3:
            self.say("Choose the level-3 (zone) parameter first.")
            return

        def work():
            for v in views:
                _pset(v, p3, new)
        ok, _ = self._run("Rename Zone", work)
        if ok:
            zones = [z for z in self._saved_zones() if z != zone] + [new]
            self._store_zones(zones)
            self.refresh(select=u"zone|" + new)
            self.say(u"Zone renamed to '{}'.".format(new))

    def on_zone_delete(self, sender, args):
        zone = self.selected_zone()
        if zone is None:
            self.say("Select a zone to delete.")
            return
        views = self._views_by_zone().get(zone, [])
        if views:
            if self.active is not None and any(_id_str(v.Id) == _id_str(self.active.Id) for v in views):
                self.say("This zone contains the active view. Open another view first.")
                return
            if not forms.alert(u"Delete zone '{}' and its {} 3D view(s)?".format(zone or NO_ZONE, len(views)),
                               title=TITLE, yes=True, no=True):
                return
            ids = [v.Id for v in views]

            def work():
                for i in ids:
                    self.doc.Delete(i)
            ok, _ = self._run("Delete Zone", work)
            if not ok:
                return
        self._store_zones([z for z in self._saved_zones() if z != zone])
        self.refresh()
        self.say(u"Zone '{}' deleted.".format(zone or NO_ZONE))

    def on_save(self, sender, args):
        src = self._active_3d_with_box()
        if src is None:
            return
        p1, p2, p3 = self.params()
        folder, group = self.folder(), self.group()
        if not p1 or not p2 or not folder:
            self.say("Choose the folder and the browser parameters first.")
            return
        zone = self.selected_zone() or ""
        if zone and not p3:
            self.say("Choose the level-3 (zone) parameter first.")
            return
        try:
            if not src.CanViewBeDuplicated(ViewDuplicateOption.Duplicate):
                self.say("The active view cannot be duplicated.")
                return
        except Exception:
            pass
        name = self._unique((self.c("tb_name").Text or "").strip() or self._suggest(zone))
        warnings = []

        def work():
            new_id = src.Duplicate(ViewDuplicateOption.Duplicate)
            nv = self.doc.GetElement(new_id)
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
            return nv
        ok, nv = self._run("Save Section Box", work)
        if not ok:
            return
        if zone:
            self._store_zones(self._saved_zones() + [zone])
        self.refresh(select=u"view|" + _id_str(nv.Id))
        msg = u"Saved '{}' in {}.".format(name, zone or NO_ZONE)
        if warnings:
            msg += u" Warning: " + "; ".join(warnings)
        self.say(msg)

    def on_apply(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            self.say("Select a saved view first.")
            return
        v = self.active
        if not isinstance(v, View3D) or v.IsTemplate:
            self.say("The active view must be a 3D view.")
            return
        stored = sel[1]

        def work():
            v.SetSectionBox(stored.GetSectionBox())
            v.IsSectionBoxActive = True
        ok, _ = self._run("Apply Section Box", work)
        if ok:
            self.say(u"Section box of '{}' applied to the active view '{}'."
                     .format(stored.Name, v.Name))

    def on_open(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            if sender is not self.c("tree"):
                self.say("Select a saved view first.")
            return
        self.open_view = sel[1]
        self.Close()

    def on_update(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            self.say("Select the saved view to update.")
            return
        src = self._active_3d_with_box()
        if src is None:
            return
        target = sel[1]
        if _id_str(target.Id) == _id_str(src.Id):
            self.say("The selected view is the active view - nothing to update.")
            return
        if not forms.alert(u"Replace the section box of '{}' with the section box of the "
                           u"active view '{}'?".format(target.Name, src.Name),
                           title=TITLE, yes=True, no=True):
            return

        def work():
            target.SetSectionBox(src.GetSectionBox())
            target.IsSectionBoxActive = True
            try:
                if not target.IsLocked:
                    target.SetOrientation(src.GetOrientation())
            except Exception:
                pass
        ok, _ = self._run("Update Section Box", work)
        if ok:
            self.say(u"'{}' updated from the active view.".format(target.Name))

    def on_rename(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            self.say("Select a saved view, type the new name, then click Rename View.")
            return
        v = sel[1]
        new = (self.c("tb_name").Text or "").strip()
        if not new or new == v.Name:
            self.say("Type a new name in 'View name' first.")
            return
        if new in self._names():
            self.say(u"A view named '{}' already exists.".format(new))
            return

        def work():
            v.Name = new
        ok, _ = self._run("Rename View", work)
        if ok:
            self.refresh(select=u"view|" + _id_str(v.Id))
            self.say(u"Renamed to '{}'.".format(new))

    def on_delete(self, sender, args):
        sel = self.selected()
        if sel[0] != "view":
            self.say("Select a saved view to delete.")
            return
        v, zone = sel[1], sel[2]
        if self.active is not None and _id_str(v.Id) == _id_str(self.active.Id):
            self.say("Cannot delete the active view. Open another view first.")
            return
        if not forms.alert(u"Delete the 3D view '{}'?".format(v.Name),
                           title=TITLE, yes=True, no=True):
            return
        name, vid = v.Name, v.Id

        def work():
            self.doc.Delete(vid)
        ok, _ = self._run("Delete View", work)
        if ok:
            if zone:
                self._store_zones(self._saved_zones() + [zone])  # keep the empty zone
            self.refresh(select=u"zone|" + zone)
            self.say(u"Deleted '{}'.".format(name))


def run():
    doc = revit.doc
    if doc is None or doc.IsFamilyDocument:
        forms.alert("Open a project first.", title=TITLE)
        return
    win = SBManager()
    win.ShowDialog()
    if win.open_view is not None:
        try:
            revit.uidoc.ActiveView = win.open_view
        except Exception:
            try:
                revit.uidoc.RequestViewChange(win.open_view)
            except Exception as ex:
                forms.alert(u"Could not open the view:\n{}".format(ex), title=TITLE)
