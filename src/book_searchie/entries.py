"""KB entries: what the KB is built from, from notes version 3 on.

An entry has a title (Nettle), any number of other names (Urtica dioica), tags on the
title (Headache, Hay fever), a topic (Herbalism: a top-level library folder), and
sub-headings (Description, Tea, Tincture).

From notes version 7, an entry is one page of text: each sub-heading holds one piece of
light Markdown, and the whole page is edited at once, with "# Tea" lines for the
sub-headings. Text saved from a book has its first word linked to the page it came from:
``[Chicory](book:3)``, where 3 is a row in ``book_links`` (the book's file path, page and
title). The links follow the book when it's moved or renamed, as book pieces did, and a
link no text uses any more is deleted.

Each topic has its own ordered list of sub-headings (from notes version 6), so Survival
entries aren't offered Tincture. A topic's list starts empty and grows as sub-headings are
typed; the first on it is where text goes when no sub-heading is given. An entry shows its
sub-headings in its topic's order.

Entry tags live in the same ``tags`` table as the old note tags, with the kind
``tag``, so renaming, merging and other names work for them too.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from .markdown import plain_links
from .search import QueryError, prepare_query

ENTRY_TAG_KIND = "tag"
# When upgrading a KB with no entries, the one list of sub-headings there was (herbal, to
# start with) goes to this topic. With entries, it goes to the topic most of them are in.
FIRST_TOPIC = "Herbalism"
# Converted notes go under this sub-heading.
CONVERTED_HEADING = "Notes"

ENTRY_TITLE_MAX = 200
HEADING_MAX = 80
PIECE_MAX = 50_000  # one piece of text saved at a time, and pieces in old backups
SECTION_MAX = 200_000  # all the text under one sub-heading
SOURCE_MAX = 500
ENTRY_TAG_MAX = 60
_TITLE_WORDS = 8  # converted notes without a title are named after their first words
# A book link no text uses is kept this long before it's deleted, so text being written in
# the Save to KB panel (which makes its links first) keeps them until it's saved.
UNUSED_LINK_GRACE = timedelta(days=1)

# The schema as notes version 3 made it. Version 7 adds sections.body and the book links,
# and drops pieces (see migrate_to_one_page).
ENTRIES_SCHEMA = [
    """CREATE TABLE entries (
        id INTEGER PRIMARY KEY,
        title TEXT NOT NULL UNIQUE COLLATE NOCASE,
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    # Other names for an entry. Never the same as an entry's title or another alias.
    """CREATE TABLE entry_aliases (
        id INTEGER PRIMARY KEY,
        entry_id INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        alias TEXT NOT NULL UNIQUE COLLATE NOCASE
    )""",
    "CREATE INDEX entry_aliases_entry ON entry_aliases(entry_id)",
    """CREATE TABLE sections (
        id INTEGER PRIMARY KEY,
        entry_id INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        heading TEXT NOT NULL COLLATE NOCASE,
        UNIQUE (entry_id, heading)
    )""",
    """CREATE TABLE pieces (
        id INTEGER PRIMARY KEY,
        section_id INTEGER NOT NULL REFERENCES sections(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        body TEXT NOT NULL,                  -- light Markdown
        source_type TEXT NOT NULL CHECK (source_type IN ('book', 'other', 'own')),
        topic TEXT,                          -- the book's topic when saved from a book
        path TEXT,                           -- book pieces: the book's file path ...
        seq INTEGER,                         -- ... and page index / spine position
        label TEXT,
        book_title TEXT,
        href TEXT,
        source_ref TEXT,                     -- other pieces: where it came from
        source_url TEXT,
        source_missing INTEGER NOT NULL DEFAULT 0,
        from_note INTEGER UNIQUE,            -- the old note this was converted from
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    "CREATE INDEX pieces_section ON pieces(section_id, position)",
    "CREATE INDEX pieces_book ON pieces(path, seq)",
    """CREATE TABLE entry_tags (
        entry_id INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
        PRIMARY KEY (entry_id, tag_id)
    )""",
    "CREATE INDEX entry_tags_tag ON entry_tags(tag_id)",
    # Kept up to date by the store. rowid = entries.id; title includes the other names.
    "CREATE VIRTUAL TABLE entries_fts USING fts5(title, tags, tokenize='unicode61 remove_diacritics 2')",
    # One row per sub-heading, rowid = sections.id, with the entry's title and tags too,
    # so "nettle tea" finds the Tea part of Nettle.
    """CREATE VIRTUAL TABLE sections_fts USING fts5(
        title, tags, heading, body, tokenize='unicode61 remove_diacritics 2'
    )""",
]

# Notes version 7: the pages of books that text was saved from, linked to as book:<id>.
# AUTOINCREMENT, so a deleted link's id is never used again: text copied before it was
# deleted can't end up pointing at another book.
BOOK_LINKS_SCHEMA = [
    """CREATE TABLE book_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        path TEXT NOT NULL,                  -- the book's file path ...
        seq INTEGER NOT NULL,                -- ... and page index / spine position
        label TEXT,                          -- page label or chapter title when saved
        book_title TEXT,
        href TEXT,                           -- EPUB chapter, for the viewer
        topic TEXT,                          -- the book's topic
        source_missing INTEGER NOT NULL DEFAULT 0,
        created TEXT NOT NULL
    )""",
    "CREATE INDEX book_links_book ON book_links(path, seq)",
    # Which sub-headings' text uses which links, worked out from the text when it's saved.
    """CREATE TABLE section_links (
        section_id INTEGER NOT NULL REFERENCES sections(id) ON DELETE CASCADE,
        link_id INTEGER NOT NULL REFERENCES book_links(id) ON DELETE CASCADE,
        PRIMARY KEY (section_id, link_id)
    )""",
    "CREATE INDEX section_links_link ON section_links(link_id)",
]

# bm25 weights: entries_fts (title, tags) and sections_fts (title, tags, heading, body).
_ENTRY_WEIGHTS = "10.0, 3.0"
_SECTION_WEIGHTS = "10.0, 3.0, 2.0, 1.0"


# The master list of sub-headings, in the order every entry shows them (notes version 4).
HEADINGS_SCHEMA = """CREATE TABLE headings (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    position INTEGER NOT NULL
)"""
# From notes version 6: a list of sub-headings per topic. '' is for entries with no topic.
TOPIC_HEADINGS_SCHEMA = """CREATE TABLE headings (
    id INTEGER PRIMARY KEY,
    topic TEXT NOT NULL COLLATE NOCASE,
    name TEXT NOT NULL COLLATE NOCASE,
    position INTEGER NOT NULL,
    UNIQUE (topic, name)
)"""

# A line starting with # in the text is a sub-heading for the text after it: "# Tea".
_HEADING_LINE = re.compile(r"^[ \t]{0,3}#+[ \t]*(\S.*?)[ \t#]*$")
# A link to the page text came from: [Chicory](book:3).
BOOK_LINK = re.compile(r"\[([^\]\n]+)\]\(book:(\d+)\)")
_ANY_LINK = re.compile(r"\[[^\]\n]+\]\([^)\s]+\)")
# A word: letters and digits, with ' or - inside ("St John's", "self-heal"), but not _ or *,
# so the Markdown around a word stays outside its link.
_WORD = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*")


def split_headings(text: str, *, keep_empty: bool = False) -> list[tuple[str | None, str]]:
    """Split text at its # lines into (sub-heading, text) parts. Text before the first #
    line has no sub-heading (None). Parts with no text are left out, unless keep_empty,
    when a sub-heading with nothing under it is kept (as an empty part)."""
    parts: list[tuple[str | None, list[str]]] = [(None, [])]
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        m = _HEADING_LINE.match(line)
        if m:
            parts.append((m.group(1), []))
        else:
            parts[-1][1].append(line)
    out = [(heading, "\n".join(lines).strip()) for heading, lines in parts]
    return [(h, body) for h, body in out if body or (keep_empty and h is not None)]


def link_first_word(text: str, target: str) -> str:
    """The text with its first word made a link to target ("book:3" or a web address).
    Words already in a link, or in a "# Tea" sub-heading line, are skipped; text with no word
    in it is left as it is."""
    taken = [m.span() for m in _ANY_LINK.finditer(text)]
    taken += [m.span() for m in re.finditer(r"(?m)^[ \t]{0,3}#+[ \t]*\S.*$", text)]
    for m in _WORD.finditer(text):
        if any(start <= m.start() < end for start, end in taken):
            continue
        return f"{text[:m.start()]}[{m.group()}]({target}){text[m.end():]}"
    return text


def book_link_ids(text: str) -> set[int]:
    return {int(m.group(2)) for m in BOOK_LINK.finditer(text or "")}


def paragraphs_with_link(text: str, link_id: int) -> list[str]:
    """The paragraphs (blocks between blank lines) of the text that link to book:<link_id>."""
    return [p.strip() for p in re.split(r"\n[ \t]*\n", text or "")
            if any(int(m.group(2)) == link_id for m in BOOK_LINK.finditer(p))]


class EntryInvalid(ValueError):
    """An entry or its text isn't right, with a message saying why."""


