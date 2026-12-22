import dataclasses

from blendbot.config import EngineConfig


def test_config_hash_is_stable_across_instances():
    assert EngineConfig().hash() == EngineConfig().hash()


def test_config_hash_changes_when_any_field_changes():
    base = EngineConfig()
    changed = dataclasses.replace(base, margin=base.margin + 0.05)
    assert base.hash() != changed.hash()


def test_config_to_json_round_trips():
    base = EngineConfig(top_n=2, max_share=70)
    assert EngineConfig.from_json(base.to_json()) == base
