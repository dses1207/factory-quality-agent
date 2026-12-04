import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.llm import FakeLLM  # noqa: E402
from agent.runtime import make_runtime  # noqa: E402
from quality_api import data  # noqa: E402
from quality_api.main import create_app  # noqa: E402


class Env:
    def __init__(self, tmp: Path, llm=None):
        self.tmp = tmp
        self.db = data.connect(str(tmp / "quality.db"))
        data.seed(self.db)
        self.client = TestClient(create_app(str(tmp / "quality.db")))
        self.rt = make_runtime(str(tmp / "agent"), http=self.client, llm=llm or FakeLLM())

    def restart(self, llm=None):
        """New runtime on the same data directory, as after a pod restart."""
        self.rt = make_runtime(str(self.tmp / "agent"), http=self.client, llm=llm or FakeLLM())
        return self.rt


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def make_env(tmp_path):
    return lambda llm=None: Env(tmp_path, llm)
