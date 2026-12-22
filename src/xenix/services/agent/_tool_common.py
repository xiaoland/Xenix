"""领域工具共享的执行上下文。身份取自已暂存的调用，说明与参数分开记录。"""

from __future__ import annotations

from ...exceptions import ValidationError
from ..audit_contracts import ExecutionOrigin
from ..llm.tool_protocol import ToolExecutionContext
from .tool_inputs import AgentToolInput


def raise_if_cancelled(context: ToolExecutionContext) -> None:
    if context.cancel_requested():
        raise ValidationError("Agent run was cancelled.")


def execution_origin(context: ToolExecutionContext, inputs: AgentToolInput, explanation: str) -> ExecutionOrigin:
    return ExecutionOrigin(
        thread_id=context.thread_id,
        tool_call_message_id=context.tool_call_message_id,
        explanation=explanation,
        submitted_parameters=inputs.model_dump(
            mode="json", exclude_unset=True, exclude={"explanation", "explanations_by_model"},
        ),
    )
