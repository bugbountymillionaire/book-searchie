"""The KB entries API: entries as one page each, and saving text to them."""

import pytest
from fastapi.testclient import TestClient

from book_searchie.indexer import run_index
from book_searchie.notes import NotesStore
from book_searchie.web.app import create_app

H = {"X-Book-Searchie": "1"}


@pytest.fixture
def client(config, db):
    run_index(config, db)
    return TestClient(create_app(config, allowed_hosts=["testserver"]))


def file_id(db, title):
    return db.conn.execute("SELECT id FROM files WHERE title = ?", (title,)).fetchone()[0]


def add(client, title, body, heading="", file_id=None, seq=None, topic=None, **extra):
    """Add text to an entry the way the Save to KB panel does: link text from a book to its
    page, put it into the entry's page (text with no sub-heading at the top, where it goes
    under the first on the list; with one, at the end), and save the page. Returns what the
    API said: the entry, and whether it's new."""
    if file_id is not None:
        res = client.post("/api/entries/link-text", json={"text": body, "file_id": file_id, "seq": seq, **extra},
                          headers=H)
        assert res.status_code == 200, res.text
        body = res.json()["text"]
    found = client.get("/api/entries/lookup", params={"title": title}).json()["entry"]
    page = client.get(f"/api/entries/{found['id']}").json() if found else {"text": None}
    loaded = page["text"] or ""
    text = f"{body}\n\n{loaded}" if not heading and not body.lstrip().startswith("#") else (
        f"{loaded}\n\n" + (f"# {heading}\n" if heading else "") + body)
    res = client.put("/api/entries/page", json={"title": title, "text": text, "topic": topic,
                                                "based_on": page["text"]}, headers=H)
    assert res.status_code == 200, res.text
    return res.json()


def get_entry(client, title):
    entry_id = client.get(f"/api/entries/lookup?title={title}").json()["entry"]["id"]
    return client.get(f"/api/entries/{entry_id}").json()


def test_saving_from_a_book_makes_then_adds_to_the_entry(client, db, config, kb):
    fid = file_id(db, "Culpeper")
    first = add(client, title="Nettle", heading="tea", body="The root of black cohosh is **bitter**.",
                file_id=fid, seq=1)
    assert (first["new_entry"], first["title"], [s["heading"] for s in first["sections"]]) == (True, "Nettle", ["Tea"])

    second = add(client, title="nettle", body="My own words.")
    assert not second["new_entry"] and second["id"] == first["id"]
    # Text with no sub-heading goes under the first on the entry's topic list.
    assert [s["heading"] for s in second["sections"]] == ["Description", "Tea"]

    entry = get_entry(client, "Nettle")
    (link,) = entry["links"]
    assert link == {"id": link["id"], "book_title": "Culpeper", "where": "p. 2", "missing": False}
    assert entry["text"] == f"# Description\nMy own words.\n\n# Tea\n[The](book:{link['id']}) root of black cohosh is **bitter**."
    tea = entry["sections"][1]
    assert tea["html"] == (f'<p><a class="book-link" href="/view/{fid}/1" title="Culpeper, p. 2">The</a> root of '
                           "black cohosh is <strong>bitter</strong>.</p>")
    with NotesStore.open(config.notes_path) as store:
        saved = store.find_entry("Nettle").links[link["id"]]
        assert (saved.path, saved.topic) == (db.get_file(fid)["path"], "Herbalism")


def test_epub_text_links_to_the_chapter(client, db, kb):
    fid = file_id(db, "Modern Herbal")
    add(client, title="Nettle", body="Nettle leaves sting.", file_id=fid, seq=1, topic="Herbalism")
    entry = get_entry(client, "Nettle")
    assert entry["links"][0]["where"] == "TOC Leaves"
    assert f'href="/view/{fid}/1" title="Modern Herbal, TOC Leaves"' in entry["sections"][0]["html"]


