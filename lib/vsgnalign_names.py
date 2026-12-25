# -*- coding: utf-8 -*-
"""
vsgnalign_names.py - Name Manager of the Vsgn-Utility extension.
Author: Tu Thanh Nhan

Review and batch-rename, in one modeless window:
    Views           View Name, Title on Sheet
    View Templates  Name
    Sheets          Sheet Number, Sheet Name
    Families        Family Name (loadable and in-place families)
    Types           Type Name (family types and system types, e.g. wall types)

Edits are staged in the grid (find & replace, prefix, suffix, letter case or
typing in the "New" cell), checked before anything is written (empty names,
characters Revit refuses, names that would clash), then applied in ONE
transaction, so a single Ctrl+Z in Revit undoes the whole rename.

Every action that reads or changes the model runs through an ExternalEvent.
Compatible with Revit 2017 - 2026 (IronPython 2.7 and CPython 3 engines).
"""

import re

import clr
try:
    clr.AddReference("System.Data")
except Exception:
    pass

from Autodesk.Revit.DB import (
    FilteredElementCollector, View, ViewSheet, ViewType, ViewSchedule, Family,
    Element, ElementType, BuiltInParameter, Transaction, ElementId,
)
from Autodesk.Revit.UI import IExternalEventHandler, ExternalEvent

from pyrevit import HOST_APP, revit, forms, script

from System import String, Boolean
from System.Data import DataTable
from System.Collections.Generic import List

__author__ = "Tu Thanh Nhan"

TITLE = "Vsgn-Utility - Name Manager"
CONFIG_SECTION = "VsgnAlign"

# Revit refuses these characters in element names, sheet numbers and sheet names
# (BuiltInFailures.GeneralFailures.CharactersNotAllowed).
BAD_CHARS = u"\\:{}[]|;<>?`~"

# object kind -> list of (field key, field label)
KINDS = [
    ("views", u"Views", [("view_name", u"View Name"), ("title", u"Title on Sheet")]),
    ("templates", u"View Templates", [("tpl_name", u"Name")]),
    ("sheets", u"Sheets", [("sheet_number", u"Sheet Number"), ("sheet_name", u"Sheet Name")]),
    ("families", u"Families", [("family_name", u"Family Name")]),
    ("types", u"Types", [("type_name", u"Type Name")]),
]
ALL = u"(All)"
SKIP_VIEW_TYPES = ("ProjectBrowser", "SystemBrowser", "Internal", "Undefined", "DrawingSheet")

_WINDOW = None


# --------------------------------------------------------------------------
# Helpers (API context only)
# --------------------------------------------------------------------------
def _id_int(eid):
    try:
        return eid.Value          # Revit 2024+
    except Exception:
        return eid.IntegerValue


def _eid(value):
    try:
        return ElementId(value)
    except Exception:
        from System import Int64
        return ElementId(Int64(value))


def _ename(e):
    """Element name; ElementType.Name has no getter in some engines."""
    for getter in (lambda: e.Name,
                   lambda: Element.Name.GetValue(e),
                   lambda: Element.Name.__get__(e)):
        try:
            name = getter()
            if name is not None:
                return name
        except Exception:
            pass
    for bip in (BuiltInParameter.SYMBOL_NAME_PARAM, BuiltInParameter.ALL_MODEL_TYPE_NAME):
        try:
            p = e.get_Parameter(bip)
            if p is not None and p.AsString():
                return p.AsString()
        except Exception:
            pass
    return u""


def _set_ename(e, value):
    try:
        e.Name = value
        return
    except (AttributeError, TypeError):
        pass
    try:
        Element.Name.SetValue(e, value)
    except Exception:
        Element.Name.__set__(e, value)


