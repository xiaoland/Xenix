"""Shared palette and widget geometry for Xenix desktop surfaces."""

from dataclasses import dataclass


@dataclass(frozen=True)
class _Colors:
    brand_orange: str = "#ED6609"
    ink: str = "#18181B"
    muted: str = "#56565F"
    canvas: str = "#FFFFFF"
    surface: str = "#FFFFFF"
    chrome: str = "#F0F0F1"
    sidebar: str = "#F7F7F8"
    subtle: str = "#F7F7F8"
    user_message: str = "#F0F0F2"
    line: str = "#E4E4E7"
    control_stroke: str = "#D4D4D8"
    control_border: str = "#8A8A93"
    action: str = "#18181B"
    action_hover: str = "#34343A"
    action_pressed: str = "#050506"
    on_action: str = "#FFFFFF"
    selected: str = "#E8E8EB"
    focus: str = "#18181B"
    link: str = "#27272A"
    button_neutral: str = "#F0F0F1"
    button_neutral_hover: str = "#E7E7E9"
    button_neutral_pressed: str = "#DCDCDF"
    button_disabled_text: str = "#71717A"
    disabled: str = "#F0F0F1"
    success: str = "#236045"
    success_surface: str = "#E7F3EB"
    info: str = "#34516F"
    info_surface: str = "#E9F0F7"
    warning: str = "#745314"
    warning_surface: str = "#FBF2DB"
    error: str = "#982F3B"
    error_surface: str = "#FBECEF"


@dataclass(frozen=True)
class _Geometry:
    micro_gap: int = 4
    control_gap: int = 8
    content_gap: int = 12
    panel_padding: int = 16
    window_padding: int = 24
    control_radius: int = 4
    panel_radius: int = 8
    control_height: int = 32
    icon_size: int = 16
    sidebar_width: int = 232
    sidebar_min_width: int = 216
    sidebar_max_width: int = 440
    conversation_width: int = 880
    inspector_record_height: int = 54


COLORS = _Colors()
GEOMETRY = _Geometry()
