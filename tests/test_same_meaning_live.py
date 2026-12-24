"""Every idiom of the corpus at a real server, against DuckDB. Skipped without one.

    DMS_TEST_SOURCES_PG='{"host":"localhost","port":5432,"user":"postgres","password":"..."}'
    DMS_TEST_SOURCES_MY='{"host":"localhost","port":3306,"user":"root","password":"..."}'
    DMS_TEST_SOURCES_MS='{"host":"localhost","port":1433,"user":"sa","password":"..."}'
    pytest tests/test_same_meaning_live.py

MySQL and MariaDB both answer to ``DMS_TEST_SOURCES_MY``. The logins are admins of
throwaway servers, as in ``test_sources_live.py``. CI runs the same corpus on MySQL 8.0,
MariaDB 11, PostgreSQL 16 and SQL Server 2022 (``fde-engines.yml``).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fixtures import same_meaning_corpus as corpus

KINDS = list(corpus.ENV)


@pytest.fixture(scope="module", params=KINDS)
def at(request: pytest.FixtureRequest) -> Iterator[corpus.Bench]:
    admin = corpus.admin_of(request.param)
    if admin is None:
        pytest.skip(f"{corpus.ENV[request.param]} is not set")
    with corpus.bench(request.param, admin) as made:
        yield made


def test_every_idiom_means_what_duckdb_means(at: corpus.Bench) -> None:
    found = [corpus.compare(at, i) for i in [*corpus.IDIOMS, *corpus.EXTRAS[at.kind][2]]]
    assert [f"{v.status} {v.idiom.name}: {v.detail}" for v in found if v.status != "right"] == []
    assert [v.idiom.name for v in found if v.did != v.idiom.expected(at.kind)] == []


def test_random_statements_mean_what_duckdb_means(
    at: corpus.Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(corpus.__file__).parent))
    import same_meaning_fuzz as fuzz

    seen: Any
    seen, wrong = fuzz.run(at, 200, 5)
    assert wrong == []
    assert seen["right at the source"] > 150
