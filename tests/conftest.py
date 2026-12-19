"""Schedule independent tests separately, keeping shared unittest fixtures together."""

import pytest


def pytest_collection_modifyitems(config, items):
    if not hasattr(config, "workerinput"):
        return
    for item in items:
        if item.cls and "setUpClass" in vars(item.cls):
            item.add_marker(pytest.mark.xdist_group(item.parent.nodeid))

    # Start the real scheduler timeout and the four-pass workflow while other tests can run.
    slow = {
        "test_timed_out_attempt_abandons_its_siblings_and_retry_reuses_them",
        "test_praxic_adapter_capability_matrix",
    }
    items.sort(key=lambda item: item.name not in slow)
