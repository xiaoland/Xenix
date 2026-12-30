"""The Getting Started conversation: an ordinary thread whose instructions carry the onboarding Skill."""

from __future__ import annotations

from .skill_catalog import AgentSkillCatalog

ONBOARDING_SKILL_NAME = "xenix-getting-started"

_TITLES = {
    "zh_CN": "开始使用",
    "zh_TW": "開始使用",
    "ja_JP": "はじめに",
    "en_US": "Getting started",
}

_INSTRUCTIONS = """

Getting Started conversation
The user has just opened Xenix and may not know what it can do for them. Follow the guidance below from your first reply; it is already loaded. Read its references with `agent.skill.read_reference` and skill_name `{name}` when you need question patterns, data requirements or export guides.

{body}"""


def onboarding_title(interface_locale: str | None) -> str:
    return _TITLES.get((interface_locale or "").strip(), _TITLES["en_US"])


def onboarding_system_prompt(base: str, catalog: AgentSkillCatalog | None = None) -> str:
    """Freeze the guidance into the thread so a later Skill revision does not change a running onboarding."""
    skills = (catalog or AgentSkillCatalog.from_default_catalog()).list_skills()
    skill = next((item for item in skills if item.name == ONBOARDING_SKILL_NAME), None)
    if skill is None:
        return base
    return base + _INSTRUCTIONS.format(name=skill.name, body=skill.body.strip())
