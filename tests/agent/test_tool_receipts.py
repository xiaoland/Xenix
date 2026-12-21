from dataclasses import replace

import pytest

from xenix.services.agent.chatbot_events import ChatbotEventStatus, project_tool_chatbot_event
from xenix.services.agent.skill_catalog import AgentSkill, AgentSkillCatalog
from xenix.services.llm import ToolExecutionContext
from xenix.services.storage.models import ConversationMessageKind, ConversationMessageRow, ConversationToolResultStatus


@pytest.mark.parametrize(("result", "status", "label"), [
    (None, ChatbotEventStatus.PENDING, "Searching knowledge..."),
    (ConversationToolResultStatus.SUCCEEDED, ChatbotEventStatus.COMPLETED, "Searched knowledge"),
    (ConversationToolResultStatus.FAILED, ChatbotEventStatus.FAILED, "Failed to search knowledge"),
    (ConversationToolResultStatus.CANCELLED, ChatbotEventStatus.CANCELLED, "Cancelled knowledge search"),
])
def test_tool_summary_and_status_follow_the_same_result(result, status, label):
    call = ConversationMessageRow(
        id=10, sequence_index=1, thread_id=2, kind=ConversationMessageKind.TOOL_CALL, tool_id="knowledge.lookup",
    )
    reply = None if result is None else ConversationMessageRow(
        id=11, sequence_index=2, thread_id=2, kind=ConversationMessageKind.TOOL_RESULT,
        tool_call_message_id=10, result_status=result, value_payload={},
    )
    event = project_tool_chatbot_event(call, result_message=reply)
    assert (event.status, event.summary) == (status, label)


def test_resource_tools_read_only_their_own_directory_without_activation():
    reference = AgentSkill(name="guide", description="guide", body="body", resources={"references": {"a": "说明"}})
    template = replace(reference, name="template", resources={"assets": {"a": "样例"}})
    tools = AgentSkillCatalog([reference, template]).resource_tools()
    assert [tool.name for tool in tools] == ["agent.skill.read_reference", "agent.skill.read_asset"]
    for tool, skill, kind, content in zip(
        tools, [reference, template], ["references", "assets"], ["说明", "样例"], strict=True,
    ):
        assert tool.provider_field_enums == (("skill_name", (skill.name,)),)
        result = tool.implementation(tool.input_model(skill_name=skill.name, path="a"), ToolExecutionContext(thread_id=1))
        assert result.value == {
            "skill_name": skill.name, "kind": kind, "path": "a", "content": content, "size_bytes": len(content.encode()),
        }
