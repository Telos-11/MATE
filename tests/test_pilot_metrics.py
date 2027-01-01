"""Regression checks for token counts, admission gates and hidden error reporting."""

import pytest

from mate.codecheck import canonical
from pilot_metrics import breakdown, exact_sum, summarize


class Bytes:
    def encode_ordinary(self, text):
        return text.encode("utf8")

    def decode_single_token_bytes(self, piece):
        return bytes([piece])


def test_boundary_labels_do_not_double_count_cached_or_nested_fields():
    inputs = {
        "cards": [{"goal": 'é "errors":', "examples": [{"data": "ü", "expected": 1}]}],
        "drafts": {"prepare": "def normalize(data): return data"},
        "errors": {"prepare": ["Error"]},
    }
    prompt = "Rules\nKeys\n" + canonical(inputs)
    counts = breakdown(prompt, Bytes())
    assert sum(counts.values()) == len(prompt.encode())
    assert counts["public_examples"] == len(
        ('"examples":' + canonical(inputs["cards"][0]["examples"])).encode()
    )
    assert counts["draft"] == len(('"drafts":' + canonical(inputs["drafts"])).encode())
    assert counts["diagnostics"] == len(
        ('"errors":' + canonical(inputs["errors"])).encode()
    )
    assert counts["rules"] == 6 and counts["output_contract"] == 5


@pytest.mark.parametrize("values,want", [([1, 2], 3), ([None, 2], None), ([], 0)])
def test_unreported_tokens_are_unknown(values, want):
    assert exact_sum(values) == want


def test_misses_are_counted_per_brief_and_per_wrong_output():
    fields = dict.fromkeys(
        [
            "online_requests",
            "local_requests",
            "online_input",
            "cached_input",
            "online_output",
            "online_tokens",
            "local_input",
            "local_output",
            "local_patches",
            "repairs",
            "wrong_answers",
            "hidden_execution_errors",
            "seconds",
        ],
        0,
    )
    rows = [
        {**fields, "status": "passed", "public_passed": True, "hidden_failed": False},
        {
            **fields,
            "status": "failed",
            "public_passed": True,
            "hidden_failed": True,
            "wrong_answers": 2,
        },
        {**fields, "status": "failed", "public_passed": False, "hidden_failed": None},
        {
            **fields,
            "status": "incomplete",
            "public_passed": False,
            "hidden_failed": None,
        },
    ]
    s = summarize(rows)
    assert (
        s["finished"],
        s["passed"],
        s["public_passed"],
        s["public_pass_hidden_fail"],
        s["wrong_answers"],
    ) == (3, 1, 2, 1, 2)
