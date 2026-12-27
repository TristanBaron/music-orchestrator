import asyncio
import os

os.environ["AUTH_ENABLED"] = "false"  # les tests de comptes l'activent eux-mêmes (fixtures authed, local)

from fastapi.testclient import TestClient

from app import main, jobs, matching


USER = {"id": "u1", "name": "bob", "is_admin": 1, "use_shared": 1}
ACCESS = {"key": "shared", "email": None, "token": None}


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
    async def q(query, kind, lim, access=None):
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
    assert [x["id"] for x in r["results"]] == ["1", "a", "b"]
    dup = {x["id"]: x.get("duplicate") for x in r["results"] if x["source"] == "ytmusic"}
    assert dup == {"a": True, "b": False}


def test_one_source_down(monkeypatch):
    async def q(*a, **k):
        raise RuntimeError("boom")

    async def y(*a):
        return [{"source": "ytmusic", "type": "track", "id": "a", "title": "X", "artist": "Y", "duration": 1}]
    monkeypatch.setattr(main.qobuz, "search", q)
    monkeypatch.setattr(main.ytm, "search", y)
    r = TestClient(main.app).get("/api/search", params={"q": "xx"}).json()
    assert "qobuz" in r["errors"] and len(r["results"]) == 1


def test_download_dispatch(monkeypatch):
    calls = []
    monkeypatch.setattr(jobs.qobuz, "run_download", lambda url, access=None: (calls.append(url) or (True, "ok")))
    refreshed = []
    monkeypatch.setattr(jobs.jellyfin, "schedule_refresh", lambda: refreshed.append(1))

    async def go():
        j = jobs.submit({"source": "qobuz", "type": "album", "id": "42", "title": "t", "artist": "a"}, USER, ACCESS)
        for _ in range(50):
            if j["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)
        return j
    j = asyncio.run(go())
    assert j["status"] == "completed" and calls == ["https://play.qobuz.com/album/42"] and refreshed


def test_ytmusic_item_redirected_to_qobuz(monkeypatch):
    async def qs(query, kind, lim, access=None):
        return [{"source": "qobuz", "type": "track", "id": "77", "title": "15 Step", "artist": "Radiohead", "duration": 238}]
    monkeypatch.setattr(jobs.qobuz, "search", qs)
    calls = []
    monkeypatch.setattr(jobs.qobuz, "run_download", lambda url, access=None: (calls.append(url) or (True, "ok")))
    monkeypatch.setattr(jobs.jellyfin, "schedule_refresh", lambda: None)

    async def go():
        j = jobs.submit({"source": "ytmusic", "type": "track", "id": "yt1", "title": "15 Step", "artist": "Radiohead", "duration": 237}, USER, ACCESS)
        for _ in range(50):
            if j["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)
        return j
    j = asyncio.run(go())
    assert j["source"] == "qobuz" and calls == ["https://play.qobuz.com/track/77"] and j["note"]


def test_ytmusic_item_falls_back_to_yubal(monkeypatch):
    async def qs(query, kind, lim, access=None):
        return [{"source": "qobuz", "type": "track", "id": "1", "title": "Other", "artist": "Nobody", "duration": 100}]
    monkeypatch.setattr(jobs.qobuz, "search", qs)
    used = []

    async def fake_yubal(job, req):
        used.append(req["id"]); job["status"] = "completed"
    monkeypatch.setattr(jobs, "_run_yubal", fake_yubal)
    monkeypatch.setattr(jobs.jellyfin, "schedule_refresh", lambda: None)

    async def go():
        j = jobs.submit({"source": "ytmusic", "type": "track", "id": "yt2", "title": "Bootleg Mix", "artist": "DJ X"}, USER, ACCESS)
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


# ---------------- Aperçus ----------------
def _fake_deezer(monkeypatch, routes):
    from app import deezer
    deezer._cache.clear()
    calls = []

    async def fake_get(path, params=None):
        calls.append((path, (params or {}).get("q")))
        for (p, needle), data in routes.items():
            if path == p and (needle is None or needle in (params or {}).get("q", "")):
                return data
        return {"data": []}
    monkeypatch.setattr(deezer, "_get", fake_get)
    return calls


def _dz(title, artist, dur, preview="http://cdn/x.mp3"):
    return {"id": 1, "title": title, "duration": dur, "preview": preview, "artist": {"name": artist}}


def test_deezer_track_picks_right_version_and_forces_https(monkeypatch):
    from app import deezer
    _fake_deezer(monkeypatch, {("/search/track", None): {"data": [
        _dz("Creep (Live)", "Radiohead", 240, "http://cdn/live.mp3"),
        _dz("Creep", "Radiohead Tribute Band", 238, "http://cdn/tribute.mp3"),
        _dz("Creep", "Radiohead", 238, "http://cdn/studio.mp3"),
    ]}})
    res = asyncio.run(deezer.find_preview("track", "Creep (Remastered)", "Radiohead", 238))
    assert res["url"] == "https://cdn/studio.mp3"


def test_deezer_falls_back_to_plain_query(monkeypatch):
    from app import deezer
    calls = _fake_deezer(monkeypatch, {("/search/track", "Daft Punk Get Lucky"): {"data": [
        _dz("Get Lucky", "Daft Punk", 369)]}})
    res = asyncio.run(deezer.find_preview("track", "Get Lucky", "Daft Punk, Pharrell Williams", 369))
    assert res and len(calls) == 2 and calls[0][1].startswith('artist:"Daft Punk"')


def test_deezer_no_match_and_cache(monkeypatch):
    from app import deezer
    calls = _fake_deezer(monkeypatch, {("/search/track", None): {"data": [_dz("Other Song", "Nobody", 100)]}})
    assert asyncio.run(deezer.find_preview("track", "Bootleg", "DJ X", 200)) is None
    n = len(calls)
    assert asyncio.run(deezer.find_preview("track", "Bootleg", "DJ X", 200)) is None
    assert len(calls) == n  # résultat négatif mis en cache


def test_deezer_album_uses_first_previewable_track(monkeypatch):
    from app import deezer
    _fake_deezer(monkeypatch, {
        ("/search/album", None): {"data": [{"id": 9, "title": "OK Computer", "artist": {"name": "Radiohead"}}]},
        ("/album/9/tracks", None): {"data": [
            {"title": "Airbag", "preview": "", "artist": {"name": "Radiohead"}},
            {"title": "Paranoid Android", "preview": "http://cdn/pa.mp3", "artist": {"name": "Radiohead"}}]}})
    res = asyncio.run(deezer.find_preview("album", "OK Computer", "Radiohead"))
    assert res["title"] == "Paranoid Android" and res["url"].startswith("https://") and res["note"]


def test_preview_endpoints(monkeypatch):
    c = TestClient(main.app)

    async def none(*a, **k):
        return None
    monkeypatch.setattr(main.deezer, "find_preview", none)
    assert c.get("/api/preview/deezer", params={"type": "track", "title": "x", "artist": "y"}).status_code == 404

    async def found(*a, **k):
        return {"url": "https://cdn/x.mp3", "title": "T", "artist": "A", "note": ""}
    monkeypatch.setattr(main.deezer, "find_preview", found)
    assert c.get("/api/preview/deezer", params={"type": "track", "title": "x"}).json()["url"].endswith("x.mp3")

    async def boom(*a, **k):
        raise RuntimeError("Deezer indisponible")
    monkeypatch.setattr(main.deezer, "find_preview", boom)
    assert c.get("/api/preview/deezer", params={"type": "track", "title": "x"}).status_code == 502

    # id YouTube invalide : refusé avant tout appel
    r = c.get("/api/preview/youtube", params={"source": "ytmusic", "type": "track", "id": "a?b=c&x", "title": "t"})
    assert r.status_code == 400


def test_youtube_embed_resolution(monkeypatch):
    from app import ytm
    # Résultat YouTube : l'identifiant sert directement
    r = ytm._embed_info("track", "ytmusic", "dQw4w9WgXcQ", "t", "a", 100)
    assert "embed/dQw4w9WgXcQ" in r["embed"] and r["link"].endswith("v=dQw4w9WgXcQ")
    # Résultat Qobuz : on cherche la vidéo correspondante
    monkeypatch.setattr(ytm, "_search_sync", lambda q, kind, lim: [
        {"id": "WRONG", "title": "Creep (Live)", "artist": "Radiohead", "duration": 240, "type": "track"},
        {"id": "RIGHT123", "title": "Creep", "artist": "Radiohead", "duration": 239, "type": "track"}])
    r = ytm._embed_info("track", "qobuz", "33933680", "Creep", "Radiohead", 238)
    assert "embed/RIGHT123" in r["embed"]
    # Aucune correspondance
    monkeypatch.setattr(ytm, "_search_sync", lambda q, kind, lim: [
        {"id": "X1234567", "title": "Other", "artist": "Nobody", "duration": 10, "type": "track"}])
    assert ytm._embed_info("track", "qobuz", "1", "Creep", "Radiohead", 238) is None


def test_tribute_band_is_not_the_original_artist():
    assert matching.score(T("Creep", "Radiohead Tribute Band", 238), T("Creep", "Radiohead", 238)) < 0.7


def test_non_latin_titles_still_match():
    a = T("死神", "Creepy Nuts", 200)
    assert matching.score(a, T("死神", "Creepy Nuts", 201)) >= 0.85
    assert matching.score(a, T("夜行性", "Creepy Nuts", 200)) < 0.85


# ---------------- Déjà téléchargé ----------------
def _jf(name, artists, album, album_id, secs, album_artist=None):
    return {"Name": name, "Artists": artists, "Album": album, "AlbumId": album_id,
            "AlbumArtist": album_artist or artists[0], "RunTimeTicks": secs * 10_000_000}


def _lib_items():
    return ([_jf(f"Track {i}", ["Radiohead"], "OK Computer", "al1", 200 + i) for i in range(12)]
            + [_jf("Creep", ["Radiohead"], "Pablo Honey", "al2", 238)]
            + [_jf("Get Lucky", ["Daft Punk", "Pharrell Williams"], "Random Access Memories", "al3", 369, "Daft Punk")])


def _setup_library(monkeypatch, tmp_path, items=None, history=()):
    from app import db, config, library
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    db.init()
    for h in history:
        db.save(h)
    idx = library.build(items if items is not None else _lib_items())
    monkeypatch.setitem(library._state, "index", idx)
    return library


def _res(**kw):
    base = {"source": "qobuz", "type": "track", "id": "1", "title": "Creep", "artist": "Radiohead", "duration": 238}
    return {**base, **kw}


def test_library_track_detected_with_different_tags(monkeypatch, tmp_path):
    lib = _setup_library(monkeypatch, tmp_path)
    rs = [_res(title="Creep (Remastered)"), _res(id="2", title="Get Lucky", artist="Daft Punk", duration=369),
          _res(id="3", title="Karma Police", duration=264), _res(id="4", title="Creep", artist="Radiohead Tribute Band")]
    asyncio.run(lib.annotate(rs))
    assert [bool(r.get("owned")) for r in rs] == [True, True, False, False]
    assert rs[0]["owned"]["where"] == ["bibliothèque"] and rs[0]["owned"]["state"] == "complete"


def test_history_exact_and_cross_source(monkeypatch, tmp_path):
    hist = [{"id": "h1", "source": "qobuz", "type": "track", "title": "Paranoid Android", "artist": "Radiohead",
             "status": "completed", "detail": "", "note": "", "created": 1.0, "item_source": "ytmusic",
             "item_id": "YTID12345", "duration": 387},
            {"id": "h2", "source": "ytmusic", "type": "track", "title": "Nope", "artist": "X",
             "status": "failed", "detail": "", "note": "", "created": 2.0}]
    lib = _setup_library(monkeypatch, tmp_path, items=[], history=hist)
    exact = _res(source="ytmusic", id="YTID12345", title="Totally Different Title", artist="Whoever")
    cross = _res(source="qobuz", id="999", title="Paranoid Android", artist="Radiohead", duration=387)
    failed = _res(source="ytmusic", id="zzz", title="Nope", artist="X")
    rs = [exact, cross, failed]
    asyncio.run(lib.annotate(rs))
    assert exact["owned"]["where"] == ["historique"] and cross["owned"]["where"] == ["historique"]
    assert "owned" not in failed  # un échec ne compte pas comme téléchargé


def test_album_complete_partial_present(monkeypatch, tmp_path):
    from app import ytm
    lib = _setup_library(monkeypatch, tmp_path)
    full = _res(type="album", id="a1", title="OK Computer", tracks=12, duration=None)
    part = _res(type="album", id="a2", title="OK Computer", tracks=20, duration=None)
    yt = _res(source="ytmusic", type="album", id="MPREb_abcdef", title="OK Computer", duration=None)
    other = _res(type="album", id="a4", title="Kid A", tracks=10, duration=None)

    async def count(browse_id):
        return 12
    monkeypatch.setattr(ytm, "album_track_count", count)
    rs = [full, part, yt, other]
    asyncio.run(lib.annotate(rs))
    assert full["owned"]["state"] == "complete"
    assert part["owned"]["state"] == "partial" and (part["owned"]["have"], part["owned"]["total"]) == (12, 20)
    assert yt["owned"]["state"] == "complete" and yt["owned"]["total"] == 12   # total demandé à YouTube Music
    assert "owned" not in other
    # Qobuz sans nombre de titres : présent, mais complétude inconnue
    unknown = _res(type="album", id="a5", title="OK Computer", duration=None)
    asyncio.run(lib.annotate([unknown]))
    assert unknown["owned"]["state"] == "present"


def test_db_migration_from_old_schema(tmp_path, monkeypatch):
    import sqlite3
    from app import db, config
    con = sqlite3.connect(tmp_path / "history.db")
    con.execute("CREATE TABLE history (id TEXT PRIMARY KEY, source TEXT, type TEXT, title TEXT, artist TEXT, "
                "status TEXT, detail TEXT, note TEXT, created REAL)")
    con.execute("INSERT INTO history VALUES ('old','qobuz','track','T','A','completed','','',1.0)")
    con.commit(); con.close()
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    db.init()
    rows = db.completed()
    assert rows[0]["id"] == "old" and rows[0]["item_id"] is None
    db.save({"id": "new", "source": "ytmusic", "type": "track", "title": "T2", "artist": "A", "status": "completed",
             "detail": "", "note": "", "created": 2.0, "item_source": "ytmusic", "item_id": "X", "duration": 10})
    assert [r["id"] for r in db.completed()] == ["new", "old"]
    monkeypatch.setattr(db, "_conn", None)


def test_jellyfin_index_paging(monkeypatch):
    import httpx
    from app import library, config
    monkeypatch.setattr(config, "JELLYFIN_URL", "http://jf")
    monkeypatch.setattr(config, "JELLYFIN_API_KEY", "k")
    pages = []

    def handler(request):
        assert request.headers["Authorization"] == 'MediaBrowser Token="k"' and request.headers["X-Emby-Token"] == "k"
        start = int(request.url.params["StartIndex"])
        pages.append(start)
        items = _lib_items()
        return httpx.Response(200, json={"Items": items[start:start + 8], "TotalRecordCount": len(items)})
    real = httpx.AsyncClient
    monkeypatch.setattr(library.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(config, "JELLYFIN_URL", "http://jf")
    # on force des pages de 8 pour tester le découpage
    asyncio.run(library.refresh())
    st = library.status()
    assert st["ready"] and st["tracks"] == 14 and st["albums"] == 3 and st["error"] is None


def test_library_not_configured(monkeypatch):
    from app import library, config
    monkeypatch.setattr(config, "JELLYFIN_URL", "")
    asyncio.run(library.refresh())
    assert "non configuré" in library.status()["error"]


def test_search_endpoint_adds_owned(monkeypatch, tmp_path):
    lib = _setup_library(monkeypatch, tmp_path)

    async def q(query, kind, lim, access=None):
        return [{"source": "qobuz", "type": "track", "id": "1", "title": "Creep", "artist": "Radiohead", "duration": 238},
                {"source": "qobuz", "type": "track", "id": "2", "title": "Karma Police", "artist": "Radiohead", "duration": 264}]

    async def y(query, kind, lim):
        return []
    monkeypatch.setattr(main.qobuz, "search", q)
    monkeypatch.setattr(main.ytm, "search", y)
    r = TestClient(main.app).get("/api/search", params={"q": "radiohead"}).json()["results"]
    assert r[0]["owned"]["state"] == "complete" and "owned" not in r[1]


# ---------------- Comptes utilisateurs ----------------
import pytest


@pytest.fixture
def authed(tmp_path, monkeypatch):
    """App avec connexion Jellyfin activée (Jellyfin simulé) et base temporaire."""
    from app import auth, config, db
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    monkeypatch.setattr(config, "JELLYFIN_URL", "http://jf")
    monkeypatch.setattr(config, "SECRET_KEY", "test-secret")
    users = {"alice": ("pw1", "ida", False), "root": ("pw2", "idr", True)}

    async def fake_login(username, password, ip):
        u = users.get(username)
        if not u or u[0] != password:
            raise main.HTTPException(401, "Identifiants Jellyfin incorrects")
        return {"id": u[1], "name": username, "is_admin": u[2]}
    monkeypatch.setattr(auth, "jellyfin_login", fake_login)

    async def jf_users():
        return [{"Id": "ida", "Name": "alice", "Policy": {}}, {"Id": "idb", "Name": "bob", "Policy": {}},
                {"Id": "idr", "Name": "root", "Policy": {"IsAdministrator": True}}]
    monkeypatch.setattr(auth, "jellyfin_users", jf_users)
    seen = []

    async def q(query, kind, lim, access=None):
        seen.append(access)
        return []

    async def y(*a):
        return []
    monkeypatch.setattr(main.qobuz, "search", q)
    monkeypatch.setattr(main.ytm, "search", y)
    with TestClient(main.app) as c:
        c.seen = seen
        yield c
    monkeypatch.setattr(db, "_conn", None)


def login(c, name, pw):
    return c.post("/api/login", json={"username": name, "password": pw})


def test_requires_login(authed):
    assert authed.get("/api/search", params={"q": "abc"}).status_code == 401
    assert authed.get("/api/history").status_code == 401
    assert authed.get("/api/me").json()["authenticated"] is False
    assert login(authed, "alice", "bad").status_code == 401
    assert authed.get("/").status_code == 200  # la page de connexion elle-même reste publique


def test_login_logout(authed):
    r = login(authed, "alice", "pw1")
    assert r.status_code == 200 and r.json()["name"] == "alice" and not r.json()["is_admin"]
    assert authed.get("/api/me").json()["authenticated"] is True
    authed.post("/api/logout")
    assert authed.get("/api/me").json()["authenticated"] is False


def test_user_without_key_has_no_qobuz(authed):
    login(authed, "alice", "pw1")
    r = authed.get("/api/search", params={"q": "radiohead"}).json()
    assert "qobuz" in r["errors"] and authed.seen == []
    assert authed.post("/api/download", json={"source": "qobuz", "type": "track", "id": "1"}).status_code == 403


def test_admin_grants_shared_key(authed):
    login(authed, "root", "pw2")
    users = {u["name"]: u for u in authed.get("/api/admin/users").json()}
    assert set(users) == {"alice", "bob", "root"}
    assert authed.put("/api/admin/users/ida", json={"use_shared": True}).status_code == 200
    login(authed, "alice", "pw1")
    assert authed.get("/api/me").json()["qobuz"]["mode"] == "shared"
    authed.get("/api/search", params={"q": "radiohead"})
    assert authed.seen[-1]["key"] == "shared"
    assert authed.get("/api/admin/users").status_code == 403  # alice n'est pas admin


def test_personal_key_is_validated_encrypted_and_has_priority(authed, monkeypatch):
    from app import db
    checked = []

    async def validate(email, token):
        checked.append((email, token))
        if token.startswith("bad"):
            raise RuntimeError("401")
    monkeypatch.setattr(main.qobuz, "validate", validate)
    login(authed, "alice", "pw1")
    assert authed.put("/api/account/qobuz", json={"email": "a@x.fr", "token": "bad" + "x" * 30}).status_code == 400
    assert db.get_user("ida")["qobuz_token"] is None
    tok = "good" + "x" * 40
    r = authed.put("/api/account/qobuz", json={"email": "a@x.fr", "token": tok})
    assert r.status_code == 200 and r.json()["qobuz"] == {"mode": "own", "own_email": "a@x.fr", "shared_allowed": False}
    assert tok not in str(db.get_user("ida")) and tok not in r.text  # chiffré en base, jamais renvoyé
    authed.get("/api/search", params={"q": "radiohead"})
    assert authed.seen[-1]["token"] == tok and authed.seen[-1]["key"] == "user:ida"
    authed.put("/api/admin/users/ida", json={"use_shared": True})  # pas admin : refusé
    assert authed.delete("/api/account/qobuz").json()["qobuz"]["mode"] is None


def test_history_is_per_user_admin_sees_all(authed):
    from app import db
    base = {"source": "qobuz", "type": "track", "title": "T", "artist": "A", "detail": "", "note": "", "status": "completed"}
    db.save({**base, "id": "h1", "created": 1.0, "user_id": "ida", "user_name": "alice"})
    db.save({**base, "id": "h2", "created": 2.0, "user_id": "idb", "user_name": "bob"})
    login(authed, "alice", "pw1")
    assert [j["id"] for j in authed.get("/api/history").json()] == ["h1"]
    login(authed, "root", "pw2")
    assert [j["id"] for j in authed.get("/api/history").json()] == ["h2", "h1"]


def test_token_encryption_roundtrip_and_wrong_key(monkeypatch):
    from app import auth, config
    monkeypatch.setattr(config, "SECRET_KEY", "k1")
    blob = auth.encrypt("secret-token")
    assert blob != "secret-token" and auth.decrypt(blob) == "secret-token"
    monkeypatch.setattr(config, "SECRET_KEY", "k2")
    assert auth.decrypt(blob) is None


def test_user_download_script_env_not_argv(monkeypatch):
    from app import qobuz
    seen = {}

    def fake_exec(cmd, access=None):
        seen["cmd"], seen["env"] = cmd, qobuz._env(access)
        return 0, "ok"
    monkeypatch.setattr(qobuz, "_exec", fake_exec)
    ok, _ = qobuz.run_download("https://play.qobuz.com/track/1", {"key": "user:x", "email": "e@x", "token": "s3cr3t-value"})
    assert ok and "s3cr3t-value" not in " ".join(seen["cmd"]) and seen["env"]["ORCH_QOBUZ_TOKEN"] == "s3cr3t-value"
    qobuz.run_download("https://play.qobuz.com/track/1", {"key": "shared", "email": None, "token": None})
    assert seen["cmd"][:5] == ["python", "-m", "qobuz_dl", "dl", "--no-db"] and seen["env"] == {}


# ---------------- Playlists ----------------
import os
import shutil
import subprocess
import time


@pytest.fixture
def music(tmp_path, monkeypatch):
    from app import config, db, libindex
    root = tmp_path / "musics"
    (root / "_Playlists").mkdir(parents=True)
    monkeypatch.setattr(config, "MUSIC_DIR", str(root))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    db.init()
    libindex.reset()
    yield root
    libindex.reset()
    monkeypatch.setattr(db, "_conn", None)


def _audio(root, rel, mtime=None):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")
    if mtime:
        os.utime(p, (mtime, mtime))
    return str(p)


def test_playlist_names_ownership_and_permissions(music):
    from app import playlists as pl
    alice = {"id": "ida", "name": "alice", "is_admin": 0}
    bob = {"id": "idb", "name": "bob", "is_admin": 0}
    root = {"id": "idr", "name": "root", "is_admin": 1}
    p1 = pl.create("Road: trip?", False, alice)
    assert p1["id"] == "alice - Road trip.m3u" and (music / "_Playlists" / p1["id"]).read_text() == "#EXTM3U\n"
    pl.create("Soirée", True, alice)
    (music / "_Playlists" / "Ancienne.m3u").write_text("#EXTM3U\n")  # playlist déjà là, inconnue de l'orchestrateur
    with pytest.raises(FileExistsError):
        pl.create("Road trip", False, alice)
    with pytest.raises(ValueError):
        pl.create(" ?? ", False, alice)
    assert {p["id"] for p in pl.list_for(alice)} == {"alice - Road trip.m3u", "Soirée.m3u", "Ancienne.m3u"}
    assert {p["id"] for p in pl.list_for(bob)} == {"Soirée.m3u", "Ancienne.m3u"}  # pas la perso d'alice
    assert len(pl.list_for(root)) == 3
    assert pl.resolve(bob, "alice - Road trip.m3u") is None
    assert pl.resolve(bob, "../../etc/passwd") is None


def test_m3u_append_relative_paths_no_duplicates(music):
    from app import playlists as pl
    user = {"id": "ida", "name": "alice", "is_admin": 0}
    pl.create("Mix", True, user)
    f = _audio(music, "Radiohead/1993 - Pablo Honey/02 - Creep.flac")
    t = {"title": "Creep", "artist": "Radiohead", "duration": 238}
    assert pl.append("Mix.m3u", [(f, t)]) == 1
    assert pl.append("Mix.m3u", [(f, t)]) == 0
    assert (music / "_Playlists" / "Mix.m3u").read_text() == (
        "#EXTM3U\n#EXTINF:238,Radiohead - Creep\n../Radiohead/1993 - Pablo Honey/02 - Creep.flac\n")


def test_select_track_and_album_ignores_foreign_files(music):
    from app import playlists as pl
    a1 = _audio(music, "R/OK/01.flac"); a2 = _audio(music, "R/OK/02.flac"); a3 = _audio(music, "R/OK/10.flac")
    other = _audio(music, "Autre/Truc/01.flac")
    tags = {
        a1: {"title": "A", "artist": "R", "album": "OK Computer", "albumartist": "R", "track": 1, "disc": 1},
        a2: {"title": "B", "artist": "R", "album": "OK Computer (Remastered)", "albumartist": "R", "track": 2, "disc": 1},
        a3: {"title": "C", "artist": "R", "album": "OK Computer", "albumartist": "R", "track": 10, "disc": 1},
        other: {"title": "Z", "artist": "Autre", "album": "Truc", "albumartist": "Autre", "track": 1, "disc": 1},
    }
    files = [other, a3, a1, a2]
    alb = pl.select("album", "OK Computer", "R", None, files, tagger=tags.get)
    assert [p for p, _ in alb] == [a1, a2, a3]  # ordre des pistes, fichier étranger écarté
    trk = pl.select("track", "B (Remastered)", "R", None, files, tagger=tags.get)
    assert [p for p, _ in trk] == [a2]
    assert pl.select("track", "Inconnu", "Personne", None, files, tagger=tags.get) == []
    assert [p for p, _ in pl.select("track", "x", "y", None, [other], tagger=lambda p: {})] == [other]  # un seul fichier, tags illisibles


def test_new_files_only_recent_and_not_playlists(music):
    from app import playlists as pl
    old = _audio(music, "Old/a.flac", mtime=time.time() - 9999)
    os.utime(old, (time.time() - 9999,) * 2)
    new = _audio(music, "New/b.mp3")
    (music / "New" / "cover.jpg").write_bytes(b"x")
    found = pl.new_files(time.time() - 60)
    # old a un ctime récent (on vient de le créer) : on vérifie donc surtout l'extension et l'exclusion des playlists
    assert new in found and all(not p.endswith(".jpg") and "_Playlists" not in p for p in found)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")
def test_read_tags_real_flac(tmp_path):
    from app import playlists as pl
    f = tmp_path / "t.flac"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=2", "-metadata", "title=Creep",
                    "-metadata", "artist=Radiohead", "-metadata", "album=Pablo Honey", "-metadata", "track=2/12",
                    str(f)], check=True)
    t = pl.read_tags(str(f))
    assert (t["title"], t["artist"], t["album"], t["track"], t["duration"]) == ("Creep", "Radiohead", "Pablo Honey", 2, 2)
    (tmp_path / "bad.flac").write_bytes(b"pas de l'audio")
    assert pl.read_tags(str(tmp_path / "bad.flac")) == {}


def test_download_adds_to_playlist(music, monkeypatch):
    from app import playlists as pl
    user = {"id": "ida", "name": "alice", "is_admin": 0, "use_shared": 1}
    plist = pl.create("Mix", False, user)
    plist2 = pl.create("Soirée", True, user)
    monkeypatch.setattr(pl, "read_tags", lambda p: {"title": "Creep", "artist": "Radiohead", "album": "Pablo Honey",
                                                    "albumartist": "Radiohead", "track": 2, "disc": 1, "duration": 238})

    def fake_dl(url, access=None):
        _audio(music, "Radiohead/1993 - Pablo Honey/02 - Creep.flac")
        return True, "ok"
    monkeypatch.setattr(jobs.qobuz, "run_download", fake_dl)
    monkeypatch.setattr(jobs.jellyfin, "schedule_refresh", lambda: None)

    async def go():
        j = jobs.submit({"source": "qobuz", "type": "track", "id": "1", "title": "Creep", "artist": "Radiohead",
                         "duration": 238, "playlists": [plist, plist2]}, user, ACCESS)
        for _ in range(100):
            if j["status"] in ("completed", "failed") and j["note"]:
                break
            await asyncio.sleep(0.05)
        return j
    j = asyncio.run(go())
    assert j["status"] == "completed" and "Ajouté aux playlists « Mix » (+1), « Soirée » (+1)" in j["note"] and j["playlist"] == "Mix, Soirée"
    for pid in (plist["id"], plist2["id"]):  # le même titre dans les deux playlists
        assert "../Radiohead/1993 - Pablo Honey/02 - Creep.flac" in (music / "_Playlists" / pid).read_text()


def test_playlist_endpoints_and_download_authorisation(authed, music, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "MUSIC_DIR", str(music))
    login(authed, "alice", "pw1")
    r = authed.post("/api/playlists", json={"name": "Privée", "shared": False})
    assert r.status_code == 201 and r.json()["id"] == "alice - Privée.m3u"
    assert authed.post("/api/playlists", json={"name": "Privée"}).status_code == 409
    assert [p["id"] for p in authed.get("/api/playlists").json()] == ["alice - Privée.m3u"]
    assert authed.get("/api/me").json()["playlists"] is True
    login(authed, "root", "pw2")
    authed.put("/api/admin/users/idb", json={"use_shared": True})
    seen = []
    monkeypatch.setattr(main.jobs, "submit", lambda data, user, access: seen.append(data["playlists"]) or {"id": "j"})
    body = {"source": "ytmusic", "type": "track", "id": "abcde", "title": "t", "artist": "a"}
    assert authed.post("/api/download", json={**body, "playlists": ["alice - Privée.m3u"]}).status_code == 202  # admin : ok
    assert [p["id"] for p in seen[-1]] == ["alice - Privée.m3u"]
    authed.post("/api/logout")
    # un utilisateur sans accès à la playlist d'un autre est refusé
    from app import db
    db.upsert_user("idb", "bob", False)
    authed.cookies.clear()
    import app.auth as a
    async def fb(u, p, ip):
        return {"id": "idb", "name": "bob", "is_admin": False}
    monkeypatch.setattr(a, "jellyfin_login", fb)
    login(authed, "bob", "x")
    assert authed.post("/api/download", json={**body, "playlists": ["alice - Privée.m3u"]}).status_code == 404
    assert authed.post("/api/download", json={**body, "playlists": ["../x.m3u"]}).status_code == 404


# ---------------- Synchronisation de playlists ----------------
import json as _json
from app import libindex, sources, syncer


def test_parse_playlist_urls():
    p = sources.parse_url
    assert p("https://www.deezer.com/fr/playlist/1313621735") == ("deezer", "1313621735")
    assert p("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc") == ("spotify", "37i9dQZF1DXcBWIGoYBM5M")
    assert p("https://open.spotify.com/intl-fr/playlist/37i9dQZF1DXcBWIGoYBM5M") == ("spotify", "37i9dQZF1DXcBWIGoYBM5M")
    assert p("spotify:playlist:37i9dQZF1DXcBWIGoYBM5M") == ("spotify", "37i9dQZF1DXcBWIGoYBM5M")
    assert p("https://music.youtube.com/playlist?list=PLabcdefghijklmnop&si=x") == ("ytmusic", "PLabcdefghijklmnop")
    assert p("https://www.youtube.com/playlist?list=PLabcdefghijklmnop") == ("ytmusic", "PLabcdefghijklmnop")
    assert p("https://open.qobuz.com/playlist/1234567") == ("qobuz", "1234567")
    assert p("https://www.qobuz.com/fr-fr/playlists/best-of/987654") == ("qobuz", "987654")
    assert p("https://evil.example/playlist/123") is None and p("n'importe quoi") is None
    assert p("https://deezer.com.evil.example/playlist/1") is None


def test_deezer_playlist_paginates(monkeypatch):
    async def fake_get(path, params=None):
        if path == "/playlist/42":
            return {"title": "Ma liste"}
        i = (params or {}).get("index", 0)
        if i == 0:
            return {"data": [{"id": 1, "title": "A", "duration": 100, "artist": {"name": "X"}}], "next": "n"}
        return {"data": [{"id": 2, "title": "B", "duration": 200, "artist": {"name": "Y"}},
                         {"id": 1, "title": "A", "duration": 100, "artist": {"name": "X"}}]}
    monkeypatch.setattr(sources.deezer, "_get", fake_get)
    r = asyncio.run(sources.fetch("deezer", "42"))
    assert r["title"] == "Ma liste" and [t["ref"] for t in r["tracks"]] == ["deezer:1", "deezer:2"]  # doublon retiré


def test_deezer_playlist_truncation_is_reported(monkeypatch):
    from app import config
    monkeypatch.setattr(config, "MAX_PLAYLIST_TRACKS", 2)

    async def fake_get(path, params=None):
        if path == "/playlist/7":
            return {"title": "Grosse", "nb_tracks": 5}
        i = (params or {}).get("index", 0)
        return {"data": [{"id": i + k, "title": f"T{i + k}", "duration": 1, "artist": {"name": "X"}} for k in range(3)], "next": "n"}
    monkeypatch.setattr(sources.deezer, "_get", fake_get)
    r = asyncio.run(sources.fetch("deezer", "7"))
    assert len(r["tracks"]) == 2 and r["truncated"] is True


def test_spotify_embed_parsing_and_errors():
    data = {"props": {"pageProps": {"state": {"data": {"entity": {"name": "Road Trip", "trackList": [
        {"uri": "spotify:track:aaa", "title": "Creep", "subtitle": "Radiohead", "duration": 238000},
        {"uri": "spotify:track:bbb", "title": "Intro", "subtitle": "A,\u00a0B", "duration": None}]}}}}}}
    html = f'<html><script id="__NEXT_DATA__" type="application/json">{_json.dumps(data)}</script></html>'
    r = sources.parse_spotify_embed(html, "pid")
    assert r["title"] == "Road Trip" and r["tracks"][0] == {"ref": "spotify:aaa", "title": "Creep", "artist": "Radiohead", "duration": 238}
    assert r["tracks"][1]["artist"] == "A, B" and r["tracks"][1]["duration"] is None and not r["truncated"]
    with pytest.raises(RuntimeError):
        sources.parse_spotify_embed("<html>rien</html>", "pid")


def test_ytmusic_and_qobuz_sources(monkeypatch):
    class FakeYT:
        def get_playlist(self, pid, limit=None):
            return {"title": "Mix YT", "tracks": [
                {"videoId": "v1", "title": "Creep", "artists": [{"name": "Radiohead"}], "duration_seconds": 238},
                {"videoId": None, "title": "Supprimée", "artists": []}]}
    monkeypatch.setattr(sources.ytm, "_get", lambda: FakeYT())
    r = asyncio.run(sources.fetch("ytmusic", "PLxxxxxxxxxxxx"))
    assert [t["video_id"] for t in r["tracks"]] == ["v1"] and r["tracks"][0]["artist"] == "Radiohead"

    async def fake_pl(pid, access):
        return {"name": "Q list", "tracks": [{"id": "9", "title": "Creep", "artist": "Radiohead", "duration": 238}]}
    monkeypatch.setattr(sources.qobuz, "fetch_playlist", fake_pl)
    r = asyncio.run(sources.fetch("qobuz", "123", None))
    assert r["tracks"][0]["qobuz_id"] == "9" and r["title"] == "Q list"
    monkeypatch.setattr(sources.qobuz, "fetch_playlist", lambda pid, access: asyncio.sleep(0, {"name": "", "tracks": []}))
    with pytest.raises(RuntimeError):
        asyncio.run(sources.fetch("qobuz", "123", None))


def test_library_index_find_and_incremental(music, monkeypatch):
    libindex.reset()
    a = _audio(music, "Radiohead/Pablo Honey/02 - Creep.flac")
    b = _audio(music, "Autre/X/01.flac")
    tags = {a: {"title": "Creep", "artist": "Radiohead", "album": "Pablo Honey", "albumartist": "Radiohead", "duration": 238},
            b: {"title": "Creep", "artist": "Autre Groupe", "album": "X", "albumartist": "Autre Groupe", "duration": 200}}
    calls = []
    tagger = lambda p: calls.append(p) or tags[p]
    assert libindex.scan(tagger=tagger)["indexed"] == 2
    path, t = libindex.find("Creep (Remastered)", "Radiohead", 239)
    assert path == a and t["artist"] == "Radiohead"
    assert libindex.find("Creep", "Quelqu'un d'autre", None) is None
    calls.clear()
    assert libindex.scan(tagger=tagger)["indexed"] == 0 and calls == []   # rien de relu
    os.remove(b)
    assert libindex.scan(tagger=tagger)["removed"] == 1
    libindex.reset()


def _fake_world(music, monkeypatch, qobuz_has=("Creep",), yt_has=("Karma Police",)):
    """Qobuz / YouTube / yubal simulés : un « téléchargement » crée un fichier audio dans la bibliothèque."""
    from app import playlists as pl
    libindex.reset()
    made = {}

    def tagger(p):
        return made.get(p) or {}
    monkeypatch.setattr(pl, "read_tags", tagger)
    downloads = []

    async def qsearch(query, kind, lim, access=None):
        return [{"source": "qobuz", "type": "track", "id": "q-" + t, "title": t, "artist": "Radiohead", "duration": 200}
                for t in qobuz_has if t.lower() in query.lower()]

    def qdl(url, access=None):
        title = url.rsplit("q-", 1)[-1]
        p = _audio(music, f"Radiohead/Q/{title}.flac")
        made[p] = {"title": title, "artist": "Radiohead", "album": "Q", "albumartist": "Radiohead", "duration": 200}
        downloads.append(("qobuz", title))
        return True, "ok"

    async def ysearch(query, kind, lim):
        return [{"source": "ytmusic", "type": "track", "id": "yt-" + t, "title": t, "artist": "Radiohead", "duration": 200}
                for t in yt_has if t.lower() in query.lower()]

    async def yubal(job, req):
        title = req["id"][3:]
        p = _audio(music, f"Radiohead/Y/{title}.opus")
        made[p] = {"title": title, "artist": "Radiohead", "album": "Y", "albumartist": "Radiohead", "duration": 200}
        downloads.append(("yubal", title))
        job["status"] = "completed"
    monkeypatch.setattr(syncer.qobuz, "search", qsearch)
    monkeypatch.setattr(syncer.qobuz, "run_download", qdl)
    monkeypatch.setattr(syncer.ytm, "search", ysearch)
    monkeypatch.setattr(syncer.jobs, "_run_yubal", yubal)
    monkeypatch.setattr(syncer.jellyfin, "schedule_refresh", lambda: None)
    return downloads


def _mk_sync(music, mirror=False, targets=None, provider="deezer", active=1, shared=True):
    from app import playlists as pl
    user = {"id": "ida", "name": "alice", "is_admin": 0, "use_shared": 1}
    db.upsert_user("ida", "alice", False)
    db.set_shared("ida", shared)  # accès à la clé Qobuz commune ?
    target = pl.create("Import", False, user)["id"]
    sid = syncer.new_id()
    db.sync_add({"id": sid, "owner_id": "ida", "owner_name": "alice", "provider": provider, "source_id": "1",
                 "source_url": "u", "title": "T", "targets": _json.dumps(targets or [target]), "mirror": int(mirror),
                 "active": active, "frequency_hours": 24, "created": time.time(), "status": "idle"})
    return sid, target


def _src(*titles, truncated=False):
    return {"title": "Ma liste", "provider": "deezer", "source_id": "1", "truncated": truncated,
            "tracks": [{"ref": f"deezer:{t}", "title": t, "artist": "Radiohead", "duration": 200} for t in titles]}


from app import db as db  # noqa: E402  (utilisé par les helpers ci-dessus)


def _submit_and_wait(req, user, access=ACCESS):
    async def go():
        j = jobs.submit(req, user, access)
        for _ in range(100):
            if j["status"] == "failed" or (j["status"] == "completed" and "« Mix »" in j["note"]):
                break
            await asyncio.sleep(0.05)
        return j
    return asyncio.run(go())


def _owned_world(music, monkeypatch, **kw):
    """« Creep » est déjà dans la bibliothèque, une playlist « Mix » vide est choisie."""
    from app import playlists as pl
    dl = _fake_world(music, monkeypatch, **kw)
    owned = _audio(music, "Radiohead/Pablo Honey/02 - Creep.flac", mtime=time.time() - 86400)
    made = pl.read_tags
    monkeypatch.setattr(pl, "read_tags", lambda p: {"title": "Creep", "artist": "Radiohead", "album": "Pablo Honey",
                                                    "albumartist": "Radiohead", "duration": 200} if p == owned else made(p))
    user = {"id": "ida", "name": "alice", "is_admin": 0, "use_shared": 1}
    plist = pl.create("Mix", False, user)

    def paths():
        return [l for l in (music / "_Playlists" / plist["id"]).read_text().splitlines() if not l.startswith("#")]
    return dl, user, plist, paths


def _req(plists, **kw):
    return {"source": "qobuz", "type": "track", "id": "q-Creep", "title": "Creep", "artist": "Radiohead", "duration": 200,
            "playlists": plists, **kw}


OWNED_REL = "../Radiohead/Pablo Honey/02 - Creep.flac"


@pytest.mark.parametrize("source,access", [("qobuz", ACCESS), ("ytmusic", ACCESS), ("ytmusic", None)])
def test_owned_track_joins_playlist_without_download(music, monkeypatch, source, access):
    dl, user, plist, paths = _owned_world(music, monkeypatch)
    j = _submit_and_wait(_req([plist], source=source), user, access)
    assert j["status"] == "completed" and dl == [] and paths() == [OWNED_REL]
    assert "rien téléchargé" in j["note"] and "« Mix » (+1)" in j["note"]
    _json.dumps(j)  # renvoyé tel quel par /api/jobs
    j = _submit_and_wait(_req([plist], source=source), user, access)  # une seconde fois : pas de doublon
    assert "déjà dedans" in j["note"] and dl == [] and paths() == [OWNED_REL]


def test_owned_track_found_under_its_qobuz_name(music, monkeypatch):
    dl, user, plist, paths = _owned_world(music, monkeypatch)
    # YouTube l'appelle « Creeep » : reconnu par Qobuz seulement
    async def qsearch(*a, **k):
        return [{"source": "qobuz", "type": "track", "id": "q-Creep", "title": "Creep", "artist": "Radiohead", "duration": 200}]
    monkeypatch.setattr(jobs.qobuz, "search", qsearch)
    j = _submit_and_wait(_req([plist], source="ytmusic", title="Creeep", id="yt-x"), user)
    assert j["status"] == "completed" and dl == [] and paths() == [OWNED_REL], (j, dl)


def test_download_still_happens_when_owned_file_does_not_apply(music, monkeypatch):
    dl, user, plist, paths = _owned_world(music, monkeypatch, qobuz_has=("Creep", "Creep (Live)"))
    # sans playlist choisie, le re-téléchargement demandé a bien lieu
    async def go():
        j = jobs.submit(_req([]), user, ACCESS)
        while j["status"] not in ("completed", "failed"):
            await asyncio.sleep(0.02)
    asyncio.run(go())
    assert dl == [("qobuz", "Creep")] and paths() == []
    # une autre version du titre n'est pas confondue avec celle possédée
    dl.clear()
    _submit_and_wait(_req([plist], id="q-Creep (Live)", title="Creep (Live)"), user)
    assert dl == [("qobuz", "Creep (Live)")] and paths() == ["../Radiohead/Q/Creep (Live).flac"]
    # index en panne : le téléchargement continue
    dl.clear()

    def boom(*a, **k):
        raise OSError("disque")
    monkeypatch.setattr(jobs.libindex, "find", boom)
    assert _submit_and_wait(_req([plist]), user)["status"] == "completed" and dl == [("qobuz", "Creep")]


def test_sync_downloads_falls_back_and_writes_m3u(music, monkeypatch):
    dl = _fake_world(music, monkeypatch)
    sid, target = _mk_sync(music)
    old = _audio(music, "Radiohead/Deja/Exists.flac")  # déjà dans la bibliothèque
    monkeypatch.setattr(syncer.playlists, "read_tags", lambda p: {
        "title": "Exists", "artist": "Radiohead", "album": "Deja", "albumartist": "Radiohead", "duration": 200}
        if p == old else {"title": os.path.splitext(os.path.basename(p))[0], "artist": "Radiohead", "album": "A",
                          "albumartist": "Radiohead", "duration": 200})
    asyncio.run(syncer.run(sid, _src("Creep", "Exists", "Karma Police", "Introuvable")))
    rep = _json.loads(db.sync_get(sid)["report"])
    assert dl == [("qobuz", "Creep"), ("yubal", "Karma Police")]          # Qobuz d'abord, sinon YouTube
    assert (rep["total"], rep["present"], rep["downloaded"], rep["added"]) == (4, 1, 2, 3), str(rep)
    assert [m["title"] for m in rep["missing"]] == ["Introuvable"] and rep["error"] is None
    m3u = (music / "_Playlists" / target).read_text().splitlines()
    paths = [l for l in m3u if not l.startswith("#")]
    assert paths == ["../Radiohead/Q/Creep.flac", "../Radiohead/Deja/Exists.flac", "../Radiohead/Y/Karma Police.opus"]  # ordre de la source
    row = db.sync_get(sid)
    assert row["status"] == "idle" and row["next_run"] > time.time() + 23 * 3600  # prochaine vérification dans 24 h
    # historique de la synchro : seulement les titres téléchargés, avec leur source réelle
    hist = [(h["title"], h["source"], h["sync_id"], h["sync_title"]) for h in db.sync_history("ida")]
    assert hist == [("Karma Police", "ytmusic", sid, "Ma liste"), ("Creep", "qobuz", sid, "Ma liste")]
    assert db.recent() == []   # l'historique principal n'est pas touché
    # seconde passe : rien n'est re-téléchargé, le titre manquant est réessayé
    dl.clear()
    asyncio.run(syncer.run(sid, _src("Creep", "Exists", "Karma Police", "Introuvable")))
    rep = _json.loads(db.sync_get(sid)["report"])
    assert dl == [] and rep["downloaded"] == 0 and rep["present"] == 3 and rep["added"] == 0
    assert len(db.sync_history("ida")) == 2
    libindex.reset()


def test_sync_mirror_only_removes_what_it_added(music, monkeypatch):
    _fake_world(music, monkeypatch, qobuz_has=("A", "B"))
    sid, target = _mk_sync(music, mirror=True)
    asyncio.run(syncer.run(sid, _src("A", "B")))
    manual = _audio(music, "Perso/Manuel.flac")
    from app import playlists as pl
    pl.append(target, [(manual, {"title": "Manuel", "artist": "Moi", "duration": 1})])   # ajouté à la main
    asyncio.run(syncer.run(sid, _src("A")))                                               # B a quitté la source
    paths = [l for l in (music / "_Playlists" / target).read_text().splitlines() if not l.startswith("#")]
    assert paths == ["../Radiohead/Q/A.flac", "../Perso/Manuel.flac"]
    text = (music / "_Playlists" / target).read_text()
    assert "Radiohead - B" not in text                                                    # son #EXTINF est parti aussi
    rep = _json.loads(db.sync_get(sid)["report"])
    assert rep["removed"] == 1
    libindex.reset()


def test_sync_mirror_keeps_tracks_pushed_past_the_limit(music, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "MAX_PLAYLIST_TRACKS", 2)
    _fake_world(music, monkeypatch, qobuz_has=("A", "B", "N"))
    source = ["A", "B"]

    async def fake_get(path, params=None):
        if path == "/playlist/1":
            return {"title": "Ma liste", "nb_tracks": len(source)}
        return {"data": [{"id": t, "title": t, "duration": 200, "artist": {"name": "Radiohead"}} for t in source]}
    monkeypatch.setattr(sources.deezer, "_get", fake_get)
    sid, target = _mk_sync(music, mirror=True)

    def sync():
        asyncio.run(syncer.run(sid))
        lines = (music / "_Playlists" / target).read_text().splitlines()
        return {os.path.basename(l) for l in lines if not l.startswith("#")}, _json.loads(db.sync_get(sid)["report"])
    assert sync()[0] == {"A.flac", "B.flac"}
    source[:] = ["N", "A", "B"]                        # B est toujours dans la source, mais au-delà de la limite
    paths, rep = sync()
    assert rep["truncated"] and rep["error"] is None
    assert paths == {"N.flac", "A.flac", "B.flac"} and rep["removed"] == 0
    assert any("aucun titre retiré" in w for w in rep["warnings"])
    source[:] = ["N", "A"]                             # lue en entier : B a vraiment quitté la source
    paths, rep = sync()
    assert paths == {"N.flac", "A.flac"} and rep["removed"] == 1 and rep["warnings"] == []
    libindex.reset()


def test_truncation_counts_unavailable_tracks(monkeypatch):
    from app import config
    monkeypatch.setattr(config, "MAX_PLAYLIST_TRACKS", 3)

    class FakeYT:
        def get_playlist(self, pid, limit=None):
            return {"title": "YT", "tracks": [{"videoId": "v1", "title": "A"}, {"videoId": None, "title": "Supprimée"},
                                              {"videoId": "v3", "title": "C"}]}
    monkeypatch.setattr(sources.ytm, "_get", lambda: FakeYT())
    r = asyncio.run(sources.fetch("ytmusic", "PLxxxxxxxxxxxx"))
    assert len(r["tracks"]) == 2 and r["truncated"] is True

    def spotify(n):
        items = [{"uri": f"spotify:track:{i}", "title": f"T{i}" if i else "", "subtitle": "X"} for i in range(n)]
        html = f'<script id="__NEXT_DATA__">{_json.dumps({"entity": {"name": "S", "trackList": items}})}</script>'
        return sources.parse_spotify_embed(html, "pid")
    assert len(spotify(100)["tracks"]) == 99 and spotify(100)["truncated"] is True
    assert spotify(99)["truncated"] is False


def test_sync_without_mirror_keeps_removed_tracks(music, monkeypatch):
    _fake_world(music, monkeypatch, qobuz_has=("A", "B"))
    sid, target = _mk_sync(music, mirror=False)
    asyncio.run(syncer.run(sid, _src("A", "B")))
    asyncio.run(syncer.run(sid, _src("A")))
    assert "../Radiohead/Q/B.flac" in (music / "_Playlists" / target).read_text()
    libindex.reset()


def test_sync_missing_target_and_errors(music, monkeypatch):
    _fake_world(music, monkeypatch)
    sid, _t = _mk_sync(music, targets=["supprimée.m3u"])
    asyncio.run(syncer.run(sid, _src("Creep")))
    rep = _json.loads(db.sync_get(sid)["report"])
    assert "cible" in rep["error"] and rep["downloaded"] == 0

    async def boom(provider, pid, access=None):
        raise RuntimeError("Deezer : erreur HTTP 500")
    monkeypatch.setattr(syncer.sources, "fetch", boom)
    asyncio.run(syncer.run(sid))
    assert "500" in _json.loads(db.sync_get(sid)["report"])["error"] and db.sync_get(sid)["status"] == "idle"
    libindex.reset()


def test_sync_without_qobuz_access_uses_youtube(music, monkeypatch):
    dl = _fake_world(music, monkeypatch, qobuz_has=("Creep",), yt_has=("Creep",))
    sid, _t = _mk_sync(music, shared=False)  # ni clé perso, ni clé commune
    asyncio.run(syncer.run(sid, _src("Creep")))
    assert dl == [("yubal", "Creep")]
    libindex.reset()


def test_due_syncs_and_restart_marks_idle(music):
    sid, _t = _mk_sync(music)
    db.sync_update(sid, next_run=time.time() - 5)
    assert [s["id"] for s in db.sync_due(time.time())] == [sid]
    db.sync_update(sid, status="running")
    assert db.sync_due(time.time()) == []
    db.init()  # redémarrage
    assert db.sync_get(sid)["status"] == "idle"
    db.sync_update(sid, active=0)
    assert db.sync_due(time.time() + 99999) == []


def test_sync_api_lifecycle_and_permissions(authed, music, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "MUSIC_DIR", str(music))
    started = []

    async def fake_run(sid, preloaded=None):
        started.append(sid)
    monkeypatch.setattr(syncer, "run", fake_run)

    async def fake_fetch(provider, pid, access=None):
        return {"title": "Road: Trip", "tracks": [{"ref": "d:1", "title": "A", "artist": "X", "duration": 1}],
                "provider": provider, "source_id": pid, "truncated": False}
    monkeypatch.setattr(main.sources, "fetch", fake_fetch)
    login(authed, "alice", "pw1")
    bad = authed.post("/api/syncs", json={"url": "https://exemple.fr/x"})
    assert bad.status_code == 400
    r = authed.post("/api/syncs", json={"url": "https://www.deezer.com/fr/playlist/42", "mode": "sync", "frequency_hours": 6})
    assert r.status_code == 201
    s = r.json()
    assert s["targets"] == ["alice - Road Trip"] and s["active"] and s["frequency_hours"] == 6
    for _ in range(100):  # la synchro part en arrière-plan, parfois juste après la réponse
        if started:
            break
        time.sleep(0.02)
    assert started == [s["id"]]
    assert (music / "_Playlists" / "alice - Road Trip.m3u").exists()               # nouveau m3u créé
    assert authed.post("/api/syncs", json={"url": "https://www.deezer.com/playlist/42"}).status_code == 409
    # téléchargement unique vers un m3u existant
    pid = authed.post("/api/playlists", json={"name": "Existante", "shared": True}).json()["id"]
    r2 = authed.post("/api/syncs", json={"url": "https://www.deezer.com/playlist/43", "mode": "once", "playlists": [pid]})
    assert r2.json()["active"] is False and r2.json()["targets"] == ["Existante"]
    assert authed.post("/api/syncs", json={"url": "https://www.deezer.com/playlist/44", "playlists": ["../x.m3u"]}).status_code == 404
    # reprendre / mettre en pause / miroir / fréquence
    one = r2.json()["id"]
    p = authed.patch(f"/api/syncs/{one}", json={"active": True, "mirror": True, "frequency_hours": 168}).json()
    assert p["active"] and p["mirror"] and p["frequency_hours"] == 168 and p["next_run"] is not None
    assert authed.patch(f"/api/syncs/{one}", json={"active": False}).json()["active"] is False
    assert authed.post(f"/api/syncs/{one}/run").status_code == 202
    assert len(authed.get("/api/syncs").json()) == 2
    # un autre utilisateur ne la voit pas ; l'admin si
    authed.post("/api/logout")
    login(authed, "root", "pw2")
    assert len(authed.get("/api/syncs").json()) == 2
    authed.post("/api/logout")
    from app import auth as a

    orig = a.jellyfin_login

    async def fb(u, p, ip):
        return {"id": "idb", "name": "bob", "is_admin": False} if u == "bob" else await orig(u, p, ip)
    monkeypatch.setattr(a, "jellyfin_login", fb)
    login(authed, "bob", "x")
    assert authed.get("/api/syncs").json() == []
    assert authed.delete(f"/api/syncs/{one}").status_code == 404
    authed.post("/api/logout")
    login(authed, "root", "pw2")  # root = admin : peut supprimer
    assert authed.delete(f"/api/syncs/{one}").status_code == 200
    assert len(authed.get("/api/syncs").json()) == 1
    assert (music / "_Playlists" / "Existante.m3u").exists()                     # les playlists restent

def test_sync_history_endpoint_filters_and_permissions(authed):
    for sid, uid, name in (("s1", "ida", "alice"), ("s2", "ida", "alice"), ("s3", "idb", "bob")):
        db.sync_history_add({"id": sid, "title": sid, "owner_id": uid, "owner_name": name}, "T-" + sid, "X", None, "qobuz", 1.0)
    assert authed.get("/api/syncs/history").status_code == 401
    login(authed, "alice", "pw1")
    assert [h["title"] for h in authed.get("/api/syncs/history").json()] == ["T-s2", "T-s1"]
    assert [h["title"] for h in authed.get("/api/syncs/history", params={"sync_id": "s1"}).json()] == ["T-s1"]
    assert authed.get("/api/syncs/history", params={"sync_id": "s3"}).json() == []   # synchro d'un autre
    assert len(authed.get("/api/syncs/history", params={"limit": 1}).json()) == 1
    db.sync_delete("s1")
    assert len(authed.get("/api/syncs/history").json()) == 2                         # l'historique survit à la synchro
    authed.post("/api/logout")
    login(authed, "root", "pw2")
    assert len(authed.get("/api/syncs/history").json()) == 3


def test_theme_css_cached_and_survives_jellyfin_down(authed, monkeypatch):
    import httpx
    from app import theme
    calls, state = [], {"down": False}

    def handler(request):
        calls.append(request.url.path)
        if state["down"]:
            raise httpx.ConnectError("down")
        return httpx.Response(200, text=":root{--abyss-accent:1,2,3}")
    real = httpx.AsyncClient
    monkeypatch.setattr(theme, "_cache", None)
    monkeypatch.setattr(theme.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(handler), **k))
    assert authed.get("/api/theme").status_code == 401
    login(authed, "alice", "pw1")
    assert authed.get("/api/theme").json() == {"css": ":root{--abyss-accent:1,2,3}"}
    authed.get("/api/theme")
    assert calls == ["/Branding/Css"]                                                # mis en cache
    state["down"] = True
    monkeypatch.setattr(theme, "TTL", 0)
    assert "1,2,3" in authed.get("/api/theme").json()["css"]                         # dernière valeur connue
    monkeypatch.setattr(theme, "_cache", None)
    r = authed.get("/api/theme")
    assert r.status_code == 200 and r.json() == {"css": ""}


