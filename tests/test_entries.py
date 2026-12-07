import sqlite3

import pytest

from book_searchie import notes as notes_mod
from book_searchie.config import load_config
from book_searchie.entries import (CONVERTED_HEADING, ENTRIES_SCHEMA, FIRST_TOPIC, EntryChanged, EntryInvalid,
                                   Piece, link_first_word, split_headings)
from book_searchie.notes import Note, NotesStore, Tag
from book_searchie.search import QueryError

BOOK = "/lib/Herbalism/Culpeper.epub"
HERBAL = ["Description", "Identification", "Harvesting", "Tea", "Tincture", "Poultice", "Infused oil", "Cautions"]


def seed(store, topics=("", "Herbalism"), names=HERBAL):
    """Give topics a list of sub-headings, as if they'd been typed. A new KB has none."""
    with store.conn:
        for topic in topics:
            for name in names:
                store._remember_heading(topic, name)


@pytest.fixture
def store(tmp_path):
    with NotesStore.open(tmp_path / "notes.db") as s:
        seed(s)
        yield s


def from_book(seq=3, **kw):
    """Where text saved from a page of Culpeper came from."""
    return Piece(body="", path=BOOK, seq=seq, label="Nettles", book_title="Culpeper", href="ch3.xhtml",
                 topic="Herbalism", **kw)


def add(store, title, heading, body, source=None, topic=None):
    return store.add_text(title, f"# {heading}\n{body}" if heading else body, source, topic)


def page(store, title):
    """An entry's page as (sub-heading, text) pairs."""
    return [(s.heading, s.body) for s in store.find_entry(title).sections]


def links(store):
    return store.conn.execute("SELECT COUNT(*) FROM book_links").fetchone()[0]


def age_links(store):
    """Make every book link older than the day an unused one is kept for."""
    with store.conn:
        store.conn.execute("UPDATE book_links SET created = '2026-01-01T00:00:00+00:00'")


# --- adding text ---


def test_typing_a_title_makes_the_entry_then_adds_to_it(store):
    first = add(store, "Nettle", "Description", "Nettles are so well known.")
    second = add(store, "  nettle ", "tea", "A cup a day in spring.")
    third = add(store, "Nettle", "Tea", "Or two.")

    assert store.entry_count() == 1
    assert first.entry_id == second.entry_id == third.entry_id
    assert (first.new_entry, second.new_entry) == (True, False)
    assert (first.entry_title, second.entry_title) == ("Nettle", "Nettle")  # keeps the first spelling
    assert second.headings == ["Tea"]  # spelt as the topic's list has it
    # One page: each sub-heading's text in one place, a blank line between what was added.
    assert page(store, "NETTLE") == [("Description", "Nettles are so well known."),
                                     ("Tea", "A cup a day in spring.\n\nOr two.")]


def test_text_from_a_book_has_its_first_word_linked_to_the_page(store):
    add(store, "Nettle", "Tea", "Nettles are so well known.", from_book())
    add(store, "Nettle", "Tea", "My own words.")
    entry = store.find_entry("Nettle")
    (link,) = entry.links.values()
    assert entry.sections[0].body == f"[Nettles](book:{link.id}) are so well known.\n\nMy own words."
    assert (link.path, link.seq, link.book_title, link.topic, link.source_missing) == (
        BOOK, 3, "Culpeper", "Herbalism", False)
    assert link.description == "Culpeper, Nettles"  # an EPUB chapter: its title, not "p."

    # The same page again uses the same link; another page gets its own.
    add(store, "Dock", "Description", "Dock leaves cool a sting.", from_book())
    add(store, "Dock", "Description", "Rub it in.", from_book(seq=4))
    assert links(store) == 2
    assert store.find_entry("Dock").sections[0].body == (
        f"[Dock](book:{link.id}) leaves cool a sting.\n\n[Rub](book:{link.id + 1}) it in.")


@pytest.mark.parametrize("text, linked", [
    ("Nettle tea.", "[Nettle](book:1) tea."),
    ("**Bold** start", "**[Bold](book:1)** start"),
    ("- a list\n- of things", "- [a](book:1) list\n- of things"),
    ("“Quoted” words", "“[Quoted](book:1)” words"),
    ("St John's wort", "[St](book:1) John's wort"),
    ("John's wort", "[John's](book:1) wort"),
    ("self-heal leaves", "[self-heal](book:1) leaves"),
    ("_italic_ word", "_[italic](book:1)_ word"),
    ("[Already](https://example.org) linked here", "[Already](https://example.org) [linked](book:1) here"),
    ("— …", "— …"),  # no word: left as it is
    ("# Tea\nA cup.", "# Tea\n[A](book:1) cup."),  # not a sub-heading's name
])
def test_link_first_word(text, linked):
    assert link_first_word(text, "book:1") == linked


@pytest.mark.parametrize("title, heading, body, source, message", [
    ("Nettle", None, "   ", None, "no text"),
    ("Nettle", None, "x" * 50_001, None, "at most 50,000"),
    ("Nettle", None, "x", Piece(body="", path=BOOK), "page it came from"),
    ("Nettle", None, "x", Piece(body="", path=BOOK, seq=-1), "page it came from"),
    ("", None, "x", None, "needs a title"),
    ("x" * 201, None, "x", None, "at most 200"),
    ("Nettle", "x" * 81, "x", None, "at most 80"),
])
def test_bad_text_is_refused(store, title, heading, body, source, message):
    with pytest.raises(EntryInvalid, match=message):
        add(store, title, heading, body, source)
    assert store.entry_count() == 0 and links(store) == 0  # nothing half-made


