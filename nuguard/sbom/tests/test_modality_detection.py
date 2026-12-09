"""Voice, image and video modality inference (issue #449)."""

from __future__ import annotations

from pathlib import Path

import pytest

from nuguard.sbom import AiSbomConfig, AiSbomExtractor
from nuguard.sbom.core.application_summary import infer_modalities_support
from nuguard.sbom.models import AiSbomDocument


def _infer(*files: tuple[str, str]) -> dict[str, bool]:
    return infer_modalities_support([], list(files))


def _extract(root: Path) -> AiSbomDocument:
    return AiSbomExtractor().extract_from_path(root, AiSbomConfig(enable_llm=False))


@pytest.mark.parametrize(
    ("name", "content"),
    [
        (
            "openai_audio.py",
            "client = OpenAI()\nclient.audio.transcriptions.create(model='whisper-1', file=f)\n",
        ),
        (
            "azure_speech.py",
            "import azure.cognitiveservices.speech as speechsdk\n"
            "cfg = speechsdk.SpeechConfig(subscription=key, region=region)\n",
        ),
        (
            "realtime.ts",
            "const rt = client.beta.realtime;\nconst model = 'gpt-4o-realtime-preview';\n",
        ),
        ("tts.py", "import pyaudio\nimport pyttsx3\n"),
        (
            "mic.ts",
            "const ctx = new AudioContext();\nconst rec = new webkitSpeechRecognition();\n",
        ),
        (
            "eleven.py",
            "from elevenlabs.client import ElevenLabs\nclient = ElevenLabs(api_key=key)\n",
        ),
    ],
)
def test_voice_apis_in_python_and_typescript_are_detected(name: str, content: str) -> None:
    assert _infer((name, content))["voice"] is True


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("vision.py", "content = [{'type': 'image_url', 'image_url': {'url': url}}]\n"),
        ("gen.py", "client.images.generate(model='gpt-image-1', prompt=prompt)\n"),
        ("ocr.py", "import pytesseract\ntext = pytesseract.image_to_string(img)\n"),
        ("responses.ts", "const part = { type: 'input_image', image_url: url };\n"),
    ],
)
def test_image_apis_in_python_and_typescript_are_detected(name: str, content: str) -> None:
    assert _infer((name, content))["image"] is True


def test_video_capture_apis_are_detected() -> None:
    content = "cap = cv2.VideoCapture(0)\nout = cv2.VideoWriter('o.mp4', fourcc, 20.0, size)\n"
    assert _infer(("cam.py", content))["video"] is True


def test_a_single_match_is_not_enough() -> None:
    support = _infer(("sms.py", "import twilio\n"))
    assert support["text"] is True
    assert support["voice"] is False


def test_unrelated_words_do_not_trigger_modalities() -> None:
    support = _infer(("billing.py", "def send_invoice(invoice):\n    return invoice\n"))
    assert support == {"text": True, "voice": False, "image": False, "video": False}


def test_documentation_mentions_do_not_count() -> None:
    prose = "We use whisper and elevenlabs. Whisper handles transcription.\n"
    assert _infer(("README.md", prose))["voice"] is False
    assert _infer(("docs/guide.mdx", prose))["voice"] is False
    assert _infer(("app.py", prose))["voice"] is True


def test_lockfile_entries_do_not_count() -> None:
    lock = '"ffmpeg-static": "5.2.0",\n"ffmpeg-static": "5.2.0"\n'
    assert _infer(("package-lock.json", lock))["video"] is False
    assert _infer(("sub/yarn.lock", lock))["video"] is False
    assert _infer(("package.json", lock))["video"] is True


def test_signals_beyond_the_first_200_files_are_found() -> None:
    files = [(f"mod{i}.py", "x = 1\n") for i in range(250)]
    files.append(("late.py", "import pyaudio\nimport sounddevice\n"))
    assert infer_modalities_support([], files)["voice"] is True


