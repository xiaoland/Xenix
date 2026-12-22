from __future__ import annotations

from xenix.ui.design import GEOMETRY

from .contracts import ScenarioSpec
from .audit_scenarios import AUDIT_SCENARIOS
from .design_scenarios import (
    build_design_confirmation,
    build_design_conversation,
    build_design_foundations,
    build_design_progress,
)
from .feature_scenarios import build_history_populated, build_settings_provider_and_ocr
from .scenarios import (
    build_chat_empty,
    build_chat_mixed_timeline,
    build_chat_running_with_attachments,
)


_SCENARIOS = (*AUDIT_SCENARIOS,
    ScenarioSpec(
        id="design.foundations",
        title="Xenix 设计系统",
        description="Logo 色彩、基础控件和任务状态。用 Tab 查看焦点样式。",
        viewport_width=840,
        viewport_height=580,
        font_family="Microsoft YaHei",
        font_point_size=10,
        locale_name="zh_CN",
        build=build_design_foundations,
    ),
    ScenarioSpec(
        id="design.conversation",
        title="Xenix 会话视觉样板",
        description="现有会话与输入器。可移除失败附件，检验发送按钮状态。",
        viewport_width=840,
        viewport_height=550,
        build=build_design_conversation,
    ),
    ScenarioSpec(
        id="design.confirmation",
        title="会话确认弹窗",
        description="带默认取消动作的重发确认。用 Enter 或 Esc 核对默认行为。",
        viewport_width=440,
        viewport_height=160,
        locale_name="zh_CN",
        build=build_design_confirmation,
    ),
    ScenarioSpec(
        id="design.progress",
        title="更新进度窗口",
        description="软件更新采用的进度条与窗口样式。",
        viewport_width=420,
        viewport_height=116,
        locale_name="zh_CN",
        build=build_design_progress,
    ),
    ScenarioSpec(
        id="main.history-populated",
        title="Populated history panel",
        description="Production history panel with synthetic summaries; not a full app shell.",
        viewport_width=GEOMETRY.sidebar_width,
        viewport_height=680,
        build=build_history_populated,
    ),
    ScenarioSpec(
        id="settings.provider-and-ocr",
        title="Provider editor and OCR status",
        description="Production settings components with synthetic provider draft and ready OCR port.",
        viewport_width=1050,
        viewport_height=760,
        build=build_settings_provider_and_ocr,
    ),
    ScenarioSpec(
        id="chat.empty",
        title="Empty chat",
        description="Fresh timeline and composer with deterministic model options.",
        viewport_width=900,
        viewport_height=680,
        build=build_chat_empty,
    ),
    ScenarioSpec(
        id="chat.mixed-timeline",
        title="Mixed chat timeline",
        description="User, assistant, repeated tool, and connection retry events.",
        viewport_width=900,
        viewport_height=720,
        build=build_chat_mixed_timeline,
    ),
    ScenarioSpec(
        id="chat.running-with-attachments",
        title="Running chat with attachments",
        description="Editable composer with ready and failed synthetic attachments during an active response.",
        viewport_width=900,
        viewport_height=680,
        build=build_chat_running_with_attachments,
    ),
)

_BY_ID = {scenario.id: scenario for scenario in _SCENARIOS}
if len(_BY_ID) != len(_SCENARIOS):
    raise RuntimeError("Widget Lab scenario IDs must be unique")


def list_scenarios() -> tuple[ScenarioSpec, ...]:
    return tuple(sorted(_SCENARIOS, key=lambda scenario: scenario.id))


def get_scenario(scenario_id: str) -> ScenarioSpec:
    try:
        return _BY_ID[scenario_id]
    except KeyError as exc:
        available = ", ".join(scenario.id for scenario in list_scenarios())
        raise ValueError(f"Unknown UI scenario '{scenario_id}'. Available: {available}") from exc