class EntryChanged(Exception):
    """An entry's page was changed (somewhere else) since it was loaded for editing."""


@dataclass
class BookLink:
    """A page or chapter that text was saved from."""
    id: int
    path: str
    seq: int
    label: str | None = None
    book_title: str | None = None
    href: str | None = None
    topic: str | None = None
    source_missing: bool = False
    created: str | None = None

    @property
    def where(self) -> str:
        """"p. 64" for a PDF page, the chapter's title for an EPUB chapter."""
        label = self.label or ""
        return label if self.href or not label else f"p. {label}"

    @property
    def description(self) -> str:
        """"The Lost Book of Herbal Remedies, p. 64"."""
        return ", ".join(part for part in (self.book_title or "a book", self.where) if part)


@dataclass
class Piece:
    """A piece of text with where it came from: what text saved from a book is sent as,
    and what entries were made of before notes version 7 (in old notes files and backups)."""
    body: str
    # book pieces
    path: str | None = None
    seq: int | None = None
    label: str | None = None
    book_title: str | None = None
    href: str | None = None
    topic: str | None = None
    # other pieces
    source_ref: str | None = None
    source_url: str | None = None
    # set by the store
    id: int | None = None
    source_type: str = "own"
    source_missing: bool = False
    created: str | None = None
    updated: str | None = None


@dataclass
class Section:
    id: int
    heading: str
    body: str


@dataclass
class Entry:
    id: int
    title: str
    aliases: list[str]
    tags: list[str]
    sections: list[Section]
    created: str
    updated: str
    topic: str = ""
    links: dict[int, BookLink] = field(default_factory=dict)  # the book links its text uses

    @property
    def headings(self) -> list[str]:
        return [s.heading for s in self.sections]

    @property
    def text(self) -> str:
        """The whole page as it's edited: each sub-heading as a # line, then its text."""
        return "\n\n".join(f"# {s.heading}\n{s.body}".rstrip() for s in self.sections)


@dataclass
class EntrySummary:
    """An entry for a list: its title and sub-headings, without the text."""
    id: int
    title: str
    aliases: list[str]
    tags: list[str]
    headings: list[str]
    updated: str
    topic: str = ""


@dataclass
class SectionHit:
    heading: str
    snippet: str


@dataclass
class EntryHit:
    entry: EntrySummary
    sections: list[SectionHit]  # the sub-headings the words were found in, in the entry's order
    title_match: bool  # the words are in the title or other names: these come first
    score: float


@dataclass
class SavedText:
    """Text saved from a page, for the viewer's "Saved from this page"."""
    entry_id: int
    entry_title: str
    heading: str
    text: str  # the paragraph that links to the page, as plain text


@dataclass
class Added:
    """What add_text did."""
    entry_id: int
    entry_title: str
    new_entry: bool
    headings: list[str]  # the sub-headings the text went under


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm(value: str | None) -> str:
    return " ".join((value or "").split())


def clean_title(title: str | None) -> str:
    title = _norm(title)
    if not title:
        raise EntryInvalid("An entry needs a title.")
    if len(title) > ENTRY_TITLE_MAX:
        raise EntryInvalid(f"An entry's title can be at most {ENTRY_TITLE_MAX} characters.")
    return title


def clean_heading(heading: str | None) -> str:
    heading = _norm(heading)
    if not heading:
        raise EntryInvalid("A sub-heading needs a name.")
    if len(heading) > HEADING_MAX:
        raise EntryInvalid(f"A sub-heading can be at most {HEADING_MAX} characters.")
    return heading


def clean_entry_tag(name: str | None) -> str:
    name = _norm(name)
    if not name:
        raise EntryInvalid("A tag needs a name.")
    if len(name) > ENTRY_TAG_MAX:
        raise EntryInvalid(f"Tags can be at most {ENTRY_TAG_MAX} characters.")
    return name


def validate_piece(piece: Piece) -> Piece:
    """A tidied copy of the piece, with its source type worked out, or raise EntryInvalid."""
    body = (piece.body or "").strip()
    if not body:
        raise EntryInvalid("There's no text to save.")
    if len(body) > PIECE_MAX:
        raise EntryInvalid(f"A piece of text can be at most {PIECE_MAX:,} characters.")
    path = _norm(piece.path) or None
    source_ref = _norm(piece.source_ref) or None
    source_url = (piece.source_url or "").strip() or None
    topic = _norm(piece.topic) or None
    label = book_title = href = None
    seq = None
    if path:
        if isinstance(piece.seq, bool) or not isinstance(piece.seq, int) or piece.seq < 0:
            raise EntryInvalid("Text from a book needs the page it came from, as a whole number, 0 or more.")
        kind, seq = "book", piece.seq
        label, book_title, href = (_norm(v) or None for v in (piece.label, piece.book_title, piece.href))
        source_ref = source_url = None
    elif source_ref or source_url:
        kind = "other"
        if (source_ref and len(source_ref) > SOURCE_MAX) or (source_url and len(source_url) > SOURCE_MAX):
            raise EntryInvalid(f"The source and link can each be at most {SOURCE_MAX} characters.")
        if source_url:
            parts = urlsplit(source_url)
            if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
                raise EntryInvalid("The link must be a web address starting with http:// or https://.")
    else:
        kind = "own"
    return replace(
        piece, body=body, source_type=kind, path=path, seq=seq, label=label, book_title=book_title,
        href=href, topic=topic, source_ref=source_ref, source_url=source_url,
    )


def _check_body(heading: str, body: str) -> None:
    if len(body) > SECTION_MAX:
        raise EntryInvalid(f"The text under {heading} is too long (at most {SECTION_MAX:,} characters).")


_PIECE_COLUMNS = (
    "body", "source_type", "topic", "path", "seq", "label", "book_title", "href", "source_ref", "source_url",
)


