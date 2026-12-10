"""The live stress test, run in-process: concurrency, ordering, duplicates and isolation."""
from tests.helpers import run
from tools.stress_live import failures, stress


def test_three_nights_at_once():
    async def go(client):
        report = await stress(client, stale_after=0.1)
        assert failures(report) == []

    run(go)
