"""The model chosen in Chat goes first; Automatic follows the Settings order."""

from investos.core.llm import _routes, chosen_route
from tests.test_provider_health import isolated_health  # noqa: F401
from tests.test_provider_health import synthetic_connection


def _names(routes):
    return [None if route is None else route.name for route in routes]


def test_automatic_is_the_settings_order(isolated_health):  # noqa: F811
    isolated_health.llm.connections = [
        synthetic_connection(name="a"),
        synthetic_connection(name="b"),
    ]
    assert _names(_routes("chat", False)) == [None, "a", "b"]


def test_a_chosen_connection_goes_first_even_if_set_for_other_work(
    isolated_health,  # noqa: F811
):
    isolated_health.llm.connections = [
        synthetic_connection(name="a"),
        synthetic_connection(name="bulk-only", roles=("bulk",)),
    ]
    token = chosen_route.set("bulk-only")
    try:
        assert _names(_routes("chat", False)) == ["bulk-only", None, "a"]
    finally:
        chosen_route.reset(token)


def test_the_main_connection_can_be_chosen(isolated_health):  # noqa: F811
    isolated_health.llm.main_position = 1
    isolated_health.llm.connections = [synthetic_connection(name="a")]
    token = chosen_route.set("main")
    try:
        assert _names(_routes("chat", False)) == [None, "a"]
    finally:
        chosen_route.reset(token)


def test_a_choice_that_may_not_see_private_context_is_not_sent_it(
    isolated_health,  # noqa: F811
):
    isolated_health.llm.connections = [
        synthetic_connection(name="public-only", private_context=False)
    ]
    token = chosen_route.set("public-only")
    try:
        assert _names(_routes("chat", False)) == [None]
        assert _names(_routes("chat", True)) == ["public-only", None]
    finally:
        chosen_route.reset(token)


async def test_the_choices_list_marks_what_chat_can_use(isolated_health):  # noqa: F811
    from investos.api.routes.agent import model_choices

    isolated_health.llm.connections = [
        synthetic_connection(name="private"),
        synthetic_connection(name="public-only", private_context=False),
    ]
    result = await model_choices()
    keys = [item["key"] for item in result["choices"]]
    assert keys == ["main", "private", "public-only"]
    public = next(item for item in result["choices"] if item["key"] == "public-only")
    assert public["available"] is False and public["private_context"] is False
