"""Contrato entre ``GeminiProvider._thinking_config_for`` e o SDK google-genai instalado.

``_thinking_config_for`` é fail-open: se o SDK não conhece o campo que o
mapeamento de reasoning produz, a construção de ``ThinkingConfig`` falha e o
turno segue SEM thinking explícito. Com google-genai 1.47 isso acontecia para
toda a família Gemini 3.x (``thinking_level`` não existia no SDK) — o reasoning
effort era ignorado em silêncio. Estes testes usam o SDK real (sem mock) para
que um pin de SDK incapaz de expressar o mapeamento falhe aqui, e não em
produção.
"""

from __future__ import annotations

import pytest
from google.genai import types as genai_types

from deile.core.models.catalog import ModelHandle, ModelPricing
from deile.core.models.gemini_provider import GeminiProvider
from deile.core.models.provider_config import ProviderConfig
from deile.core.models.tier import ModelTier


def _provider(model_id: str, monkeypatch) -> GeminiProvider:
    """Constrói o provider com o SDK real; nenhuma chamada de rede é feita."""
    monkeypatch.setenv("GOOGLE_API_KEY", "fake")
    handle = ModelHandle(
        provider_id="gemini",
        model_id=model_id,
        tier=ModelTier.TIER_2,
        pricing=ModelPricing(input_per_1m_usd=0.30, output_per_1m_usd=2.50),
        context_window=1_000_000,
        capabilities=frozenset({"function_calling"}),
        display_name=model_id,
        label="test",
    )
    cfg = ProviderConfig(provider_id="gemini", api_key_env="GOOGLE_API_KEY", base_url=None)
    return GeminiProvider(handle, cfg)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model_id", "effort", "expected_level"),
    [
        ("gemini-3-flash-preview", "high", "HIGH"),
        ("gemini-3.1-pro-preview", "low", "LOW"),
        ("gemini-3.1-flash-lite", "off", "MINIMAL"),
        ("gemini-3.1-pro-preview", "off", "LOW"),
    ],
)
def test_gemini_3x_effort_becomes_thinking_level(monkeypatch, model_id, effort, expected_level):
    config = _provider(model_id, monkeypatch)._thinking_config_for(effort)

    assert isinstance(config, genai_types.ThinkingConfig), (
        "o SDK instalado não aceita thinking_level: o reasoning effort da "
        "família Gemini 3.x seria descartado em silêncio"
    )
    assert config.thinking_level is not None
    assert config.thinking_level.name == expected_level
    assert config.thinking_budget is None


@pytest.mark.unit
def test_gemini_25_effort_becomes_thinking_budget(monkeypatch):
    config = _provider("gemini-2.5-flash", monkeypatch)._thinking_config_for("high")

    assert isinstance(config, genai_types.ThinkingConfig)
    assert config.thinking_budget == 24576
    assert config.thinking_level is None


@pytest.mark.unit
@pytest.mark.parametrize("effort", [None, "", "auto"])
def test_no_explicit_effort_omits_thinking_config(monkeypatch, effort):
    assert _provider("gemini-3.5-flash", monkeypatch)._thinking_config_for(effort) is None
