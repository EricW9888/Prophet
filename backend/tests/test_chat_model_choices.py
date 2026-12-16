"""Chat's model menu: each enabled model, with its place in Settings."""

from investos.api.routes.agent import model_choices
from investos.services.runtime_settings import RuntimeSettings, RuntimeSettingsStore
from tests.test_provider_health import isolated_health  # noqa: F401
from tests.test_provider_health import synthetic_connection


async def test_each_choice_carries_its_place_in_settings(
    isolated_health, monkeypatch  # noqa: F811
):
    first, off, twin = (
        synthetic_connection(name="first"),
        synthetic_connection(name="off"),
        synthetic_connection(name="twin"),
    )
    off.enabled = False
    twin.model = first.model
    isolated_health.llm.connections = [first, off, twin]
    snapshot = isolated_health.model_dump_json()
    monkeypatch.setattr(
        RuntimeSettingsStore,
        "load",
        lambda: RuntimeSettings.model_validate_json(snapshot),
    )

    choices = (await model_choices())["choices"]

    # Two choices with one model read the same; their places differ. A
    # switched-off connection is not offered but still holds its place.
    assert {c["key"]: (c["label"], c["position"]) for c in choices} == {
        "first": (first.model, 1),
        "twin": (first.model, 3),
    }
