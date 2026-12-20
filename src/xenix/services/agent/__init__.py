from __future__ import annotations

from importlib import import_module


_EXPORTS = {
    "SourceAttachmentInput": ".source_attachments",
    "AttachmentImportEvent": ".contracts",
    "LiveChatEvent": ".contracts",
    "TurnSnapshot": ".contracts",
    "TitleUpdated": ".contracts",
    "ChatbotEvent": ".chatbot_events",
    "ChatbotEventAuthor": ".chatbot_events",
    "ChatbotEventKind": ".chatbot_events",
    "ChatbotEventStatus": ".chatbot_events",
    "build_activity_chatbot_event": ".chatbot_events",
    "build_thinking_chatbot_event": ".chatbot_events",
    "enrich_chatbot_events_with_source_attachments": ".chatbot_events",
    "project_chatbot_events": ".chatbot_events",
    "thinking_chatbot_event_id": ".chatbot_events",
    "AgentHarnessService": ".harness_service",
    "AgentHarnessStreamEvent": ".contracts",
    "AttachmentImportProgress": ".contracts",
    "AttachmentImportStatus": ".contracts",
    "DatasetAttachmentInput": "..dataset_contracts",
    "SubmitUserTurnInput": ".contracts",
    "AgentSkill": ".skill_catalog",
    "AgentSkillCatalog": ".skill_catalog",
    "ToolServices": ".tools",
    "build_agent_tools": ".tools",
    "HeadlessAgentServices": ".composition",
    "build_headless_agent_services": ".composition",
    "ToolPresentation": ".tool_presentations",
    "tool_presentation_for_name": ".tool_presentations",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> object:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(module_name, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted([*globals(), *__all__])