def test_bad_requests(client, db, kb):
    def refused(status, url, **kw):
        res = client.request("POST" if url.endswith("link-text") else "PUT", url, json=kw, headers=H)
        assert res.status_code == status, res.text
        return res.json()["error"] if status != 422 else ""

    link, page = "/api/entries/link-text", "/api/entries/page"
    fid = file_id(db, "Culpeper")
    assert "no text" in refused(400, link, text="  ", file_id=fid, seq=1)
    refused(422, link, text="x", file_id=fid)  # no page
    assert "isn't in the index" in refused(400, link, text="x", file_id=9999, seq=1)
    assert "isn't in this book" in refused(400, link, text="x", file_id=fid, seq=999)
    assert "needs a title" in refused(400, page, title=" ", text="x")
    assert "at most 80" in refused(400, page, title="Nettle", text="# " + "x" * 81 + "\ny")
    assert client.get("/api/entries/lookup?title=Nettle").json()["entry"] is None  # nothing half-made
    assert client.post(link, json={"text": "x", "file_id": fid, "seq": 1}).status_code == 403  # no app header
    assert client.put(page, json={"title": "Nettle", "text": "x"}).status_code == 403


def test_a_book_source_cant_be_forged(client, db, config, kb):
    # Where text came from is taken from the index, never from the request.
    add(client, title="Nettle", body="x", file_id=file_id(db, "Culpeper"), seq=1, topic="Herbalism",
        path="/etc/passwd", book_title="Forged", source_url="https://example.org")
    entry = get_entry(client, "Nettle")
    assert entry["links"][0]["book_title"] == "Culpeper"
    with NotesStore.open(config.notes_path) as store:
        assert next(iter(store.find_entry("Nettle").links.values())).path == db.get_file(file_id(db, "Culpeper"))["path"]


def test_selected_text_is_linked_to_its_page(client, db, kb):
    fid = file_id(db, "Culpeper")
    res = client.post("/api/entries/link-text", json={"text": " Black cohosh root. ", "file_id": fid, "seq": 1},
                      headers=H)
    assert res.status_code == 200
    linked = res.json()["text"]
    assert linked.startswith("[Black](book:") and linked.endswith(") cohosh root.")
    again = client.post("/api/entries/link-text", json={"text": "More.", "file_id": fid, "seq": 1}, headers=H).json()
    assert again["text"] == f"[More]({linked.split('](')[1].split(')')[0]})."  # the same page's link


def test_a_page_changed_elsewhere_isnt_overwritten(client, kb):
    first = add(client, title="Nettle", heading="Tea", body="A cup.")
    # Saved somewhere else since this copy was loaded, straight away.
    client.put(f"/api/entries/{first['id']}/text", json={"text": "# Tea\nTwo cups."}, headers=H)
    for url, body in ((f"/api/entries/{first['id']}/text", {}), ("/api/entries/page", {"title": "Nettle"})):
        res = client.put(url, json={**body, "text": "# Tea\nMine.", "based_on": first["text"]}, headers=H)
        assert res.status_code == 409 and "changed somewhere else" in res.json()["error"]
    assert get_entry(client, "Nettle")["text"] == "# Tea\nTwo cups."
    # Based on the page as it is now, it saves.
    res = client.put("/api/entries/page", json={"title": "Nettle", "text": "# Tea\nMine.",
                                                "based_on": "# Tea\nTwo cups."}, headers=H)
    assert res.status_code == 200 and res.json()["text"] == "# Tea\nMine."


def test_saving_the_whole_page(client, db, kb):
    fid = file_id(db, "Culpeper")
    add(client, title="Nettle", heading="Tea", body="A cup.", file_id=fid, seq=1, topic="Herbalism")
    entry = get_entry(client, "Nettle")
    link_id = entry["links"][0]["id"]

    res = client.put(f"/api/entries/{entry['id']}/text", headers=H, json={
        "text": f"Stings.\n# Tea\n[A](book:{link_id}) cup, rewritten.\n# Soup\nYoung tops."})
    assert res.status_code == 200, res.text
    saved = res.json()
    assert [(s["heading"], s["body"]) for s in saved["sections"]] == [
        ("Description", "Stings."), ("Tea", f"[A](book:{link_id}) cup, rewritten."), ("Soup", "Young tops.")]
    assert 'class="book-link"' in saved["sections"][1]["html"]

    res = client.put(f"/api/entries/{entry['id']}/text", headers=H, json={"text": "# " + "x" * 81 + "\ny"})
    assert res.status_code == 400 and "at most 80" in res.json()["error"]
    assert client.put("/api/entries/999/text", headers=H, json={"text": "x"}).status_code == 404
    assert client.put(f"/api/entries/{entry['id']}/text", json={"text": "x"}).status_code == 403  # no app header
    assert len(get_entry(client, "Nettle")["sections"]) == 3  # unchanged by the refused saves


