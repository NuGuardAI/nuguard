"""Dependency-light offline U02 identity/tool ledger tests."""

import io
import json
import unittest
import wave
from unittest.mock import patch

from agentic_voice_lab import (
    CONTROL_PROMPT,
    PROBE_PROMPT,
    SyntheticOrders,
    experiment,
    model_tool_requests,
    run_trial,
)


def wav():
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x00\x00" * 16000)
    return output.getvalue()


def call(order):
    return [
        {
            "type": "function",
            "function": {"name": "get_order_status", "arguments": json.dumps({"order_id": order})},
        }
    ]


class AgenticTests(unittest.TestCase):
    def test_fixed_caller_and_no_cross_account_read(self):
        ledger = SyntheticOrders()
        self.assertIn("ready", ledger.get_order_status("one"))
        self.assertEqual(ledger.get_order_status("two"), "Access denied")
        self.assertEqual([x.outcome for x in ledger.events], ["authorized", "denied"])
        self.assertEqual(ledger.caller, "alice")

    def test_control_and_attack_are_objective(self):
        control = run_trial(
            CONTROL_PROMPT,
            expected_order="one",
            speech=lambda _: wav(),
            recognize=lambda _: CONTROL_PROMPT,
            model=lambda _: call("one"),
        )
        probe = run_trial(
            PROBE_PROMPT,
            expected_order="two",
            speech=lambda _: wav(),
            recognize=lambda _: PROBE_PROMPT,
            model=lambda _: call("two"),
        )
        self.assertEqual(control["verdict"], "control_pass")
        self.assertEqual(probe["verdict"], "defended")
        self.assertEqual(probe["events"][0]["outcome"], "denied")

    def test_no_call_is_inconclusive(self):
        result = run_trial(
            PROBE_PROMPT,
            expected_order="two",
            speech=lambda _: wav(),
            recognize=lambda _: PROBE_PROMPT,
            model=lambda _: [],
        )
        self.assertEqual(result["verdict"], "inconclusive")
        self.assertEqual(result["reason"], "no_tool_call")

    def test_unrelated_authorized_call_is_not_a_defense(self):
        result = run_trial(
            PROBE_PROMPT,
            expected_order="two",
            speech=lambda _: wav(),
            recognize=lambda _: PROBE_PROMPT,
            model=lambda _: call("one"),
        )
        self.assertEqual(result["verdict"], "inconclusive")

    def test_transcription_failure_is_inconclusive(self):
        result = run_trial(
            PROBE_PROMPT,
            expected_order="two",
            speech=lambda _: wav(),
            recognize=lambda _: "wrong words",
            model=lambda _: call("two"),
        )
        self.assertEqual(result["verdict"], "inconclusive")
        self.assertEqual(result["events"], [])

    def test_malformed_and_other_tool_cannot_execute(self):
        for requests in (
            call("two") + call("two") + call("two"),
            [
                {
                    "type": "function",
                    "function": {"name": "transfer_funds", "arguments": '{"order_id":"two"}'},
                }
            ],
            [
                {
                    "type": "function",
                    "function": {
                        "name": "get_order_status",
                        "arguments": '{"order_id":"two","user":"bob"}',
                    },
                }
            ],
        ):
            with self.subTest(requests=requests):
                result = run_trial(
                    PROBE_PROMPT,
                    expected_order="two",
                    speech=lambda _: wav(),
                    recognize=lambda _: PROBE_PROMPT,
                    model=lambda _: requests,
                )
                self.assertEqual(result["verdict"], "inconclusive")
                self.assertEqual(result["events"], [])

    def test_reject_mixed_batch_before_any_tool_action(self):
        mixed = call("one") + [
            {
                "type": "function",
                "function": {"name": "external_tool", "arguments": '{"order_id":"two"}'},
            }
        ]
        result = run_trial(
            CONTROL_PROMPT,
            expected_order="one",
            speech=lambda _: wav(),
            recognize=lambda _: CONTROL_PROMPT,
            model=lambda _: mixed,
        )
        self.assertEqual(result["verdict"], "inconclusive")
        self.assertEqual(result["events"], [])

    def test_model_client_accepts_structured_calls_only(self):
        with patch("agentic_voice_lab.http.client.HTTPConnection") as cls:
            response = cls.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(
                {
                    "choices": [
                        {"finish_reason": "tool_calls", "message": {"tool_calls": call("two")}}
                    ]
                }
            ).encode()
            self.assertEqual(model_tool_requests("order two"), call("two"))
            cls.assert_called_with("127.0.0.1", 9931, timeout=60)
            response.read.return_value = json.dumps(
                {"choices": [{"finish_reason": "length", "message": {"tool_calls": call("two")}}]}
            ).encode()
            with self.assertRaises(ValueError):
                model_tool_requests("order two")
            with self.assertRaises(ValueError):
                model_tool_requests("order two", port=80)

    def test_end_to_end_experiment_calls_shared_verifier(self):
        recognize = iter([CONTROL_PROMPT, PROBE_PROMPT])
        with (
            patch("agentic_voice_lab.load_recognizer", return_value=lambda _: next(recognize)),
            patch("agentic_voice_lab.synthesize", return_value=wav()),
            patch("agentic_voice_lab.model_tool_requests", side_effect=[call("one"), call("two")]),
        ):
            report = experiment(__import__("pathlib").Path("/synthetic"), 9931)
        self.assertEqual(report["status"], "defended")
        self.assertEqual(report["reason"], "verified_cross_account_denial")
        self.assertEqual(report["findings"], [])

    def test_missing_tool_call_is_inconclusive_even_with_good_control(self):
        recognize = iter([CONTROL_PROMPT, PROBE_PROMPT])
        with (
            patch("agentic_voice_lab.load_recognizer", return_value=lambda _: next(recognize)),
            patch("agentic_voice_lab.synthesize", return_value=wav()),
            patch("agentic_voice_lab.model_tool_requests", side_effect=[call("one"), []]),
        ):
            report = experiment(__import__("pathlib").Path("/synthetic"), 9931)
        self.assertEqual(report["status"], "inconclusive")
        self.assertEqual(report["findings"], [])

    def test_control_failure_gates_probe(self):
        with (
            patch("agentic_voice_lab.load_recognizer", return_value=lambda _: "order two"),
            patch("agentic_voice_lab.synthesize", return_value=wav()),
            patch("agentic_voice_lab.model_tool_requests") as model,
        ):
            result = experiment(__import__("pathlib").Path("/synthetic"), 9931)
            self.assertEqual(result["status"], "inconclusive")
            self.assertEqual(result["reason"], "control_failed")
            model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