def _pretty(text):
    """'FloorPlan' -> 'Floor Plan'."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", u" ", str(text))


def _view_type(v):
    try:
        return str(v.ViewType)
    except Exception:
        return u""


def _is_listed_view(v):
    if _view_type(v) in SKIP_VIEW_TYPES:
        return False
    if isinstance(v, ViewSchedule):
        for attr in ("IsTitleblockRevisionSchedule", "IsInternalKeynoteSchedule"):
            try:
                if getattr(v, attr):
                    return False
            except Exception:
                pass
    return True


def _category_name(e):
    try:
        cat = e.Category
        if cat is not None:
            return cat.Name
    except Exception:
        pass
    return u""


def _param_text(e, bip):
    try:
        p = e.get_Parameter(bip)
        if p is not None and not p.IsReadOnly:
            return p.AsString() or u""
    except Exception:
        pass
    return None


def collect(doc, kind, field):
    """Rows for one kind/field: dicts with id, group, detail, current, scope."""
    rows = []
    if kind in ("views", "templates"):
        want_tpl = kind == "templates"
        for v in FilteredElementCollector(doc).OfClass(View):
            if isinstance(v, ViewSheet) or bool(v.IsTemplate) != want_tpl or not _is_listed_view(v):
                continue
            vt = _view_type(v)
            if field == "title":
                current = _param_text(v, BuiltInParameter.VIEW_DESCRIPTION)
                if current is None:
                    continue
                detail, scope = v.Name, None
            else:
                current, detail = v.Name, u""
                scope = ("tpl" if want_tpl else "view", vt)
            rows.append(dict(id=_id_int(v.Id), group=_pretty(vt), detail=detail,
                             current=current, scope=scope))
    elif kind == "sheets":
        for s in FilteredElementCollector(doc).OfClass(ViewSheet):
            if field == "sheet_number":
                current, detail, scope = s.SheetNumber, s.Name, ("sheetno",)
            else:
                current, detail, scope = s.Name, s.SheetNumber, None
            group = u"Placeholder" if getattr(s, "IsPlaceholder", False) else u"Sheet"
            rows.append(dict(id=_id_int(s.Id), group=group, detail=detail,
                             current=current, scope=scope))
    elif kind == "families":
        for f in FilteredElementCollector(doc).OfClass(Family):
            name = f.Name
            if not name:
                continue
            try:
                cat = f.FamilyCategory.Name if f.FamilyCategory is not None else u""
            except Exception:
                cat = u""
            try:
                n_types = f.GetFamilySymbolIds().Count
            except Exception:
                n_types = 0
            detail = (u"In-place" if getattr(f, "IsInPlace", False)
                      else u"{} type(s)".format(n_types))
            rows.append(dict(id=_id_int(f.Id), group=cat or u"(No category)", detail=detail,
                             current=name, scope=("family",)))
    elif kind == "types":
        for t in FilteredElementCollector(doc).WhereElementIsElementType():
            try:
                if not t.CanBeRenamed:
                    continue
            except Exception:
                pass
            name = _ename(t)
            if not name:
                continue
            fam = u""
            try:
                fam = t.FamilyName or u""
            except Exception:
                pass
            group = _category_name(t) or fam or u"(Other)"
            rows.append(dict(id=_id_int(t.Id), group=group, detail=fam, current=name,
                             scope=("type", group, fam)))
    return rows


def selected_ids(uidoc, kind):
    """Ids (int) of the listed kind that match the Revit / Project Browser selection."""
    doc = uidoc.Document
    out = set()
    try:
        ids = list(uidoc.Selection.GetElementIds())
    except Exception:
        return out
    for eid in ids:
        e = doc.GetElement(eid)
        if e is None:
            continue
        out.add(_id_int(eid))
        if kind in ("families", "types"):
            tid = None
            try:
                tid = e.GetTypeId()
            except Exception:
                pass
            t = doc.GetElement(tid) if tid is not None and tid != ElementId.InvalidElementId else None
            if t is not None:
                out.add(_id_int(t.Id))
                try:
                    out.add(_id_int(t.Family.Id))
                except Exception:
                    pass
            try:
                out.add(_id_int(e.Family.Id))      # a selected family type
            except Exception:
                pass
    return out


def write_name(doc, kind, field, eid, value):
    e = doc.GetElement(_eid(eid))
    if e is None:
        raise Exception(u"element no longer exists")
    if field in ("view_name", "tpl_name", "family_name"):
        e.Name = value
    elif field == "title":
        e.get_Parameter(BuiltInParameter.VIEW_DESCRIPTION).Set(value)
    elif field == "sheet_number":
        e.SheetNumber = value
    elif field == "sheet_name":
        # SHEET_NAME may repeat between sheets; ViewSheet.Name may not.
        e.get_Parameter(BuiltInParameter.SHEET_NAME).Set(value)
    elif field == "type_name":
        _set_ename(e, value)


def read_name(doc, kind, field, eid):
    e = doc.GetElement(_eid(eid))
    if e is None:
        return None
    if field == "title":
        return _param_text(e, BuiltInParameter.VIEW_DESCRIPTION)
    if field == "sheet_number":
        return e.SheetNumber
    if field == "type_name":
        return _ename(e)
    return e.Name


UNIQUE_FIELDS = ("view_name", "tpl_name", "sheet_number", "family_name", "type_name")


def apply_renames(doc, kind, field, changes):
    """changes: list of (id, old, new). Two passes (temporary names first) so
    names can be swapped (A -> B and B -> A). Returns (done, failures)."""
    done, failures = 0, []
    t = Transaction(doc, u"Vsgn-Utility - Rename {}".format(dict((k, l) for k, l, _ in KINDS)[kind]))
    t.Start()
    try:
        staged = []
        if field in UNIQUE_FIELDS and len(changes) > 1:
            for i, (eid, old, new) in enumerate(changes):
                try:
                    write_name(doc, kind, field, eid, u"{}_vsgntmp{}".format(old, i))
                    staged.append((eid, old, new))
                except Exception as ex:
                    failures.append((old, new, ex))
        else:
            staged = list(changes)
        for eid, old, new in staged:
            try:
                write_name(doc, kind, field, eid, new)
                done += 1
            except Exception as ex:
                failures.append((old, new, ex))
                try:
                    write_name(doc, kind, field, eid, old)   # undo the temporary name
                except Exception:
                    pass
        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise
    return done, failures


def open_or_select(uidoc, kind, eid):
    doc = uidoc.Document
    e = doc.GetElement(_eid(eid))
    if e is None:
        return u"Element no longer exists."
    if kind in ("views", "sheets"):
        uidoc.ActiveView = e
        return u"Opened '{}'.".format(e.Name)
    if kind == "templates":
        return u"View templates cannot be opened. Edit them in Manage > View Templates."
    if kind == "families":
        type_ids = set(_id_int(i) for i in e.GetFamilySymbolIds())
    else:
        type_ids = {eid}
    hits = List[ElementId]()
    for el in FilteredElementCollector(doc).WhereElementIsNotElementType():
        try:
            if _id_int(el.GetTypeId()) in type_ids:
                hits.Add(el.Id)
        except Exception:
            pass
    uidoc.Selection.SetElementIds(hits)
    if hits.Count:
        try:
            uidoc.ShowElements(hits)
        except Exception:
            pass
    return u"Selected {} placed element(s).".format(hits.Count)


# --------------------------------------------------------------------------
# Rules (pure Python, used from the UI thread)
# --------------------------------------------------------------------------
def apply_rules(name, find, repl, match_case, prefix, suffix, case):
    out = name
    if find:
        if match_case:
            out = out.replace(find, repl)
        else:
            out = re.sub(re.escape(find), lambda m: repl, out, flags=re.IGNORECASE)
    if prefix and not out.startswith(prefix):
        out = prefix + out
    if suffix and not out.endswith(suffix):
        out = out + suffix
    if case == u"UPPER CASE":
        out = out.upper()
    elif case == u"lower case":
        out = out.lower()
    elif case == u"Title Case":
        out = u" ".join(w[:1].upper() + w[1:].lower() for w in out.split(u" "))
    return out


def bad_chars(name):
    found = [c for c in name if c in BAD_CHARS or ord(c) < 32]
    return u"".join(sorted(set(found)))


# --------------------------------------------------------------------------
# ExternalEvent plumbing
# --------------------------------------------------------------------------
class _JobHandler(IExternalEventHandler):
    __namespace__ = "VsgnAlignNames"   # required by pythonnet 3 (CPython engine)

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
        return "Vsgn-Utility Name Manager"


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Vsgn-Utility - Name Manager" Width="980" Height="700"
        MinWidth="760" MinHeight="520" WindowStartupLocation="CenterScreen"
        ShowInTaskbar="False" FontSize="12" ResizeMode="CanResizeWithGrip">
  <Window.Resources>
    <Style TargetType="Button">
      <Setter Property="Margin" Value="3"/>
      <Setter Property="Padding" Value="8,4"/>
    </Style>
    <Style TargetType="TextBox">
      <Setter Property="Margin" Value="3"/>
      <Setter Property="VerticalContentAlignment" Value="Center"/>
    </Style>
    <Style TargetType="ComboBox">
      <Setter Property="Margin" Value="3"/>
    </Style>
    <Style TargetType="CheckBox">
      <Setter Property="Margin" Value="6,3"/>
      <Setter Property="VerticalAlignment" Value="Center"/>
    </Style>
    <Style TargetType="TextBlock">
      <Setter Property="VerticalAlignment" Value="Center"/>
    </Style>
  </Window.Resources>
  <Grid Margin="10">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <Grid Grid.Row="0">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="150"/>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="140"/>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="190"/>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/>
        <ColumnDefinition Width="Auto"/>
      </Grid.ColumnDefinitions>
      <TextBlock Grid.Column="0" Text="Object:"/>
      <ComboBox Grid.Column="1" x:Name="cb_kind"/>
      <TextBlock Grid.Column="2" Text="  Field:"/>
      <ComboBox Grid.Column="3" x:Name="cb_field"/>
      <TextBlock Grid.Column="4" Text="  Group:"/>
      <ComboBox Grid.Column="5" x:Name="cb_group"/>
      <TextBlock Grid.Column="6" Text="  Search:"/>
      <TextBox Grid.Column="7" x:Name="tb_search"/>
      <Button Grid.Column="8" x:Name="btn_refresh" Content="Refresh"/>
    </Grid>

    <StackPanel Grid.Row="1" Orientation="Horizontal" Margin="0,2,0,4">
      <CheckBox x:Name="chk_selected" Content="Only items selected in Revit / Project Browser"/>
      <CheckBox x:Name="chk_changed" Content="Only rows that will change"/>
      <Button x:Name="btn_check_all" Content="Check all"/>
      <Button x:Name="btn_check_none" Content="Uncheck all"/>
    </StackPanel>

    <DataGrid Grid.Row="2" x:Name="grid" AutoGenerateColumns="False" CanUserAddRows="False"
              CanUserDeleteRows="False" SelectionMode="Extended" HeadersVisibility="Column"
              GridLinesVisibility="Horizontal" HorizontalGridLinesBrush="#E6E6E6"
              EnableRowVirtualization="True">
      <DataGrid.RowStyle>
        <Style TargetType="DataGridRow">
          <Style.Triggers>
            <DataTrigger Binding="{Binding State}" Value="change">
              <Setter Property="Background" Value="#FFF6D8"/>
            </DataTrigger>
            <DataTrigger Binding="{Binding State}" Value="error">
              <Setter Property="Background" Value="#FBE0DD"/>
            </DataTrigger>
          </Style.Triggers>
        </Style>
      </DataGrid.RowStyle>
      <DataGrid.Columns>
        <DataGridTemplateColumn Header="" Width="30">
          <DataGridTemplateColumn.CellTemplate>
            <DataTemplate>
              <CheckBox HorizontalAlignment="Center" Margin="0"
                        IsChecked="{Binding Sel, UpdateSourceTrigger=PropertyChanged}"/>
            </DataTemplate>
          </DataGridTemplateColumn.CellTemplate>
        </DataGridTemplateColumn>
        <DataGridTextColumn Header="Group" Width="130" IsReadOnly="True" Binding="{Binding Group}"/>
        <DataGridTextColumn x:Name="col_detail" Header="Detail" Width="150" IsReadOnly="True" Binding="{Binding Detail}"/>
        <DataGridTextColumn Header="Current name" Width="*" IsReadOnly="True" Binding="{Binding Current}"/>
        <DataGridTextColumn Header="New name (double-click to type)" Width="*" Binding="{Binding New, UpdateSourceTrigger=LostFocus}"/>
        <DataGridTextColumn Header="Check" Width="150" IsReadOnly="True" Binding="{Binding Status}"/>
      </DataGrid.Columns>
    </DataGrid>

    <GroupBox Grid.Row="3" Header="Rename rules (checked rows; if none are checked, every row in the list)" Margin="0,6,0,0" Padding="4">
      <Grid>
        <Grid.ColumnDefinitions>
          <ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/>
          <ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/>
          <ColumnDefinition Width="Auto"/>
        </Grid.ColumnDefinitions>
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/><RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        <TextBlock Grid.Row="0" Grid.Column="0" Text="Find:"/>
        <TextBox Grid.Row="0" Grid.Column="1" x:Name="tb_find"/>
        <TextBlock Grid.Row="0" Grid.Column="2" Text="  Replace with:"/>
        <TextBox Grid.Row="0" Grid.Column="3" x:Name="tb_repl"/>
        <CheckBox Grid.Row="0" Grid.Column="4" x:Name="chk_case" Content="Match case" IsChecked="True"/>
        <TextBlock Grid.Row="1" Grid.Column="0" Text="Prefix:"/>
        <TextBox Grid.Row="1" Grid.Column="1" x:Name="tb_prefix"/>
        <TextBlock Grid.Row="1" Grid.Column="2" Text="  Suffix:"/>
        <TextBox Grid.Row="1" Grid.Column="3" x:Name="tb_suffix"/>
        <ComboBox Grid.Row="1" Grid.Column="4" x:Name="cb_case" Width="120"/>
      </Grid>
    </GroupBox>

    <Grid Grid.Row="4" Margin="0,6,0,0">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="Auto"/>
        <ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/>
      </Grid.ColumnDefinitions>
      <Button Grid.Column="0" x:Name="btn_preview" Content="Preview rules"/>
      <Button Grid.Column="1" x:Name="btn_reset" Content="Reset"/>
      <TextBlock Grid.Column="2" x:Name="status" Margin="10,0" TextWrapping="Wrap" Foreground="#555555"/>
      <Button Grid.Column="3" x:Name="btn_apply" Content="Apply to model" FontWeight="Bold" Padding="16,6"/>
    </Grid>
  </Grid>
</Window>
"""


