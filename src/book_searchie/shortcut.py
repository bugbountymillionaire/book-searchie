"""An app-menu entry that starts Book-Searchie ('book-searchie shortcut').

On Linux and other freedesktop systems (KDE, GNOME, Xfce, ...) this writes a .desktop
file to ~/.local/share/applications and the icon to ~/.local/share/icons. The entry runs
'book-searchie start' in a terminal window, like the Windows launcher: it picks up new,
changed and deleted books, opens Book-Searchie in the browser, and closing the window
stops it.
"""

from __future__ import annotations

import os
import shutil
import sys
from importlib import resources
from pathlib import Path

APP_ID = "book-searchie"
ICON_SIZE = "256x256"

# Characters that make an Exec argument need quoting (Desktop Entry spec, "The Exec key").
_RESERVED = set(" \t\n\"'\\><~|&;$*?#()`")


class ShortcutError(Exception):
    """The menu entry can't be made here."""


def supported() -> bool:
    return sys.platform not in ("win32", "darwin")


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def entry_path() -> Path:
    return data_home() / "applications" / f"{APP_ID}.desktop"


def icon_path() -> Path:
    return data_home() / "icons" / "hicolor" / ICON_SIZE / "apps" / f"{APP_ID}.png"


def install(config_path: Path, python: str | None = None) -> Path:
    """Write the menu entry and its icon. Returns the .desktop file."""
    if not supported():
        raise ShortcutError(
            "'shortcut' makes a Linux app-menu entry. On Windows, use tools\\start-book-searchie.cmd "
            "(see the README); on macOS, run 'book-searchie start'."
        )
    config_path = config_path.resolve()
    python = python or sys.executable
    for value in (str(config_path), python):
        if "\n" in value or "\r" in value:
            raise ShortcutError(f"can't make a menu entry for a path with a line break in it: {value!r}")

    icon = icon_path()
    icon.parent.mkdir(parents=True, exist_ok=True)
    with resources.as_file(resources.files("book_searchie") / f"{APP_ID}.png") as source:
        shutil.copyfile(source, icon)

    entry = entry_path()
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(desktop_entry(config_path, python), encoding="utf-8")
    return entry


def remove() -> list[Path]:
    """Delete the menu entry and its icon. Returns what was deleted."""
    removed = []
    for path in (entry_path(), icon_path()):
        if path.is_file():
            path.unlink()
            removed.append(path)
    return removed


def desktop_entry(config_path: Path, python: str) -> str:
    # 'python -m book_searchie' rather than the book-searchie command: the app menu
    # doesn't always have ~/.local/bin (where pipx puts it) on its PATH.
    command = [python, "-m", "book_searchie", "--config", str(config_path), "start", "--pause-on-error"]
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Book-Searchie",
        "GenericName=Book search",
        "Comment=Search your library of PDFs and EPUBs",
        f"Exec={_string(' '.join(_exec_arg(a) for a in command))}",
        f"TryExec={_string(python)}",  # the menu hides the entry if this install is removed
        f"Path={_string(str(config_path.parent))}",
        f"Icon={APP_ID}",
        "Terminal=true",
        "Categories=Office;",
        "Keywords=books;pdf;epub;search;library;",
    ]
    return "\n".join(lines) + "\n"


def _exec_arg(arg: str) -> str:
    """Quote one Exec argument: double quotes, with ", `, $ and \\ escaped. % is doubled."""
    arg = arg.replace("%", "%%")
    if not any(c in _RESERVED for c in arg):
        return arg
    return '"' + "".join("\\" + c if c in '"`$\\' else c for c in arg) + '"'


def _string(value: str) -> str:
    """Escape a value for a .desktop file, which reads \\\\ as one backslash."""
    return value.replace("\\", "\\\\")