class EntriesMixin:
    """The entry half of NotesStore. Expects self.conn, and self.seed_headings: the
    sub-headings from the config, which start the master list."""

    conn: sqlite3.Connection
    seed_headings: list[str]

    def _table_exists(self, name: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None

    @property
    def _has_pieces(self) -> bool:
        """True while upgrading a notes file from before version 7, which keeps text in pieces."""
        return self._table_exists("pieces")

    # --- sub-headings: one ordered list per topic ---

    def _entry_topic(self, entry_id: int | None) -> str:
        if entry_id is None:
            return ""
        try:
            row = self.conn.execute("SELECT topic FROM entries WHERE id = ?", (entry_id,)).fetchone()
        except sqlite3.OperationalError:  # while upgrading from before version 6
            return ""
        return row[0] if row else ""

    def headings_for(self, topic: str | None) -> list[str]:
        """A topic's sub-headings, in the order its entries show them."""
        try:
            return [r[0] for r in self.conn.execute(
                "SELECT name FROM headings WHERE topic = ? ORDER BY position, id", (_norm(topic),))]
        except sqlite3.OperationalError:  # while upgrading from before version 6
            return []

    def heading_topics(self) -> list[str]:
        """The topics that have sub-headings, A to Z, with no topic ('') last."""
        topics = [r[0] for r in self.conn.execute("SELECT DISTINCT topic FROM headings")]
        return sorted(topics, key=lambda t: (t == "", t.casefold()))

    def used_topics(self) -> list[str]:
        """Every topic an entry is in or that has sub-headings, A to Z, with no topic ('')
        left out."""
        topics = {r[0] for r in self.conn.execute(
            "SELECT topic FROM headings UNION SELECT topic FROM entries")} - {""}
        return sorted(topics, key=str.casefold)

    def topic_name(self, topic: str | None, known: list[str] = ()) -> str:
        """A typed topic with the spelling it already has (in the library, given as `known`,
        or in the KB). A new one typed all in small letters gets a capital: "survival" is
        Survival."""
        topic = _norm(topic)
        for name in [*known, *self.used_topics()]:
            if name.casefold() == topic.casefold():
                return name
        return topic[:1].upper() + topic[1:] if topic == topic.lower() else topic

    def _remember_heading(self, topic: str | None, heading: str) -> None:
        """Add a sub-heading to the end of a topic's list, if it isn't on it."""
        try:
            self.conn.execute(
                "INSERT OR IGNORE INTO headings (topic, name, position)"
                " SELECT ?1, ?2, COALESCE(MAX(position), -1) + 1 FROM headings WHERE topic = ?1",
                (_norm(topic), heading))
        except sqlite3.OperationalError:  # while upgrading from before version 6
            pass

    def add_headings(self, topic: str | None, names: list[str]) -> list[str]:
        """Add sub-headings to the end of a topic's list, skipping any on it. Returns the list."""
        names = [clean_heading(n) for n in names]
        with self.conn:
            for name in names:
                self._remember_heading(topic, name)
        return self.headings_for(topic)

    def heading_counts(self, topic: str | None) -> list[tuple[str, int]]:
        """A topic's list, in order, with how many of its entries use each sub-heading."""
        return [(r[0], r[1]) for r in self.conn.execute(
            "SELECT h.name, COUNT(s.id) FROM headings h LEFT JOIN sections s ON s.heading = h.name"
            " AND s.entry_id IN (SELECT id FROM entries WHERE topic = h.topic)"
            " WHERE h.topic = ? GROUP BY h.id ORDER BY h.position, h.id", (_norm(topic),))]

    def _order_key(self, topic: str | None):
        """A sort key for (heading, section id): the topic's order, then any others in the
        order they were made."""
        order = {h.casefold(): i for i, h in enumerate(self.headings_for(topic))}
        return lambda heading, section_id: (
            (order[heading.casefold()], 0) if heading.casefold() in order else (len(order), section_id))

    def default_heading(self, topic: str | None) -> str | None:
        """Where text goes when no sub-heading is given: the first on the topic's list, or
        None if the topic has none yet."""
        found = self.headings_for(topic)
        return found[0] if found else None

    @staticmethod
    def _no_headings(topic: str | None) -> EntryInvalid:
        where = f"{topic} has" if _norm(topic) else "Entries with no topic have"
        return EntryInvalid(f"{where} no sub-headings yet. Start the text with a # line for one, e.g. # Overview.")

    # --- finding entries ---

    def entry_id(self, title: str) -> int | None:
        """The entry with this title, in any capitals, or with it as another name."""
        title = _norm(title)
        row = self.conn.execute("SELECT id FROM entries WHERE title = ?", (title,)).fetchone()
        if row is None:
            row = self.conn.execute("SELECT entry_id FROM entry_aliases WHERE alias = ?", (title,)).fetchone()
        return row[0] if row else None

    def find_entry(self, title: str) -> Entry | None:
        entry_id = self.entry_id(title)
        return self.get_entry(entry_id) if entry_id is not None else None

    def _heading_for(self, entry_id: int | None, heading: str) -> str:
        """How to spell a sub-heading: as the entry's topic list has it, or as the entry
        already has it, or as typed. So "tea" goes under Tea."""
        heading = clean_heading(heading)
        for known in self.headings_for(self._entry_topic(entry_id)):
            if known.casefold() == heading.casefold():
                return known
        if entry_id is not None:
            row = self.conn.execute(
                "SELECT heading FROM sections WHERE entry_id = ? AND heading = ?", (entry_id, heading)
            ).fetchone()
            if row:
                return row[0]
        return heading

    # --- writing ---

    def create_entry(self, title: str, tags: list[str] = (), topic: str | None = None) -> Entry:
        title = clean_title(title)
        topic = self.topic_name(topic)
        with self.conn:
            if self.entry_id(title) is not None:
                raise EntryInvalid(f"There's already an entry called \"{title}\" (or with that as another name).")
            entry_id = self._insert_entry(title, topic)
            self._set_entry_tags(entry_id, tags)
            self._reindex_entry(entry_id)
        return self.get_entry(entry_id)

    def _insert_entry(self, title: str, topic: str | None = None) -> int:
        # Typing "nettle" makes Nettle. A title with capitals of its own is kept as typed.
        if title == title.lower():
            title = title[:1].upper() + title[1:]
        now = _now()
        return self.conn.execute(
            "INSERT INTO entries (title, topic, created, updated) VALUES (?, ?, ?, ?)", (title, _norm(topic), now, now)
        ).lastrowid

    def set_entry_topic(self, entry_id: int, topic: str | None) -> str:
        """Move an entry to another topic. Its sub-headings are added to that topic's list
        if they aren't on it. Returns the topic."""
        topic = self.topic_name(topic)
        with self.conn:
            entry = self.get_entry(entry_id)
            if entry is None:
                raise EntryInvalid("There's no such entry.")
            self.conn.execute("UPDATE entries SET topic = ? WHERE id = ?", (topic, entry_id))
            for heading in entry.headings:
                self._remember_heading(topic, heading)
            self._touch(entry_id)
        return topic

    def _section_id(self, entry_id: int, heading: str) -> int:
        heading = self._heading_for(entry_id, heading)
        row = self.conn.execute(
            "SELECT id FROM sections WHERE entry_id = ? AND heading = ?", (entry_id, heading)
        ).fetchone()
        if row:
            return row[0]
        self._remember_heading(self._entry_topic(entry_id), heading)
        return self.conn.execute(
            "INSERT INTO sections (entry_id, heading) VALUES (?, ?)", (entry_id, heading)
        ).lastrowid

    def _touch(self, entry_id: int) -> None:
        self.conn.execute("UPDATE entries SET updated = ? WHERE id = ?", (_now(), entry_id))

    def _write_section(self, entry_id: int, heading: str, body: str, *, append: bool = False) -> int:
        """Set the text under one of an entry's sub-headings, making it if it's new, or with
        append, add the text to the end of what's there. Returns the section's id."""
        section_id = self._section_id(entry_id, heading)
        if append:
            old = self.conn.execute("SELECT body FROM sections WHERE id = ?", (section_id,)).fetchone()[0]
            body = f"{old.rstrip()}\n\n{body}" if old.strip() and body else (body or old)
        heading = self.conn.execute("SELECT heading FROM sections WHERE id = ?", (section_id,)).fetchone()[0]
        _check_body(heading, body)
        self.conn.execute("UPDATE sections SET body = ? WHERE id = ?", (body, section_id))
        self._link_section(section_id, body)
        return section_id

    def _link_section(self, section_id: int, body: str) -> None:
        """Record which book links the text uses. book:<id> for a link that doesn't exist
        (typed, or deleted) is just text."""
        self.conn.execute("DELETE FROM section_links WHERE section_id = ?", (section_id,))
        self.conn.executemany(
            "INSERT OR IGNORE INTO section_links (section_id, link_id) SELECT ?, id FROM book_links WHERE id = ?",
            [(section_id, link_id) for link_id in sorted(book_link_ids(body))])

    def _drop_unused_links(self) -> None:
        """Delete book links no text uses, once they're a day old (UNUSED_LINK_GRACE)."""
        before = (datetime.now(timezone.utc) - UNUSED_LINK_GRACE).isoformat(timespec="seconds")
        self.conn.execute("DELETE FROM book_links WHERE id NOT IN (SELECT link_id FROM section_links)"
                          " AND created < ?", (before,))

    def link_text(self, text: str, source: Piece) -> str:
        """Text from a book page with its first word linked to the page, for writing into an
        entry's page. The link is made now (or the page's existing one used), and kept for a
        day even if the text isn't saved."""
        source = validate_piece(replace(source, body="-"))
        if source.source_type != "book":
            raise EntryInvalid("Linking text needs the book and page it came from.")
        text = (text or "").strip()
        if not text:
            raise EntryInvalid("There's no text to add.")
        if len(text) > PIECE_MAX:
            raise EntryInvalid(f"A piece of text can be at most {PIECE_MAX:,} characters.")
        with self.conn:
            link_id = self._book_link(source)
        return link_first_word(text, f"book:{link_id}")

    def _book_link(self, source: Piece, *, missing: bool = False, created: str | None = None) -> int:
        """The book link for a page: the one there is for it, brought up to date, or a new one."""
        row = self.conn.execute(
            "SELECT id FROM book_links WHERE path = ? AND seq = ? ORDER BY id LIMIT 1", (source.path, source.seq)
        ).fetchone()
        values = (source.label, source.book_title, source.href, source.topic)
        if row:
            self.conn.execute(
                "UPDATE book_links SET label = COALESCE(?, label), book_title = COALESCE(?, book_title),"
                " href = COALESCE(?, href), topic = COALESCE(?, topic) WHERE id = ?", (*values, row[0]))
            return row[0]
        return self.conn.execute(
            "INSERT INTO book_links (path, seq, label, book_title, href, topic, source_missing, created)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (source.path, source.seq, *values, int(missing), created or _now())).lastrowid

    def _sourced_text(self, piece: Piece) -> str:
        """A piece's text with where it came from in it: the first word linked to the book
        page or web address. A source with no address is added in brackets at the end."""
        body = piece.body.strip()
        if piece.source_type == "book" and piece.path and piece.seq is not None:
            link_id = self._book_link(piece, missing=piece.source_missing, created=piece.created)
            return link_first_word(body, f"book:{link_id}")
        if piece.source_type == "other":
            if piece.source_url:
                linked = link_first_word(body, piece.source_url)
                if linked != body:
                    return linked + (f" ({piece.source_ref})" if piece.source_ref else "")
            source = piece.source_ref or piece.source_url
            return f"{body} ({source})" if source else body
        return body

    def add_text(self, title: str, text: str, source: Piece | None = None,
                 topic: str | None = None) -> Added:
        """Add text to the end of an entry's page, making the entry first if it's new (in the
        given topic, or the source's). Lines starting with # are sub-headings for the text
        after them ("# Tea"); text before any goes under the first sub-heading on the entry's
        topic list (Description), or if the topic has none yet, under the first one typed.
        Each part is added to the end of its sub-heading. Text from a book (source) has the
        first word of each part linked to the page."""
        title = clean_title(title)
        source = validate_piece(replace(source or Piece(body=""), body="-"))
        parts = split_headings(text)
        if not parts:
            raise EntryInvalid("There's no text to save.")
        for heading, body in parts:
            if heading is not None:
                clean_heading(heading)
            if len(body) > PIECE_MAX:
                raise EntryInvalid(f"A piece of text can be at most {PIECE_MAX:,} characters.")
        with self.conn:
            entry_id = self.entry_id(title)
            new = entry_id is None
            if new:
                entry_id = self._insert_entry(title, topic if topic is not None else source.topic)
            default = None
            if any(heading is None for heading, _ in parts):
                entry_topic = self._entry_topic(entry_id)
                default = self.default_heading(entry_topic) or next((h for h, _ in parts if h is not None), None)
                if default is None:
                    raise self._no_headings(entry_topic)
            headings: list[str] = []
            for heading, body in parts:
                section_id = self._write_section(entry_id, heading or default,
                                                 self._sourced_text(replace(source, body=body)), append=True)
                name = self.conn.execute("SELECT heading FROM sections WHERE id = ?", (section_id,)).fetchone()[0]
                if name not in headings:
                    headings.append(name)
            self._drop_unused_links()
            self._touch(entry_id)
            self._reindex_entry(entry_id)
            entry_title = self.conn.execute("SELECT title FROM entries WHERE id = ?", (entry_id,)).fetchone()[0]
        return Added(entry_id, entry_title, new, headings)

    def save_entry_text(self, entry_id: int, text: str, *, based_on: str | None = None) -> Entry | None:
        """Replace an entry's whole page with this text: "# Tea" lines for its sub-headings,
        each followed by its text. Text before the first # line goes under the first
        sub-heading on the entry's topic list, or failing that the first one typed. A
        sub-heading typed twice has the text from both. A sub-heading with nothing under it
        is kept, ready to fill in. Returns None if there's no such entry.

        based_on is the page's text (Entry.text) as it was loaded for editing: if the page
        has been changed since, EntryChanged is raised and nothing is saved."""
        with self.conn:
            if self.conn.execute("SELECT 1 FROM entries WHERE id = ?", (entry_id,)).fetchone() is None:
                return None
            self._check_unchanged(entry_id, based_on)
            self._save_text(entry_id, text)
        return self.get_entry(entry_id)

    def save_entry_page(self, title: str, text: str, *, topic: str | None = None,
                        based_on: str | None = None) -> tuple[Entry, bool]:
        """Save an entry's whole page by its title (or other name), making the entry first, in
        the given topic, if there isn't one. All or nothing: a new entry isn't left behind if
        the text can't be saved. based_on is as for save_entry_text. Returns (the entry,
        whether it's new)."""
        title = clean_title(title)
        with self.conn:
            entry_id = self.entry_id(title)
            new = entry_id is None
            if new:
                entry_id = self._insert_entry(title, self.topic_name(topic))
            else:
                self._check_unchanged(entry_id, based_on)
            self._save_text(entry_id, text)
        return self.get_entry(entry_id), new

    def _check_unchanged(self, entry_id: int, based_on: str | None) -> None:
        """Raise EntryChanged if the entry's page isn't the text it was loaded as."""
        if based_on is None:
            return
        if self.get_entry(entry_id).text != based_on.replace("\r\n", "\n"):
            raise EntryChanged("This entry was changed somewhere else since you opened it. "
                               "Copy your changes, then open it again to see the latest.")

    def _save_text(self, entry_id: int, text: str) -> None:
        """Replace an entry's page (see save_entry_text), in the caller's transaction."""
        parts = split_headings(text, keep_empty=True)
        for heading, _ in parts:
            if heading is not None:
                clean_heading(heading)
        default = None
        if any(heading is None for heading, _ in parts):
            topic = self._entry_topic(entry_id)
            default = self.default_heading(topic) or next((h for h, _ in parts if h is not None), None)
            if default is None:
                raise self._no_headings(topic)
        names = {h: self._heading_for(entry_id, h) for h in {h or default for h, _ in parts}}
        texts: dict[str, list[str]] = {}
        spelling: dict[str, str] = {}
        for heading, body in parts:
            name = names[heading or default]
            spelling.setdefault(name.casefold(), name)
            texts.setdefault(name.casefold(), [])
            if body:
                texts[name.casefold()].append(body)
        old = [r[0] for r in self.conn.execute("SELECT id FROM sections WHERE entry_id = ?", (entry_id,))]
        self.conn.executemany("DELETE FROM sections_fts WHERE rowid = ?", [(s,) for s in old])
        self.conn.execute("DELETE FROM sections WHERE entry_id = ?", (entry_id,))
        for key, bodies in texts.items():
            self._write_section(entry_id, spelling[key], "\n\n".join(bodies))
        self._drop_unused_links()
        self._touch(entry_id)
        self._reindex_entry(entry_id)

    def delete_entry(self, entry_id: int) -> bool:
        """Delete an entry with all its text."""
        with self.conn:
            sections = [r[0] for r in self.conn.execute("SELECT id FROM sections WHERE entry_id = ?", (entry_id,))]
            if self.conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,)).rowcount == 0:
                return False
            self.conn.execute("DELETE FROM entries_fts WHERE rowid = ?", (entry_id,))
            self.conn.executemany("DELETE FROM sections_fts WHERE rowid = ?", [(s,) for s in sections])
            self._drop_unused_tags()
            self._drop_unused_links()
        return True

    def rename_entry(self, entry_id: int, new_title: str) -> tuple[str, bool]:
        """Rename an entry. If another entry already has the new title (or it's one of its
        other names), the two are merged: text under the same sub-heading is put together,
        tags and other names are combined, and the old title becomes another name, so
        typing it later still finds the entry.

        Returns (the entry's title now, whether it was merged).
        """
        new_title = clean_title(new_title)
        with self.conn:
            row = self.conn.execute("SELECT title FROM entries WHERE id = ?", (entry_id,)).fetchone()
            if row is None:
                raise EntryInvalid("There's no such entry.")
            old_title = row[0]
            target = self.entry_id(new_title)
            if target is None or target == entry_id:
                self.conn.execute("DELETE FROM entry_aliases WHERE alias = ?", (new_title,))
                self.conn.execute("UPDATE entries SET title = ? WHERE id = ?", (new_title, entry_id))
                self._touch(entry_id)
                self._reindex_entry(entry_id)
                return new_title, False
            for section_id, heading, body in self.conn.execute(
                    "SELECT id, heading, body FROM sections WHERE entry_id = ? ORDER BY id", (entry_id,)).fetchall():
                self._write_section(target, heading, body, append=True)
                self.conn.execute("DELETE FROM sections_fts WHERE rowid = ?", (section_id,))
            self.conn.execute(
                "INSERT OR IGNORE INTO entry_tags (entry_id, tag_id) SELECT ?, tag_id FROM entry_tags WHERE entry_id = ?",
                (target, entry_id),
            )
            self.conn.execute("UPDATE entry_aliases SET entry_id = ? WHERE entry_id = ?", (target, entry_id))
            self.conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
            self.conn.execute("DELETE FROM entries_fts WHERE rowid = ?", (entry_id,))
            self.conn.execute("INSERT INTO entry_aliases (entry_id, alias) VALUES (?, ?)", (target, old_title))
            self._touch(target)
            self._reindex_entry(target)
            return self.conn.execute("SELECT title FROM entries WHERE id = ?", (target,)).fetchone()[0], True

    def add_entry_alias(self, entry_id: int, alias: str) -> list[str]:
        """Give an entry another name. Returns its other names."""
        alias = clean_title(alias)
        with self.conn:
            if self.conn.execute("SELECT 1 FROM entries WHERE id = ?", (entry_id,)).fetchone() is None:
                raise EntryInvalid("There's no such entry.")
            other = self.entry_id(alias)
            if other == entry_id:
                raise EntryInvalid(f"\"{alias}\" is already a name for this entry.")
            if other is not None:
                other_title = self.conn.execute("SELECT title FROM entries WHERE id = ?", (other,)).fetchone()[0]
                raise EntryInvalid(
                    f"\"{alias}\" is already the entry \"{other_title}\" or one of its other names. "
                    "To make them one entry, rename one to the other."
                )
            self.conn.execute("INSERT INTO entry_aliases (entry_id, alias) VALUES (?, ?)", (entry_id, alias))
            self._reindex_entry(entry_id)
        return self._entry_aliases(entry_id)

    def remove_entry_alias(self, alias: str) -> bool:
        alias = _norm(alias)
        with self.conn:
            row = self.conn.execute("SELECT entry_id FROM entry_aliases WHERE alias = ?", (alias,)).fetchone()
            if row is None:
                return False
            self.conn.execute("DELETE FROM entry_aliases WHERE alias = ?", (alias,))
            self._reindex_entry(row[0])
        return True

    def set_entry_tags(self, entry_id: int, tags: list[str]) -> list[str]:
        """Replace an entry's tags. Returns them as stored."""
        with self.conn:
            if self.conn.execute("SELECT 1 FROM entries WHERE id = ?", (entry_id,)).fetchone() is None:
                raise EntryInvalid("There's no such entry.")
            self.conn.execute("DELETE FROM entry_tags WHERE entry_id = ?", (entry_id,))
            self._set_entry_tags(entry_id, tags)
            self._drop_unused_tags()
            self._touch(entry_id)
            self._reindex_entry(entry_id)
        return self._entry_tags(entry_id)

    def rename_section(self, entry_id: int, heading: str, new_heading: str) -> str:
        """Rename one of an entry's sub-headings. If the entry already has the new one, the
        text is moved to the end of it. Returns the sub-heading's name now."""
        with self.conn:
            row = self.conn.execute(
                "SELECT id FROM sections WHERE entry_id = ? AND heading = ?", (entry_id, _norm(heading))
            ).fetchone()
            if row is None:
                raise EntryInvalid(f"This entry has no sub-heading \"{heading}\".")
            new_heading = self._heading_for(entry_id, clean_heading(new_heading))
            self._remember_heading(self._entry_topic(entry_id), new_heading)
            section_id = self._rename_section(entry_id, row[0], new_heading)
            self._touch(entry_id)
            self._reindex_entry(entry_id)
            return self.conn.execute("SELECT heading FROM sections WHERE id = ?", (section_id,)).fetchone()[0]

    def _rename_section(self, entry_id: int, section_id: int, new_heading: str) -> int:
        """Give a section a new heading, or if its entry already has that one, move its text
        to the end of it. Returns the section the text is in now."""
        into = self.conn.execute(
            "SELECT id FROM sections WHERE entry_id = ? AND heading = ?", (entry_id, new_heading)
        ).fetchone()
        if into is None or into[0] == section_id:
            self.conn.execute("UPDATE sections SET heading = ? WHERE id = ?", (new_heading, section_id))
            return section_id
        body = self.conn.execute("SELECT body FROM sections WHERE id = ?", (section_id,)).fetchone()[0]
        self.conn.execute("DELETE FROM sections WHERE id = ?", (section_id,))
        self.conn.execute("DELETE FROM sections_fts WHERE rowid = ?", (section_id,))
        return self._write_section(entry_id, new_heading, body, append=True)

    # --- a topic's list of sub-headings: order, rename and merge, remove ---

    def _topic_heading(self, topic: str, name: str):
        return self.conn.execute(
            "SELECT id, name FROM headings WHERE topic = ? AND name = ?", (topic, _norm(name))).fetchone()

    def reorder_headings(self, topic: str | None, names: list[str]) -> list[str]:
        """Put a topic's list in this order. Any left out keep their order, after these.
        Returns the list."""
        topic = _norm(topic)
        with self.conn:
            current = self.headings_for(topic)
            given: list[str] = []
            for name in names:
                match = next((h for h in current if h.casefold() == _norm(name).casefold()), None)
                if match is not None and match not in given:
                    given.append(match)
            order = given + [h for h in current if h not in given]
            self.conn.executemany("UPDATE headings SET position = ? WHERE topic = ? AND name = ?",
                                  [(i, topic, h) for i, h in enumerate(order)])
        return self.headings_for(topic)

    def rename_heading(self, topic: str | None, name: str, new_name: str) -> tuple[str, bool]:
        """Rename a sub-heading in every entry in a topic. If the new name is already on the
        topic's list, the two are merged: in each entry, text under the old one goes to the
        end of the new one.

        Returns (the sub-heading's name now, whether it was merged)."""
        topic, new_name = _norm(topic), clean_heading(new_name)
        with self.conn:
            row = self._topic_heading(topic, name)
            if row is None:
                raise EntryInvalid(f"There's no sub-heading called \"{name}\".")
            target = self._topic_heading(topic, new_name)
            merged = target is not None and target[0] != row[0]
            final = target[1] if merged else new_name
            affected = self.conn.execute(
                "SELECT s.id, s.entry_id FROM sections s JOIN entries e ON e.id = s.entry_id"
                " WHERE s.heading = ? AND e.topic = ?", (row[1], topic)).fetchall()
            for section_id, entry_id in affected:
                self._rename_section(entry_id, section_id, final)
            if merged:
                self.conn.execute("DELETE FROM headings WHERE id = ?", (row[0],))
            else:
                self.conn.execute("UPDATE headings SET name = ? WHERE id = ?", (final, row[0]))
            for entry_id in {e for _, e in affected}:
                self._touch(entry_id)
                self._reindex_entry(entry_id)
        return final, merged

    def remove_heading(self, topic: str | None, name: str) -> bool:
        """Take a sub-heading that none of a topic's entries use off its list. Returns False
        if it isn't on it."""
        topic = _norm(topic)
        with self.conn:
            row = self._topic_heading(topic, name)
            if row is None:
                return False
            used = self.conn.execute(
                "SELECT COUNT(*) FROM sections s JOIN entries e ON e.id = s.entry_id"
                " WHERE s.heading = ? AND e.topic = ?", (row[1], topic)).fetchone()[0]
            if used:
                raise EntryInvalid(
                    f"{used} entr{'ies use' if used != 1 else 'y uses'} \"{row[1]}\". "
                    "To combine it with another sub-heading, rename it to that one."
                )
            self.conn.execute("DELETE FROM headings WHERE id = ?", (row[0],))
        return True

    def _set_entry_tags(self, entry_id: int, tags) -> None:
        seen = set()
        for name in tags:
            name = clean_entry_tag(name)
            if name.casefold() in seen:
                continue
            seen.add(name.casefold())
            tag_id = self._tag_id(ENTRY_TAG_KIND, name)
            if tag_id is None:
                tag_id = self.conn.execute(
                    "INSERT INTO tags (kind, name) VALUES (?, ?)", (ENTRY_TAG_KIND, name)
                ).lastrowid
            self.conn.execute("INSERT OR IGNORE INTO entry_tags (entry_id, tag_id) VALUES (?, ?)", (entry_id, tag_id))

    def _reindex_entry(self, entry_id: int) -> None:
        row = self.conn.execute("SELECT title FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            return
        title = " ".join([row[0], *self._entry_aliases(entry_id)])
        # Tags with their other names, so searching "Cephalalgia" finds entries tagged Headache.
        tags = " ".join(r[0] for r in self.conn.execute(
            "SELECT t.name FROM entry_tags et JOIN tags t ON t.id = et.tag_id WHERE et.entry_id = ?1"
            " UNION ALL SELECT a.alias FROM entry_tags et JOIN tag_aliases a ON a.tag_id = et.tag_id"
            " WHERE et.entry_id = ?1", (entry_id,)))
        self.conn.execute("DELETE FROM entries_fts WHERE rowid = ?", (entry_id,))
        self.conn.execute("INSERT INTO entries_fts (rowid, title, tags) VALUES (?, ?, ?)", (entry_id, title, tags))
        for section_id, heading, body in self.conn.execute(
                "SELECT id, heading, body FROM sections WHERE entry_id = ?", (entry_id,)).fetchall():
            self.conn.execute("DELETE FROM sections_fts WHERE rowid = ?", (section_id,))
            # Links as their words only, so "book" doesn't find every entry with book text.
            self.conn.execute(
                "INSERT INTO sections_fts (rowid, title, tags, heading, body) VALUES (?, ?, ?, ?, ?)",
                (section_id, title, tags, heading, plain_links(body)),
            )

    def _reindex_entries_with_tag(self, tag_id: int) -> None:
        for (entry_id,) in self.conn.execute(
                "SELECT entry_id FROM entry_tags WHERE tag_id = ?", (tag_id,)).fetchall():
            self._reindex_entry(entry_id)

    # --- reading ---

    def _entry_aliases(self, entry_id: int) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT alias FROM entry_aliases WHERE entry_id = ? ORDER BY alias COLLATE NOCASE", (entry_id,))]

    def _entry_tags(self, entry_id: int) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT t.name FROM entry_tags et JOIN tags t ON t.id = et.tag_id WHERE et.entry_id = ?"
            " ORDER BY t.name COLLATE NOCASE", (entry_id,))]

    @staticmethod
    def _link(row: sqlite3.Row) -> BookLink:
        return BookLink(row["id"], row["path"], row["seq"], row["label"], row["book_title"], row["href"],
                        row["topic"], bool(row["source_missing"]), row["created"])

    def book_links(self) -> list[BookLink]:
        """Every book link, oldest first (for exporting)."""
        return [self._link(r) for r in self.conn.execute("SELECT * FROM book_links ORDER BY id")]

    def get_entry(self, entry_id: int) -> Entry | None:
        row = self.conn.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            return None
        sections = [Section(s["id"], s["heading"], s["body"]) for s in self.conn.execute(
            "SELECT id, heading, body FROM sections WHERE entry_id = ?", (entry_id,))]
        topic = row["topic"] if "topic" in row.keys() else ""
        order = self._order_key(topic)
        sections.sort(key=lambda s: order(s.heading, s.id))
        links = {r["id"]: self._link(r) for r in self.conn.execute(
            "SELECT DISTINCT b.* FROM book_links b JOIN section_links sl ON sl.link_id = b.id"
            " JOIN sections s ON s.id = sl.section_id WHERE s.entry_id = ?", (entry_id,))}
        return Entry(row["id"], row["title"], self._entry_aliases(entry_id), self._entry_tags(entry_id),
                     sections, row["created"], row["updated"], topic, links)

    def _order_keys(self, topics: dict[int, str]):
        """A sort key per entry id, from each entry's topic."""
        keys = {t.casefold(): self._order_key(t) for t in set(topics.values())}
        return {entry_id: keys[t.casefold()] for entry_id, t in topics.items()}

    def _topics(self, ids) -> dict[int, str]:
        ids = list(ids)
        if not ids:
            return {}
        return dict(self.conn.execute(
            f"SELECT id, topic FROM entries WHERE id IN ({', '.join('?' * len(ids))})", ids).fetchall())

    def _summaries(self, ids: list[int]) -> dict[int, EntrySummary]:
        if not ids:
            return {}
        marks = ", ".join("?" * len(ids))
        heads: dict[int, list[tuple]] = {}
        topics = self._topics(ids)
        orders = self._order_keys(topics)
        for r in self.conn.execute(f"SELECT id, entry_id, heading FROM sections WHERE entry_id IN ({marks})", ids):
            order = orders[r["entry_id"]]
            heads.setdefault(r["entry_id"], []).append((order(r["heading"], r["id"]), r["heading"]))
        return {
            r["id"]: EntrySummary(
                r["id"], r["title"], self._entry_aliases(r["id"]), self._entry_tags(r["id"]),
                [h for _, h in sorted(heads.get(r["id"], []))], r["updated"], topics.get(r["id"], ""),
            )
            for r in self.conn.execute(f"SELECT id, title, updated FROM entries WHERE id IN ({marks})", ids)
        }

    def entry_summary(self, entry_id: int) -> EntrySummary | None:
        return self._summaries([entry_id]).get(entry_id)

    # Entries in a topic, or with text saved from its books. Takes the topic twice.
    _IN_TOPIC = ("(e.topic = ? COLLATE NOCASE OR EXISTS (SELECT 1 FROM sections s"
                 " JOIN section_links sl ON sl.section_id = s.id JOIN book_links b ON b.id = sl.link_id"
                 " WHERE s.entry_id = e.id AND b.topic = ? COLLATE NOCASE))")

    def entry_list(self, *, tag: str | None = None, topic: str | None = None) -> list[EntrySummary]:
        """Every entry A to Z, with its sub-headings, for the KB's left column. With a tag
        (or one of its other names), only entries with it; with a topic, only entries in it
        or with text from its books."""
        sql, params = "SELECT e.id FROM entries e WHERE 1", []
        if tag is not None:
            tag_id = self._tag_id(ENTRY_TAG_KIND, _norm(tag))
            sql += " AND e.id IN (SELECT entry_id FROM entry_tags WHERE tag_id = ?)"
            params.append(tag_id)
        if topic:
            sql += " AND " + self._IN_TOPIC
            params += [topic, topic]
        ids = [r[0] for r in self.conn.execute(sql + " ORDER BY e.title COLLATE NOCASE", params)]
        found = self._summaries(ids)
        return [found[i] for i in ids]

    def entry_titles(self, prefix: str = "", limit: int = 10) -> list[str]:
        """Titles starting with the prefix, or with another name that does, for autocomplete."""
        like = _like_prefix(prefix)
        return [r[0] for r in self.conn.execute(
            "SELECT title FROM entries e WHERE title LIKE ?1 ESCAPE '\\' OR EXISTS (SELECT 1 FROM entry_aliases a"
            " WHERE a.entry_id = e.id AND a.alias LIKE ?1 ESCAPE '\\') ORDER BY title COLLATE NOCASE LIMIT ?2",
            (like, limit))]

    def entry_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]

    def all_entries(self) -> list[Entry]:
        """Every entry, A to Z, with all its text (for exporting)."""
        ids = [r[0] for r in self.conn.execute("SELECT id FROM entries ORDER BY title COLLATE NOCASE")]
        return [self.get_entry(i) for i in ids]

    def saved_from_page(self, path: str, seq: int) -> list[SavedText]:
        """Text saved from one page or chapter: each paragraph that links to it, with the entry
        and sub-heading it's under, oldest link first."""
        found: list[SavedText] = []
        for r in self.conn.execute(
                "SELECT b.id AS link_id, s.heading, s.body, e.id AS entry_id, e.title FROM book_links b"
                " JOIN section_links sl ON sl.link_id = b.id JOIN sections s ON s.id = sl.section_id"
                " JOIN entries e ON e.id = s.entry_id WHERE b.path = ? AND b.seq = ?"
                " ORDER BY b.id, e.title COLLATE NOCASE, s.id", (path, seq)):
            for paragraph in paragraphs_with_link(r["body"], r["link_id"]):
                found.append(SavedText(r["entry_id"], r["title"], r["heading"], plain_links(paragraph)))
        return found

    def entry_tag_counts(self, prefix: str = "", limit: int | None = None) -> list[tuple[str, int, list[str]]]:
        """Entry tags in use, A to Z, with how many entries have each and their other names.
        prefix is for autocomplete: it matches the start of a tag's name or of another name."""
        sql = ("SELECT t.id, t.name, COUNT(*) FROM tags t JOIN entry_tags et ON et.tag_id = t.id"
               " WHERE t.kind = ?")
        params: list = [ENTRY_TAG_KIND]
        if prefix.strip():
            sql += (" AND (t.name LIKE ?2 ESCAPE '\\' OR EXISTS (SELECT 1 FROM tag_aliases a"
                    " WHERE a.tag_id = t.id AND a.alias LIKE ?2 ESCAPE '\\'))")
            params.append(_like_prefix(prefix))
        sql += " GROUP BY t.id ORDER BY t.name COLLATE NOCASE"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [(name, count, self.aliases_of(tag_id))
                for tag_id, name, count in self.conn.execute(sql, params).fetchall()]

    def search_entries(self, query: str, *, topic: str | None = None, limit: int = 50, offset: int = 0,
                       mark: tuple[str, str] = ("[", "]")) -> tuple[list[EntryHit], int]:
        """Entries matching the search, entries with the words in their title first, then
        best matches. Each lists the sub-headings the words were found in, with a snippet.
        Returns (this page of hits, how many entries matched in all)."""
        fts = prepare_query(query)
        try:
            entry_scores = dict(self.conn.execute(
                f"SELECT rowid, bm25(entries_fts, {_ENTRY_WEIGHTS}) FROM entries_fts WHERE entries_fts MATCH ?",
                (fts,)).fetchall())
            rows = self.conn.execute(
                f"SELECT s.id, s.entry_id, s.heading, bm25(sections_fts, {_SECTION_WEIGHTS}) AS score,"
                " highlight(sections_fts, 2, ?1, ?2) AS heading_hit,"
                " snippet(sections_fts, 3, ?1, ?2, '…', 24) AS snippet"
                " FROM sections_fts JOIN sections s ON s.id = sections_fts.rowid WHERE sections_fts MATCH ?3",
                (mark[0], mark[1], fts)).fetchall()
        except sqlite3.OperationalError as e:
            raise QueryError(f"Can't understand that search ({e}). Check quotes, brackets and AND/OR/NOT.") from None

        try:
            title_ids = {r[0] for r in self.conn.execute(
                "SELECT rowid FROM entries_fts WHERE entries_fts MATCH ?", (f"title : ({fts})",))}
        except sqlite3.OperationalError:
            title_ids = set()  # a search that can't be limited to titles: rank it all by score

        scores = dict(entry_scores)
        found: dict[int, list[tuple]] = {}
        orders = self._order_keys(self._topics({r["entry_id"] for r in rows}))
        for r in rows:
            scores[r["entry_id"]] = min(scores.get(r["entry_id"], 0.0), r["score"])
            # A sub-heading counts as found in when the words are in its name or its text, not
            # just because every row carries the entry's title.
            if mark[0] in r["heading_hit"] or mark[0] in r["snippet"]:
                found.setdefault(r["entry_id"], []).append(
                    (orders[r["entry_id"]](r["heading"], r["id"]), SectionHit(r["heading"], r["snippet"])))
        if topic:
            allowed = {r[0] for r in self.conn.execute(
                f"SELECT e.id FROM entries e WHERE {self._IN_TOPIC}", (topic, topic))}
            scores = {k: v for k, v in scores.items() if k in allowed}
        ranked = sorted(scores, key=lambda i: (i not in title_ids, scores[i], i))
        page = ranked[offset:offset + limit]
        summaries = self._summaries(page)
        hits = [
            EntryHit(summaries[i], [h for _, h in sorted(found.get(i, []), key=lambda x: x[0])],
                     i in title_ids, scores[i])
            for i in page
        ]
        return hits, len(ranked)

    # --- keeping book links attached to their books (called with the note versions) ---

    def _move_book_links(self, old_path: str, new_path: str, topic: str, book_title: str) -> int:
        table = "pieces" if self._has_pieces else "book_links"
        kind = " AND source_type = 'book'" if table == "pieces" else ""
        return self.conn.execute(
            f"UPDATE {table} SET path = ?, topic = ?, book_title = ?, source_missing = 0 WHERE path = ?{kind}",
            (new_path, topic, book_title, old_path),
        ).rowcount

    # --- converting old notes (notes versions 1 and 2) ---

    def _convert_notes(self) -> int:
        """Turn notes into text, each under an entry named after the note's title (or its
        first words), in a Notes sub-heading, with its quote and text joined. Notes already
        converted are skipped. Returns how many were converted.

        Run while upgrading to notes version 3, it makes pieces, which version 7 turns into
        text; restoring a version 1 backup, it adds the text to each entry's page."""
        legacy = self._has_pieces
        done = "SELECT from_note FROM pieces WHERE from_note IS NOT NULL" if legacy else "SELECT NULL WHERE 0"
        rows = self.conn.execute(f"SELECT * FROM notes WHERE id NOT IN ({done}) ORDER BY id").fetchall()
        topics: dict[int, list[str | None]] = {}  # each entry's notes' topics, to give it one
        for n in rows:
            title = _norm(n["title"])
            if not title:
                words = (n["quote"] or n["body"]).split()
                title = " ".join(words[:_TITLE_WORDS]) + ("…" if len(words) > _TITLE_WORDS else "")
            title = title[:ENTRY_TITLE_MAX].strip() or "Untitled"
            entry_id = self.entry_id(title)
            if entry_id is None:
                now = n["created"]
                entry_id = self.conn.execute(
                    "INSERT INTO entries (title, created, updated) VALUES (?, ?, ?)", (title, now, n["updated"])
                ).lastrowid
            elif n["updated"] > self.conn.execute("SELECT updated FROM entries WHERE id = ?",
                                                  (entry_id,)).fetchone()[0]:
                self.conn.execute("UPDATE entries SET updated = ? WHERE id = ?", (n["updated"], entry_id))
            body = "\n\n".join(t for t in ((n["quote"] or "").strip(), (n["body"] or "").strip()) if t)
            piece = Piece(
                body=body or title, source_type=n["source_type"], topic=n["topic"], path=n["path"], seq=n["seq"],
                label=n["label"], book_title=n["book_title"], href=n["href"], source_ref=n["source_ref"],
                source_url=n["source_url"], source_missing=bool(n["source_missing"]),
                created=n["created"], updated=n["updated"],
            )
            topics.setdefault(entry_id, []).append(n["topic"])
            if legacy:  # version 6 gives entries topics, from their pieces
                self._insert_legacy_piece(self._section_id(entry_id, CONVERTED_HEADING), piece, n["id"])
            else:
                self._write_section(entry_id, CONVERTED_HEADING, self._sourced_text(piece), append=True)
            for tag_id, name in self.conn.execute(
                    "SELECT t.id, t.name FROM note_tags nt JOIN tags t ON t.id = nt.tag_id WHERE nt.note_id = ?",
                    (n["id"],)).fetchall():
                self._convert_tag(entry_id, tag_id, name)
            if not legacy:  # an upgrade indexes everything once it reaches version 7
                self._reindex_entry(entry_id)
        if not legacy:
            for entry_id, found in topics.items():
                self.conn.execute("UPDATE entries SET topic = ? WHERE id = ? AND topic = ''",
                                  (most_common_topic(found), entry_id))
        return len(rows)

    def _insert_legacy_piece(self, section_id: int, piece: Piece, from_note: int) -> int:
        position = self.conn.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM pieces WHERE section_id = ?", (section_id,)
        ).fetchone()[0]
        return self.conn.execute(
            f"INSERT INTO pieces (section_id, position, {', '.join(_PIECE_COLUMNS)}, source_missing, from_note,"
            f" created, updated) VALUES (?, ?, {', '.join('?' * len(_PIECE_COLUMNS))}, ?, ?, ?, ?)",
            (section_id, position, *(getattr(piece, c) for c in _PIECE_COLUMNS), int(piece.source_missing),
             from_note, piece.created, piece.updated),
        ).lastrowid

    def _convert_tag(self, entry_id: int, old_id: int, name: str) -> None:
        """Give the entry the plain tag for an old kinded tag, bringing its other names."""
        tag_id = self._tag_id(ENTRY_TAG_KIND, name)
        if tag_id is None:
            tag_id = self.conn.execute(
                "INSERT INTO tags (kind, name) VALUES (?, ?)", (ENTRY_TAG_KIND, name)).lastrowid
        for (alias,) in self.conn.execute("SELECT alias FROM tag_aliases WHERE tag_id = ?", (old_id,)).fetchall():
            if self._tag_id(ENTRY_TAG_KIND, alias) is None:
                self.conn.execute(
                    "INSERT INTO tag_aliases (tag_id, kind, alias) VALUES (?, ?, ?)", (tag_id, ENTRY_TAG_KIND, alias))
        self.conn.execute("INSERT OR IGNORE INTO entry_tags (entry_id, tag_id) VALUES (?, ?)", (entry_id, tag_id))