def test_new_headings_can_be_typed_and_come_after_the_configured_ones(store):
    add(store, "Nettle", "Soup", "Young tops.")
    add(store, "Nettle", "Cautions", "Wear gloves.")
    add(store, "Nettle", "Dye", "Green from the leaves.")
    add(store, "Nettle", "Description", "Stings.")
    add(store, "Nettle", "soup", "With potatoes.")  # the entry's own spelling wins

    assert store.find_entry("Nettle").headings == ["Description", "Cautions", "Soup", "Dye"]
    assert page(store, "Nettle")[2] == ("Soup", "Young tops.\n\nWith potatoes.")


def test_heading_order_follows_the_topic_list(tmp_path):
    with NotesStore.open(tmp_path / "n.db") as s:
        seed(s, ["Gardening"], ["Uses", "Description"])
        add(s, "Nettle", "Description", "a", topic="Gardening")
        add(s, "Nettle", None, "b")  # the first heading: Uses
        assert s.find_entry("Nettle").headings == ["Uses", "Description"]
        assert s.find_entry("Nettle").topic == "Gardening"


def test_create_entry_with_tags_and_no_text(store):
    entry = store.create_entry("Birch Tree", ["Joint pain", "joint pain", "Diuretic"])
    assert (entry.title, entry.tags, entry.sections, entry.text) == ("Birch Tree", ["Diuretic", "Joint pain"], [], "")
    with pytest.raises(EntryInvalid, match="already an entry"):
        store.create_entry("birch tree")


# --- editing the whole page ---


def test_the_page_is_edited_as_one_text(store):
    add(store, "Nettle", "Tea", "A cup.", from_book())
    add(store, "Nettle", "Description", "Stings.")
    entry = store.find_entry("Nettle")
    link_id = next(iter(entry.links))
    assert entry.text == f"# Description\nStings.\n\n# Tea\n[A](book:{link_id}) cup."

    saved = store.save_entry_text(entry.id, (
        "Stings when touched.\n\n"  # before any # line: the first on the topic's list
        f"# tea\n[A](book:{link_id}) cup, rewritten.\n\nTwo cups.\n"
        "# Soup\nYoung tops.\n"
        "# Tea\nThree cups.\n"  # typed twice: one sub-heading with both
        "# Cautions\n"))  # nothing under it yet: kept, ready to fill in
    assert [(s.heading, s.body) for s in saved.sections] == [
        ("Description", "Stings when touched."),
        ("Tea", f"[A](book:{link_id}) cup, rewritten.\n\nTwo cups.\n\nThree cups."),
        ("Cautions", ""),
        ("Soup", "Young tops."),
    ]
    assert saved.links[link_id].path == BOOK
    assert store.headings_for("Herbalism")[-1] == "Soup"  # remembered on the topic's list
    assert store.search_entries("rewritten")[1] == 1
    assert store.search_entries("stings")[1] == 1
    assert store.search_entries("book")[1] == 0  # links are searched as their words only
    assert store.conn.execute("SELECT COUNT(*) FROM sections_fts").fetchone()[0] == 4


def test_deleting_a_link_from_the_text_forgets_it(store):
    add(store, "Nettle", "Tea", "A cup.", from_book())
    entry = store.find_entry("Nettle")
    link_id = next(iter(entry.links))
    store.save_entry_text(entry.id, f"# Tea\nA cup, no link.\n\nA [typed](book:999) one.\n\n[Kept](book:{link_id}).")
    assert links(store) == 1
    store.save_entry_text(entry.id, "# Tea\nA cup, no link.")
    assert store.find_entry("Nettle").links == {}
    assert links(store) == 1  # kept for a day, in case it's put back (or being written in the panel)
    age_links(store)
    store.save_entry_text(entry.id, "# Tea\nA cup, no link.")
    assert links(store) == 0
    # The same page saved again gets a new link: an old id is never used for another book.
    add(store, "Nettle", "Tea", "Again.", from_book(seq=9))
    assert next(iter(store.find_entry("Nettle").links)) > link_id


def test_saving_an_empty_page_clears_it(store):
    add(store, "Nettle", "Tea", "A cup.", from_book())
    age_links(store)
    entry = store.save_entry_text(store.entry_id("Nettle"), "   ")
    assert (entry.sections, entry.text) == ([], "")
    assert store.entry_count() == 1 and links(store) == 0
    assert store.save_entry_text(999, "x") is None


def test_bad_page_text_changes_nothing(store):
    add(store, "Nettle", "Tea", "A cup.")
    entry_id = store.entry_id("Nettle")
    with pytest.raises(EntryInvalid, match="at most 80"):
        store.save_entry_text(entry_id, "# " + "x" * 81 + "\nText")
    with pytest.raises(EntryInvalid, match="too long"):
        store.save_entry_text(entry_id, "# Tea\n" + "x" * 200_001)
    assert page(store, "Nettle") == [("Tea", "A cup.")]


