from __future__ import annotations

import re

from PySide6.QtCore import QObject, QRect, QSize
from PySide6.QtWidgets import QAbstractButton, QComboBox, QLayout, QLayoutItem, QWidget
from shiboken6 import isValid

from ..semantic_identity import item_reference
from .schema import (
    LayoutItemNode,
    LayoutSnapshot,
    LayoutTreeNode,
    OwnershipNode,
    RectSnapshot,
    SizeSnapshot,
    UI_ARTIFACT_SCHEMA_VERSION,
    UiTreeArtifact,
    WidgetSnapshot,
)


_SAFE_ID = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,127}")
MAX_UI_SNAPSHOT_NODES = 5_000
MAX_UI_SNAPSHOT_DEPTH = 64


def capture_ui_snapshot(root: QObject) -> UiTreeArtifact:
    if not isValid(root):
        raise ValueError("Cannot capture a deleted Qt object")

    traversal = _SnapshotTraversal()
    ownership = traversal.ownership(root, depth=0)
    root_layout = root if isinstance(root, QLayout) else root.layout() if isinstance(root, QWidget) else None
    layout = None
    if root_layout is not None:
        if traversal.full:
            ownership["truncated"] = True
        else:
            layout = traversal.layout(root_layout, depth=0)
    return {"schema_version": UI_ARTIFACT_SCHEMA_VERSION, "ownership": ownership, "layout": layout}


class _SnapshotTraversal:
    """One identity map and node budget for the ownership tree and the layout tree, including spacers."""

    def __init__(self) -> None:
        # Keep Qt's Python wrappers alive across both walks. A recycled id()
        # can otherwise alias two controls or leave a layout reference dangling.
        self._references: dict[int, tuple[QObject, str]] = {}
        self._visited_layouts: set[int] = set()
        self._emitted = 0

    @property
    def full(self) -> bool:
        return self._emitted >= MAX_UI_SNAPSHOT_NODES

    def reference(self, obj: QObject) -> str:
        _, reference = self._references.setdefault(id(obj), (obj, f"o{len(self._references)}"))
        return reference

    def ownership(self, obj: QObject, *, depth: int) -> OwnershipNode:
        self._emitted += 1
        node: OwnershipNode = {
            "node_id": self.reference(obj),
            "class_name": type(obj).__name__,
            "object_name": _safe_identity(obj.objectName()),
            "semantic_id": _safe_identity(obj.accessibleIdentifier()) if isinstance(obj, QWidget) else "",
            "children": [],
        }
        if isinstance(obj, QWidget):
            reference = item_reference(obj)
            if reference is not None:
                node["item_reference"] = reference
            node["widget"] = _capture_widget(obj)
        if isinstance(obj, QLayout):
            node["layout"] = _capture_layout_properties(obj)
        children = [
            child
            for child in obj.children()
            if isinstance(child, (QWidget, QLayout)) and isValid(child)
        ]
        if depth >= MAX_UI_SNAPSHOT_DEPTH or self.full:
            node["truncated"] = bool(children)
            return node
        for child in children:
            if self.full:
                node["truncated"] = True
                break
            node["children"].append(self.ownership(child, depth=depth + 1))
        return node

    def layout(self, layout: QLayout, *, depth: int) -> LayoutTreeNode:
        self._emitted += 1
        properties = _capture_layout_properties(layout)
        node: LayoutTreeNode = {
            "object_ref": self.reference(layout),
            "class_name": type(layout).__name__,
            "geometry": properties["geometry"],
            "margins": properties["margins"],
            "spacing": properties["spacing"],
            "items": [],
        }
        if id(layout) in self._visited_layouts:
            return node
        self._visited_layouts.add(id(layout))
        if depth >= MAX_UI_SNAPSHOT_DEPTH or self.full:
            node["truncated"] = layout.count() > 0
            return node
        for index in range(layout.count()):
            if self.full:
                node["truncated"] = True
                break
            item = layout.itemAt(index)
            if item is not None:
                node["items"].append(self._item(item, node, depth=depth))
        return node

    def _item(self, item: QLayoutItem, parent: LayoutTreeNode, *, depth: int) -> LayoutItemNode:
        self._emitted += 1
        entry: LayoutItemNode = {"kind": "spacer", "alignment": int(item.alignment())}
        child = item.layout()
        if child is not None:
            entry["kind"] = "layout"
            entry["object_ref"] = self.reference(child)
        elif (widget := item.widget()) is not None and isValid(widget):
            entry["kind"] = "widget"
            entry["object_ref"] = self.reference(widget)
            child = widget.layout()
        elif (spacer := item.spacerItem()) is not None:
            entry["size_hint"] = _size(spacer.sizeHint())
            entry["horizontal_size_policy"] = _enum_name(spacer.sizePolicy().horizontalPolicy())
            entry["vertical_size_policy"] = _enum_name(spacer.sizePolicy().verticalPolicy())
        if child is not None:
            if self.full:
                parent["truncated"] = True
            else:
                entry["child_layout"] = self.layout(child, depth=depth + 1)
        return entry


def _capture_widget(widget: QWidget) -> WidgetSnapshot:
    policy = widget.sizePolicy()
    result: WidgetSnapshot = {
        "geometry": _rect(widget.geometry()),
        "size": _size(widget.size()),
        "size_hint": _size(widget.sizeHint()),
        "minimum_size_hint": _size(widget.minimumSizeHint()),
        "minimum_size": _size(widget.minimumSize()),
        "maximum_size": _size(widget.maximumSize()),
        "horizontal_size_policy": _enum_name(policy.horizontalPolicy()),
        "vertical_size_policy": _enum_name(policy.verticalPolicy()),
        "enabled": widget.isEnabled(),
        "visible": widget.isVisible(),
        "hidden": widget.isHidden(),
        "has_focus": widget.hasFocus(),
    }
    if isinstance(widget, QAbstractButton):
        result["checked"] = widget.isChecked()
    if isinstance(widget, QComboBox):
        result["current_index"] = widget.currentIndex()
    return result


def _capture_layout_properties(layout: QLayout) -> LayoutSnapshot:
    margins = layout.contentsMargins()
    return {
        "geometry": _rect(layout.geometry()),
        "margins": {
            "left": margins.left(),
            "top": margins.top(),
            "right": margins.right(),
            "bottom": margins.bottom(),
        },
        "spacing": layout.spacing(),
    }


def _safe_identity(value: str) -> str:
    if not value:
        return ""
    return value if _SAFE_ID.fullmatch(value) is not None else "<redacted>"


def _rect(rect: QRect) -> RectSnapshot:
    return {"x": rect.x(), "y": rect.y(), "width": rect.width(), "height": rect.height()}


def _size(size: QSize) -> SizeSnapshot:
    return {"width": size.width(), "height": size.height()}


def _enum_name(value: object) -> str:
    name = getattr(value, "name", None)
    return name if isinstance(name, str) else str(value)
