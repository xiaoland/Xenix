from __future__ import annotations

from types import SimpleNamespace

from xenix.services import answer_ui
from xenix.ui.conversation.shimmer import PENDING_LINK, LinkReadiness, mark_pending_links


DOC = (
    "先看结论。\n\n"
    "<script>\nconst [n, setN] = useState(2)\n</script>\n\n"
    "<Metric\n  label=\"份数\"\n  value={n}\n/>\n\n"
    "收尾一句。"
)


def test_stream_parts_grow_into_the_final_document():
    seen = []
    for end in range(1, len(DOC) + 1):
        parts, _ = answer_ui.stream_parts(DOC[:end])
        kinds = [kind for kind, _ in parts]
        assert "pending" not in kinds[:-1]
        seen.append(parts)
    assert seen[-1] == answer_ui.split_document(DOC).parts


def test_stream_parts_hold_back_a_half_typed_tag():
    parts, _ = answer_ui.stream_parts("先看结论。\n\n<Met")
    assert [kind for kind, _ in parts] == ["markdown"]
    assert "<Met" not in parts[0][1]


def test_unclosed_component_is_pending_until_it_closes():
    parts, _ = answer_ui.stream_parts('先看结论。\n\n<Metric\n  label="份数"\n')
    assert parts[-1][0] == "pending"
    closed, _ = answer_ui.stream_parts('先看结论。\n\n<Metric\n  label="份数"\n/>\n')
    assert closed[-1][0] == "jsx"


def test_v1_preview_shows_only_the_prose_before_its_block():
    assert answer_ui.preview_text("结论\n```xenix-ui\nfunction Answer(){", answer_ui.MARKER) == "结论"
    assert answer_ui.preview_text("结论\n~~~xen", answer_ui.MARKER) == "结论"
    assert answer_ui.preview_text("结论\n~~~xen", answer_ui.DOCUMENT_MARKER) == "结论\n~~~xen"


def _ready(pending: set[str]) -> LinkReadiness:
    def resolve(uri: str):
        if uri == "artifact://9":
            raise LookupError(uri)
        return SimpleNamespace(ready_to_open=uri not in pending)

    return LinkReadiness(resolve)


def test_links_without_a_destination_are_marked_pending():
    text, waiting = mark_pending_links(
        "见 [明细](artifact://1)、[草稿](artifact://2)、[丢失](artifact://9)、[官网](https://example.com)",
        _ready({"artifact://2"}),
    )
    assert waiting
    assert "[明细](artifact://1)" in text
    assert f"[草稿]({PENDING_LINK}artifact://2)" in text
    assert f"[丢失]({PENDING_LINK}artifact://9)" in text
    assert "[官网](https://example.com)" in text


def test_images_and_ready_links_are_left_alone():
    source = "![图](artifact://2) 和 [明细](artifact://1)"
    text, waiting = mark_pending_links(source, _ready({"artifact://2"}))
    assert text == source and not waiting


def test_a_link_still_being_written_is_pending():
    text, _ = mark_pending_links("测算明细见 [毛利空间", LinkReadiness(None), partial=True)
    assert text.endswith(f"[毛利空间]({PENDING_LINK})")
    text, _ = mark_pending_links("测算明细见 [毛利空间](artifact://1", LinkReadiness(None), partial=True)
    assert text.endswith(f"[毛利空间]({PENDING_LINK})")


def test_readiness_is_remembered_once_ready():
    calls = []

    def resolve(uri: str):
        calls.append(uri)
        return SimpleNamespace(ready_to_open=len(calls) > 1)

    ready = LinkReadiness(resolve)
    assert not ready("artifact://1")
    assert ready("artifact://1")
    assert ready("artifact://1")
    assert len(calls) == 2


def test_new_threads_are_written_as_answer_documents():
    from xenix.services.agent.onboarding import onboarding_system_prompt

    prompt = "BASE" + answer_ui.INSTRUCTIONS
    assert answer_ui.interactive_prompt(prompt) == answer_ui.DOCUMENT_MARKER
    assert answer_ui.interactive_prompt(onboarding_system_prompt(prompt)) == answer_ui.DOCUMENT_MARKER
