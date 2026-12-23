"""Shared palette and widget geometry for Xenix desktop surfaces."""

from dataclasses import dataclass


@dataclass(frozen=True)
class _Colors:
    brand_orange: str = "#ED6609"
    ink: str = "#1B1F24"
    muted: str = "#5A6270"
    canvas: str = "#FFFFFF"
    surface: str = "#FFFFFF"
    chrome: str = "#EEF0F3"
    sidebar: str = "#F5F6F8"
    subtle: str = "#F5F6F8"
    user_message: str = "#EEF1F6"
    line: str = "#E2E5EA"
    control_stroke: str = "#D2D6DC"
    control_border: str = "#868D98"
    action: str = "#2D5BD0"
    action_hover: str = "#264FB8"
    action_pressed: str = "#1F43A0"
    on_action: str = "#FFFFFF"
    selected: str = "#E3EAFA"
    focus: str = "#2D5BD0"
    link: str = "#2650B8"
    button_neutral: str = "#EEF0F3"
    button_neutral_hover: str = "#E5E8EC"
    button_neutral_pressed: str = "#DBDFE5"
    button_disabled_text: str = "#6E7580"
    disabled: str = "#EEF0F3"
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
