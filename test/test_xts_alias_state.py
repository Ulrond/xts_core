#!/usr/bin/env python3
#** *****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file the
# * following copyright and licenses apply:
# *
# * Copyright 2026 RDK Management
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# *
# http://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# *
#* ******************************************************************************

import sys

import pytest

from xts_core import xts_alias
from xts_core.xts import XTS

GOOD = "run:\n  hi:\n    command: echo %s\n"


@pytest.fixture
def run(monkeypatch, tmp_path, capfd):
    """Run xts against an empty home and return (code, stdout, stderr)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "300")
    monkeypatch.setattr(xts_alias, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(xts_alias, "ALIAS_FILE", str(tmp_path / "aliases.json"))

    def _run(*args):
        monkeypatch.setattr(sys, "argv", ["xts", *map(str, args)])
        with pytest.raises(SystemExit) as result:
            XTS().run()
        out, err = capfd.readouterr()
        return result.value.code, out, err

    return _run


class Reply:
    """A stand-in for a requests response."""

    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


@pytest.fixture
def sources(run, tmp_path):
    """Add one alias for each state a local file can be in."""
    files = {name: tmp_path / f"{name}.xts" for name in ("same", "edited", "gone")}
    for name, path in files.items():
        path.write_text(GOOD % name, encoding="utf-8")
        assert run("alias", "add", path)[0] == 0
    files["edited"].write_text(GOOD % "new", encoding="utf-8")
    files["gone"].unlink()
    return files


def no_network(*_args, **_kwargs):
    raise AssertionError("made a network call")


def test_list_marks_changed_and_missing_files_without_the_network(run, sources, monkeypatch):
    (cached := sources["same"].with_name("web.xts")).write_text(GOOD % "web", encoding="utf-8")
    xts_alias.add_alias("web", str(cached), "http://host/web.xts")
    monkeypatch.setattr(xts_alias.requests, "get", no_network)
    code, out, _ = run("alias", "list")
    assert code == 0
    assert [line.split(" ->")[0] for line in out.splitlines()] == [
        "edited (changed)", "gone (missing)", "same", "web"]


@pytest.mark.parametrize("reply, state", [
    (GOOD % "web", "up to date"),
    (GOOD % "newer", "changed"),
    (None, "unreachable"),
])
def test_list_check_reports_the_state_of_a_url(run, monkeypatch, reply, state):
    monkeypatch.setattr(xts_alias.requests, "get", lambda *_a, **_k: Reply(GOOD % "web"))
    run("alias", "add", "http://host/web.xts")

    def get(*_args, **_kwargs):
        if reply is None:
            raise xts_alias.requests.ConnectionError()
        return Reply(reply)

    monkeypatch.setattr(xts_alias.requests, "get", get)
    before = xts_alias.load_aliases()
    assert f"web ({state}) ->" in run("alias", "list", "--check")[1]
    assert xts_alias.load_aliases() == before


def test_a_changed_alias_warns_and_runs_the_copy_that_was_added(run, sources):
    code, out, err = run("edited", "run", "hi")
    assert (code, out) == (0, "edited\n")
    assert len(err.splitlines()) == 1 and "xts alias refresh edited" in err


@pytest.mark.parametrize("name", ["same", "gone"])
def test_other_aliases_run_without_a_warning(run, sources, name):
    assert run(name, "run", "hi") == (0, f"{name}\n", "")


@pytest.mark.parametrize("answer", ["", "n", EOFError()])
def test_clean_removes_nothing_without_a_yes(run, sources, monkeypatch, answer):
    def reply(_prompt=""):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr("builtins.input", reply)
    assert run("alias", "clean")[0] == 1
    assert set(xts_alias.load_aliases()) == {"same", "edited", "gone"}


def test_clean_yes_removes_only_aliases_with_a_missing_file(run, sources, monkeypatch):
    (cached := sources["same"].with_name("web.xts")).write_text(GOOD % "web", encoding="utf-8")
    xts_alias.add_alias("web", str(cached), "http://unreachable/web.xts")
    xts_alias.add_alias("lost", "/nowhere/lost.xts", "http://host/lost.xts")
    monkeypatch.setattr(xts_alias.requests, "get", no_network)
    assert run("alias", "clean", "--yes")[0] == 0
    assert set(xts_alias.load_aliases()) == {"same", "edited", "web"}
    assert run("alias", "clean")[:2] == (0, "No aliases to clean\n")


def test_a_source_replaced_by_a_folder_is_missing(run, sources):
    sources["same"].unlink()
    sources["same"].mkdir()
    assert "same (missing) ->" in run("alias", "list")[1]
    run("alias", "clean", "--yes")
    assert "same" not in xts_alias.load_aliases()


def test_clean_keeps_an_alias_whose_file_cannot_be_read(run, sources, monkeypatch):
    read_bytes = xts_alias.Path.read_bytes

    def denied(path):
        if path == sources["same"]:
            raise PermissionError(path)
        return read_bytes(path)

    monkeypatch.setattr(xts_alias.Path, "read_bytes", denied)
    assert "same (unreadable) ->" in run("alias", "list")[1]
    run("alias", "clean", "--yes")
    assert set(xts_alias.load_aliases()) == {"same", "edited"}


def test_an_unreadable_cache_folder_is_reported_not_a_crash(run, sources, monkeypatch):
    real_open = open

    def denied(path, *args, **kwargs):
        if str(path).startswith(xts_alias.CACHE_DIR):
            raise PermissionError(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", denied)
    states = {line.split(" ->")[0] for line in run("alias", "list", "--check")[1].splitlines()}
    assert states == {"same (unreadable)", "edited (unreadable)", "gone (unreadable)"}
    run("alias", "clean", "--yes")
    assert set(xts_alias.load_aliases()) == {"same", "edited", "gone"}


def test_an_unreadable_copy_of_a_url_is_reported_by_check(run, monkeypatch):
    monkeypatch.setattr(xts_alias.requests, "get", lambda *_a, **_k: Reply(GOOD % "web"))
    run("alias", "add", "http://host/web.xts")
    read_bytes = xts_alias.Path.read_bytes

    def denied(path):
        if str(path).startswith(xts_alias.CACHE_DIR):
            raise PermissionError(path)
        return read_bytes(path)

    monkeypatch.setattr(xts_alias.Path, "read_bytes", denied)
    assert "web (unreadable) ->" in run("alias", "list", "--check")[1]


@pytest.mark.parametrize("change", ["restored", "re-added", "removed"])
def test_clean_removes_only_what_it_showed_if_still_missing(run, sources, monkeypatch, change):
    def reply(_prompt=""):
        if change == "restored":
            sources["gone"].write_text(GOOD % "back", encoding="utf-8")
        elif change == "re-added":
            sources["same"].rename(sources["gone"].with_name("new.xts"))
            xts_alias.remove_alias("gone")
            run("alias", "add", sources["gone"].with_name("new.xts"), "--name", "gone")
        else:
            xts_alias.remove_alias("gone")
        return "y"

    monkeypatch.setattr("builtins.input", reply)
    code, out, _ = run("alias", "clean")
    assert code == 0 and "Removed alias" not in out
    if change != "removed":
        assert "gone" in xts_alias.load_aliases()
        assert run("gone", "run", "hi")[0] == 0


def test_remove_with_an_expected_entry_leaves_a_changed_one(run, sources):
    shown = xts_alias.load_aliases()["gone"]
    run("alias", "add", sources["same"], "--name", "gone")
    assert xts_alias.remove_alias("gone", expected=shown) is False
    assert run("gone", "run", "hi")[:2] == (0, "same\n")


def test_removing_one_of_two_names_for_a_file_keeps_the_other_working(run, sources):
    run("alias", "add", sources["same"], "--name", "twin")
    assert run("alias", "remove", "twin")[0] == 0
    assert run("same", "run", "hi")[:2] == (0, "same\n")