def test_a_link_to_a_book_thats_gone_shows_its_word_only(client, db, config, kb):
    add(client, title="Nettle", body="Stings.", file_id=file_id(db, "Culpeper"), seq=1, topic="Herbalism")
    with NotesStore.open(config.notes_path) as store:
        store.sync_books(set())
    html = get_entry(client, "Nettle")["sections"][0]["html"]
    assert html == ('<p><span class="book-link missing" title="Culpeper, p. 2 (no longer in your library)">'
                    "Stings</span>.</p>")


def test_list_lookup_titles_and_saved_from_page(client, db, kb):
    fid = file_id(db, "Culpeper")
    add(client, title="Nettle", heading="Tea", body="a", file_id=fid, seq=1, topic="Herbalism")
    add(client, title="Nettle", heading="Description", body="b")
    add(client, title="Birch Tree", heading="Poultice", body="c")

    listing = client.get("/api/entries").json()
    assert [(e["title"], e["headings"]) for e in listing["entries"]] == [
        ("Birch Tree", ["Poultice"]), ("Nettle", ["Description", "Tea"])]
    assert listing["headings"][0] == "Description"
    assert [e["title"] for e in client.get("/api/entries?topic=Herbalism").json()["entries"]] == ["Nettle"]

    assert client.get("/api/entries/titles?q=n").json() == {"titles": ["Nettle"]}
    found = client.get("/api/entries/lookup?title=NETTLE").json()["entry"]
    assert (found["title"], found["headings"]) == ("Nettle", ["Description", "Tea"])
    assert client.get("/api/entries/lookup?title=Yarrow").json()["entry"] is None
    assert client.get("/api/entries/999").status_code == 404

    saved = client.get(f"/api/saved?file_id={fid}&seq=1").json()["saved"]
    assert saved == [{"entry_id": found["id"], "entry_title": "Nettle", "heading": "Tea", "text": "a",
                      "url": f"/kb/entry/{found['id']}#h-tea"}]
    assert client.get(f"/api/saved?file_id={fid}&seq=2").json() == {"saved": []}
    assert client.get("/api/saved?file_id=9999&seq=1").status_code == 404


def test_reading_before_there_is_a_notes_file(client, config):
    assert not config.notes_path.exists()
    assert client.get("/api/entries").json()["entries"] == []
    assert client.get("/api/entries/titles?q=n").json() == {"titles": []}
    assert client.get("/api/entries/lookup?title=Nettle").json()["entry"] is None
    assert client.get("/api/entries/search?q=nettle").json() == {"total": 0, "entries": []}
    assert client.get("/api/entries/tags").json() == {"tags": []}
    assert not config.notes_path.exists()  # reading doesn't make one


def test_search(client):
    add(client, title="Yarrow", body="# Tea\nMix with nettle & <honey>.")
    add(client, title="Nettle", body="# Description\nStings.")
    res = client.get("/api/entries/search?q=nettle").json()
    assert res["total"] == 2
    nettle, yarrow = res["entries"]
    assert (nettle["title"], nettle["title_match"], nettle["found_in"]) == ("Nettle", True, [])
    assert yarrow["found_in"] == [{"heading": "Tea", "snippet_html": "Mix with <mark>nettle</mark> &amp; &lt;honey&gt;."}]
    assert client.get("/api/entries/search?q=AND").status_code == 400