def test_a_topic_with_no_sub_headings_needs_one_typed_on_the_page(tmp_path):
    with NotesStore.open(tmp_path / "n.db") as s:
        entry = s.create_entry("Fire", topic="Survival")
        with pytest.raises(EntryInvalid, match="Survival has no sub-headings yet"):
            s.save_entry_text(entry.id, "Dry tinder first.")
        saved = s.save_entry_text(entry.id, "Dry tinder first.\n# Method\nA spark.")
        assert [(x.heading, x.body) for x in saved.sections] == [("Method", "Dry tinder first.\n\nA spark.")]
        assert s.headings_for("Survival") == ["Method"]


def test_link_text_links_the_first_word_to_the_page(store):
    linked = store.link_text("  Nettle tops in spring.  ", from_book())
    (link_id,) = [r[0] for r in store.conn.execute("SELECT id FROM book_links")]
    assert linked == f"[Nettle](book:{link_id}) tops in spring."
    assert store.link_text("Another bit.", from_book()) == f"[Another](book:{link_id}) bit."  # the same page's link
    # Not saved yet, so no text uses it; it's kept for a day all the same.
    store.save_entry_text(store.create_entry("Dock").id, "# Description\nNothing linked.")
    assert links(store) == 1
    with pytest.raises(EntryInvalid, match="no text"):
        store.link_text("  ", from_book())
    with pytest.raises(EntryInvalid, match="book and page"):
        store.link_text("x", Piece(body=""))


def test_save_entry_page_by_title(store):
    entry, new = store.save_entry_page("nettle", "# Tea\nA cup.", topic="herbalism")
    assert (new, entry.title, entry.topic, entry.headings) == (True, "Nettle", "Herbalism", ["Tea"])
    entry, new = store.save_entry_page("NETTLE", "Stings.\n# Tea\nA cup.", based_on=entry.text)
    assert not new and [(s.heading, s.body) for s in entry.sections] == [("Description", "Stings."), ("Tea", "A cup.")]
    # Bad text: nothing saved, and no new entry left behind.
    with pytest.raises(EntryInvalid, match="at most 80"):
        store.save_entry_page("Yarrow", "# " + "x" * 81 + "\ny")
    assert store.entry_id("Yarrow") is None


def test_a_page_changed_elsewhere_isnt_overwritten(store):
    entry, _ = store.save_entry_page("Nettle", "# Tea\nA cup.")
    loaded = entry.text
    store.save_entry_text(entry.id, "# Tea\nTwo cups.")  # saved somewhere else, even in the same second
    with pytest.raises(EntryChanged, match="changed somewhere else"):
        store.save_entry_page("Nettle", "# Tea\nMine.", based_on=loaded)
    with pytest.raises(EntryChanged):
        store.save_entry_text(entry.id, "# Tea\nMine.", based_on=loaded)
    assert page(store, "Nettle") == [("Tea", "Two cups.")]
    # Tags and other names don't count: only the page.
    store.set_entry_tags(entry.id, ["Hay fever"])
    saved = store.save_entry_text(entry.id, "# Tea\r\nMine.", based_on="# Tea\r\nTwo cups.")
    assert page(store, "Nettle") == [("Tea", "Mine.")] and saved.text == "# Tea\nMine."


# --- deleting, renaming and merging ---


def test_delete_entry(store):
    add(store, "Nettle", "Tea", "a", from_book())
    store.set_entry_tags(store.entry_id("Nettle"), ["Hay fever"])
    entry_id = store.entry_id("Nettle")
    age_links(store)
    assert store.delete_entry(entry_id)
    assert not store.delete_entry(entry_id)
    assert store.entry_count() == 0 and links(store) == 0
    assert store.conn.execute("SELECT COUNT(*) FROM sections_fts").fetchone()[0] == 0
    assert store.entry_tag_counts() == []  # unused tags go
    with pytest.raises(QueryError):
        store.search_entries("   ")


def test_rename_section_and_merge(store):
    add(store, "Nettle", "Infusion", "a", from_book())
    add(store, "Nettle", "Tea", "b")
    entry_id = store.entry_id("Nettle")
    assert store.rename_section(entry_id, "infusion", "Tisane") == "Tisane"
    assert store.rename_section(entry_id, "Tisane", "tea") == "Tea"
    (link_id,) = store.find_entry("Nettle").links
    assert page(store, "Nettle") == [("Tea", f"b\n\n[a](book:{link_id})")]
    with pytest.raises(EntryInvalid, match="no sub-heading"):
        store.rename_section(entry_id, "Poultice", "x")


def test_other_names_find_the_entry(store):
    entry_id = add(store, "Nettle", "Tea", "a").entry_id
    assert store.add_entry_alias(entry_id, "Urtica dioica") == ["Urtica dioica"]
    assert add(store, "urtica DIOICA", "Tea", "b").entry_id == entry_id
    assert store.entry_titles("urt") == ["Nettle"]
    assert store.search_entries("urtica")[0][0].title_match

    store.create_entry("Yarrow")
    with pytest.raises(EntryInvalid, match="already a name"):
        store.add_entry_alias(entry_id, "nettle")
    with pytest.raises(EntryInvalid, match="already the entry \"Yarrow\""):
        store.add_entry_alias(entry_id, "yarrow")

    assert store.remove_entry_alias("URTICA dioica")
    assert not store.remove_entry_alias("Urtica dioica")
    assert store.entry_id("Urtica dioica") is None


