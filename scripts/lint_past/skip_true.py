"""Past shape: a test that is always skipped."""

import pytest


@pytest.mark.skipif(True, reason="parked")
def test_parked():
    assert False
