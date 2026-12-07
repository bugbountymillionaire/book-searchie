"""The KB entries API: entries (Nettle), each one page of text under its sub-headings.

Text saved from a book is sent with the book's index id and page (``file_id`` and
``seq``). Where it came from is then taken from the index, never from the request, as
for book notes, and the first word of the text is linked to the page.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from html import escape

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from .. import ai, markdown
from ..config import Config
from ..db import Database
from ..entries import BookLink, Entry, EntryChanged, EntryHit, EntryInvalid, EntrySummary, Piece
from ..search import QueryError
from .notes_api import book_source, file_ids, open_notes_for


def heading_id(heading: str) -> str:
    """The id of a sub-heading on an entry's page, for links like #h-infused-oil."""
    return "h-" + (re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-") or "x")

# Marks around matched words in snippets, turned into <mark> after escaping.
_OPEN, _CLOSE = "\x02", "\x03"


class EntryIn(BaseModel):
    title: str
    tags: list[str] = Field(default_factory=list)
    topic: str = ""  # whose sub-headings it uses; "" for none


class PageIn(BaseModel):
    text: str  # the whole page: "# Tea" lines for sub-headings, each followed by its text
    # The page's text as it was loaded for editing; if the page has changed since, the save
    # is refused (409) rather than overwriting the change.
    based_on: str | None = None


class PageByTitleIn(PageIn):
    title: str  # the entry: made if there isn't one with this title or other name
    topic: str | None = None  # a new entry's topic


class LinkTextIn(BaseModel):
    text: str
    # the book's id in the index and its page (PDF) or spine position (EPUB)
    file_id: int
    seq: int


class TitleIn(BaseModel):
    title: str


class TagsIn(BaseModel):
    tags: list[str]


class AliasIn(BaseModel):
    alias: str


class HeadingRenameIn(BaseModel):
    heading: str
    new_heading: str


def library_topics(db: Database) -> list[str]:
    """The library's topics (its folders), A to Z."""
    return [r["topic"] for r in db.topics() if r["topic"]]


class TopicIn(BaseModel):
    topic: str


class HeadingOrderIn(BaseModel):
    topic: str = ""
    names: list[str]


class HeadingNameIn(BaseModel):
    topic: str = ""
    name: str
    new_name: str


def snippet_html(snippet: str) -> str:
    return escape(snippet).replace(_OPEN, "<mark>").replace(_CLOSE, "</mark>")


def book_lookup(db: Database, links: dict[int, BookLink]):
    """For markdown.render: what each book link in an entry points to. A book that's gone
    from the library shows its words without a link."""
    ids = file_ids(db, links.values())

    def find(link_id: int) -> dict | None:
        link = links.get(link_id)
        if link is None:
            return None
        file_id = ids.get(link.path)
        if link.source_missing or file_id is None:
            return {"url": None, "missing": True, "title": f"{link.description} (no longer in your library)"}
        return {"url": f"/view/{file_id}/{link.seq}", "missing": False, "title": link.description}
    return find


def entry_sections(db: Database, entry: Entry) -> list[dict]:
    """An entry's sub-headings with their text as HTML, book links and all."""
    find = book_lookup(db, entry.links)
    return [{"heading": s.heading, "body": s.body, "html": markdown.render(s.body, find)} for s in entry.sections]


def add_entries_routes(
    app: FastAPI,
    config: Config,
    open_db: Callable[[], Database],
    require_app_header: Callable[[str | None], None],
) -> None:
    def open_notes(*, create: bool = True):
        return open_notes_for(config, create=create)

    def summary_json(entry: EntrySummary) -> dict:
        return {"id": entry.id, "title": entry.title, "aliases": entry.aliases, "tags": entry.tags,
                "topic": entry.topic, "headings": entry.headings, "updated": entry.updated}

    def entry_json(db: Database, entry: Entry) -> dict:
        return {
            "id": entry.id, "title": entry.title, "aliases": entry.aliases, "tags": entry.tags,
            "topic": entry.topic, "text": entry.text,
            "sections": [{"heading": s["heading"], "body": s["body"], "html": str(s["html"])}
                         for s in entry_sections(db, entry)],
            "links": [{"id": link.id, "book_title": link.book_title, "where": link.where,
                       "missing": link.source_missing} for link in entry.links.values()],
            "created": entry.created, "updated": entry.updated,
        }

    def hit_json(hit: EntryHit) -> dict:
        return {**summary_json(hit.entry), "title_match": hit.title_match,
                "found_in": [{"heading": s.heading, "snippet_html": snippet_html(s.snippet)} for s in hit.sections]}

    def checked(action):
        try:
            return action()
        except EntryInvalid as e:
            raise HTTPException(400, str(e)) from None
        except EntryChanged as e:
            raise HTTPException(409, str(e)) from None

    def entry_or_404(store, entry_id: int) -> Entry:
        entry = store.get_entry(entry_id) if store else None
        if entry is None:
            raise HTTPException(404, "That entry isn't in your KB. It may have been deleted or merged.")
        return entry

    # --- Reading -------------------------------------------------------------------
    # Fixed paths come before /api/entries/{entry_id}.

    @app.get("/api/entries")
    def list_entries(tag: str = "", topic: str = ""):
        """Every entry A to Z with its sub-headings, for the KB's left column."""
        with open_notes(create=False) as store:
            found = store.entry_list(tag=tag or None, topic=topic or None) if store else []
            headings = store.headings_for(topic) if store else []
        return {"entries": [summary_json(e) for e in found], "headings": headings}

    @app.get("/api/entries/titles")
    def entry_titles(q: str = "", limit: int = 10):
        """Titles starting with q (or with another name that does), for autocomplete."""
        with open_notes(create=False) as store:
            titles = store.entry_titles(q, min(max(limit, 1), 100)) if store else []
        return {"titles": titles}

    @app.get("/api/entries/lookup")
    def lookup_entry(title: str, topic: str = ""):
        """The entry a title (or other name) goes to, or null if typing it would make a new one
        (in `topic`), with the sub-headings it would be offered: its own topic's, or `topic`'s."""
        with open_notes(create=False) as store:
            entry_id = store.entry_id(title) if store and title.strip() else None
            found = store.entry_summary(entry_id) if entry_id is not None else None
            headings = store.headings_for(found.topic if found else topic) if store else []
        return {"entry": summary_json(found) if found else None, "headings": headings}

    @app.get("/api/headings")
    def headings(topic: str = ""):
        """A topic's sub-headings, in the order its entries show them, with how many of its
        entries use each, and every topic that has sub-headings. A topic starts with none."""
        with open_notes(create=False) as store:
            found = store.heading_counts(topic) if store else []
            topics = store.heading_topics() if store else []
        return {"topic": topic, "topics": topics, "headings": [{"name": name, "entries": n} for name, n in found]}

    @app.get("/api/entries/search")
    def search_entries(q: str, topic: str = "", limit: int = 50, offset: int = 0):
        with open_notes(create=False) as store:
            if store is None:
                return {"total": 0, "entries": []}
            try:
                hits, total = store.search_entries(q, topic=topic or None, limit=min(max(limit, 1), 200),
                                                   offset=max(offset, 0), mark=(_OPEN, _CLOSE))
            except QueryError as e:
                raise HTTPException(400, str(e)) from None
        return {"total": total, "entries": [hit_json(h) for h in hits]}

    @app.get("/api/entries/tags")
    def entry_tags(q: str = "", limit: int = 20):
        """Entry tags in use, A to Z with how many entries have each, for autocomplete.
        q matches the start of a tag's name or of one of its other names."""
        with open_notes(create=False) as store:
            found = store.entry_tag_counts(q, min(max(limit, 1), 200)) if store else []
        return {"tags": [{"name": name, "entries": n, "aliases": aliases} for name, n, aliases in found]}

    @app.get("/api/entries/{entry_id}")
    def get_entry(entry_id: int):
        with open_db() as db, open_notes(create=False) as store:
            return entry_json(db, entry_or_404(store, entry_id))

    @app.get("/api/saved")
    def saved_from_page(file_id: int, seq: int):
        """Text saved from one page or chapter, for the viewer's "Saved from this page"."""
        with open_db() as db, open_notes(create=False) as store:
            row = db.get_file(file_id)
            if row is None:
                raise HTTPException(404, "That book isn't in the index any more.")
            found = store.saved_from_page(row["path"], seq) if store else []
        return {"saved": [{"entry_id": t.entry_id, "entry_title": t.entry_title, "heading": t.heading,
                           "text": t.text, "url": f"/kb/entry/{t.entry_id}#{heading_id(t.heading)}"}
                          for t in found]}

    # --- Writing -------------------------------------------------------------------

    @app.post("/api/entries", status_code=201)
    def create_entry(data: EntryIn, x_book_searchie: str | None = Header(default=None)):
        require_app_header(x_book_searchie)
        with open_db() as db, open_notes() as store:
            topic = store.topic_name(data.topic, library_topics(db))
            return entry_json(db, checked(lambda: store.create_entry(data.title, data.tags, topic)))

    @app.post("/api/entries/link-text")
    def link_text(data: LinkTextIn, x_book_searchie: str | None = Header(default=None)):
        """Text selected on a book page, with its first word linked to the page, ready to put
        into an entry's page. Where it came from is taken from the index."""
        require_app_header(x_book_searchie)
        with open_db() as db:
            source = Piece(body="", **book_source(db, config, data.file_id, data.seq))
        with open_notes() as store:
            return {"text": checked(lambda: store.link_text(data.text, source))}

    @app.put("/api/entries/page")
    def save_page_by_title(data: PageByTitleIn, x_book_searchie: str | None = Header(default=None)):
        """Save an entry's whole page by its title, making the entry (in `topic`) if it's new:
        what the Save to KB panel does."""
        require_app_header(x_book_searchie)
        with open_db() as db, open_notes() as store:
            topic = store.topic_name(data.topic, library_topics(db)) if data.topic else None
            entry, new = checked(lambda: store.save_entry_page(data.title, data.text, topic=topic,
                                                              based_on=data.based_on))
            return {**entry_json(db, entry), "new_entry": new}

    @app.put("/api/entries/{entry_id}/text")
    def save_page(entry_id: int, data: PageIn, x_book_searchie: str | None = Header(default=None)):
        """Replace an entry's whole page: "# Tea" lines for its sub-headings, each followed
        by its text."""
        require_app_header(x_book_searchie)
        with open_db() as db, open_notes(create=False) as store:
            entry = checked(lambda: store.save_entry_text(entry_id, data.text, based_on=data.based_on)) if store else None
            if entry is None:
                raise HTTPException(404, "That entry isn't in your KB. It may have been deleted or merged.")
            return entry_json(db, entry)

    @app.delete("/api/entries/aliases")
    def remove_alias(alias: str, x_book_searchie: str | None = Header(default=None)):
        require_app_header(x_book_searchie)
        with open_notes(create=False) as store:
            if store is None or not store.remove_entry_alias(alias):
                raise HTTPException(404, "No entry has that other name.")
        return {"deleted": alias}

    @app.delete("/api/entries/{entry_id}")
    def delete_entry(entry_id: int, x_book_searchie: str | None = Header(default=None)):
        """Delete an entry with all its text."""
        require_app_header(x_book_searchie)
        with open_notes(create=False) as store:
            if store is None or not store.delete_entry(entry_id):
                raise HTTPException(404, "That entry isn't in your KB. It may have been deleted or merged.")
        return {"deleted": entry_id}

    @app.post("/api/entries/{entry_id}/rename")
    def rename_entry(entry_id: int, data: TitleIn, x_book_searchie: str | None = Header(default=None)):
        """Rename an entry. Renaming to another entry's title (or other name) merges the two;
        the id returned is then the entry it was merged into."""
        require_app_header(x_book_searchie)
        with open_notes(create=False) as store:
            entry_or_404(store, entry_id)
            title, merged = checked(lambda: store.rename_entry(entry_id, data.title))
            return {"id": store.entry_id(title), "title": title, "merged": merged}

    @app.put("/api/entries/{entry_id}/tags")
    def set_tags(entry_id: int, data: TagsIn, x_book_searchie: str | None = Header(default=None)):
        require_app_header(x_book_searchie)
        with open_notes(create=False) as store:
            entry_or_404(store, entry_id)
            return {"tags": checked(lambda: store.set_entry_tags(entry_id, data.tags))}

    @app.post("/api/entries/{entry_id}/suggest-tags")
    def suggest_tags(entry_id: int, x_book_searchie: str | None = Header(default=None)):
        """Tags a local AI model suggests for an entry, from its title and text. Only ever
        suggestions: nothing is added until you pick one."""
        require_app_header(x_book_searchie)
        if not config.ai_enabled:
            raise HTTPException(404, "AI tag suggestions are off. Turn them on with [ai] enabled = true in the config.")
        with open_notes(create=False) as store:
            entry = entry_or_404(store, entry_id)
            text = "\n\n".join(f"{s.heading}:\n{markdown.plain_links(s.body)}" for s in entry.sections)
            try:
                found = ai.suggest_entry_tags(config, store, title=entry.title, text=text, current=entry.tags)
            except ai.AiUnavailable as e:
                raise HTTPException(503, str(e)) from None
        return {"suggestions": [{"name": s.name, "existing": s.existing} for s in found]}

    @app.post("/api/entries/{entry_id}/aliases")
    def add_alias(entry_id: int, data: AliasIn, x_book_searchie: str | None = Header(default=None)):
        require_app_header(x_book_searchie)
        with open_notes(create=False) as store:
            entry_or_404(store, entry_id)
            return {"aliases": checked(lambda: store.add_entry_alias(entry_id, data.alias))}

    @app.put("/api/entries/{entry_id}/topic")
    def set_topic(entry_id: int, data: TopicIn, x_book_searchie: str | None = Header(default=None)):
        """Move an entry to another topic: it shows its sub-headings in that topic's order."""
        require_app_header(x_book_searchie)
        with open_db() as db, open_notes(create=False) as store:
            entry_or_404(store, entry_id)
            topic = store.topic_name(data.topic, library_topics(db))
            return {"topic": checked(lambda: store.set_entry_topic(entry_id, topic))}

    @app.post("/api/entries/{entry_id}/headings/rename")
    def rename_heading(entry_id: int, data: HeadingRenameIn, x_book_searchie: str | None = Header(default=None)):
        """Rename one of an entry's sub-headings; renaming to one it has already merges them."""
        require_app_header(x_book_searchie)
        with open_notes(create=False) as store:
            entry_or_404(store, entry_id)
            return {"heading": checked(lambda: store.rename_section(entry_id, data.heading, data.new_heading))}

    # --- A topic's list of sub-headings -----------------------------------------------

    @app.put("/api/headings/order")
    def order_headings(data: HeadingOrderIn, x_book_searchie: str | None = Header(default=None)):
        """Reorder a topic's list; its entries show their sub-headings in this order."""
        require_app_header(x_book_searchie)
        with open_notes() as store:
            store.reorder_headings(data.topic, data.names)
        return headings(data.topic)

    @app.post("/api/headings/rename")
    def rename_heading_everywhere(data: HeadingNameIn, x_book_searchie: str | None = Header(default=None)):
        """Rename a sub-heading in every entry in a topic; renaming to one on its list merges the two."""
        require_app_header(x_book_searchie)
        with open_notes() as store:
            name, merged = checked(lambda: store.rename_heading(data.topic, data.name, data.new_name))
        return {"name": name, "merged": merged}

    @app.delete("/api/headings")
    def remove_heading(name: str, topic: str = "", x_book_searchie: str | None = Header(default=None)):
        """Take a sub-heading that none of a topic's entries use off its list."""
        require_app_header(x_book_searchie)
        with open_notes() as store:
            if not checked(lambda: store.remove_heading(topic, name)):
                raise HTTPException(404, "That sub-heading isn't on the list.")
        return {"deleted": name}