def test_rename_entry(store):
    entry_id = add(store, "Nettel", "Tea", "a").entry_id
    store.add_entry_alias(entry_id, "Stinging nettle")
    assert store.rename_entry(entry_id, "Nettle") == ("Nettle", False)
    assert store.get_entry(entry_id).title == "Nettle"
    # Renaming to one of its own other names swaps it out of the other names.
    assert store.rename_entry(entry_id, "stinging nettle") == ("stinging nettle", False)
    assert store.get_entry(entry_id).aliases == []


def test_rename_entry_onto_another_merges_them(store):
    a = add(store, "Nettle", "Tea", "tea 1").entry_id
    add(store, "Nettle", "Description", "desc")
    store.set_entry_tags(a, ["Hay fever"])
    b = add(store, "Common nettle", "Tea", "tea 2", from_book()).entry_id
    add(store, "Common nettle", "Poultice", "poultice")
    store.set_entry_tags(b, ["Joint pain", "hay fever"])
    store.add_entry_alias(b, "Urtica")

    assert store.rename_entry(b, "nettle") == ("Nettle", True)
    assert store.entry_count() == 1
    entry = store.find_entry("Nettle")
    (link_id,) = entry.links  # the book link came too
    assert page(store, "Nettle") == [
        ("Description", "desc"), ("Tea", f"tea 1\n\n[tea](book:{link_id}) 2"), ("Poultice", "poultice")]
    assert entry.tags == ["Hay fever", "Joint pain"]
    assert entry.aliases == ["Common nettle", "Urtica"]  # the old title is another name now
    hits, total = store.search_entries("poultice")
    assert total == 1 and hits[0].entry.title == "Nettle"
    assert store.conn.execute("SELECT COUNT(*) FROM sections_fts").fetchone()[0] == 3


def test_entry_tags_work_with_tag_tidying(store):
    entry_id = add(store, "Feverfew", "Description", "Daisy-like flowers.").entry_id
    assert store.set_entry_tags(entry_id, ["Headache", " migraine "]) == ["Headache", "migraine"]
    assert store.entry_tag_counts() == [("Headache", 1, []), ("migraine", 1, [])]
    store.add_alias("tag", "Headache", "Cephalalgia")
    assert store.entry_tag_counts("ceph") == [("Headache", 1, ["Cephalalgia"])]
    assert store.entry_tag_counts("mig_") == []
    assert store.search_entries("cephalalgia")[1] == 1

    # Merging two tags (the existing tag tidying) carries entry tags too.
    assert store.rename_tag("tag", "migraine", "Headache") == ("Headache", True)
    assert store.get_entry(entry_id).tags == ["Headache"]
    assert store.search_entries("migraine")[1] == 1  # the old name is another name now
    assert [e.title for e in store.entry_list(tag="migraine")] == ["Feverfew"]

    store.set_entry_tags(entry_id, [])
    # Kept because it has other names, as with note tags.
    assert store.resolve_tag("tag", "Cephalalgia") == "Headache"
    with pytest.raises(EntryInvalid, match="at most 60"):
        store.set_entry_tags(entry_id, ["x" * 61])


# --- reading and searching ---


def test_entry_list_is_a_to_z_with_headings(store):
    add(store, "yarrow", "Poultice", "a")  # made as Yarrow
    add(store, "Birch Tree", "Tea", "b")
    add(store, "Birch Tree", "Description", "c")
    add(store, "Nettle", "Tea", "d", from_book())
    store.create_entry("Comfrey", ["Wounds"])

    listing = store.entry_list()
    assert [(e.title, e.headings) for e in listing] == [
        ("Birch Tree", ["Description", "Tea"]), ("Comfrey", []), ("Nettle", ["Tea"]), ("Yarrow", ["Poultice"])]
    assert [e.title for e in store.entry_list(tag="wounds")] == ["Comfrey"]
    assert [e.title for e in store.entry_list(tag="Nothing")] == []
    assert [e.title for e in store.entry_list(topic="herbalism")] == ["Nettle"]  # has text from its books
    assert store.entry_titles("b") == ["Birch Tree"]
    assert store.entry_titles("50%") == []
    assert [e.title for e in store.all_entries()] == ["Birch Tree", "Comfrey", "Nettle", "Yarrow"]
    assert store.create_entry("birch sap").title == "Birch sap"
    assert store.create_entry("pH balance").title == "pH balance"  # has capitals: kept as typed


def test_search_puts_title_matches_first_and_shows_where(store):
    # Lots of mentions of nettle in Yarrow, but Nettle is the nettle entry.
    add(store, "Yarrow", "Tea", "Mix with nettle. Nettle and yarrow. More nettle, nettle, nettle.")
    add(store, "Nettle", "Description", "Stings when touched.")
    add(store, "Nettle", "Tea", "A spring tonic.")

    hits, total = store.search_entries("nettle")
    assert total == 2
    assert [h.entry.title for h in hits] == ["Nettle", "Yarrow"]
    assert hits[0].title_match and not hits[1].title_match
    # The title matched, not the text, so no sub-headings are listed for Nettle.
    assert hits[0].sections == []
    assert [s.heading for s in hits[1].sections] == ["Tea"]
    assert "[nettle]" in hits[1].sections[0].snippet.lower()

    hits, _ = store.search_entries("nettle tonic")
    assert [(h.entry.title, [s.heading for s in h.sections]) for h in hits] == [("Nettle", ["Tea"])]
    hits, _ = store.search_entries("tea")  # a sub-heading's name counts
    assert {h.entry.title: [s.heading for s in h.sections] for h in hits} == {"Nettle": ["Tea"], "Yarrow": ["Tea"]}

    hits, total = store.search_entries("nettle", limit=1, offset=1)
    assert (total, [h.entry.title for h in hits]) == (2, ["Yarrow"])
    with pytest.raises(QueryError):
        store.search_entries("AND")