def test_page_assets_served_and_revalidated():
    c = TestClient(main.app)
    page = c.get("/")
    assert page.headers["cache-control"] == "no-cache"
    for path in ("static/style.css", "static/app.js"):
        assert f'"{path}"' in page.text                                              # chemin relatif : marche derrière un proxy
        r = c.get("/" + path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
        again = c.get("/" + path, headers={"If-None-Match": r.headers["etag"]})
        assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"


def _jf_account(uid, name, admin=False, disabled=False):
    return {"Id": uid, "Name": name, "Policy": {"IsAdministrator": admin, "IsDisabled": disabled}}


def test_accounts_follow_jellyfin(authed):
    from app import auth
    logged = lambda: authed.get("/api/me").json()
    login(authed, "root", "pw2")
    auth.apply_accounts([])                                                          # réponse vide : personne n'est déconnecté
    assert logged()["authenticated"] and logged()["is_admin"]
    auth.apply_accounts([_jf_account("idr", "root")])                                # droit admin retiré : effet immédiat
    assert logged()["authenticated"] and not logged()["is_admin"]
    assert authed.get("/api/admin/users").status_code == 403
    auth.apply_accounts([_jf_account("idr", "root", admin=True, disabled=True)])     # compte désactivé
    assert not logged()["authenticated"] and authed.get("/api/history").status_code == 401
    assert not db.get_user("idr")["is_admin"]
    login(authed, "alice", "pw1")
    auth.apply_accounts([_jf_account("idr", "root", admin=True), _jf_account("ida", "alice")])
    assert logged()["authenticated"]
    auth.apply_accounts([_jf_account("idr", "root", admin=True)])                    # compte supprimé
    assert not logged()["authenticated"]


def test_account_loop_survives_jellyfin_down(authed, monkeypatch):
    from app import auth, config
    calls = []

    async def users():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("Jellyfin injoignable")
        return [_jf_account("idr", "root", admin=True)]                              # alice n'existe plus
    login(authed, "alice", "pw1")
    monkeypatch.setattr(auth, "jellyfin_users", users)

    monkeypatch.setattr(config, "ACCOUNT_CHECK_MINUTES", 0.0005)

    async def go():
        task = asyncio.create_task(auth.loop())
        for _ in range(200):
            if len(calls) == 1:
                assert authed.get("/api/me").json()["authenticated"]                 # panne : session conservée
            if len(calls) >= 3:
                break
            await asyncio.sleep(0.01)
        task.cancel()
    asyncio.run(go())
    assert not authed.get("/api/me").json()["authenticated"]


# ---------------------------------------------------------------- sécurité
def test_client_ip_ignores_forged_header():
    from types import SimpleNamespace as NS
    from app import auth
    req = lambda h: NS(headers=h, client=NS(host="172.18.0.2"))
    assert auth.client_ip(req({"x-forwarded-for": "1.2.3.4, 9.9.9.9"})) == "9.9.9.9"   # seul le proxy écrit la fin
    assert auth.client_ip(req({})) == "172.18.0.2"


def test_login_rate_limits(monkeypatch):
    from app import auth
    monkeypatch.setattr(auth, "_fails", {})
    ok = lambda user, ip: auth.begin_attempt(user, ip)

    def blocked(user, ip):
        with pytest.raises(main.HTTPException) as e:
            auth.begin_attempt(user, ip)
        return e.value.status_code == 429
    for _ in range(5):
        ok("Alice", "1.1.1.1")
    assert blocked("alice", "1.1.1.1")
    for _ in range(3):
        ok("alice", "2.2.2.2")()                                                     # essais réussis : non comptés
    assert len(auth._fails["user:alice"]) == 5
    for i in range(15):
        ok(f"compte{i}", "1.1.1.1")
    assert blocked("encore-un", "1.1.1.1")                                           # une adresse, beaucoup de comptes
    for i in range(25):
        ok("alice", f"3.3.3.{i}")
    assert blocked("alice", "4.4.4.4")                                               # un compte, beaucoup d'adresses
    old = time.time() - 1000
    monkeypatch.setattr(auth, "_fails", {k: [old] * len(v) for k, v in auth._fails.items()})
    ok("alice", "1.1.1.1")                                                           # la limite expire


def test_headers_origin_and_size(authed, monkeypatch):
    from app import config
    r = authed.get("/")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self';" in csp and "frame-ancestors" not in csp and r.headers["x-content-type-options"] == "nosniff"
    monkeypatch.setattr(config, "FRAME_ANCESTORS", "https://jellyfin.exemple.fr")
    assert "frame-ancestors 'self' https://jellyfin.exemple.fr" in authed.get("/").headers["content-security-policy"]
    assert authed.get("/api/me").headers["cache-control"] == "no-store"
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert authed.get(path).status_code == 404
    login(authed, "alice", "pw1")
    assert authed.post("/api/logout", headers={"Origin": "https://pirate.example"}).status_code == 403
    assert authed.post("/api/logout", headers={"Origin": "null"}).status_code == 403
    for site in ("cross-site", "same-site"):                                         # same-site : autre sous-domaine
        assert authed.post("/api/logout", headers={"Sec-Fetch-Site": site}).status_code == 403
    assert authed.get("/api/me").json()["authenticated"]
    # proxy qui remplace Host par l'adresse interne : notre propre page doit continuer à marcher
    assert authed.post("/api/login", json={"username": "alice", "password": "pw1"}, headers={
        "Host": "192.168.1.10", "Origin": "https://musique.exemple.fr", "Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert authed.post("/api/login", content=b"x" * 70000).status_code == 413
    assert authed.post("/api/login", content=iter([b"x"])).status_code == 413        # taille non annoncée
    assert authed.post("/api/logout", headers={"Origin": "http://testserver:8443"}).status_code == 200


def test_download_id_is_validated(authed):
    login(authed, "root", "pw2")
    for bad in ("../artist/123", "1 -d /etc", "1?x=1", "", "a" * 65, "1\n"):
        r = authed.post("/api/download", json={"source": "qobuz", "type": "track", "id": bad})
        assert r.status_code == 422, bad


def test_exec_targets_container_by_name(monkeypatch):
    from types import SimpleNamespace as NS
    from app import config, qobuz
    monkeypatch.setattr(config, "QOBUZ_CONTAINER", "qobuz-dl")
    seen = []
    api = NS(exec_create=lambda name, cmd, environment: seen.append((name, cmd, environment)) or {"Id": "e1"},
             exec_start=lambda eid: "é".encode(), exec_inspect=lambda eid: {"ExitCode": 3})
    monkeypatch.setattr(qobuz, "_client", lambda: NS(api=api))
    assert qobuz._exec(["ls"], {"token": "T", "email": "e"}) == (3, "é")
    assert seen == [("qobuz-dl", ["ls"], {"ORCH_QOBUZ_EMAIL": "e", "ORCH_QOBUZ_TOKEN": "T"})]


def test_deezer_short_link_never_leaves_deezer(monkeypatch):
    import httpx
    seen, target = [], {"to": "http://192.168.1.1/admin"}

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"location": target["to"]})
    real = httpx.AsyncClient
    monkeypatch.setattr(sources.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(handler), **k))
    asyncio.run(sources.resolve_short("https://link.deezer.com/s/abc"))
    assert seen == ["link.deezer.com"]                                               # l'adresse locale n'est jamais appelée
    target["to"] = "https://www.deezer.com/fr/playlist/42"
    assert sources.parse_url(asyncio.run(sources.resolve_short("https://link.deezer.com/s/abc"))) == ("deezer", "42")


