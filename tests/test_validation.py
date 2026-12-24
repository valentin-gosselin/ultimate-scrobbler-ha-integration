"""What hassfest and HACS check, plus the rules of this repository."""

import ast
import json
from pathlib import Path
import re

import pytest
import yaml

ROOT = Path(__file__).parent.parent
COMPONENT = ROOT / "custom_components" / "lastfm_scrobbler"
LANGUAGES = ("en", "fr", "de", "es", "it", "ru", "zh-Hans")
PLACEHOLDER = re.compile(r"\{(\w+)\}")
# Pictographs and symbols; arrows and the warning sign of the 1.x readme are not.
EMOJI = re.compile("[\U0001f000-\U0001faff\u2600-\u26ff\u2700-\u27bf\ufe0f]")


def load(name: str) -> dict:
    return json.loads((COMPONENT / name).read_text(encoding="utf-8"))


def flatten(tree: dict, prefix: str = "") -> dict[str, str]:
    flat = {}
    for key, value in tree.items():
        path = f"{prefix}.{key}" if prefix else key
        flat |= flatten(value, path) if isinstance(value, dict) else {path: value}
    return flat


STRINGS = flatten(load("strings.json"))


def source() -> str:
    return "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(COMPONENT.rglob("*.py"))
    )


def test_manifest_is_what_existing_installations_expect():
    manifest = load("manifest.json")
    assert manifest["domain"] == "lastfm_scrobbler"
    assert manifest["name"] == "Ultimate Scrobbler"
    assert manifest["version"] == "2.0.0"
    assert manifest["config_flow"] is True
    # Nothing new is installed for people who only scrobble music.
    assert manifest["requirements"] == ["requests", "pylast"]
    assert manifest["dependencies"] == []
    allowed = {
        "domain", "name", "after_dependencies", "documentation", "dependencies",
        "version", "codeowners", "config_flow", "requirements", "issue_tracker",
        "iot_class", "integration_type", "zeroconf",
    }  # fmt: skip
    assert set(manifest) <= allowed
    hacs = json.loads((ROOT / "hacs.json").read_text())
    assert hacs["name"] == "Ultimate Scrobbler"
    assert hacs["filename"] == "lastfm_scrobbler.zip"


def test_english_translation_is_the_strings_file():
    assert flatten(load("translations/en.json")) == STRINGS


@pytest.mark.parametrize("language", LANGUAGES)
def test_translation_is_complete(language):
    texts = flatten(load(f"translations/{language}.json"))
    assert set(texts) == set(STRINGS)
    for key, text in texts.items():
        assert text.strip(), key
        assert sorted(PLACEHOLDER.findall(text)) == sorted(
            PLACEHOLDER.findall(STRINGS[key])
        ), key


@pytest.mark.parametrize("language", [lang for lang in LANGUAGES if lang != "en"])
def test_movies_and_shows_are_really_translated(language):
    texts = flatten(load(f"translations/{language}.json"))
    same = [
        key
        for key, text in texts.items()
        if text == STRINGS[key] and len(text.split()) > 3
    ]
    assert same == []


def test_every_step_error_and_abort_of_the_code_has_a_text():
    code = source()
    flows = ("config.", "options.", "config_subentries.destination.")
    steps = set(re.findall(r'step_id="(\w+)"', code))
    for options in re.findall(r"menu_options=(\[[^\]]*\])", code):
        steps |= set(ast.literal_eval(options))
    for step in steps:
        assert any(
            key.startswith(f"{flow}step.{step}.")
            or f"menu_options.{step}" in key
            and key.startswith(flow)
            for flow in flows
            for key in STRINGS
        ), step
    for error in re.findall(r'"base"\]? ?[=:] ?"(\w+)"', code):
        assert any(f"{flow}error.{error}" in STRINGS for flow in flows), error
    for reason in re.findall(r'reason="(\w+)"', code):
        assert any(f"{flow}abort.{reason}" in STRINGS for flow in flows), reason


def test_every_issue_and_exception_of_the_code_has_a_text():
    code = source()
    keys = set(re.findall(r'translation_key="(\w+)"', code))
    assert keys
    for key in keys:
        assert (
            f"issues.{key}.title" in STRINGS or f"exceptions.{key}.message" in STRINGS
        ), key


def test_services_are_described_and_have_an_icon():
    services = yaml.safe_load((COMPONENT / "services.yaml").read_text())
    icons = load("icons.json")
    assert set(services) == set(icons["services"])
    for name, service in services.items():
        assert f"services.{name}.name" in STRINGS
        assert f"services.{name}.description" in STRINGS
        for field in service.get("fields", {}):
            assert f"services.{name}.fields.{field}.name" in STRINGS, (name, field)
            assert f"services.{name}.fields.{field}.description" in STRINGS
    described = {key.split(".")[1] for key in STRINGS if key.startswith("services.")}
    assert described == set(services)
    for name in services:
        assert f'"{name}"' in source(), name


def test_every_entity_has_a_name_and_an_icon():
    icons = load("icons.json")["entity"]
    for platform, entities in icons.items():
        for key in entities:
            assert f"entity.{platform}.{key}.name" in STRINGS
    named = {
        tuple(key.split(".")[1:3]) for key in STRINGS if key.startswith("entity.")
    }
    assert named == {(p, k) for p, entities in icons.items() for k in entities}


def test_no_dash_and_no_emoji_anywhere():
    files = [
        path
        for folder in (COMPONENT, ROOT / "tests")
        for path in folder.rglob("*")
        if path.suffix in {".py", ".json", ".yaml", ".js", ".md"}
    ] + [ROOT / "readme.md", ROOT / "changelog.md", ROOT / "hacs.json"]
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "\u2013" not in text and "\u2014" not in text, path
        if path.suffix != ".md" and path.name != "test_validation.py":
            assert not EMOJI.search(text), path


def test_music_never_imports_movies_and_shows():
    """A broken video side must not be able to stop music from loading."""
    # The sensor and button platforms are only ever loaded by a video entry.
    for name in ("__init__.py", "media_player.py"):
        tree = ast.parse((COMPONENT / name).read_text())
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("video"), name
                assert "video" not in [alias.name for alias in node.names], name
    assert "plexapi" not in load("manifest.json")["requirements"]
    for path in (COMPONENT / "video").glob("*.py"):
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module = getattr(node, "module", None) or node.names[0].name
                assert not module.startswith("plexapi"), path
