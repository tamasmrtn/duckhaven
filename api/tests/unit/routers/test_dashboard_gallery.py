"""The gallery file uses every widget type and option, and every widget of it answers."""

from __future__ import annotations

from pathlib import Path
from typing import get_args

from pydantic import BaseModel

from api.services.dashboards import loader
from api.services.dashboards.spec import DashboardSpec

from . import test_dashboard_run as runs
from .test_dashboard_run import _view, _widgets

# The run tests' signed-in owner, database, workspace and stand-in agent.
owner = runs.owner
as_owner = runs.as_owner
db_engine = runs.db_engine
sessions = runs.sessions
agent = runs.agent
ws = runs.ws

GALLERY = Path(__file__).with_name("dashboard_gallery.yml")


def _models(annotation: object) -> list[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    return [model for part in get_args(annotation) for model in _models(part)]


def _owner(model: type[BaseModel], field: str) -> str:
    """The class that declares a field, so an option the types share counts once."""
    return next(c for c in model.__mro__ if field in c.__dict__.get("__annotations__", {})).__name__


def _declared() -> set[tuple[str, str]]:
    seen: set[type[BaseModel]] = set()
    out: set[tuple[str, str]] = set()
    todo: list[type[BaseModel]] = [DashboardSpec]
    while todo:
        model = todo.pop()
        if model in seen:
            continue
        seen.add(model)
        for name, field in model.model_fields.items():
            out.add((_owner(model, name), name))
            todo.extend(_models(field.annotation))
    return out


def _written(value: object, out: set[tuple[str, str]]) -> None:
    if isinstance(value, BaseModel):
        for name in value.model_fields_set:
            out.add((_owner(type(value), name), name))
            _written(getattr(value, name), out)
    elif isinstance(value, dict):
        for item in value.values():
            _written(item, out)
    elif isinstance(value, list):
        for item in value:
            _written(item, out)


def test_the_gallery_uses_every_widget_type_and_option():
    loaded = loader.load(GALLERY.read_text())
    written: set[tuple[str, str]] = set()
    _written(loaded.spec, written)

    types = {w.type for _, w in loaded.spec.widgets()}
    every = {
        get_args(model.model_fields["type"].annotation)[0]
        for model in _models(get_args(DashboardSpec.model_fields["rows"].annotation)[0])
        for model in _models(model.model_fields["widgets"].annotation)
    }
    assert types == every
    # A file is laid out in rows or in tabs, and this one has tabs.
    assert sorted(_declared() - written - {("DashboardSpec", "rows")}) == []


async def test_every_widget_of_the_gallery_answers(as_owner, ws, agent):
    base = f"/workspaces/{ws}/semantic/models/sales"
    status = await as_owner.post(f"{base}/dimensions", json={"name": "status", "dataset": "orders"})
    assert status.status_code == 201, status.text
    assert (await as_owner.post(f"{base}/publish")).status_code == 200
    text = GALLERY.read_text()
    created = await as_owner.post(f"/workspaces/{ws}/dashboards", json={"source_text": text})
    assert created.status_code == 201, created.text
    version = {"base_version": created.json()["version"]}
    published = await as_owner.post(f"/workspaces/{ws}/dashboards/gallery/publish", json=version)
    assert published.status_code == 200, published.text

    events = await _view(as_owner, ws, name="gallery")

    answered = _widgets(events)
    failed = {
        id: (event["state"], event.get("error"))
        for id, event in answered.items()
        if event["state"] != "ok"
    }
    assert failed == {}
    expected = {w.id for _, w in loader.load(text).spec.widgets() if w.type != "text"}
    assert set(answered) == expected