def most_common_topic(topics: list[str | None]) -> str:
    """The topic most of an entry's text came from; on a tie, the first. "" if none had one."""
    counts: dict[str, list] = {}
    for i, topic in enumerate(t for t in topics if _norm(t)):
        counts.setdefault(_norm(topic).casefold(), [0, i, _norm(topic)])[0] += 1
    return min(counts.values(), key=lambda c: (-c[0], c[1]))[2] if counts else ""


def _like_prefix(prefix: str) -> str:
    return re.sub(r"([\\%_])", r"\\\1", _norm(prefix)) + "%"


def migrate_to_heading_list(store) -> None:
    """Notes version 4: the master list of sub-headings, starting with the config's list,
    then any other sub-headings entries already have."""
    store.conn.execute(HEADINGS_SCHEMA)
    others = [r[0] for r in store.conn.execute("SELECT heading FROM sections GROUP BY heading ORDER BY MIN(id)")]
    for heading in [*store.seed_headings, *others]:
        store.conn.execute(
            "INSERT OR IGNORE INTO headings (name, position) SELECT ?, COALESCE(MAX(position), -1) + 1 FROM headings",
            (heading,))


def migrate_to_topic_headings(store) -> None:
    """Notes version 6: a topic on each entry, and a list of sub-headings per topic."""
    conn = store.conn
    conn.execute("ALTER TABLE entries ADD COLUMN topic TEXT NOT NULL DEFAULT '' COLLATE NOCASE")
    old = [r[0] for r in conn.execute("SELECT name FROM headings ORDER BY position, id")]
    conn.execute("DROP TABLE headings")
    conn.execute(TOPIC_HEADINGS_SCHEMA)
    rebuild_heading_lists(store, old, set_topics=True)


