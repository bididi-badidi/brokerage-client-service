import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from google.genai import types as genai_types

from evals.run_eval import answer_config, judge_config, parse_args

GEMINI_4_MODELS = ["gemini-4-hydrogen", "gemini-4-carbon"]
GEMINI_3_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]


def wire_fields(config: genai_types.GenerateContentConfig) -> dict:
    return config.model_dump(exclude_none=True, by_alias=True)


def test_default_model_is_gemini_3_5_flash_lite():
    assert parse_args([]).model == "gemini-3.5-flash-lite"


def test_model_flag_overrides_default():
    assert parse_args(["--model", "gemini-4-carbon"]).model == "gemini-4-carbon"


def test_gemini4_answer_config_omits_temperature():
    for model in GEMINI_4_MODELS:
        fields = wire_fields(answer_config(model, "system prompt", []))
        assert "temperature" not in fields, model
        assert fields["systemInstruction"] == "system prompt"
        assert fields["automaticFunctionCalling"]["disable"] is True


def test_gemini3_answer_config_keeps_zero_temperature():
    for model in GEMINI_3_MODELS:
        fields = wire_fields(answer_config(model, "system prompt", []))
        assert fields["temperature"] == 0.0, model


def test_gemini4_judge_config_omits_temperature():
    for model in GEMINI_4_MODELS:
        fields = wire_fields(judge_config(model))
        assert "temperature" not in fields, model
        assert fields["responseMimeType"] == "application/json"


def test_gemini3_judge_config_keeps_zero_temperature():
    for model in GEMINI_3_MODELS:
        fields = wire_fields(judge_config(model))
        assert fields["temperature"] == 0.0, model
        assert fields["responseMimeType"] == "application/json"