"""Shared palette and widget geometry for Xenix desktop surfaces."""

from dataclasses import dataclass


@dataclass(frozen=True)
class _Colors:
    brand_orange: str = "#ED6609"
    ink: str = "#262626"
    muted: str = "#5F5F5F"
    canvas: str = "#FAFAFA"
    surface: str = "#FFFFFF"
    chrome: str = "#EFEFEF"
    sidebar: str = "#F2F2F2"
    subtle: str = "#F4F4F4"
    user_message: str = "#EFEFEF"
    line: str = "#DFDFDF"
    control_stroke: str = "#D4D4D4"
    control_border: str = "#898989"
    action: str = "#2C2C2C"
    action_hover: str = "#434343"
    action_pressed: str = "#1F1F1F"
    on_action: str = "#FFFFFF"
    selected: str = "#E3E3E3"
    focus: str = "#696969"
    link: str = "#454545"
    button_neutral: str = "#EFEFEF"
    button_neutral_hover: str = "#E7E7E7"
    button_neutral_pressed: str = "#DFDFDF"
    button_disabled_text: str = "#707070"
    disabled: str = "#EEEEEE"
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