def test_docker_filter_allows_exactly_what_we_use(monkeypatch):
    """Vrai client Docker face à un faux Docker qui applique les règles de docker-compose.yml."""
    import json, re, struct, threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path
    from app import config, qobuz
    compose = (Path(__file__).parent.parent / "docker-compose.yml").read_text(encoding="utf-8")
    rules = dict(re.findall(r"'-allow(GET|POST)=(.+?)'", compose))
    monkeypatch.setattr(config, "QOBUZ_CONTAINER", re.search(r"QOBUZ_CONTAINER: (\S+)", compose).group(1))
    allowed = lambda method, path: bool(re.fullmatch(rules[method], path))
    refused = []

    class Docker(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def answer(self, body, code=200):
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def handle_any(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if not allowed(self.command, self.path):
                refused.append(self.path)
                return self.answer(b"Forbidden", 403)
            if self.path.endswith("/start"):
                data = "sortie é".encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.flush()
                time.sleep(0.3)                                                      # comme une vraie commande
                self.wfile.write(struct.pack(">BxxxL", 1, len(data)) + data)
                return
            self.answer(json.dumps({"ApiVersion": "1.47", "Id": "ab12", "ExitCode": 0}).encode())
        do_GET = do_POST = handle_any

    server = ThreadingHTTPServer(("127.0.0.1", 0), Docker)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("DOCKER_HOST", f"tcp://127.0.0.1:{server.server_port}")
        assert qobuz._exec(["ls"]) == (0, "sortie é") and refused == []
    finally:
        server.shutdown()
        server.server_close()
    for path in ("/v1.47/containers/create", "/v1.47/containers/jellyfin/exec", "/v1.47/containers/qobuzdl/exec/../../create",
                 "/v1.47/containers/ab12/start", "/v1.47/images/create"):
        assert not allowed("POST", path), path
    assert not allowed("GET", "/v1.47/containers/json")


# ---------------------------------------------------------------- comptes sans Jellyfin
ADMIN_PW = "un mot de passe long"


@pytest.fixture
def local(tmp_path, monkeypatch, caplog):
    """App avec comptes propres à l'orchestrateur (pas de Jellyfin), sans aucun compte au départ."""
    from app import auth, config
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    monkeypatch.setattr(config, "JELLYFIN_URL", "")
    monkeypatch.setattr(auth, "_fails", {})
    with TestClient(main.app) as c:
        c.code = caplog.text.rsplit("code : ", 1)[1].split()[0]
        yield c
    monkeypatch.setattr(db, "_conn", None)


def make_admin(c, **kw):
    return c.post("/api/setup", json={"code": c.code, "username": "Chef", "password": ADMIN_PW, **kw})


def test_auth_is_on_without_jellyfin():
    import subprocess
    import sys
    run = lambda env: subprocess.run([sys.executable, "-c", "from app import config; print(config.local_accounts())"],
                                     env={**{k: v for k, v in os.environ.items() if k not in ("AUTH_ENABLED", "JELLYFIN_URL")}, **env},
                                     capture_output=True, text=True).stdout.strip()
    assert run({}) == "True"                                                         # protégé par défaut
    assert run({"JELLYFIN_URL": "http://jf"}) == "False" and run({"AUTH_ENABLED": "false"}) == "False"


def test_local_setup_needs_code_once(local):
    m = local.get("/api/me").json()
    assert m == {"authenticated": False, "auth_enabled": True, "accounts": "local", "setup": True}
    assert local.get("/api/history").status_code == 401
    assert make_admin(local, code="0" * 12).status_code == 403
    assert make_admin(local, password="court").status_code == 400
    assert make_admin(local, username="../x").status_code == 400
    db.save({"id": "h", "source": "qobuz", "type": "track", "title": "Avant", "artist": "", "status": "completed",
             "created": 1, "user_id": "local", "user_name": "local"})
    r = make_admin(local)
    assert r.status_code == 201 and r.json()["is_admin"] and r.json()["accounts"] == "local"
    assert local.get("/api/history").json()[0]["user_name"] == "Chef"                # données d'avant les comptes reprises
    assert make_admin(local, username="Pirate").status_code == 409                   # le code ne sert qu'une fois
    assert ADMIN_PW not in str(db.local_get(name_key="chef"))
    local.post("/api/logout")
    assert local.get("/api/me").json()["setup"] is False


def test_local_setup_code_guessing_is_limited(local):
    codes = [make_admin(local, code=f"{i:012d}").status_code for i in range(6)]
    assert codes == [403] * 5 + [429]


def test_local_login_and_password_change(local):
    make_admin(local)
    other = TestClient(main.app)
    assert login(other, "chef", "mauvais mot de passe").status_code == 401
    assert login(other, "inconnu", ADMIN_PW).status_code == 401
    assert login(other, " CHEF ", ADMIN_PW).status_code == 200
    change = lambda cur, new: local.put("/api/account/password", json={"current": cur, "new": new}).status_code
    assert change("faux", "nouveau mot de passe") == 403
    assert change(ADMIN_PW, "court") == 400
    assert change(ADMIN_PW, "nouveau mot de passe") == 200
    assert local.get("/api/history").status_code == 200                              # cet appareil reste connecté
    assert other.get("/api/history").status_code == 401                              # les autres non
    assert login(other, "chef", ADMIN_PW).status_code == 401
    assert login(other, "chef", "nouveau mot de passe").status_code == 200


def test_local_user_management(local):
    me = make_admin(local).json()
    r = local.post("/api/admin/users", json={"name": "Alice"})
    alice = r.json()
    assert r.status_code == 201 and len(alice["password"]) >= 16
    assert local.post("/api/admin/users", json={"name": "ALICE"}).status_code == 409
    a, url = TestClient(main.app), "/api/admin/users/" + alice["id"]
    assert login(a, "alice", alice["password"]).status_code == 200
    for call in (lambda: a.get("/api/admin/users"), lambda: a.post("/api/admin/users", json={"name": "x"}),
                 lambda: a.put(url, json={"is_admin": True}), lambda: a.post(url + "/password"), lambda: a.delete(url)):
        assert call().status_code == 403
    listed = local.get("/api/admin/users").json()
    assert [u["name"] for u in listed] == ["Alice", "Chef"] and "password" not in str(listed)
    # impossible de se retrouver sans administrateur
    assert local.delete("/api/admin/users/" + me["id"]).status_code == 409
    assert local.put("/api/admin/users/" + me["id"], json={"is_admin": False}).status_code == 409
    assert local.put(url, json={"is_admin": True}).status_code == 200 and a.get("/api/admin/users").status_code == 200
    assert local.put(url, json={"is_admin": False}).status_code == 200 and a.get("/api/admin/users").status_code == 403
    new = local.post(url + "/password").json()["password"]
    assert a.get("/api/history").status_code == 401 and login(a, "alice", new).status_code == 200
    db.sync_add({"id": "s1", "owner_id": alice["id"], "owner_name": "Alice", "title": "T", "targets": "[]", "active": 1,
                 "next_run": 1, "status": "idle"})
    assert local.delete(url).status_code == 200
    assert a.get("/api/history").status_code == 401 and login(a, "alice", new).status_code == 401
    s = db.sync_get("s1")
    assert (s["owner_name"], s["active"], s["next_run"]) == ("Chef", 0, None)        # en pause, confiée à l'admin
    assert local.delete(url).status_code == 404


def test_account_kinds_do_not_mix(local, monkeypatch):
    from app import auth, config
    me = make_admin(local).json()
    db.upsert_user("abc123", "jelly", True)
    assert [u["name"] for u in local.get("/api/admin/users").json()] == ["Chef"]
    monkeypatch.setattr(config, "JELLYFIN_URL", "http://jf")                          # Jellyfin ajouté ensuite
    assert local.get("/api/me").json() == {"authenticated": False, "auth_enabled": True, "accounts": "jellyfin", "setup": False}
    auth.apply_accounts([_jf_account("abc123", "jelly", admin=True)])
    assert db.get_user(me["id"])["is_admin"]                                         # le compte local est conservé intact
    assert make_admin(local).status_code == 400


def test_password_rescue_command(local, capsys):
    from app import accounts
    make_admin(local)
    assert accounts.main(["personne"]) == 1 and "Chef (admin)" in capsys.readouterr().out
    assert accounts.main(["chef"]) == 0
    new = capsys.readouterr().out.split(" : ")[1].split()[0]
    assert local.get("/api/history").status_code == 401
    assert login(local, "chef", new).status_code == 200


# ---------------------------------------------------------------- fichiers supprimés à la main
def _disk_library(music, monkeypatch, files):
    """files : {chemin relatif: (titre, artiste, album, artiste d'album, durée)} créés sur le disque puis indexés."""
    from app import library, playlists as pl
    tags = {_audio(music, rel): dict(zip(("title", "artist", "album", "albumartist", "duration"), t)) for rel, t in files.items()}
    monkeypatch.setattr(pl, "read_tags", lambda p: tags.get(p) or {})
    # Jellyfin et l'historique affirment tout posséder : ils ne doivent plus compter
    monkeypatch.setitem(library._state, "index", library.build(_lib_items()))
    libindex.scan()
    return library


def _state(lib, r):
    asyncio.run(lib.annotate([r]))
    return (r.get("owned") or {}).get("state")


def test_deleted_track_loses_its_label_at_once(music, monkeypatch):
    lib = _disk_library(music, monkeypatch, {"R/PH/02.flac": ("Creep", "Radiohead", "Pablo Honey", "Radiohead", 238)})
    db.save({"id": "h", "source": "qobuz", "type": "track", "title": "Creep", "artist": "Radiohead", "status": "completed",
             "created": 1, "item_source": "qobuz", "item_id": "1", "duration": 238, "path": "R/PH/02.flac"})
    assert _state(lib, _res()) == "complete"
    os.remove(music / "R/PH/02.flac")
    assert _state(lib, _res()) is None                                               # sans attendre de nouvelle lecture
    _audio(music, "R/PH/02.flac")
    assert _state(lib, _res()) == "complete"


def test_old_history_without_file_does_not_count(music, monkeypatch):
    lib = _disk_library(music, monkeypatch, {})
    row = {"id": "h", "source": "qobuz", "type": "track", "title": "Autre nom", "artist": "X", "status": "completed",
           "created": 1, "item_source": "qobuz", "item_id": "77"}
    db.save(row)
    assert _state(lib, _res(id="77", title="Nom Qobuz", artist="Y")) is None
    # fichier connu mais aux tags différents du résultat : retrouvé grâce à l'historique
    _audio(music, "R/x.flac")
    db.save({**row, "path": "R/x.flac"})
    assert _state(lib, _res(id="77", title="Nom Qobuz", artist="Y")) == "complete"


def test_moved_track_is_still_owned(music, monkeypatch):
    t = ("Creep", "Radiohead", "Pablo Honey", "Radiohead", 238)
    lib = _disk_library(music, monkeypatch, {"A/02.flac": t, "Favoris/02.flac": t})
    os.remove(music / "A/02.flac")
    assert _state(lib, _res()) == "complete"
    assert libindex.find("Creep", "Radiohead", 238)[0] == str(music / "Favoris" / "02.flac")


def test_album_count_follows_files(music, monkeypatch):
    lib = _disk_library(music, monkeypatch, {f"R/OK/{i:02d}.flac": (f"T{i}", "Radiohead", "OK Computer", "Radiohead", 200) for i in range(12)}
                        | {"Z/GH/01.flac": ("T", "Zed", "OK Computer", "", 200)})
    album = lambda: _res(type="album", title="OK Computer", tracks=12, duration=None)
    assert _state(lib, album()) == "complete"
    os.remove(music / "R/OK/00.flac"); os.remove(music / "R/OK/01.flac")
    r = album()
    assert _state(lib, r) == "partial" and (r["owned"]["have"], r["owned"]["total"]) == (10, 12)
    shutil.rmtree(music / "R")
    assert _state(lib, album()) is None


def test_index_stays_searchable_during_scan_and_survives_missing_mount(music, monkeypatch):
    _disk_library(music, monkeypatch, {"a.flac": ("Creep", "Radiohead", "PH", "Radiohead", 238)})
    during = []
    _audio(music, "b.flac")
    libindex.scan(tagger=lambda p: during.append(libindex.find("Creep", "Radiohead", 238)) or {})  # bloquerait sinon
    assert during[0]
    for f in ("a.flac", "b.flac"):
        os.rename(music / f, music.parent / f)
    assert libindex.scan()["removed"] == 0 and libindex.find("Creep", "Radiohead", 238) is None     # montage absent
    os.rename(music.parent / "a.flac", music / "a.flac")
    assert libindex.find("Creep", "Radiohead", 238)


def _job(req, user):
    """Attend la fin complète du travail (note comprise)."""
    async def go():
        j = jobs.submit(req, user, ACCESS)
        await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))
        return j
    return asyncio.run(go())


