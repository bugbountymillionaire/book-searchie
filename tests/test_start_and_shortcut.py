"""'book-searchie start' and the app-menu entry from 'book-searchie shortcut'."""

import sys
from pathlib import Path

import pytest

from book_searchie import shortcut
from book_searchie.cli import main
from book_searchie.config import render_config
from book_searchie.db import Database


@pytest.fixture
def config_file(library, tmp_path) -> Path:
    folder = tmp_path / "my books $HOME 'quoted' \"double\" 100%"  # characters the Exec line must quote
    folder.mkdir()
    path = folder / "book-searchie.toml"
    path.write_text(render_config([str(library)]), encoding="utf-8")
    return path


@pytest.fixture
def served(monkeypatch):
    """Replace the web server: record how it was started instead."""
    calls = []
    monkeypatch.setattr("book_searchie.web.server.serve", lambda config, **kw: calls.append((config, kw)) or 0)
    # Not running, whatever is on the real port 8004 (such as your own Book-Searchie).
    monkeypatch.setattr("book_searchie.web.server.is_running", lambda config, port=None: False)
    return calls


def _books(config_file: Path) -> int:
    with Database.open(config_file.parent / "book-searchie.db", create=False) as db:
        return db.stats()["books"]


def test_start_indexes_then_serves(config_file, served, capsys):
    assert main(["--config", str(config_file), "start", "--no-browser"]) == 0
    assert _books(config_file) == 5
    assert len(served) == 1 and served[0][1] == {"port": None, "open_browser": False}
    out = capsys.readouterr().out
    assert "Checking your library" in out and "5 added" in out


def test_start_when_already_running_just_opens_it(config_file, served, monkeypatch, capsys):
    monkeypatch.setattr("book_searchie.web.server.is_running", lambda config, port=None: True)
    assert main(["--config", str(config_file), "start"]) == 0
    assert not (config_file.parent / "book-searchie.db").exists()  # no indexing under a running server
    assert len(served) == 1


def test_pause_on_error_keeps_the_window_open(tmp_path, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "")
    assert main(["--config", str(tmp_path / "missing.toml"), "start", "--pause-on-error"]) == 2
    assert asked == ["Press Enter to close this window."]
    assert "Config file not found" in capsys.readouterr().err


def test_pause_on_error_also_catches_unexpected_errors(config_file, monkeypatch, capsys):
    def crash(config, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr("book_searchie.web.server.serve", crash)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    assert main(["--config", str(config_file), "start", "--pause-on-error"]) == 1
    assert "RuntimeError: boom" in capsys.readouterr().err


def test_no_pause_without_the_flag(tmp_path, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("shouldn't wait"))
    assert main(["--config", str(tmp_path / "missing.toml"), "start"]) == 2


def _desktop_file(path: Path) -> dict[str, str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "[Desktop Entry]"
    return dict(line.split("=", 1) for line in lines[1:])


def _exec_args(exec_line: str) -> list[str]:
    """Split an Exec value the way the Desktop Entry spec says a launcher does."""
    value = exec_line.replace("\\\\", "\\")  # the .desktop string escape comes first
    args, current, quoted, i, started = [], [], False, 0, False
    while i < len(value):
        c = value[i]
        if quoted:
            if c == "\\" and value[i + 1] in '"`$\\':
                current.append(value[i + 1])
                i += 1
            elif c == '"':
                quoted = False
            elif c == "%":
                assert value[i + 1] == "%", "a literal % must be written %%"
                current.append("%")
                i += 1
            else:
                current.append(c)
        elif c == '"':
            quoted = started = True
        elif c == " ":
            if started:
                args.append("".join(current))
            current, started = [], False
        elif c == "%":
            assert value[i + 1] == "%", "field codes aren't expected"
            current.append("%")
            started = True
            i += 1
        else:
            current.append(c)
            started = True
        i += 1
    assert not quoted
    if started:
        args.append("".join(current))
    return args


@pytest.mark.skipif(not shortcut.supported(), reason="the app-menu entry is for Linux")
def test_shortcut_adds_and_removes_the_menu_entry(config_file, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    assert main(["--config", str(config_file), "shortcut"]) == 0

    entry = tmp_path / "share" / "applications" / "book-searchie.desktop"
    icon = tmp_path / "share" / "icons" / "hicolor" / "256x256" / "apps" / "book-searchie.png"
    assert icon.read_bytes().startswith(b"\x89PNG")
    keys = _desktop_file(entry)
    assert keys["Terminal"] == "true" and keys["Icon"] == "book-searchie" and keys["Type"] == "Application"
    assert _exec_args(keys["Exec"]) == [
        sys.executable, "-m", "book_searchie", "--config", str(config_file.resolve()), "start", "--pause-on-error",
    ]
    assert keys["Path"] == str(config_file.parent.resolve())
    assert keys["TryExec"] == sys.executable

    assert main(["shortcut", "--remove"]) == 0
    assert not entry.exists() and not icon.exists()
    assert "Removed" in capsys.readouterr().out


def test_shortcut_needs_a_config_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BOOK_SEARCHIE_CONFIG", raising=False)
    monkeypatch.setenv("BOOK_SEARCHIE_ROOTS", str(tmp_path))  # a config from the environment alone
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    assert main(["shortcut"]) == 2
    assert not (tmp_path / "share").exists()


def test_exec_quoting():
    assert shortcut._exec_arg("start") == "start"
    assert shortcut._exec_arg("/a b/c") == '"/a b/c"'
    assert shortcut._exec_arg('a"b$c`d\\e') == '"a\\"b\\$c\\`d\\\\e"'
    assert shortcut._exec_arg("50%") == "50%%"


def test_shortcut_not_offered_on_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(shortcut.ShortcutError, match="start-book-searchie.cmd"):
        shortcut.install(tmp_path / "book-searchie.toml")