def test_entries_tags_aliases_rename_and_delete(client):
    res = client.post("/api/entries", json={"title": "Birch Tree", "tags": ["Joint pain"]}, headers=H)
    assert res.status_code == 201
    birch = res.json()
    assert (birch["title"], birch["tags"], birch["sections"], birch["text"]) == ("Birch Tree", ["Joint pain"], [], "")
    assert client.post("/api/entries", json={"title": "birch tree"}, headers=H).status_code == 400

    eid = birch["id"]
    assert client.put(f"/api/entries/{eid}/tags", json={"tags": ["Diuretic", "Joint pain"]}, headers=H).json() == {
        "tags": ["Diuretic", "Joint pain"]}
    assert client.get("/api/entries/tags?q=di").json() == {"tags": [{"name": "Diuretic", "entries": 1, "aliases": []}]}

    assert client.post(f"/api/entries/{eid}/aliases", json={"alias": "Betula"}, headers=H).json() == {
        "aliases": ["Betula"]}
    assert client.post(f"/api/entries/{eid}/aliases", json={"alias": "betula"}, headers=H).status_code == 400
    assert client.get("/api/entries/lookup?title=betula").json()["entry"]["title"] == "Birch Tree"
    assert client.delete("/api/entries/aliases?alias=Betula", headers=H).json() == {"deleted": "Betula"}
    assert client.delete("/api/entries/aliases?alias=Betula", headers=H).status_code == 404

    add(client, title="Birch", body="# Infusion\nLeaves.")
    add(client, title="Birch", body="# Tea\nSap.")
    birch2 = client.get("/api/entries/lookup?title=Birch").json()["entry"]["id"]
    assert client.post(f"/api/entries/{birch2}/headings/rename", json={"heading": "infusion", "new_heading": "tea"},
                       headers=H).json() == {"heading": "Tea"}
    assert client.post(f"/api/entries/{birch2}/headings/rename", json={"heading": "Nope", "new_heading": "Tea"},
                       headers=H).status_code == 400

    # Renaming onto another entry's title merges them.
    merged = client.post(f"/api/entries/{birch2}/rename", json={"title": "birch tree"}, headers=H).json()
    assert merged == {"id": eid, "title": "Birch Tree", "merged": True}
    entry = client.get(f"/api/entries/{eid}").json()
    assert entry["aliases"] == ["Birch"]
    assert [(s["heading"], s["body"]) for s in entry["sections"]] == [("Tea", "Sap.\n\nLeaves.")]
    assert client.post(f"/api/entries/{birch2}/rename", json={"title": "x"}, headers=H).status_code == 404

    assert client.delete(f"/api/entries/{eid}", headers=H).json() == {"deleted": eid}
    assert client.delete(f"/api/entries/{eid}", headers=H).status_code == 404
    assert client.get("/api/entries").json()["entries"] == []


def test_headings_typed_in_the_text(client, db, kb):
    fid = file_id(db, "Culpeper")
    data = add(client, title="nettle", file_id=fid, seq=1, topic="Herbalism",
               body="Stings.\n# tea\nA cup a day.\n\n#Hair rinse\nFor shine.\n# Tincture\n")
    assert (data["title"], data["new_entry"]) == ("Nettle", True)
    # In the topic's order; Tincture, with nothing under it yet, is kept to fill in.
    assert [(s["heading"], s["body"][:9]) for s in data["sections"]] == [
        ("Description", "[Stings]("), ("Tea", "A cup a d"), ("Tincture", ""), ("Hair rinse", "For shine")]

    # A new heading goes on the end of the entry's topic list (the book's topic), and only that one.
    names = [h["name"] for h in client.get("/api/headings?topic=Herbalism").json()["headings"]]
    assert names[:2] == ["Description", "Identification"] and names[-1] == "Hair rinse"
    assert "Hair rinse" not in [h["name"] for h in client.get("/api/headings").json()["headings"]]
    assert client.get("/api/entries/lookup?title=nettle").json()["headings"] == names
    # A title that would make a new entry is offered the given topic's list.
    assert client.get("/api/entries/lookup?title=Water&topic=Survival").json() == {"entry": None, "headings": []}



