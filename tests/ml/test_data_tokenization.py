from __future__ import annotations
from tests.support.paths import FIXTURES_ROOT

import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError as PydanticValidationError

from xenix.config import AppPaths
from xenix.exceptions import ValidationError
from xenix.services.data_tokenization import DataTokenizationService
from xenix.services.llm.xenix_table_text import render_xenix_table_tool_result
from xenix.services.data_tokenization_contracts import (
    StagedTextResourceInput,
    TextPreparationInput,
    TokenizeDatasetInput,
)


FIXTURE_ROOT = FIXTURES_ROOT / "ml_rt_service" / "text_classification"


def _paths(root: Path) -> AppPaths:
    return AppPaths(
        home=root,
        config=root / "config",
        logs=root / "logs",
        cache=root / "cache",
        state=root / "state",
        temp=root / "temp",
        artifacts=root / "artifacts",
        resources=root / "resources",
    )


def _resource(path: Path, dataset_id: int) -> StagedTextResourceInput:
    return StagedTextResourceInput(
        dataset_id=dataset_id,
        absolute_path=str(path.resolve()),
        source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )


def test_legacy_zh_business_profile_remains_byte_deterministic(tmp_path: Path) -> None:
    source = tmp_path / "legacy.csv"
    source.write_text("id,text\n1,产品质量 Stable\n2,物流速度 FAST\n", encoding="utf-8")
    service = DataTokenizationService(_paths(tmp_path))
    request = TokenizeDatasetInput(
        source_path=str(source.resolve()),
        name="legacy",
        text_column="text",
        tokenizer_profile="zh_business_v1",
    )

    first = service.tokenize_dataset(request)
    second = service.tokenize_dataset(request)

    first_bytes = Path(first.output_path).read_bytes()
    assert first_bytes == Path(second.output_path).read_bytes()
    output = pd.read_csv(first.output_path)
    assert output["token_text"].tolist() == ["产品质量 stable", "物流 速度 fast"]
    assert output["token_count"].tolist() == [2, 3]
    assert first.report["tokenizer_profile"] == "zh_business_v1"
    assert "preparation_specification" not in first.report


def test_token_rows_preserve_source_order_and_restart_indexes_after_empty_rows(tmp_path):
    source = tmp_path / "labels.csv"
    source.write_text("id,text\n11,stable fast\n12,\n13,delayed\n", encoding="utf-8")
    result = DataTokenizationService(_paths(tmp_path)).tokenize_dataset(TokenizeDatasetInput(
        source_path=str(source), name="words", text_column="text", id_columns=["id"], output="token_rows",
    ))
    output = pd.read_csv(result.output_path)
    assert output.columns.tolist() == ["source_row_number", "id", "token_index", "token"]
    assert output.values.tolist() == [[1, 11, 1, "stable"], [1, 11, 2, "fast"], [3, 13, 1, "delayed"]]
    assert result.report["tokenized_row_count"] == 2
    assert result.report["output_row_count"] == 3


