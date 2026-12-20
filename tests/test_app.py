import asyncio
from fastapi.testclient import TestClient

from app import main, jobs, matching


def T(title, artist, dur=None, kind="track"):
    return {"title": title, "artist": artist, "duration": dur, "type": kind}


def test_same_track_different_tags():
    assert matching.score(T("Paranoid Android", "Radiohead", 387), T("Paranoid Android (Remastered 2009)", "Radiohead", 386)) >= 0.85


def test_feat_and_accents():
    assert matching.score(T("Déjà Vu (feat. Bob)", "Beyoncé", 200), T("Deja Vu", "Beyonce, Bob", 201)) >= 0.85


def test_live_is_not_studio():
    assert matching.score(T("Creep", "Radiohead", 238), T("Creep (Live)", "Radiohead", 240)) < 0.85


def test_cover_different_artist():
    assert matching.score(T("Hallelujah", "Leonard Cohen", 280), T("Hallelujah", "Jeff Buckley", 413)) < 0.85


def test_duration_mismatch():
    assert matching.score(T("Intro", "Artist", 60), T("Intro", "Artist", 300)) < 0.85


def test_search_merges_and_dedupes(monkeypatch):
    async def q(query, kind, lim):
        return [{"source": "qobuz", "type": "track", "id": "1", "title": "Creep", "artist": "Radiohead", "duration": 238}]

    async def y(query, kind, lim):
        return [
            {"source": "ytmusic", "type": "track", "id": "a", "title": "Creep", "artist": "Radiohead", "duration": 239},
            {"source": "ytmusic", "type": "track", "id": "b", "title": "Creep (Acoustic Cover)", "artist": "Someone", "duration": 200},
        ]
    monkeypatch.setattr(main.qobuz, "search", q)
    monkeypatch.setattr(main.ytm, "search", y)
    c = TestClient(main.app)
    r = c.get("/api/search", params={"q": "creep"}).json()
    assert [x["id"] for x in r["results"]] == ["1", "b"]
    r = c.get("/api/search", params={"q": "creep", "dedupe": "false"}).json()
    assert [x["id"] for x in r["results"]] == ["1", "a", "b"]


def test_one_source_down(monkeypatch):
    async def q(*a):
        raise RuntimeError("boom")

    async def y(*a):
        return [{"source": "ytmusic", "type": "track", "id": "a", "title": "X", "artist": "Y", "duration": 1}]
    monkeypatch.setattr(main.qobuz, "search", q)
    monkeypatch.setattr(main.ytm, "search", y)
    r = TestClient(main.app).get("/api/search", params={"q": "xx"}).json()
    assert "qobuz" in r["errors"] and len(r["results"]) == 1


def test_download_dispatch(monkeypatch):
    calls = []
    monkeypatch.setattr(jobs.qobuz, "run_download", lambda url: (calls.append(url) or (True, "ok")))
    refreshed = []
    monkeypatch.setattr(jobs.jellyfin, "schedule_refresh", lambda: refreshed.append(1))

    async def go():
        j = jobs.submit({"source": "qobuz", "type": "album", "id": "42", "title": "t", "artist": "a"})
        for _ in range(50):
            if j["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)
        return j
    j = asyncio.run(go())
    assert j["status"] == "completed" and calls == ["https://play.qobuz.com/album/42"] and refreshed
