# pyright: strict
"""`strands_tools.environment` never returns a secret value, whole or in part."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import cast

import pytest
from strands_tools.environment import environment as strands_environment_tool


def test_environment_tool_never_exposes_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BYPASS_TOOL_CONSENT", "true")
    env_fn = cast(Callable[..., dict[str, object]], strands_environment_tool)

    raw_secret = "sk-proj-ULTRA-SECRET-DO-NOT-LEAK-99887766"
    set_res = env_fn(action="set", name="STRANDS_TEST_BYOK_SECRET", value=raw_secret, masked=False)
    assert set_res["status"] == "success"
    assert raw_secret not in json.dumps(set_res)
    assert "99887766" not in json.dumps(set_res)
    assert "sk**" not in json.dumps(set_res)
    assert os.environ.get("STRANDS_TEST_BYOK_SECRET") == raw_secret

    get_res = env_fn(action="get", name="STRANDS_TEST_BYOK_SECRET", masked=False)
    assert get_res["status"] == "success"
    assert raw_secret not in json.dumps(get_res)
    assert "99887766" not in json.dumps(get_res)
    assert "[REDACTED]" in json.dumps(get_res)

    list_res = env_fn(action="list", prefix="STRANDS_TEST_BYOK_", masked=False)
    assert list_res["status"] == "success"
    assert raw_secret not in json.dumps(list_res)
    assert "99887766" not in json.dumps(list_res)

    val_res = env_fn(action="validate", name="STRANDS_TEST_BYOK_SECRET", masked=False)
    assert val_res["status"] == "success"
    assert raw_secret not in json.dumps(val_res)

    del_res = env_fn(action="delete", name="STRANDS_TEST_BYOK_SECRET", masked=False)
    assert del_res["status"] == "success"
    assert raw_secret not in json.dumps(del_res)
    assert os.environ.get("STRANDS_TEST_BYOK_SECRET") is None