def test_search_by_topic(store):
    add(store, "Nettle", "Tea", "Nettle tea.", from_book())
    add(store, "Nettle beds", "Description", "Nettles by the shed.", topic="Gardening")
    assert [h.entry.title for h in store.search_entries("nettle*", topic="Herbalism")[0]] == ["Nettle"]


def test_saved_from_page(store):
    add(store, "Nettle", "Tea", "One.\n\nMy own note in between.", from_book())
    store.save_entry_text(store.entry_id("Nettle"), store.find_entry("Nettle").text + "\n\nMine, after.")
    add(store, "Dock", "Description", "Two **bold**.", from_book())
    add(store, "Dock", "Description", "Elsewhere.", from_book(seq=4))
    # Only the paragraphs that link to the page, as plain text.
    assert [(t.entry_title, t.heading, t.text) for t in store.saved_from_page(BOOK, 3)] == [
        ("Dock", "Description", "Two **bold**."), ("Nettle", "Tea", "One.")]
    assert store.saved_from_page(BOOK, 99) == []


def test_book_links_follow_their_books(store):
    add(store, "Nettle", "Tea", "one", from_book())
    store.move_book(BOOK, "/lib/Herbs/Culpeper's Herbal.epub", "Herbs", "Culpeper's Herbal")
    (link,) = store.find_entry("Nettle").links.values()
    assert (link.path, link.topic, link.book_title, link.source_missing) == (
        "/lib/Herbs/Culpeper's Herbal.epub", "Herbs", "Culpeper's Herbal", False)
    assert store.saved_from_page("/lib/Herbs/Culpeper's Herbal.epub", 3)[0].text == "one"

    assert store.sync_books(set()) == 0  # counts old notes only
    assert next(iter(store.find_entry("Nettle").links.values())).source_missing
    store.sync_books({"/lib/Herbs/Culpeper's Herbal.epub"})
    assert not next(iter(store.find_entry("Nettle").links.values())).source_missing


# --- upgrading older notes files ---


def _v2_file(path):
    """A notes file as version 2 left it, with three notes: made now, then with the
    version 3 tables taken out again."""
    store = NotesStore.open(path)
    notes = [
        Note(source_type="book", topic="Herbalism", title="Nettles for joint aches",
             quote="An handful of the leaves of green Nettles.", body="Try it.", path=BOOK, seq=3,
             label="Nettles", book_title="Culpeper", href="ch3.xhtml", tags=[Tag("subject", "Nettle")]),
        Note(source_type="book", topic="Herbalism", quote="The leaves being gently rubbed on any place stung "
             "by a nettle or a bee, take away the pain.", path=BOOK, seq=4,
             tags=[Tag("use", "Stings"), Tag("subject", "nettle")]),
        Note(source_type="other", topic="Woodwork", title="nettles for joint aches", source_ref="A class",
             body="Same title, other capitals.", tags=[Tag("use", "Joint pain")]),
    ]
    for note in notes:
        store.create(note)
    store.add_alias("subject", "Nettle", "Urtica dioica")
    assert store.entry_count() == 0  # notes made now aren't entries
    store.conn.executescript(
        "DROP TABLE entries_fts; DROP TABLE sections_fts; DROP TABLE entry_tags; DROP TABLE section_links;"
        " DROP TABLE book_links; DROP TABLE sections; DROP TABLE entry_aliases; DROP TABLE entries;"
        " DROP TABLE headings; DROP TABLE research; PRAGMA user_version = 2;"
    )
    store.close()


def test_upgrading_converts_notes_to_entries(tmp_path):
    path = tmp_path / "notes.db"
    _v2_file(path)
    with NotesStore.open(path) as s:
        assert s.schema_version == len(notes_mod._MIGRATIONS)
        assert s.count() == 3  # the notes are kept for now
        assert [e.title for e in s.entry_list()] == [
            "Nettles for joint aches", "The leaves being gently rubbed on any place…"]

        entry = s.find_entry("NETTLES FOR JOINT ACHES")
        assert entry.headings == [CONVERTED_HEADING]
        # Its text is from Herbalism and Woodwork, one note each: the first one's topic wins.
        assert entry.topic == "Herbalism"
        assert s.heading_topics() == ["Herbalism"]
        assert s.headings_for("Herbalism") == [CONVERTED_HEADING]
        (link,) = entry.links.values()
        assert entry.sections[0].body == (
            f"[An](book:{link.id}) handful of the leaves of green Nettles.\n\nTry it.\n\n"
            "Same title, other capitals. (A class)")  # a source with no address, in brackets
        assert (link.path, link.seq, link.label, link.href, link.topic) == (BOOK, 3, "Nettles", "ch3.xhtml", "Herbalism")
        # Kinds of tag become one plain list; "Nettle" and "nettle" are one tag.
        assert entry.tags == ["Joint pain", "Nettle"]
        assert s.find_entry("The leaves being gently rubbed on any place…").tags == ["Nettle", "Stings"]
        assert s.resolve_tag("tag", "urtica dioica") == "Nettle"  # other names come too
        assert s.search_entries("urtica")[1] == 2
        assert s.search_entries("handful")[1] == 1
        assert s.saved_from_page(BOOK, 4)[0].entry_title.startswith("The leaves")
        assert not s._has_pieces
    assert (tmp_path / "notes.db.v2.bak").is_file()

    with NotesStore.open(path) as s:  # opening it again converts nothing twice
        assert s.find_entry("Nettles for joint aches").sections[0].body.count("handful") == 1
        assert s.entry_count() == 2