def test_headings_before_there_is_a_notes_file(client, config):
    assert client.get("/api/headings?topic=Herbalism").json() == {"topic": "Herbalism", "topics": [], "headings": []}
    assert not config.notes_path.exists()


def test_topics_for_new_entries_and_moving_them(client, db):
    # A topic with no sub-headings yet needs one typed.
    res = client.put("/api/entries/page", json={"title": "Water", "text": "Boil it.", "topic": "Survival"}, headers=H)
    assert res.status_code == 400 and "Survival has no sub-headings yet" in res.json()["error"]
    assert client.get("/api/entries/lookup?title=Water").json()["entry"] is None  # not left half-made
    water = add(client, title="Water", body="# Method\nBoil it.", topic="survival")
    assert client.get(f"/api/entries/{water['id']}").json()["topic"] == "Survival"
    assert [s["heading"] for s in add(client, title="Water", body="A rolling boil.")["sections"]] == ["Method"]  # now the default
    assert client.get("/api/headings?topic=survival").json()["headings"] == [{"name": "Method", "entries": 1}]
    assert "Survival" in client.get("/api/headings").json()["topics"]

    # A book's topic is used when none is given; an entry with no text gets the topic asked for.
    nettle = add(client, title="Nettle", body="# Tea\nx", file_id=file_id(db, "Culpeper"), seq=1, topic="Herbalism")
    assert client.get("/api/entries/lookup?title=Nettle").json()["entry"]["topic"] == "Herbalism"
    made = client.post("/api/entries", json={"title": "Fire", "topic": "Survival"}, headers=H).json()
    assert made["topic"] == "Survival"

    res = client.put(f"/api/entries/{nettle['id']}/topic", json={"topic": "Foraging"}, headers=H)
    assert res.json() == {"topic": "Foraging"}
    assert [h["name"] for h in client.get("/api/headings?topic=Foraging").json()["headings"]] == ["Tea"]
    assert client.put("/api/entries/999/topic", json={"topic": "x"}, headers=H).status_code == 404
    # A topic typed in other capitals gets the library's (or the KB's) spelling.
    assert client.put(f"/api/entries/{nettle['id']}/topic", json={"topic": " woodwork "}, headers=H).json() == {
        "topic": "Woodwork"}
    assert client.post("/api/entries", json={"title": "Smoke", "topic": "SURVIVAL"}, headers=H).json()["topic"] == "Survival"
    # A new one typed in small letters gets a capital; one with capitals of its own is kept.
    assert client.post("/api/entries", json={"title": "Knots", "topic": "rope work"}, headers=H).json()["topic"] == "Rope work"
    assert client.post("/api/entries", json={"title": "Radio", "topic": "HAM radio"}, headers=H).json()["topic"] == "HAM radio"
    assert client.put(f"/api/entries/{nettle['id']}/topic", json={"topic": "x"}).status_code == 403


def test_heading_list_api(client, kb):
    add(client, title="Nettle", body="# Infusion\nLeaves.")
    names = lambda: [h["name"] for h in client.get("/api/headings").json()["headings"]]  # noqa: E731
    res = client.put("/api/headings/order", json={"names": ["Infusion", "Tea"]}, headers=H)
    assert res.status_code == 200 and [h["name"] for h in res.json()["headings"]][:3] == ["Infusion", "Tea", "Description"]
    assert client.post("/api/headings/rename", json={"name": "infusion", "new_name": "Tea"}, headers=H).json() == {
        "name": "Tea", "merged": True}
    assert names()[:2] == ["Tea", "Description"]
    res = client.delete("/api/headings?name=Tea", headers=H)
    assert res.status_code == 400 and "1 entry uses" in res.json()["error"]
    assert client.delete("/api/headings?name=Cautions", headers=H).json() == {"deleted": "Cautions"}
    assert client.delete("/api/headings?name=Cautions", headers=H).status_code == 404
    assert client.put("/api/headings/order", json={"names": []}).status_code == 403
