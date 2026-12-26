"""The scenario catalog stays usable without loading Qt or production services."""

from __future__ import annotations

from functools import partial

from xenix.ui.design_tokens import GEOMETRY

from .contracts import ScenarioContext, ScenarioHandle, ScenarioSpec


def _audit(context: ScenarioContext, *, variant: str) -> ScenarioHandle:
    from .audit_scenarios import build_audit

    return build_audit(context, variant=variant)


def _jobs(context: ScenarioContext, *, variant: str) -> ScenarioHandle:
    from .audit_scenarios import build_jobs

    return build_jobs(context, variant=variant)


def _navigation(context: ScenarioContext) -> ScenarioHandle:
    from .audit_scenarios import build_navigation

    return build_navigation(context)


def _design_confirmation(context: ScenarioContext) -> ScenarioHandle:
    from .design_scenarios import build_design_confirmation

    return build_design_confirmation(context)


def _design_conversation(context: ScenarioContext) -> ScenarioHandle:
    from .design_scenarios import build_design_conversation

    return build_design_conversation(context)


def _design_foundations(context: ScenarioContext) -> ScenarioHandle:
    from .design_scenarios import build_design_foundations

    return build_design_foundations(context)


def _design_progress(context: ScenarioContext) -> ScenarioHandle:
    from .design_scenarios import build_design_progress

    return build_design_progress(context)


def _history_populated(context: ScenarioContext) -> ScenarioHandle:
    from .feature_scenarios import build_history_populated

    return build_history_populated(context)


def _settings_provider_and_ocr(context: ScenarioContext) -> ScenarioHandle:
    from .feature_scenarios import build_settings_provider_and_ocr

    return build_settings_provider_and_ocr(context)


def _chat_empty(context: ScenarioContext) -> ScenarioHandle:
    from .scenarios import build_chat_empty

    return build_chat_empty(context)


def _chat_mixed_timeline(context: ScenarioContext) -> ScenarioHandle:
    from .scenarios import build_chat_mixed_timeline

    return build_chat_mixed_timeline(context)


def _chat_running_with_attachments(context: ScenarioContext) -> ScenarioHandle:
    from .scenarios import build_chat_running_with_attachments

    return build_chat_running_with_attachments(context)


_AUDIT_SCENARIOS = tuple(
    ScenarioSpec(
        id=f"audit.{variant}",
        title=f"Audit ({variant})",
        description="Production result details with synthetic recorded evidence.",
        viewport_width=280 if variant == "compact-zh" else 420 if variant == "wide-en" else 330,
        viewport_height=600 if variant == "compact-zh" else 800 if variant == "wide-en" else 740,
        font_family="Microsoft YaHei",
        locale_name="en_US" if variant == "wide-en" else "zh_CN",
        build=partial(_audit, variant=variant),
    )
    for variant in (
        "model-explained",
        "dataset-lineage",
        "chart-limits",
        "awaiting-interpretation",
        "history-incomplete",
        "empty-and-error",
        "compact-zh",
        "wide-en",
    )
) + tuple(
    ScenarioSpec(
        id=f"jobs.{variant}",
        title=f"Background tasks ({variant})",
        description="Production Job Center with scoped synthetic tasks and logs.",
        viewport_width=330,
        viewport_height=740,
        font_family="Microsoft YaHei",
        locale_name="zh_CN",
        build=partial(_jobs, variant=variant),
    )
    for variant in ("session-and-global", "running-and-failed")
) + (
    ScenarioSpec(
        id="centers.navigation",
        title="Center navigation",
        description="Production inspector routes background tasks to their results and back.",
        viewport_width=330,
        viewport_height=740,
        font_family="Microsoft YaHei",
        locale_name="zh_CN",
        build=_navigation,
    ),
)


_SCENARIOS = (
    *_AUDIT_SCENARIOS,
    ScenarioSpec(
        id="design.foundations",
        title="Xenix 设计系统",
        description="Logo 色彩、基础控件和任务状态。用 Tab 查看焦点样式。",
        viewport_width=840,
        viewport_height=580,
        font_family="Microsoft YaHei",
        font_point_size=10,
        locale_name="zh_CN",
        build=_design_foundations,
    ),
    ScenarioSpec(
        id="design.conversation",
        title="Xenix 会话视觉样板",
        description="现有会话与输入器。可移除失败附件，检验发送按钮状态。",
        viewport_width=840,
        viewport_height=550,
        build=_design_conversation,
    ),
    ScenarioSpec(
        id="design.confirmation",
        title="会话确认弹窗",
        description="带默认取消动作的重发确认。用 Enter 或 Esc 核对默认行为。",
        viewport_width=440,
        viewport_height=160,
        locale_name="zh_CN",
        build=_design_confirmation,
    ),
    ScenarioSpec(
        id="design.progress",
        title="更新进度窗口",
        description="软件更新采用的进度条与窗口样式。",
        viewport_width=420,
        viewport_height=116,
        locale_name="zh_CN",
        build=_design_progress,
    ),
    ScenarioSpec(
        id="main.history-populated",
        title="Populated history panel",
        description="Production history panel with synthetic summaries; not a full app shell.",
        viewport_width=GEOMETRY.sidebar_width,
        viewport_height=680,
        build=_history_populated,
    ),
    ScenarioSpec(
        id="settings.provider-and-ocr",
        title="Provider editor and OCR status",
        description="Production settings components with synthetic provider draft and ready OCR port.",
        viewport_width=1050,
        viewport_height=760,
        build=_settings_provider_and_ocr,
    ),
    ScenarioSpec(
        id="chat.empty",
        title="Empty chat",
        description="Fresh timeline and composer with deterministic model options.",
        viewport_width=900,
        viewport_height=680,
        build=_chat_empty,
    ),
    ScenarioSpec(
        id="chat.mixed-timeline",
        title="Mixed chat timeline",
        description="User, assistant, repeated tool, and connection retry events.",
        viewport_width=900,
        viewport_height=720,
        build=_chat_mixed_timeline,
    ),
    ScenarioSpec(
        id="chat.running-with-attachments",
        title="Running chat with attachments",
        description="Editable composer with ready and failed synthetic attachments during an active response.",
        viewport_width=900,
        viewport_height=680,
        build=_chat_running_with_attachments,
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
