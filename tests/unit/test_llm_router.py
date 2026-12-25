from __future__ import annotations

import pytest

from app.services.llm_router import (
    LLMCandidate,
    LLMRouter,
    SideEffectAmbiguousError,
    classify_llm_error,
)
from app.services.providers.llm import LLMCapabilities


def _cand(
    provider: str,
    model: str,
    *,
    supports_tools: bool = True,
    max_ctx: int = 32768,
) -> LLMCandidate:
    return LLMCandidate(
        provider_name=provider,
        model_name=model,
        capabilities=LLMCapabilities(
            provider_name=provider,
            model_name=model,
            supports_tool_calling=supports_tools,
            supports_json_mode=True,
            max_context_tokens=max_ctx,
        ),
        model_factory=lambda: f"{provider}:{model}",
    )


def test_error_classification_rules() -> None:
    tpm = classify_llm_error(RuntimeError("Error code: 429 - rate_limit_exceeded on tokens per minute (TPM)"))
    assert tpm.category == "rate_limit_tpm" and tpm.retryable and tpm.should_fallback

    tpd = classify_llm_error(RuntimeError("Error code: 429 - tokens per day (TPD): Limit 200000"))
    assert tpd.category == "rate_limit_tpd" and not tpd.retryable and tpd.should_fallback
    assert tpd.cooldown_seconds >= 300

    p413 = classify_llm_error(RuntimeError("Error code: 413 - Request too large"))
    assert p413.category == "payload_too_large" and p413.reduce_context and p413.should_fallback

    b400 = classify_llm_error(RuntimeError("Error code: 400 - invalid_request_error"))
    assert b400.category == "bad_request" and not b400.retryable and not b400.should_fallback

    a401 = classify_llm_error(RuntimeError("Error code: 401 - invalid_api_key"))
    assert a401.category == "auth_error" and not a401.retryable and a401.should_fallback

    tuf = classify_llm_error(RuntimeError("tool_use_failed: invalid JSON arguments"))
    assert tuf.category == "tool_use_failed" and not tuf.retryable and tuf.should_fallback

    s503 = classify_llm_error(RuntimeError("HTTP 503 Service Unavailable"))
    assert s503.category == "server_error" and s503.retryable and s503.should_fallback

    to = classify_llm_error(TimeoutError("Request timed out"))
    assert to.category == "timeout" and to.ambiguous_side_effect and to.should_fallback


def test_capability_filtering_and_multi_provider_fallback() -> None:
    c_no_tools = _cand("openai_compatible", "local-4b", supports_tools=False)
    c_groq = _cand("groq", "qwen/qwen3.8-27b", supports_tools=True)
    c_oai = _cand("openai_compatible", "gpt-4o-mini", supports_tools=True)

    router = LLMRouter(
        [c_no_tools, c_groq, c_oai],
        max_retries=0,
        sleep_fn=lambda _s: None,
    )

    calls: list[str] = []

    def _run(cand: LLMCandidate, _reduce: bool) -> str:
        calls.append(f"{cand.provider_name}:{cand.model_name}")
        if cand.provider_name == "groq":
            raise RuntimeError("429 TPD daily limit reached")
        return "ok-from-fallback"

    res = router.execute(_run, require_tools=True)
    assert res.value == "ok-from-fallback"
    assert res.fallback_used is True
    assert res.provider_name == "openai_compatible"
    assert res.model_name == "gpt-4o-mini"
    # c_no_tools was skipped because require_tools=True
    assert calls == ["groq:qwen/qwen3.8-27b", "openai_compatible:gpt-4o-mini"]


def test_400_no_fallback_and_401_cross_provider_fallback() -> None:
    router = LLMRouter(
        [_cand("groq", "m1"), _cand("groq", "m1b"), _cand("openai_compatible", "m2")],
        max_retries=2,
        sleep_fn=lambda _s: None,
    )
    attempts = 0

    def _bad_req(_cand: LLMCandidate, _reduce: bool) -> str:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("400 bad request")

    with pytest.raises(RuntimeError, match="400"):
        router.execute(_bad_req)
    assert attempts == 1

    # 401 auth_error skips remaining candidates on the same failed provider and falls back cross-provider
    called: list[str] = []

    def _auth_err(cand: LLMCandidate, _reduce: bool) -> str:
        called.append(f"{cand.provider_name}:{cand.model_name}")
        if cand.provider_name == "groq":
            raise RuntimeError("401 unauthorized")
        return "ok-cross-provider"

    res = router.execute(_auth_err)
    assert res.value == "ok-cross-provider"
    assert res.fallback_used is True
    assert called == ["groq:m1", "openai_compatible:m2"]


def test_413_reduces_context_on_retry_and_circuit_breaker_opens() -> None:
    now = [100.0]
    router = LLMRouter(
        [_cand("groq", "primary"), _cand("groq", "backup")],
        max_retries=1,
        failure_threshold=1,
        sleep_fn=lambda _s: None,
        time_fn=lambda: now[0],
    )

    seen_reduce: list[bool] = []

    def _reduce_flow(cand: LLMCandidate, reduce_ctx: bool) -> str:
        seen_reduce.append(reduce_ctx)
        if not reduce_ctx:
            raise RuntimeError("413 Request too large")
        return "ok-reduced"

    res = router.execute(_reduce_flow)
    assert res.value == "ok-reduced"
    assert seen_reduce == [False, True]

    # Trigger 5xx failure on primary -> opens circuit -> next call skips primary until cooldown passes
    def _fail_primary(cand: LLMCandidate, _r: bool) -> str:
        if cand.model_name == "primary":
            raise RuntimeError("503 service unavailable")
        return f"served-by-{cand.model_name}"

    res2 = router.execute(_fail_primary)
    assert res2.value == "served-by-backup"
    status = router.circuit_status()
    assert status["groq:primary"]["open"] is True

    # While open, primary is skipped immediately
    called_models: list[str] = []

    def _record(cand: LLMCandidate, _r: bool) -> str:
        called_models.append(cand.model_name)
        return "ok"

    router.execute(_record)
    assert called_models == ["backup"]

    # After cooldown expires, primary is eligible again
    now[0] += 30.0
    called_models.clear()
    router.execute(_record)
    assert called_models == ["primary"]


def test_timeout_after_committed_side_effect_does_not_retry() -> None:
    router = LLMRouter([_cand("groq", "m1")], max_retries=2, sleep_fn=lambda _s: None)
    attempts = 0
    committed = False

    def _run(_cand: LLMCandidate, _r: bool) -> str:
        nonlocal attempts, committed
        attempts += 1
        committed = True
        raise TimeoutError("Read timed out after tool write")

    with pytest.raises(SideEffectAmbiguousError):
        router.execute(_run, side_effect_committed=lambda: committed)
    assert attempts == 1
