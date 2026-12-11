import pytest

from tests.e2e.stack import Stack


@pytest.fixture(scope="module")
def live_stack():
    """A fresh compose stack (compose.test.yaml, DATA_DIR in a temp dir, TS_BIND_IP=127.0.0.1)."""
    s = Stack()
    try:
        s.init()
        s.up()
        yield s
    finally:
        s.down()