def rebuild_heading_lists(store, old: list[str], *, set_topics: bool) -> None:
    """Make the lists of sub-headings from one old list (from before version 6, or a version 2
    backup). With set_topics, each entry first gets the topic most of its text came from.

    The old list goes to the topic most entries are in (or FIRST_TOPIC if none have a
    topic); every other topic gets the sub-headings its entries use, in the old list's order."""
    conn = store.conn
    if set_topics:
        if store._has_pieces:
            sources = ("SELECT p.topic, p.id AS n FROM pieces p JOIN sections s ON s.id = p.section_id"
                       " WHERE s.entry_id = ?")
        else:
            sources = ("SELECT b.topic, b.id AS n FROM book_links b JOIN section_links sl ON sl.link_id = b.id"
                       " JOIN sections s ON s.id = sl.section_id WHERE s.entry_id = ?")
        for (entry_id,) in conn.execute("SELECT id FROM entries").fetchall():
            row = conn.execute(
                f"SELECT topic FROM ({sources}) WHERE COALESCE(topic, '') != ''"
                " GROUP BY topic COLLATE NOCASE ORDER BY COUNT(*) DESC, MIN(n) LIMIT 1", (entry_id,)).fetchone()
            conn.execute("UPDATE entries SET topic = ? WHERE id = ?", (row[0] if row else "", entry_id))
    conn.execute("DELETE FROM headings")
    topics = [r[0] for r in conn.execute(
        "SELECT topic FROM entries WHERE topic != '' GROUP BY topic ORDER BY COUNT(*) DESC, topic COLLATE NOCASE")]
    first = topics[0] if topics else FIRST_TOPIC
    for heading in old:
        try:
            store._remember_heading(first, clean_heading(heading))
        except (EntryInvalid, TypeError):
            continue
    rank = {h.casefold(): i for i, h in enumerate(old) if isinstance(h, str)}
    for (topic,) in conn.execute("SELECT DISTINCT topic FROM entries").fetchall():
        used = conn.execute(
            "SELECT s.heading, MIN(s.id) FROM sections s JOIN entries e ON e.id = s.entry_id"
            " WHERE e.topic = ? GROUP BY s.heading", (topic,)).fetchall()
        for heading, _ in sorted(used, key=lambda r: (rank.get(r[0].casefold(), len(rank)), r[1])):
            store._remember_heading(topic, heading)