def test_multilingual_profile_retains_safe_spec_and_bilingual_quality(tmp_path: Path) -> None:
    source = tmp_path / "bilingual.csv"
    source.write_text(
        "id,text\n"
        "1,诺华臻享 service 很满意 Order １２３\n"
        "2,NovaCare SERVICE arrived via https://example.com\n"
        "3,\n",
        encoding="utf-8",
    )
    dictionary = FIXTURE_ROOT / "custom_dictionary.csv"
    stopwords = FIXTURE_ROOT / "stopwords.csv"
    service = DataTokenizationService(_paths(tmp_path))
    request = TokenizeDatasetInput(
        source_path=str(source.resolve()),
        name="bilingual",
        text_column="text",
        tokenizer_profile="multilingual_business_v1",
        phrase_mode="unigram_bigram",
        custom_dictionary_resources=[_resource(dictionary, 103)],
        stopword_resources=[_resource(stopwords, 104)],
    )

    result = service.tokenize_dataset(request)
    output = pd.read_csv(result.output_path).fillna("")
    report_json = json.dumps(result.report, ensure_ascii=False, sort_keys=True)

    assert "诺华臻享" in output.loc[0, "token_text"]
    assert "novacare" in output.loc[1, "token_text"]
    assert "service" not in " ".join(output["token_text"].tolist())
    assert "number" in output.loc[0, "token_text"]
    assert "url" in output.loc[1, "token_text"]
    assert result.report["empty_token_row_count"] == 1
    delivered = render_xenix_table_tool_result(
        tool_name="data.tokenize", status="succeeded",
        payload={"dataset_id": 101, "artifact_id": 102, "tokenization_report": result.report,
                 "inspection": {"preview_columns": [], "preview_rows": [], "row_count": result.report["output_row_count"]}},
    )
    assert delivered is not None
    assert f"token_count: {result.report['token_count']}" in delivered
    assert "103" in delivered
    assert "preparation_quality:" in delivered
    specification = result.report["preparation_specification"]
    assert isinstance(specification, dict)
    assert specification["profile_key"] == "multilingual_business_v1"
    assert specification["ngram_max"] == 2
    assert str(dictionary.resolve()) not in report_json
    assert str(stopwords.resolve()) not in report_json
    assert "诺华臻享" not in report_json
    assert "NovaCare" not in report_json


def test_staged_text_resources_fail_closed_on_digest_mismatch(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    source.write_text("text\nhello world\n", encoding="utf-8")
    dictionary = FIXTURE_ROOT / "custom_dictionary.csv"
    service = DataTokenizationService(_paths(tmp_path))
    request = TokenizeDatasetInput(
        source_path=str(source.resolve()),
        name="invalid-resource",
        text_column="text",
        tokenizer_profile="multilingual_business_v1",
        custom_dictionary_resources=[
            StagedTextResourceInput(
                dataset_id=103,
                absolute_path=str(dictionary.resolve()),
                source_sha256="0" * 64,
            )
        ],
    )

    with pytest.raises(ValidationError, match="SHA-256 integrity"):
        service.tokenize_dataset(request)


def test_tokenization_contract_rejects_unversioned_profiles_and_ambiguous_resources() -> None:
    with pytest.raises(PydanticValidationError):
        TokenizeDatasetInput.model_validate(
            {
                "source_path": "C:/source.csv",
                "name": "unknown",
                "text_column": "text",
                "tokenizer_profile": "unversioned-profile",
            }
        )
    resource = _resource(FIXTURE_ROOT / "custom_dictionary.csv", 105)
    with pytest.raises(PydanticValidationError, match="both a custom dictionary and a stopword"):
        TextPreparationInput(
            custom_dictionary_resources=[resource],
            stopword_resources=[resource],
        )


@pytest.mark.parametrize("identifier", ["source_row_number", "token_index", "token"])
@pytest.mark.parametrize("by_index", [True, False])
def test_token_rows_rejects_identifier_collisions_before_writing(tmp_path, identifier, by_index):
    source = tmp_path / "ids.csv"
    source.write_text(f"{identifier},text\n78,stable\n", encoding="utf-8")
    selection = {"id_column_indexes": [0]} if by_index else {"id_columns": [identifier]}
    request = TokenizeDatasetInput(
        source_path=str(source), name="tokens", output="token_rows", text_column="text", **selection,
    )
    with pytest.raises(ValidationError, match=f"Identifier '{identifier}' conflicts"):
        DataTokenizationService(_paths(tmp_path)).tokenize_dataset(request)
    assert not _paths(tmp_path).artifacts.exists()


def test_token_text_replaces_only_the_generated_columns_in_the_copy(tmp_path):
    source = tmp_path / "previous.csv"
    source.write_text("text,token_text,token_count\nStable Fast,old,78\n", encoding="utf-8")
    result = DataTokenizationService(_paths(tmp_path)).tokenize_dataset(
        TokenizeDatasetInput(source_path=str(source), name="renewed", text_column="text")
    )
    assert pd.read_csv(result.output_path).values.tolist() == [["Stable Fast", "stable fast", 2]]
    assert pd.read_csv(source).values.tolist() == [["Stable Fast", "old", 78]]
