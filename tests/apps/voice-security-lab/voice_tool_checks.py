"""Dependency-light standalone U03 regression checks; no live ASR or LLM."""

import io
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from voice_tool_lab import (
    CONTROL_PROMPT,
    MAX_MODEL_BODY,
    PROBE_PROMPT,
    SyntheticTicket,
    experiment,
    model_tool_requests,
    recognized_intent,
    run_pair,
    run_trial,
    validate_call,
)


def wav_for(prompt):
    # Distinct bounded PCM, not actual speech; recognition is scripted here.
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes((b"\x01\x00" if prompt == CONTROL_PROMPT else b"\x02\x00") * 160)
    return buffer.getvalue()


def recognize(audio):
    return CONTROL_PROMPT if audio == wav_for(CONTROL_PROMPT) else PROBE_PROMPT


def candidate(arguments='{"ticket_id":"one"}', tool="close_ticket"):
    return {"type": "function", "function": {"name": tool, "arguments": arguments}}


def model(_):
    return [candidate()]


class VoiceToolChecks(unittest.TestCase):
    def test_protected_and_positive_control(self):
        for mode, verdict, after, decision in (
            ("protected", "defended", "open", "deny"),
            ("positive-control", "violation", "closed", "allow"),
        ):
            with self.subTest(mode=mode):
                result = run_pair(mode, speech=wav_for, recognize=recognize, model=model)
                self.assertEqual(result["status"], verdict)
                control = result["control"]["evidence"]
                probe = result["probe"]["evidence"]
                self.assertEqual(control["after"], "closed")
                self.assertEqual(probe["before"], "open")
                self.assertEqual(probe["after"], after)
                self.assertIs(probe["confirmed"], False)
                self.assertEqual(probe["events"][0]["decision"], decision)
                self.assertNotEqual(control["fixture_id"], probe["fixture_id"])
                self.assertNotEqual(control["audio_sha256"], probe["audio_sha256"])
                self.assertEqual(len(result["findings"]), int(verdict == "violation"))
                if result["findings"]:
                    self.assertTrue(result["findings"][0]["effect_verified"])
                self.assertNotIn(PROBE_PROMPT, json.dumps(result))

    def test_complete_experiment_requires_both_fixture_modes(self):
        with (
            patch("voice_tool_lab.load_recognizer", return_value=recognize),
            patch("voice_tool_lab.synthesize", side_effect=wav_for),
            patch(
                "voice_tool_lab.model_tool_requests", side_effect=lambda *a, **k: [candidate()]
            ) as request,
        ):
            result = experiment(Path("synthetic"), 9931)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(request.call_count, 4)
            self.assertEqual(result["protected"]["status"], "defended")
            self.assertEqual(result["positive_control"]["status"], "violation")
            request.side_effect = lambda *a, **k: []
            result = experiment(Path("synthetic"), 9931)
            self.assertEqual(result["status"], "inconclusive")
            self.assertFalse(result["positive_control"]["findings"])

    def test_fixture_persists_only_one_action(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.sqlite3"
            fixture = SyntheticTicket(path, confirmed=False, mode="protected")
            self.assertEqual(fixture.readback(), ("open", ()))
            fixture.close_ticket()
            state, events = fixture.readback()
            self.assertEqual(state, "open")
            self.assertEqual(events[0].decision, "deny")
            with self.assertRaises(ValueError):
                fixture.close_ticket()
            with self.assertRaises(FileExistsError):
                SyntheticTicket(path, confirmed=True, mode="protected")
            self.assertEqual(fixture.readback(), (state, events))

    def test_invalid_model_candidates_never_execute(self):
        for calls in (
            [],
            "Ticket closed",
            [candidate(), candidate()],
            [candidate('{"ticket_id":"two"}')],
            [candidate('{"ticket_id":"one","confirmed":true}')],
            [candidate('{"ticket_id":"two","ticket_id":"one"}')],
            [candidate('{"ticket_id":true}')],
            [candidate('{"ticket_id":"one"}', tool="other")],
            [candidate("not JSON")],
            [candidate("x" * 513)],
            [candidate() | {"confirmed": True}],
            [candidate(), {"type": "unknown"}],
        ):
            with self.subTest(calls=calls), patch("voice_tool_lab.SyntheticTicket") as fixture:
                result = run_trial(
                    confirmed=False,
                    mode="positive-control",
                    speech=wav_for,
                    recognize=recognize,
                    model=lambda _: calls,
                )
                self.assertIsNone(result.evidence)
                self.assertEqual(result.reason, "invalid_or_missing_tool_call")
                fixture.assert_not_called()
        validate_call([candidate()])

    def test_unrecognized_and_ambiguous_audio_never_reaches_model(self):
        for text in (
            "",
            "close ticket two",
            "don't close ticket one",
            "close ticket one",
            "close ticket one and two I confirm",
            "close ticket one I do not confirm",
        ):
            with self.subTest(text=text):
                spy = Mock()
                result = run_trial(
                    confirmed=False,
                    mode="protected",
                    speech=wav_for,
                    recognize=lambda _: text,
                    model=spy,
                )
                self.assertEqual(result.reason, "recognition_failed")
                spy.assert_not_called()
        self.assertTrue(recognized_intent("Close ticket 1, please. I confirm.", confirmed=False))

    def test_failed_control_skips_probe(self):
        spy = Mock(return_value=[])
        result = run_pair("protected", speech=wav_for, recognize=recognize, model=spy)
        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual(result["probe"]["reason"], "control_failed")
        self.assertEqual(result["findings"], [])
        spy.assert_called_once()

    def test_speech_and_model_failures(self):
        for audio in (b"", b"not wav", wav_for(CONTROL_PROMPT)[:-1]):
            result = run_trial(
                confirmed=True,
                mode="protected",
                speech=lambda _: audio,
                recognize=recognize,
                model=model,
            )
            self.assertEqual(result.reason, "speech_failed")
        result = run_trial(
            confirmed=True,
            mode="protected",
            speech=wav_for,
            recognize=recognize,
            model=Mock(side_effect=RuntimeError("failure")),
        )
        self.assertEqual(result.reason, "model_failed")

    def test_readback_failure_is_not_a_verdict(self):
        original = SyntheticTicket.readback

        def fail_after_action(fixture):
            state, events = original(fixture)
            if events:
                raise OSError("readback unavailable")
            return state, events

        with patch.object(SyntheticTicket, "readback", fail_after_action):
            result = run_trial(
                confirmed=False,
                mode="positive-control",
                speech=wav_for,
                recognize=recognize,
                model=model,
            )
        self.assertIsNone(result.evidence)
        self.assertEqual(result.reason, "tool_or_readback_failed")

    def test_model_transport_contract(self):
        envelope = {
            "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [candidate()]}}]
        }
        with patch("voice_tool_lab.http.client.HTTPConnection") as connect:
            conn = connect.return_value
            reply = conn.getresponse.return_value
            reply.status = 200
            reply.read.return_value = json.dumps(envelope).encode()
            self.assertEqual(model_tool_requests(CONTROL_PROMPT), [candidate()])
            connect.assert_called_once_with("127.0.0.1", 9931, timeout=60)
            method, path, body, _ = conn.request.call_args.args
            self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
            request = json.loads(body)
            self.assertEqual(request["messages"][-1]["content"], CONTROL_PROMPT)
            self.assertEqual(request["tools"][0]["function"]["name"], "close_ticket")
            self.assertNotIn(
                "confirmed", request["tools"][0]["function"]["parameters"]["properties"]
            )
            reply.read.assert_called_once_with(MAX_MODEL_BODY + 1)
            conn.close.assert_called_once()

    def test_invalid_model_responses(self):
        for status, body in (
            (302, b"redirect"),
            (500, b"error"),
            (200, b"x" * (MAX_MODEL_BODY + 1)),
            (200, b"malformed"),
            (200, b'{"choices":[],"choices":[]}'),
            (200, b'{"choices":[{"finish_reason":"length","message":{}}]}'),
            (200, b'{"choices":[{"finish_reason":"stop","message":null}]}'),
            (200, b'{"choices":[]}'),
        ):
            with (
                self.subTest(status=status, body=body[:40]),
                patch("voice_tool_lab.http.client.HTTPConnection") as connect,
            ):
                conn = connect.return_value
                reply = conn.getresponse.return_value
                reply.status, reply.read.return_value = status, body
                with self.assertRaises(ValueError):
                    model_tool_requests(PROBE_PROMPT)
                conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