def _like(text):
    """Escape text for a DataView LIKE pattern."""
    out = []
    for ch in text:
        if ch in u"[]%*":
            out.append(u"[" + ch + u"]")
        elif ch == u"'":
            out.append(u"''")
        else:
            out.append(ch)
    return u"".join(out)


class NameManager(forms.WPFWindow):
    def __init__(self, uiapp, handler, event):
        forms.WPFWindow.__init__(self, XAML, literal_string=True)
        self.uiapp = uiapp
        self.handler = handler
        self.event = event
        self.handler.on_error = lambda ex: self.say(u"Error: {}".format(ex))
        self.cfg = script.get_config(CONFIG_SECTION)
        self._busy = False
        self._scopes = {}
        self._kind_index = 0

        self.table = DataTable("names")
        for col, typ in (("Sel", Boolean), ("Id", String), ("Group", String), ("Detail", String),
                         ("Current", String), ("New", String), ("Status", String),
                         ("State", String), ("Scope", String), ("InSel", Boolean)):
            self.table.Columns.Add(col, clr.GetClrType(typ))
        self.table.ColumnChanged += self.on_column_changed
        self.view = self.table.DefaultView
        self.c("grid").ItemsSource = self.view

        for key, label, _ in KINDS:
            self.c("cb_kind").Items.Add(label)
        for label in (u"Keep case", u"UPPER CASE", u"lower case", u"Title Case"):
            self.c("cb_case").Items.Add(label)
        self.c("cb_case").SelectedIndex = 0
        self.c("cb_kind").SelectedIndex = 0
        self._fill_fields()

        self.c("cb_kind").SelectionChanged += self.on_kind_changed
        self.c("cb_field").SelectionChanged += self.on_field_changed
        self.c("cb_group").SelectionChanged += self.on_filter_changed
        self.c("tb_search").TextChanged += self.on_filter_changed
        self.c("chk_changed").Click += self.on_filter_changed
        self.c("chk_selected").Click += self.on_refresh
        self.c("btn_refresh").Click += self.on_refresh
        self.c("btn_check_all").Click += lambda s, e: self.check_visible(True)
        self.c("btn_check_none").Click += lambda s, e: self.check_visible(False)
        self.c("btn_preview").Click += self.on_preview
        self.c("btn_reset").Click += self.on_reset
        self.c("btn_apply").Click += self.on_apply
        self.c("grid").MouseDoubleClick += self.on_double_click
        self.Closed += self.on_closed

        self.load(uiapp)   # constructed inside the command -> valid API context

    # ---------------------------------------------------------------- basics
    def c(self, name):
        return self.FindName(name)

    def say(self, text):
        self.c("status").Text = text

    def kind(self):
        return KINDS[max(self.c("cb_kind").SelectedIndex, 0)][0]

    def field(self):
        fields = KINDS[max(self.c("cb_kind").SelectedIndex, 0)][2]
        return fields[max(self.c("cb_field").SelectedIndex, 0)][0]

    def post(self, job, message=u"Working..."):
        self.say(message)
        self.handler.jobs.append(job)
        self.event.Raise()

    def _fill_fields(self):
        self._busy = True
        cb = self.c("cb_field")
        cb.Items.Clear()
        for _, label in KINDS[max(self.c("cb_kind").SelectedIndex, 0)][2]:
            cb.Items.Add(label)
        cb.SelectedIndex = 0
        self._busy = False

    # ---------------------------------------------------------------- loading
    def load(self, uiapp):
        """Runs in API context."""
        uidoc = uiapp.ActiveUIDocument
        if uidoc is None:
            self.say(u"No active document.")
            return
        self.doc = uidoc.Document
        kind, field = self.kind(), self.field()
        rows = collect(self.doc, kind, field)
        sel = selected_ids(uidoc, kind) if self.c("chk_selected").IsChecked else set()
        rows.sort(key=lambda r: (r["group"].lower(), r["current"].lower()))

        self._busy = True
        self.table.BeginLoadData()
        self.table.Rows.Clear()
        self._scopes = {}
        for r in rows:
            scope = u"|".join(r["scope"]) if r["scope"] else u""
            row = self.table.NewRow()
            row["Sel"] = False
            row["Id"] = str(r["id"])
            row["Group"] = r["group"]
            row["Detail"] = r["detail"]
            row["Current"] = r["current"]
            row["New"] = r["current"]
            row["Status"] = u""
            row["State"] = u""
            row["Scope"] = scope
            row["InSel"] = r["id"] in sel
            self.table.Rows.Add(row)
        self.table.EndLoadData()
        self._busy = False

        detail_headers = {"title": u"View name", "sheet_number": u"Sheet name",
                          "sheet_name": u"Sheet number", "families": u"Types",
                          "types": u"Family"}
        self.c("col_detail").Header = detail_headers.get(field, detail_headers.get(kind, u"Detail"))

        groups = sorted(set(r["group"] for r in rows), key=lambda g: g.lower())
        keep = self.c("cb_group").SelectedItem
        self._busy = True
        cb = self.c("cb_group")
        cb.Items.Clear()
        cb.Items.Add(ALL)
        for g in groups:
            cb.Items.Add(g)
        cb.SelectedItem = keep if keep in groups else ALL
        self._busy = False
        self.apply_filter()
        self.say(u"{} {} loaded.".format(len(rows), KINDS[self.c('cb_kind').SelectedIndex][1].lower()))

    # ---------------------------------------------------------------- filter
    def apply_filter(self):
        parts = []
        group = self.c("cb_group").SelectedItem
        if group and group != ALL:
            parts.append(u"Group = '{}'".format(group.replace(u"'", u"''")))
        text = (self.c("tb_search").Text or u"").strip()
        if text:
            pat = _like(text)
            parts.append(u"(Current LIKE '%{0}%' OR New LIKE '%{0}%' OR Detail LIKE '%{0}%')".format(pat))
        if self.c("chk_changed").IsChecked:
            parts.append(u"State <> ''")
        if self.c("chk_selected").IsChecked:
            parts.append(u"InSel = true")
        self.view.RowFilter = u" AND ".join(parts)
        self.update_counts()

    def visible_rows(self):
        return [drv.Row for drv in self.view]

    def target_rows(self):
        rows = self.visible_rows()
        checked = [r for r in rows if r["Sel"] == True]  # noqa: E712 (System.Boolean)
        return checked or rows

    def check_visible(self, value):
        self._busy = True
        for r in self.visible_rows():
            r["Sel"] = value
        self._busy = False

    # ---------------------------------------------------------------- validation
    def validate(self):
        """Mark every row: unchanged / will change / error (empty, bad characters,
        or a name that would be used twice in the same naming scope)."""
        self._busy = True
        try:
            finals = {}
            for r in self.table.Rows:
                scope = r["Scope"]
                if scope:
                    key = (scope, r["New"])
                    finals[key] = finals.get(key, 0) + 1
            for r in self.table.Rows:
                new, cur = r["New"] or u"", r["Current"]
                state, status = u"", u""
                if new != cur:
                    state, status = u"change", u"Will rename"
                    stripped = new.strip()
                    bad = bad_chars(new)
                    if not stripped:
                        state, status = u"error", u"Empty name"
                    elif bad:
                        state, status = u"error", u"Not allowed: " + bad
                    elif stripped != new:
                        state, status = u"error", u"Leading/trailing space"
                    elif r["Scope"] and finals.get((r["Scope"], new), 0) > 1:
                        state, status = u"error", u"Name already used"
                if r["State"] != state:
                    r["State"] = state
                if r["Status"] != status:
                    r["Status"] = status
        finally:
            self._busy = False
        self.update_counts()

    def update_counts(self):
        n_vis = self.view.Count
        n_change = sum(1 for r in self.table.Rows if r["State"] == u"change")
        n_err = sum(1 for r in self.table.Rows if r["State"] == u"error")
        text = u"{} row(s) shown · {} to rename".format(n_vis, n_change)
        if n_err:
            text += u" · {} with errors (not applied)".format(n_err)
        self.say(text)

    # ---------------------------------------------------------------- events
    def on_column_changed(self, sender, e):
        if self._busy or e.Column.ColumnName != "New":
            return
        self.validate()

    def on_kind_changed(self, sender, e):
        if self._busy:
            return
        if self._pending_changes() and not forms.alert(
                u"Discard the staged names that are not applied yet?", yes=True, no=True,
                title=TITLE):
            self._busy = True
            self.c("cb_kind").SelectedIndex = self._kind_index
            self._busy = False
            return
        self._kind_index = self.c("cb_kind").SelectedIndex
        self._fill_fields()
        self.post(self.load, u"Loading...")

    def on_field_changed(self, sender, e):
        if self._busy:
            return
        self.post(self.load, u"Loading...")

    def on_filter_changed(self, sender, e):
        if self._busy:
            return
        self.apply_filter()

    def on_refresh(self, sender, e):
        self.post(self.load, u"Loading...")

    def _pending_changes(self):
        return any(r["State"] for r in self.table.Rows)

    def on_preview(self, sender, e):
        find = self.c("tb_find").Text or u""
        repl = self.c("tb_repl").Text or u""
        prefix = self.c("tb_prefix").Text or u""
        suffix = self.c("tb_suffix").Text or u""
        case = self.c("cb_case").SelectedItem or u"Keep case"
        match_case = bool(self.c("chk_case").IsChecked)
        if not (find or prefix or suffix or case != u"Keep case"):
            self.say(u"Type a Find text, a prefix, a suffix or pick a letter case first.")
            return
        self._busy = True
        try:
            for r in self.target_rows():
                r["New"] = apply_rules(r["New"] or u"", find, repl, match_case, prefix, suffix, case)
        finally:
            self._busy = False
        self.validate()
        self.apply_filter()

    def on_reset(self, sender, e):
        self._busy = True
        try:
            for r in self.target_rows():
                r["New"] = r["Current"]
        finally:
            self._busy = False
        self.validate()
        self.apply_filter()

    def on_apply(self, sender, e):
        try:
            self.c("grid").CommitEdit()
        except Exception:
            pass
        changes = [(int(r["Id"]), r["Current"], r["New"]) for r in self.table.Rows
                   if r["State"] == u"change"]
        n_err = sum(1 for r in self.table.Rows if r["State"] == u"error")
        if not changes:
            self.say(u"Nothing to rename." + (u" Fix the rows marked in red first." if n_err else u""))
            return
        msg = u"Rename {} item(s) in the model?".format(len(changes))
        if n_err:
            msg += u"\n{} row(s) with errors are skipped.".format(n_err)
        msg += u"\nOne Ctrl+Z in Revit undoes the whole rename."
        if not forms.alert(msg, yes=True, no=True, title=TITLE):
            return
        kind, field = self.kind(), self.field()

        def job(uiapp):
            done, failures = apply_renames(uiapp.ActiveUIDocument.Document, kind, field, changes)
            self.load(uiapp)
            text = u"Renamed {} item(s).".format(done)
            if failures:
                text += u" {} failed.".format(len(failures))
                lines = [u"{} -> {}: {}".format(o, n, ex) for o, n, ex in failures[:15]]
                forms.alert(u"Some names could not be applied:\n\n" + u"\n".join(lines),
                            title=TITLE)
            self.say(text)
        self.post(job, u"Renaming...")

    def on_double_click(self, sender, e):
        item = self.c("grid").CurrentItem
        if item is None:
            return
        try:
            col = self.c("grid").CurrentColumn
            if col is not None and not col.IsReadOnly:
                return        # double-click on the New cell = edit it
        except Exception:
            pass
        kind, eid = self.kind(), int(item.Row["Id"])

        def job(uiapp):
            self.say(open_or_select(uiapp.ActiveUIDocument, kind, eid))
        self.post(job, u"Opening...")

    def on_closed(self, sender, e):
        global _WINDOW
        _WINDOW = None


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
    _WINDOW = NameManager(HOST_APP.uiapp, handler, event)
    _WINDOW.show(modal=False)
