import os

import pytest


@pytest.fixture(scope="session", autouse=True)
def private_runtime_umask():
    """Match the application's private file permissions for SQLite fixtures."""
    previous = os.umask(0o077) if os.name == "posix" else None
    try:
        yield
    finally:
        if previous is not None:
            os.umask(previous)