def migrate_to_entries(store) -> None:
    """Notes version 3: add entries, and convert the notes there are into them."""
    for statement in ENTRIES_SCHEMA:
        store.conn.execute(statement)
    store._convert_notes()


def migrate_to_one_page(store) -> None:
    """Notes version 7: each entry is one page. The pieces under each sub-heading become one
    text, in their order, a blank line apart. Text from a book has its first word linked to
    the page; text from a web address has its first word linked to that, and a source with
    no address is added in brackets."""
    conn = store.conn
    conn.execute("ALTER TABLE sections ADD COLUMN body TEXT NOT NULL DEFAULT ''")
    for statement in BOOK_LINKS_SCHEMA:
        conn.execute(statement)
    for (section_id,) in conn.execute("SELECT id FROM sections ORDER BY id").fetchall():
        texts = []
        for p in conn.execute("SELECT * FROM pieces WHERE section_id = ? ORDER BY position, id", (section_id,)):
            piece = Piece(**{c: p[c] for c in _PIECE_COLUMNS}, source_missing=bool(p["source_missing"]),
                          created=p["created"], updated=p["updated"])
            texts.append(store._sourced_text(piece))
        body = "\n\n".join(t for t in texts if t)
        conn.execute("UPDATE sections SET body = ? WHERE id = ?", (body, section_id))
        store._link_section(section_id, body)
    conn.execute("DROP TABLE pieces")
    for (entry_id,) in conn.execute("SELECT id FROM entries").fetchall():
        store._reindex_entry(entry_id)
