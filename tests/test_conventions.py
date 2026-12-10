"""The desk-style ruleset's hand-written answers must pass the checks a model's reply goes through."""
import pytest

from app import compiler
from tests.rule_cases import DESK


@pytest.mark.parametrize("text,expected", DESK)
def test_expected_answer_is_accepted_unchanged(text, expected):
    assert compiler.check_rule(expected, text) == expected