def _old_file(path, pieces, *, version=6):
    """A notes file as version 6 (or 5) left it: entries made of pieces. pieces is a list of
    (entry title, entry topic, sub-heading, Piece)."""
    with NotesStore.open(path) as s:
        conn = s.conn
        conn.executescript("DROP TABLE section_links; DROP TABLE book_links; ALTER TABLE sections DROP COLUMN body;")
        for statement in ENTRIES_SCHEMA:
            if "pieces" in statement and "CREATE" in statement:
                conn.execute(statement)
        for title, topic, heading, p in pieces:
            entry_id = s.entry_id(title) or conn.execute(
                "INSERT INTO entries (title, topic, created, updated) VALUES (?, ?, 'then', 'then')",
                (title, topic)).lastrowid
            section_id = s._section_id(entry_id, heading)
            position = conn.execute("SELECT COUNT(*) FROM pieces WHERE section_id = ?", (section_id,)).fetchone()[0]
            conn.execute(
                "INSERT INTO pieces (section_id, position, body, source_type, topic, path, seq, label, book_title,"
                " href, source_ref, source_url, source_missing, created, updated)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'then', 'then')",
                (section_id, position, p.body, p.source_type, p.topic, p.path, p.seq, p.label, p.book_title, p.href,
                 p.source_ref, p.source_url, int(p.source_missing)))
        if version == 5:
            old = [r[0] for r in conn.execute("SELECT name FROM headings WHERE topic = '' ORDER BY position")]
            conn.executescript(
                "ALTER TABLE entries DROP COLUMN topic; DROP TABLE headings;"
                " CREATE TABLE headings (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,"
                " position INTEGER NOT NULL);")
            conn.executemany("INSERT INTO headings (name, position) VALUES (?, ?)", [(h, i) for i, h in enumerate(old)])
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()


def book_piece(body, seq=3, missing=False):
    return Piece(body=body, source_type="book", path=BOOK, seq=seq, label="64", book_title="Lost Book",
                 topic="Herbalism", source_missing=missing)


def test_upgrading_makes_each_entry_one_page(tmp_path):
    path = tmp_path / "notes.db"
    _old_file(path, [
        ("Fatty Liver", "Herbalism", "Overview", book_piece("Chicory leaves, seeds and roots -")),
        ("Fatty Liver", "Herbalism", "Overview", book_piece("Oregon Grape", seq=249)),
        ("Fatty Liver", "Herbalism", "Overview", book_piece("Liver Tonic Blend reversed it.", seq=70)),
        ("Fatty Liver", "Herbalism", "Overview", book_piece("Same page as the first.")),
        ("Fatty Liver", "Herbalism", "Tea", Piece(body="My own blend.")),
        ("Fatty Liver", "Herbalism", "Tea", Piece(body="Seen on a walk.", source_type="other",
                                                  source_ref="Walk", source_url="https://example.org/walk")),
        ("Fatty Liver", "Herbalism", "Tea", Piece(body="—", source_type="other", source_url="https://example.org/x")),
        ("Dock", "Herbalism", "Description", book_piece("Gone from the library.", seq=5, missing=True)),
    ])
    with NotesStore.open(path) as s:
        assert s.schema_version == 7 and not s._has_pieces
        entry = s.find_entry("Fatty Liver")
        ids = {link.seq: link.id for link in entry.links.values()}
        assert sorted(ids) == [3, 70, 249]  # one link per page
        assert [(x.heading, x.body) for x in entry.sections] == [
            ("Overview", f"[Chicory](book:{ids[3]}) leaves, seeds and roots -\n\n[Oregon](book:{ids[249]}) Grape\n\n"
                         f"[Liver](book:{ids[70]}) Tonic Blend reversed it.\n\n[Same](book:{ids[3]}) page as the first."),
            ("Tea", "My own blend.\n\n[Seen](https://example.org/walk) on a walk. (Walk)\n\n— (https://example.org/x)"),
        ]
        assert entry.links[ids[70]].description == "Lost Book, p. 64"
        (gone,) = s.find_entry("Dock").links.values()
        assert gone.source_missing
        assert s.search_entries("oregon")[1] == 1
        assert [t.text for t in s.saved_from_page(BOOK, 3)] == [
            "Chicory leaves, seeds and roots -", "Same page as the first."]
    assert (tmp_path / "notes.db.v6.bak").is_file()


