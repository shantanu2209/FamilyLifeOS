"""Root pytest hooks shared across all test suites.

Records marker metadata and exact pytest node IDs on each collected item so
JUnit XML reports can be validated by tools/check_invariant_tests.py
(Test_Automation_Strategy.md section 3).
"""

from __future__ import annotations

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Attach gate-relevant markers and nodeid to each test's JUnit properties."""
    for item in items:
        item.user_properties.append(("quarantine", str(item.get_closest_marker("quarantine") is not None).lower()))
        item.user_properties.append(("safety", str(item.get_closest_marker("safety") is not None).lower()))
        item.user_properties.append(("xfail", str(item.get_closest_marker("xfail") is not None).lower()))
        item.user_properties.append(("nodeid", item.nodeid))
