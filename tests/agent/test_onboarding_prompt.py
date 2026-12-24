from __future__ import annotations

from xenix.services.agent.onboarding import ONBOARDING_SKILL_NAME, onboarding_system_prompt, onboarding_title
from xenix.services.agent.skill_catalog import AgentSkillCatalog


def test_onboarding_prompt_embeds_the_getting_started_skill():
    skill = next(item for item in AgentSkillCatalog.from_default_catalog().list_skills() if item.name == ONBOARDING_SKILL_NAME)
    prompt = onboarding_system_prompt("BASE")
    assert prompt.startswith("BASE") and "Getting Started conversation" in prompt
    assert skill.body.strip() in prompt and f"skill_name `{ONBOARDING_SKILL_NAME}`" in prompt


def test_getting_started_title_follows_the_interface_language():
    assert onboarding_title("zh_CN") == "开始使用"
    assert onboarding_title("ja_JP") == "はじめに"
    assert onboarding_title(None) == "Getting started"


def test_skill_references_named_in_the_guidance_exist():
    skill = next(item for item in AgentSkillCatalog.from_default_catalog().list_skills() if item.name == ONBOARDING_SKILL_NAME)
    for path in ("references/question-patterns.md", "references/data-requirements.md",
                 "references/export-guides/restaurant.md", "references/export-guides/retail-ecommerce.md",
                 "references/export-guides/cross-border.md"):
        assert path in skill.resources["references"]
