import asyncio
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
    monkeypatch.setattr(main, "_jellyfin_users", jf_users)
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
    assert seen["cmd"][:4] == ["python", "-m", "qobuz_dl", "dl"] and seen["env"] == {}


# ---------------- Playlists ----------------
import os
import shutil
import subprocess
import time


@pytest.fixture
def music(tmp_path, monkeypatch):
    from app import config, db
    root = tmp_path / "musics"
    (root / "_Playlists").mkdir(parents=True)
    monkeypatch.setattr(config, "MUSIC_DIR", str(root))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    db.init()
    yield root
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