def test_redownload_after_deletion_and_honest_notes(music, monkeypatch):
    from app import library
    dl, user, plist, paths = _owned_world(music, monkeypatch)
    libindex.scan()
    creep = lambda: {"source": "qobuz", "type": "track", "id": "q-Creep", "title": "Creep", "artist": "Radiohead", "duration": 200}
    assert _state(library, creep()) == "complete"
    os.remove(music / OWNED_REL[3:])
    assert _state(library, creep()) is None
    j = _job(_req([]), user)
    assert j["path"] == "Radiohead/Q/Creep.flac" and j["note"] == "" and dl == [("qobuz", "Creep")]
    assert _state(library, creep()) == "complete"                                    # sans attendre la prochaine lecture
    # qobuz-dl réussit sans rien écrire : fichier déjà là, puis fichier absent
    os.utime(music / "Radiohead/Q/Creep.flac", (1, 1))
    monkeypatch.setattr(jobs.qobuz, "run_download", lambda url, access=None: (True, "ok"))
    monkeypatch.setattr(jobs.playlists, "new_files", lambda since: [])
    j = _job(_req([]), user)
    assert (j["status"], j["note"]) == ("completed", jobs.ALREADY)
    os.remove(music / "Radiohead/Q/Creep.flac")
    j = _job(_req([plist]), user)
    assert j["status"] == "completed" and "aucun nouveau fichier" in j["note"] and "rien ajouté" in j["note"] and paths() == []
    assert db.recent()[0]["path"] is None


