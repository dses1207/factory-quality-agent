"""Wiring: configuration, shared stores, the LangGraph checkpointer and owner lookup."""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from langgraph.checkpoint.sqlite import SqliteSaver

from .knowledge import Knowledge
from .llm import get_llm
from .store import Store
from .tools import Tools

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Runtime:
    api_url: str
    patrol_token: str
    store: Store
    knowledge: Knowledge
    checkpointer: SqliteSaver
    owners: dict
    llm: object
    http: httpx.Client | None = None  # injected in tests (FastAPI TestClient)
    ui_url: str = "http://localhost:8000"
    tools_class: type = Tools  # swap in another backend's Tools subclass
    _graphs: dict = field(default_factory=dict)

    def tools(self, token: str, actor: str, thread: str) -> Tools:
        return self.tools_class(self.api_url, token, actor, thread, self.store, self.knowledge, http=self.http)

    def _plant(self, plant: str) -> dict:
        plants = self.owners["plants"]
        return plants.get(plant) or plants.get("default") or next(iter(plants.values()))

    def recipients(self, plant: str, level: int) -> list[str]:
        levels = self._plant(plant)["levels"]
        return levels[min(level, len(levels) - 1)]

    def max_level(self, plant: str) -> int:
        return len(self._plant(plant)["levels"]) - 1

    def access_contact(self, plant: str) -> str:
        return self.owners["plants"].get(plant, {}).get("access_contact", "the quality system owner")

    def graph(self, name: str):
        if name not in self._graphs:
            from .graphs import incident, patrol, qa

            builders = {"incident": incident.build, "patrol": patrol.build, "qa": qa.build}
            self._graphs[name] = builders[name](self)
        return self._graphs[name]


def make_runtime(data_dir: str | None = None, http: httpx.Client | None = None, llm=None,
                 tools_class: type = Tools, owners: dict | None = None, seed_dir: str | Path | None = None) -> Runtime:
    data = Path(data_dir or os.environ.get("AGENT_DATA", ROOT / "data"))
    data.mkdir(parents=True, exist_ok=True)
    store = Store(str(data / "agent.db"))
    knowledge = Knowledge(store)
    if not knowledge.db.execute("SELECT 1 FROM docs LIMIT 1").fetchone():
        knowledge.load_seed(seed_dir or ROOT / "knowledge")
    saver = SqliteSaver(sqlite3.connect(str(data / "checkpoints.db"), check_same_thread=False))
    owners = owners or json.loads((ROOT / "config" / "owners.json").read_text(encoding="utf-8"))
    return Runtime(
        api_url=os.environ.get("QUALITY_API_URL", "http://localhost:8000"),
        patrol_token=os.environ.get("PATROL_TOKEN", "tok-patrol"),
        store=store, knowledge=knowledge, checkpointer=saver, owners=owners,
        llm=llm or get_llm(), http=http,
        ui_url=os.environ.get("QUALITY_UI_URL", "http://localhost:8000"), tools_class=tools_class,
    )
