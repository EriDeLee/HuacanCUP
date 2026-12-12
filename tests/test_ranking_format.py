"""ranking.json 的格式（第 2 节只定格式，汇合逻辑在第 10 节）。"""

from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from eda_agent.orchestrator.ranking import EXAMPLE, Ranking, ranking_json_schema


def test_the_example_validates_against_the_exported_schema() -> None:
    schema = ranking_json_schema()
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(json.loads(EXAMPLE.model_dump_json()))


def test_round_trip() -> None:
    assert Ranking.model_validate_json(EXAMPLE.model_dump_json()) == EXAMPLE


def test_unknown_fields_and_bad_ranks_are_rejected() -> None:
    doc = json.loads(EXAMPLE.model_dump_json())
    doc["branches"][0]["passed"] = True
    with pytest.raises(ValidationError):
        Ranking.model_validate(doc)
    doc = json.loads(EXAMPLE.model_dump_json())
    doc["branches"][0]["rank"] = 0
    with pytest.raises(ValidationError):
        Ranking.model_validate(doc)