def test_upgrading_gives_entries_topics_and_each_topic_a_list(tmp_path):
    path = tmp_path / "notes.db"
    with NotesStore.open(path) as s:
        seed(s, [""], ["Description", "Tea", "Cautions", "Soup", "Method", "Kit", "Thoughts"])
    survival = dict(source_type="book", path="/lib/Survival/Water.pdf", seq=1, topic="Survival")
    _old_file(path, [
        ("Nettle", "", "Tea", book_piece("a")),
        ("Nettle", "", "Soup", Piece(body="b", topic="Foraging")),
        ("Comfrey", "", "Description", book_piece("c")),
        ("Water", "", "Method", Piece(body="d", **survival)),
        ("Water", "", "Cautions", Piece(body="e", **survival)),
        ("Water", "", "Kit", Piece(body="f", **survival)),
        ("Idea", "", "Thoughts", Piece(body="g")),
    ], version=5)
    old = ["Description", "Tea", "Cautions", "Soup", "Method", "Kit", "Thoughts"]
    with NotesStore.open(path) as s:
        assert [(e.title, e.topic) for e in s.all_entries()] == [
            ("Comfrey", "Herbalism"), ("Idea", ""), ("Nettle", "Herbalism"), ("Water", "Survival")]
        assert s.headings_for("Herbalism") == old  # the topic most entries are in keeps the whole list
        assert s.headings_for("Survival") == ["Cautions", "Method", "Kit"]  # in the old list's order
        assert s.headings_for("") == ["Thoughts"]
        assert s.headings_for("Foraging") == []  # Nettle's soup text is in Herbalism's Nettle
        assert page(s, "Water") == [("Cautions", "[e](book:2)"), ("Method", "[d](book:2)"), ("Kit", "[f](book:2)")]
    assert (tmp_path / "notes.db.v5.bak").is_file()


def test_upgrading_a_kb_with_no_entries_gives_its_list_to_the_first_topic(tmp_path):
    path = tmp_path / "notes.db"
    with NotesStore.open(path) as s:
        seed(s, [""], ["Description", "Tea"])
    _old_file(path, [], version=5)
    with NotesStore.open(path) as s:
        assert s.heading_topics() == [FIRST_TOPIC]
        assert s.headings_for(FIRST_TOPIC) == ["Description", "Tea"]


def test_a_failed_upgrade_leaves_the_file_as_it_was(tmp_path, monkeypatch):
    path = tmp_path / "notes.db"
    _v2_file(path)

    def broken(store):
        notes_mod.migrate_to_entries(store)
        raise RuntimeError("power cut")

    monkeypatch.setattr(notes_mod, "_MIGRATIONS", [*notes_mod._MIGRATIONS[:2], broken])
    with pytest.raises(RuntimeError):
        NotesStore.open(path)
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'entries'").fetchone() is None
    assert conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 3
    conn.close()


# --- config ---


def test_headings_in_the_config_are_no_longer_used(tmp_path):
    cfg = tmp_path / "book-searchie.toml"
    cfg.write_text('[library]\nroots = ["lib"]\n[notes]\nheadings = ["Uses", "Uses"]\n', encoding="utf-8")
    assert not hasattr(load_config(cfg), "headings")  # an old config still loads


# --- sub-headings typed in the text, and each topic's list ---


def test_split_headings():
    assert split_headings("Plain text.") == [(None, "Plain text.")]
    assert split_headings("Intro\n# Tea \nA cup.\n  ## Tincture ##\nDrops.\n#\tPoultice\n\n") == [
        (None, "Intro"), ("Tea", "A cup."), ("Tincture", "Drops.")]
    assert split_headings("#Tea\r\nA cup.\r\n\r\nMore.") == [("Tea", "A cup.\n\nMore.")]
    assert split_headings("# \nText") == [(None, "# \nText")]  # a # with no name is just text
    assert split_headings("   \n# Tea\n") == []
    assert split_headings("   \n# Tea\n# Soup\nb", keep_empty=True) == [("Tea", ""), ("Soup", "b")]


def test_add_text_with_headings(store):
    added = store.add_text("nettle", "Stings.\n# tea\nA cup.\n# Hair rinse\nFor shine.", from_book())
    assert (added.entry_title, added.new_entry, added.headings) == ("Nettle", True, ["Description", "Tea", "Hair rinse"])
    (link_id,) = store.find_entry("Nettle").links
    assert page(store, "Nettle") == [("Description", f"[Stings](book:{link_id}).",), ("Tea", f"[A](book:{link_id}) cup."),
                                     ("Hair rinse", f"[For](book:{link_id}) shine.")]
    assert store.headings_for("Herbalism")[-1] == "Hair rinse"  # remembered at the end of its topic's list
    assert "Hair rinse" not in store.headings_for("")
    assert not store.add_text("Nettle", "# hair RINSE\nAgain.").new_entry
    assert store.find_entry("Nettle").headings == ["Description", "Tea", "Hair rinse"]
    assert store.heading_counts("Herbalism")[-1] == ("Hair rinse", 1)
    with pytest.raises(EntryInvalid, match="no text"):
        store.add_text("Nettle", "# Tea\n")
    with pytest.raises(EntryInvalid, match="at most 80"):
        store.add_text("Nettle", "Fine.\n# " + "x" * 81 + "\nText")
    assert page(store, "Nettle")[0] == ("Description", f"[Stings](book:{link_id}).")  # nothing half-saved


