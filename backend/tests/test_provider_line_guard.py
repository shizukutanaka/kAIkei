import json
import logging
from types import SimpleNamespace

import pytest

from app.services.ai.anthropic_provider import AnthropicProvider
from app.services.ai.base_provider import (
    InferenceRequest,
    InferenceResult,
    inference_result_from_line,
)
from app.services.ai.enhanced_inference import EnhancedInferenceEngine
from app.services.ai.local_llm_provider import LocalLLMProvider
from app.services.ai.openai_provider import OpenAIProvider


def _line(
    account_code: str,
    amount=1000,
    tax_rate=0.1,
    confidence=0.9,
    debit_credit: str = "debit",
) -> dict:
    return {
        "account_code": account_code,
        "account_name": f"科目{account_code}",
        "debit_credit": debit_credit,
        "amount": amount,
        "tax_rate": tax_rate,
        "tax_type": "tax_10_ex",
        "confidence": confidence,
        "reasoning": f"根拠{account_code}",
    }


def _request() -> InferenceRequest:
    return InferenceRequest(
        description="消耗品を購入",
        amount=1000,
        transaction_date="2026-12-17",
    )


def _payload(lines: list[dict]) -> str:
    return json.dumps({"lines": lines}, ensure_ascii=False)


def _mixed_payload() -> str:
    return _payload(
        [
            _line("100", amount=1000),
            _line("bad-str", amount="金額不明"),
            _line("bad-huge", amount=10**400),
            _line("bad-inf", amount="1e999"),
            _line("bad-tax", tax_rate="税率不明"),
            _line("bad-confidence", confidence=10**400),
            _line("200", amount=2000, confidence=0.8, debit_credit="credit"),
        ]
    )


def _assert_only_valid_lines(results: list[InferenceResult]) -> None:
    assert [r.account_code for r in results] == ["100", "200"]
    assert results[0] == InferenceResult(
        account_code="100",
        account_name="科目100",
        debit_credit="debit",
        amount=1000.0,
        tax_rate=0.1,
        tax_type="tax_10_ex",
        confidence=0.9,
        reasoning="根拠100",
    )
    assert results[1].amount == 2000.0
    assert results[1].debit_credit == "credit"


class _FakeOpenAICompletions:
    def __init__(self, content: str):
        self._content = content

    async def create(self, **kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self._content))]
        )


def _openai_provider(content: str) -> OpenAIProvider:
    provider = OpenAIProvider(api_key="test-key")
    completions = _FakeOpenAICompletions(content)
    provider._client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )
    return provider


class _FakeAnthropicMessages:
    def __init__(self, content: str):
        self._content = content

    async def create(self, **kwargs):
        return SimpleNamespace(content=[SimpleNamespace(text=self._content)])


def _anthropic_provider(content: str) -> AnthropicProvider:
    provider = AnthropicProvider(api_key="test-key")
    provider._client = SimpleNamespace(
        messages=_FakeAnthropicMessages(content)
    )
    return provider


class TestInferenceResultFromLine:
    def test_valid_line_matches_legacy_conversion(self):
        result = inference_result_from_line(_line("100"), source="test")

        assert result == InferenceResult(
            account_code="100",
            account_name="科目100",
            debit_credit="debit",
            amount=1000.0,
            tax_rate=0.1,
            tax_type="tax_10_ex",
            confidence=0.9,
            reasoning="根拠100",
        )

    @pytest.mark.parametrize("field", ["amount", "tax_rate", "confidence"])
    @pytest.mark.parametrize(
        "value",
        ["数値ではない", 10**400, "1e999", float("inf"), float("nan"), None],
    )
    def test_broken_numeric_line_is_skipped_with_warning(
        self, field: str, value, caplog
    ):
        line = _line("bad") | {field: value}

        with caplog.at_level(logging.WARNING, logger="app.services.ai.base_provider"):
            result = inference_result_from_line(line, source="test")

        assert result is None
        assert "Skipping malformed inference line" in caplog.text
        assert field in caplog.text

    def test_non_object_line_is_skipped(self, caplog):
        with caplog.at_level(logging.WARNING, logger="app.services.ai.base_provider"):
            assert inference_result_from_line("not an object", source="test") is None

        assert "expected object" in caplog.text

    @pytest.mark.parametrize("field", ["amount", "tax_rate", "confidence"])
    def test_missing_numeric_field_is_skipped(self, field: str, caplog):
        line = _line("bad")
        del line[field]

        with caplog.at_level(logging.WARNING, logger="app.services.ai.base_provider"):
            assert inference_result_from_line(line, source="test") is None

        assert "missing numeric field" in caplog.text


class TestOpenAIProviderLineGuard:
    async def test_broken_lines_are_skipped_and_valid_lines_remain(self):
        provider = _openai_provider(_mixed_payload())

        results = await provider.infer_journal(_request())

        _assert_only_valid_lines(results)

    async def test_all_broken_lines_return_empty_result(self):
        provider = _openai_provider(_payload([_line("bad", amount="不明")]))

        assert await provider.infer_journal(_request()) == []

    async def test_normal_response_is_unchanged(self):
        lines = [
            _line("100", amount=1000),
            _line("200", amount="2000", tax_rate="0.1", confidence="0.8", debit_credit="credit"),
        ]
        provider = _openai_provider(_payload(lines))

        results = await provider.infer_journal(_request())

        assert results == [
            InferenceResult(
                account_code="100",
                account_name="科目100",
                debit_credit="debit",
                amount=1000.0,
                tax_rate=0.1,
                tax_type="tax_10_ex",
                confidence=0.9,
                reasoning="根拠100",
            ),
            InferenceResult(
                account_code="200",
                account_name="科目200",
                debit_credit="credit",
                amount=2000.0,
                tax_rate=0.1,
                tax_type="tax_10_ex",
                confidence=0.8,
                reasoning="根拠200",
            ),
        ]


class TestAnthropicProviderLineGuard:
    async def test_broken_lines_are_skipped_and_valid_lines_remain(self):
        provider = _anthropic_provider(_mixed_payload())

        results = await provider.infer_journal(_request())

        _assert_only_valid_lines(results)


class TestLocalLLMProviderLineGuard:
    async def test_broken_lines_are_skipped_and_valid_lines_remain(self, monkeypatch):
        provider = LocalLLMProvider(api_key="test-key")

        async def fake_chat_completion(system_prompt, user_prompt, max_tokens=None):
            return _mixed_payload()

        monkeypatch.setattr(provider, "_chat_completion", fake_chat_completion)

        results = await provider.infer_journal(_request())

        _assert_only_valid_lines(results)


class TestEnhancedInferenceLineGuard:
    async def test_openai_conversion_skips_broken_lines(self):
        provider = _openai_provider(_mixed_payload())
        engine = EnhancedInferenceEngine([])

        results = await engine._call_openai(provider, "prompt")

        _assert_only_valid_lines(results)

    async def test_anthropic_conversion_skips_broken_lines(self):
        provider = _anthropic_provider(_mixed_payload())
        engine = EnhancedInferenceEngine([])

        results = await engine._call_anthropic(provider, "prompt")

        _assert_only_valid_lines(results)
