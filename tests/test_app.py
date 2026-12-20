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

def test_ytmusic_item_redirected_to_qobuz(monkeypatch):
    async def qs(query, kind, lim):
        return [{"source": "qobuz", "type": "track", "id": "77", "title": "15 Step", "artist": "Radiohead", "duration": 238}]
    monkeypatch.setattr(jobs.qobuz, "search", qs)
    calls = []
    monkeypatch.setattr(jobs.qobuz, "run_download", lambda url: (calls.append(url) or (True, "ok")))
    monkeypatch.setattr(jobs.jellyfin, "schedule_refresh", lambda: None)

    async def go():
        j = jobs.submit({"source": "ytmusic", "type": "track", "id": "yt1", "title": "15 Step", "artist": "Radiohead", "duration": 237})
        for _ in range(50):
            if j["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)
        return j
    j = asyncio.run(go())
    assert j["source"] == "qobuz" and calls == ["https://play.qobuz.com/track/77"] and j["note"]


def test_ytmusic_item_falls_back_to_yubal(monkeypatch):
    async def qs(query, kind, lim):
        return [{"source": "qobuz", "type": "track", "id": "1", "title": "Other", "artist": "Nobody", "duration": 100}]
    monkeypatch.setattr(jobs.qobuz, "search", qs)
    used = []

    async def fake_yubal(job, req):
        used.append(req["id"]); job["status"] = "completed"
    monkeypatch.setattr(jobs, "_run_yubal", fake_yubal)
    monkeypatch.setattr(jobs.jellyfin, "schedule_refresh", lambda: None)

    async def go():
        j = jobs.submit({"source": "ytmusic", "type": "track", "id": "yt2", "title": "Bootleg Mix", "artist": "DJ X"})
        await asyncio.sleep(0.3)
        return j
    j = asyncio.run(go())
    assert used == ["yt2"] and j["source"] == "ytmusic"

def test_history_persists_and_marks_interrupted(tmp_path, monkeypatch):
    from app import db, config
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    db.init()
    base = {"source": "qobuz", "type": "track", "title": "T", "artist": "A", "detail": "", "note": ""}
    db.save({**base, "id": "done", "status": "completed", "created": 2.0})
    db.save({**base, "id": "stuck", "status": "downloading", "created": 1.0})
    db.init()  # simule un redémarrage
    rows = {r["id"]: r for r in db.recent()}
    assert rows["done"]["status"] == "completed"
    assert rows["stuck"]["status"] == "failed" and "redémarrage" in rows["stuck"]["detail"]
    assert [r["id"] for r in db.recent()] == ["done", "stuck"]
    monkeypatch.setattr(db, "_conn", None)


def test_history_endpoint(tmp_path, monkeypatch):
    from app import db, config
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    with TestClient(main.app) as c:   # lance le lifespan => db.init()
        db.save({"id": "x1", "source": "ytmusic", "type": "album", "title": "T", "artist": "A",
                 "status": "completed", "detail": "", "note": "", "created": 5.0})
        r = c.get("/api/history").json()
    assert [j["id"] for j in r] == ["x1"]
    monkeypatch.setattr(db, "_conn", None)