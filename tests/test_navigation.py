import json

import pytest

from nexo import config, navigation
from test_server import base_url, call


def test_navigation_order_labels_and_visibility_persist():
    settings = navigation.defaults()
    settings["items"].reverse()
    workspace = next(i for i in settings["items"] if i["id"] == "workspace")
    workspace.update(label="Code & terminals", visible=False)
    navigation.save(settings)
    assert navigation.load() == settings
    assert navigation.defaults()["items"][1]["label"] == "Workspace"


@pytest.mark.parametrize("change", ["duplicate", "unknown", "empty_label", "long_label", "hide_tasks", "not_boolean", "extra_entry", "bad_id"])
def test_invalid_settings_do_not_replace_saved_navigation(change):
    original = navigation.save(navigation.defaults())
    settings = navigation.defaults()
    items = settings["items"]
    if change == "duplicate": items[1]["id"] = "tasks"
    if change == "unknown": items[1]["id"] = "unknown"
    if change == "empty_label": items[1]["label"] = "   "
    if change == "long_label": items[1]["label"] = "x" * 41
    if change == "hide_tasks": items[0]["visible"] = False
    if change == "not_boolean": items[1]["visible"] = "yes"
    if change == "extra_entry": items.append("oops")
    if change == "bad_id": items[1]["id"] = []
    with pytest.raises(ValueError):
        navigation.save(settings)
    assert navigation.load() == original


def test_corrupt_saved_navigation_recovers_defaults():
    (config.home() / "navigation.json").write_text(json.dumps({"items": "bad"}), encoding="utf-8")
    assert navigation.load() == navigation.defaults()


def test_adding_agents_page_preserves_existing_menu_preferences():
    old = navigation.defaults()
    old["items"] = [i for i in old["items"] if i["id"] != "agents"]
    old["items"][1].update(label="My editor", visible=False)
    (config.home() / "navigation.json").write_text(json.dumps(old), encoding="utf-8")
    saved = navigation.load()
    assert next(i for i in saved["items"] if i["id"] == "workspace")["label"] == "My editor"
    assert not next(i for i in saved["items"] if i["id"] == "workspace")["visible"]
    assert any(i["id"] == "agents" for i in saved["items"])


def test_navigation_api_requires_token_and_returns_saved_settings(base_url):
    assert call(base_url + "/api/navigation", token=None)[0] == 401
    status, data = call(base_url + "/api/navigation")
    assert status == 200 and data["defaults"] == navigation.defaults()["items"]
    settings = navigation.defaults()
    settings["items"][1]["label"] = "Editor"
    assert call(base_url + "/api/navigation", "POST", settings, token=None)[0] == 401
    assert call(base_url + "/api/navigation", "POST", settings)[0] == 200
    assert call(base_url + "/api/navigation")[1]["items"][1]["label"] == "Editor"
    assert call(base_url + "/api/navigation", "POST", {"items": []})[0] == 400
