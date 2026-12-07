from __future__ import annotations

import pytest

from src.worker import run_until_idle


async def test_run_until_idle_repeats_while_there_is_work() -> None:
    results = [True, True, False, True]

    async def step() -> bool:
        return results.pop(0)

    await run_until_idle(step)

    assert results == [True]


async def test_error_in_a_step_is_logged_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    async def step() -> bool:
        raise RuntimeError("database is down")

    await run_until_idle(step)

    assert "database is down" in caplog.text