def test_extractor_reports_voice_for_a_python_app(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(
        "import azure.cognitiveservices.speech as speechsdk\n"
        "cfg = speechsdk.SpeechConfig(subscription=key, region=region)\n"
    )
    doc = _extract(tmp_path)
    assert doc.summary is not None
    assert doc.summary.modality_support["voice"] is True
    assert "VOICE" in doc.summary.modalities


def test_extractor_reports_voice_for_a_typescript_app(tmp_path: Path) -> None:
    (tmp_path / "voice.ts").write_text(
        "const ctx = new AudioContext();\nconst rec = new webkitSpeechRecognition();\n"
    )
    doc = _extract(tmp_path)
    assert doc.summary is not None
    assert doc.summary.modality_support["voice"] is True


def test_extractor_ignores_voice_words_that_only_appear_in_a_readme(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("whisper elevenlabs whisper\n")
    (tmp_path / "app.py").write_text("print('hello')\n")
    doc = _extract(tmp_path)
    assert doc.summary is not None
    assert doc.summary.modality_support["voice"] is False


@pytest.mark.parametrize(
    ("content", "modality", "has_input", "has_output"),
    [
        (
            "client.audio.transcriptions.create(file=f)",
            "voice",
            True,
            False,
        ),
        (
            "client.audio.speech.create(input=text)",
            "voice",
            False,
            True,
        ),
        (
            "client.audio.transcriptions.create(file=f)\nclient.audio.speech.create(input=text)",
            "voice",
            True,
            True,
        ),
        (
            "const part = {type: 'input_image'};",
            "image",
            True,
            False,
        ),
        (
            "client.images.generate(prompt=text)",
            "image",
            False,
            True,
        ),
        (
            "client.images.edit(image=f)",
            "image",
            True,
            True,
        ),
    ],
)
def test_directional_modality_detection(
    content: str,
    modality: str,
    has_input: bool,
    has_output: bool,
) -> None:
    support = _infer(("app.py", content))
    assert support[modality] is True
    assert support[f"{modality}_input"] is has_input
    assert support[f"{modality}_output"] is has_output


def test_ambiguous_voice_direction_remains_unknown() -> None:
    support = _infer(("app.py", "import twilio\nimport webrtc\n"))
    assert support["voice"] is True
    assert "voice_input" not in support
    assert "voice_output" not in support


def test_directional_detection_ignores_documentation() -> None:
    support = _infer(
        ("README.md", "client.images.generate(prompt=text)"),
        ("app.py", "print('hello')"),
    )
    assert "image_input" not in support
    assert "image_output" not in support


def test_directional_signals_in_late_files() -> None:
    files = [(f"module{i}.py", "x = 1") for i in range(250)]
    files.append(("late.py", "client.audio.speech.create(input=text)"))
    support = infer_modalities_support([], files)
    assert support["voice_output"] is True
    assert support["voice_input"] is False


def test_extractor_preserves_aggregate_modality_names(
    tmp_path: Path,
) -> None:
    (tmp_path / "app.py").write_text(
        "from openai import OpenAI\nclient = OpenAI()\nclient.images.generate(prompt='example')\n"
    )
    doc = _extract(tmp_path)
    assert doc.summary is not None
    assert doc.summary.modality_support["image_output"] is True
    assert doc.summary.modality_support["image_input"] is False
    assert "IMAGE" in doc.summary.modalities
    assert "IMAGE_OUTPUT" not in doc.summary.modalities

    restored = AiSbomDocument.model_validate_json(doc.model_dump_json())
    assert restored.summary is not None
    assert restored.summary.modality_support == doc.summary.modality_support


@pytest.mark.parametrize(
    ("content", "modality"),
    [
        (
            "import livekit\nclient.audio.speech.create(input=text)",
            "voice",
        ),
        (
            "import cv2\nclient.images.generate(prompt=text)",
            "image",
        ),
    ],
)
def test_ambiguous_input_is_not_classified_as_absent(
    content: str,
    modality: str,
) -> None:
    support = _infer(("app.py", content))

    assert support[modality] is True
    assert support[f"{modality}_output"] is True
    assert f"{modality}_input" not in support


@pytest.mark.parametrize(
    "identifier",
    ["ocr", "stt", "tts", "pil", "whisper"],
)
def test_bare_identifiers_are_not_directional_evidence(
    identifier: str,
) -> None:
    support = _infer(("app.py", f"{identifier} = 1\nprint({identifier})"))
    assert not {
        "voice_input",
        "voice_output",
        "image_input",
        "image_output",
    }.intersection(support)


@pytest.mark.parametrize(
    ("content", "key"),
    [
        ("import pytesseract", "image_input"),
        ("import whisper", "voice_input"),
        ("import pyttsx3", "voice_output"),
        ("new SpeechRecognizer(config)", "voice_input"),
        ("new SpeechSynthesizer(config)", "voice_output"),
        ("client.images.generate(prompt=text)", "image_output"),
    ],
)
def test_specific_sdk_usage_is_directional_evidence(
    content: str,
    key: str,
) -> None:
    assert _infer(("app.py", content))[key] is True


def test_unrelated_tts_identifier_does_not_change_voice_direction() -> None:
    support = _infer(
        (
            "app.py",
            "tts = 1\nclient.audio.transcriptions.create(file=f)",
        )
    )
    assert support["voice_input"] is True
    assert support["voice_output"] is False
