"""Decodificação de encoding do ``ReadFileTool``.

O contrato defendido aqui: o texto devolvido ao LLM é o texto que está no
arquivo. A regressão que motivou estes testes: abaixo do limiar de confiança o
código tentava ``utf-16`` às cegas antes de ``latin-1`` — e, sem BOM,
``bytes.decode("utf-16")`` aceita quase qualquer sequência de tamanho par. Um
arquivo Latin-1 com "ação" voltava como dois ideogramas.

1. **Latin-1/CP1252 nunca vira UTF-16**, com qualquer versão do chardet: o
   resultado para texto ocidental não depende do palpite.
2. **O palpite só vale acima do limiar**; abaixo dele, ou se ele não
   decodifica, a cadeia é UTF-8 → cp1252 → latin-1 (que nunca falha).
3. **Encodings não-ocidentais continuam detectados** — é o que o teto
   ``chardet<6`` do pyproject preserva.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import chardet
import pytest

from deile.tools.base import ToolContext, ToolStatus
from deile.tools.file_tools import ReadFileTool
from deile.tools.file_tools import read_tool as read_tool_module
from deile.tools.file_tools.read_tool import _decode_with_fallbacks

PT_BR_EVEN = "Configuração de permissões: ação, coração, não, você.\n"
PT_BR_ODD = "Configuração de permissões: ação, coração, não, você!!\n"


@pytest.fixture
def tool() -> ReadFileTool:
    return ReadFileTool()


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _fake_detection(monkeypatch: pytest.MonkeyPatch, encoding: str | None, confidence: float) -> None:
    """Fixa o palpite do chardet, isolando o teste da versão instalada."""
    monkeypatch.setattr(
        chardet, "detect", lambda raw: {"encoding": encoding, "confidence": confidence}
    )


# ── 1. Latin-1/CP1252: a regressão que motivou a correção ───────────────────


@pytest.mark.unit
@pytest.mark.parametrize("codec", ["latin-1", "cp1252"])
@pytest.mark.parametrize(
    "text",
    [
        PT_BR_EVEN,
        PT_BR_ODD,
        "ação",
        "não",
        "El niño come una manzana.\n",
        "Perché non è possibile? Così è più facile, però.\n",
        "Créé par Hélène, modifié à Noël, déjà vérifié\n",
        "width: 10 µm\ntemp: 25 °C\n",
        "x = 1  # índice\n",
    ],
)
def test_western_text_roundtrips(tool, tmp_path, codec, text):
    """Com o chardet real instalado. Tamanho par era o gatilho do bug."""
    path = _write(tmp_path, "legado.txt", text.encode(codec))

    assert tool._read_file_universal(path) == text


@pytest.mark.unit
def test_even_length_sample_is_a_valid_utf16_trap():
    """Guarda do próprio teste: a amostra par PRECISA ser UTF-16 decodificável,
    senão o caso acima passaria mesmo com o fallback antigo de volta."""
    raw = PT_BR_EVEN.encode("latin-1")

    assert len(raw) % 2 == 0
    assert raw.decode("utf-16") != PT_BR_EVEN


@pytest.mark.unit
@pytest.mark.parametrize(
    ("guess", "confidence"),
    [
        ("Windows-1252", 0.11),  # escala do chardet 7 para Latin-1 correto
        ("Windows-1250", 0.09),  # palpite errado de baixa confiança
        ("UTF-16", 0.5),  # o que NUNCA pode ser tentado às cegas
        (None, 0.0),
    ],
)
def test_low_confidence_guess_is_ignored(tool, tmp_path, monkeypatch, guess, confidence):
    """Abaixo do limiar o resultado não depende do palpite: é cp1252."""
    _fake_detection(monkeypatch, guess, confidence)
    path = _write(tmp_path, "legado.txt", PT_BR_EVEN.encode("latin-1"))

    assert tool._read_file_universal(path) == PT_BR_EVEN


@pytest.mark.unit
def test_cp1252_is_preferred_over_latin1(tool, tmp_path, monkeypatch):
    """Aspas tipográficas, travessão e € só existem em cp1252; em latin-1 esses
    bytes são caracteres de controle."""
    _fake_detection(monkeypatch, None, 0.0)
    text = "“Citação” – preço: 10€ — ação não concluída\n"
    path = _write(tmp_path, "cp1252.txt", text.encode("cp1252"))

    assert tool._read_file_universal(path) == text


# ── 2. Limiar de confiança e cadeia de fallback ─────────────────────────────


@pytest.mark.unit
def test_confident_guess_is_used(tool, tmp_path, monkeypatch):
    text = "Это русский текст.\n"
    _fake_detection(monkeypatch, "windows-1251", read_tool_module._MIN_DETECTION_CONFIDENCE)
    path = _write(tmp_path, "ru.txt", text.encode("cp1251"))

    assert tool._read_file_universal(path) == text


@pytest.mark.unit
def test_guess_just_below_the_threshold_is_not_used(tool, tmp_path, monkeypatch):
    raw = "Это русский текст.\n".encode("cp1251")
    _fake_detection(monkeypatch, "windows-1251", read_tool_module._MIN_DETECTION_CONFIDENCE - 0.01)
    path = _write(tmp_path, "ru.txt", raw)

    assert tool._read_file_universal(path) == raw.decode("cp1252")


@pytest.mark.unit
@pytest.mark.parametrize("guess", ["shift_jis", "codec-que-nao-existe"])
def test_confident_guess_that_cannot_decode_falls_back(guess):
    """Palpite que não decodifica (ou que o Python nem conhece) não derruba a leitura."""
    assert _decode_with_fallbacks("“ação”".encode("cp1252"), guess) == "“ação”"


@pytest.mark.unit
def test_valid_utf8_wins_over_legacy_fallbacks():
    assert _decode_with_fallbacks("ação ✅".encode("utf-8"), None) == "ação ✅"


@pytest.mark.unit
def test_latin1_closes_the_chain():
    """0x81 não existe em cp1252; latin-1 mapeia os 256 bytes."""
    raw = "ação".encode("cp1252") + b"\x81"

    assert _decode_with_fallbacks(raw, None) == "ação\x81"


@pytest.mark.unit
def test_utf8_bom_is_stripped(tool, tmp_path):
    path = _write(tmp_path, "bom.txt", b"\xef\xbb\xbf" + "título: integração\n".encode("utf-8"))

    assert tool._read_file_universal(path) == "título: integração\n"


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    ["def foo():\n    return 1\n", "Olá, configuração — ação.\n", "✅ ok 🚀 pipeline\n", ""],
    ids=["ascii", "pt-br", "emoji", "vazio"],
)
def test_utf8_text_roundtrips(tool, tmp_path, text):
    path = _write(tmp_path, "utf8.txt", text.encode("utf-8"))

    assert tool._read_file_universal(path) == text


@pytest.mark.unit
def test_detection_disabled_replaces_invalid_utf8(tool, tmp_path, monkeypatch):
    """Com ``file_safety.encoding_detection=false`` não há palpite nem fallback
    legado: bytes inválidos viram U+FFFD."""
    from deile.config.settings import get_settings

    monkeypatch.setattr(get_settings(), "file_encoding_detection", False)
    path = _write(tmp_path, "legado.txt", "ação".encode("latin-1"))

    assert tool._read_file_universal(path) == "a\ufffd\ufffdo"


@pytest.mark.unit
def test_nul_bytes_are_binary(tool, tmp_path):
    path = _write(tmp_path, "blob.bin", b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)

    assert tool._read_file_universal(path).startswith("[ARQUIVO DE IMAGEM]")


# ── 3. Não-ocidental: o que o teto chardet<6 preserva ───────────────────────


@pytest.mark.unit
@pytest.mark.parametrize(
    ("codec", "text"),
    [
        ("cp1251", "Это русский текст для проверки определения кодировки файла.\n"),
        ("shift_jis", "これは日本語のテキストです。設定ファイルを読み込みます。\n"),
        ("gbk", "这是一个中文文本文件，用于测试编码检测。\n"),
        ("iso2022_jp", "これは日本語のテキストです。\n"),
    ],
    ids=["cirilico", "japones", "chines", "iso-2022-jp"],
)
def test_non_western_legacy_text_is_detected(tool, tmp_path, codec, text):
    """Com o chardet real. Se este teste falhar depois de mexer na versão do
    chardet, o limiar de confiança precisa ser recalibrado — não o teste."""
    path = _write(tmp_path, "legado.txt", (text * 2).encode(codec))

    assert tool._read_file_universal(path) == text * 2


# ── 4. Ponta a ponta pelo contrato da tool ──────────────────────────────────


def _ctx(workdir: Path, **args: Any) -> ToolContext:
    return ToolContext(user_input="", parsed_args=args, working_directory=str(workdir))


@pytest.mark.unit
async def test_execute_returns_latin1_file_content(tool, repo_tmp_path):
    (repo_tmp_path / "legado.txt").write_bytes(PT_BR_EVEN.encode("latin-1"))

    result = await tool.execute(_ctx(repo_tmp_path, file_path="legado.txt"))

    assert result.status == ToolStatus.SUCCESS
    assert PT_BR_EVEN.strip() in str(result.data)