def test_entries_show_headings_in_the_lists_order(store):
    store.add_text("Nettle", "# Cautions\na\n# Tea\nb\n# Description\nc")
    assert store.find_entry("Nettle").headings == ["Description", "Tea", "Cautions"]
    # Reordering the list (the Sub-headings page) reorders every entry.
    store.conn.execute("UPDATE headings SET position = -1 WHERE name = 'Cautions' AND topic = ''")
    assert store.find_entry("Nettle").headings == ["Cautions", "Description", "Tea"]
    assert store.entry_list()[0].headings == ["Cautions", "Description", "Tea"]
    assert store.default_heading("") == "Cautions"
    assert store.default_heading("Herbalism") == "Description"  # another topic's list is its own


def test_a_new_kb_has_no_sub_headings(tmp_path):
    with NotesStore.open(tmp_path / "n.db") as s:
        assert s.heading_topics() == [] and s.default_heading("Survival") is None


def test_a_topic_with_no_sub_headings_needs_one_typed(tmp_path):
    with NotesStore.open(tmp_path / "n.db") as s:
        seed(s, ["Herbalism"])
        water = Piece(body="", topic="Survival")
        with pytest.raises(EntryInvalid, match="Survival has no sub-headings yet"):
            s.add_text("Water", "Boil it for a minute.", water)
        with pytest.raises(EntryInvalid, match="no topic have no sub-headings"):
            s.add_text("Fire", "Dry tinder first.")
        assert s.entry_count() == 0  # nothing half-saved

        # Text before the first # goes under the first one typed, which starts the list.
        added = s.add_text("water", "Boil it for a minute.\n# Method\nRolling boil.\n# Kit\nA billy can.", water)
        assert added.headings == ["Method", "Kit"]
        assert page(s, "Water") == [("Method", "Boil it for a minute.\n\nRolling boil."), ("Kit", "A billy can.")]
        assert s.find_entry("Water").topic == "Survival"
        assert s.headings_for("Survival") == ["Method", "Kit"]
        assert s.heading_topics() == ["Herbalism", "Survival"]
        assert s.headings_for("Herbalism") == HERBAL  # unchanged
        # Now it has a default, and other topics' sub-headings aren't offered.
        assert s.add_text("Water", "Filter it first.").headings == ["Method"]
        assert s.add_text("Water", "# tea\nPine needle.").headings == ["tea"]  # not spelt as Herbalism's Tea
        assert s.headings_for("Survival") == ["Method", "Kit", "tea"]


def test_an_entry_keeps_its_topic_and_can_be_moved(store):
    store.add_text("Comfrey", "Knitbone.", from_book())
    store.add_text("Comfrey", "# Compost\nCut three times a summer.", Piece(body="", topic="Gardening"))
    comfrey = store.find_entry("Comfrey")
    assert comfrey.topic == "Herbalism"  # set when it was made, not by later text
    assert store.headings_for("Herbalism")[-1] == "Compost"
    assert store.headings_for("Gardening") == []

    entry = store.create_entry("Potatoes", topic="Gardening")
    assert entry.topic == "Gardening" and store.entry_summary(entry.id).topic == "Gardening"

    assert store.set_entry_topic(comfrey.id, " Gardening ") == "Gardening"
    assert store.headings_for("Gardening") == ["Description", "Compost"]  # its sub-headings come too
    assert store.find_entry("Comfrey").topic == "Gardening"
    with pytest.raises(EntryInvalid, match="no such entry"):
        store.set_entry_topic(999, "Gardening")


def test_reorder_rename_and_remove_headings(store):
    store.add_text("Nettle", "# Infusion\na\n# Tea\nb")
    store.add_text("Yarrow", "# Infusion\nc")

    assert store.reorder_headings("", ["tea", "Cautions", "nonsense", "Tea"])[:3] == ["Tea", "Cautions", "Description"]
    assert store.headings_for("Herbalism")[:2] == ["Description", "Identification"]  # only that topic's
    assert store.find_entry("Nettle").headings == ["Tea", "Infusion"]

    # Renaming to a new name keeps its place on the list.
    assert store.rename_heading("", "infusion", "Tisane") == ("Tisane", False)
    assert store.headings_for("")[-1] == "Tisane"
    assert store.find_entry("Yarrow").headings == ["Tisane"]
    assert store.search_entries("tisane")[1] == 2

    # Renaming onto one on the list merges them in every entry.
    assert store.rename_heading("", "Tisane", "tea") == ("Tea", True)
    assert "Tisane" not in store.headings_for("")
    assert page(store, "Nettle") == [("Tea", "b\n\na")]
    assert store.find_entry("Yarrow").headings == ["Tea"]
    with pytest.raises(EntryInvalid, match="no sub-heading"):
        store.rename_heading("", "Nope", "x")

    with pytest.raises(EntryInvalid, match="2 entries use"):
        store.remove_heading("", "Tea")
    assert store.remove_heading("", "cautions")
    assert not store.remove_heading("", "Cautions")
    assert "Cautions" not in store.headings_for("")
    assert "Cautions" in store.headings_for("Herbalism")