def test_album_download_notes(music, monkeypatch):
    _disk_library(music, monkeypatch, {"R/OK/01.flac": ("T1", "Radiohead", "OK Computer", "Radiohead", 200)})
    monkeypatch.setattr(jobs.qobuz, "run_download", lambda url, access=None: (True, "ok"))
    monkeypatch.setattr(jobs.playlists, "new_files", lambda since: [])
    monkeypatch.setattr(jobs.jellyfin, "schedule_refresh", lambda: None)
    user = {"id": "ida", "name": "alice", "is_admin": 0, "use_shared": 1}
    req = {"source": "qobuz", "type": "album", "id": "a1", "title": "OK Computer", "artist": "Radiohead", "playlists": []}
    assert _job(req, user)["note"] == jobs.ALREADY
    assert "aucun nouveau fichier" in _job({**req, "title": "Kid A"}, user)["note"]


def test_sync_downloads_deleted_track_again_from_qobuz(music, monkeypatch):
    dl = _fake_world(music, monkeypatch)
    sid, target = _mk_sync(music)
    asyncio.run(syncer.run(sid, _src("Creep")))
    os.remove(music / "Radiohead/Q/Creep.flac")
    asyncio.run(syncer.run(sid, _src("Creep")))
    assert dl == [("qobuz", "Creep")] * 2 and os.path.exists(music / "Radiohead/Q/Creep.flac")
    lines = [l for l in (music / "_Playlists" / target).read_text().splitlines() if not l.startswith("#")]
    assert lines == ["../Radiohead/Q/Creep.flac"]                                    # même emplacement : pas de doublon
