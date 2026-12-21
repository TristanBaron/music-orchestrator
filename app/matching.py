"""Décide si un résultat YouTube Music correspond à un résultat Qobuz."""
import re
import unicodedata
from difflib import SequenceMatcher

# Mots qui changent la nature de l'enregistrement : s'ils sont présents d'un seul côté, ce n'est pas le même titre.
_VARIANT_WORDS = {"live", "remix", "acoustic", "instrumental", "demo", "karaoke", "cover", "radio edit", "sped up", "slowed"}
_BRACKETS = re.compile(r"[\(\[\{].*?[\)\]\}]")
_FEAT = re.compile(r"\b(feat\.?|ft\.?|featuring|with)\b.*$")


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def normalize(s: str) -> str:
    s = _strip_accents(s or "").lower().replace("&", " and ")
    s = re.sub(r"[\W_]+", " ", s)  # garde toutes les lettres (japonais, cyrillique…), pas seulement a-z
    return re.sub(r"\s+", " ", s).strip()


def core_title(title: str) -> str:
    """Titre sans (Remastered 2011), (feat. X), etc."""
    t = _BRACKETS.sub(" ", title or "").lower()
    return normalize(_FEAT.sub("", t))


def variants(title: str) -> set[str]:
    low = normalize(title)
    return {w for w in _VARIANT_WORDS if re.search(rf"\b{re.escape(w)}\b", low)}


def _ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


_SPLIT = re.compile(r"\s*(?:,|&|/|;|\band\b|\bfeat\.?|\bft\.?|\bfeaturing\b|\bwith\b)\s*", re.I)


def names(artists: str) -> set[str]:
    """Noms d'artistes normalisés d'une liste « A, B & C »."""
    return {n for n in (normalize(p) for p in _SPLIT.split(artists or "")) if n}


def artist_score(a: str, b: str) -> float:
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    # Même liste d'artistes, ou au moins un artiste en commun (« Daft Punk » / « Daft Punk, Pharrell »).
    if na == nb or names(a) & names(b):
        return 1.0
    ta, tb = set(na.split()), set(nb.split())
    return max(_ratio(na, nb), len(ta & tb) / max(len(ta), len(tb)))


def score(a: dict, b: dict) -> float:
    """Score 0..1 entre deux résultats du même type (title, artist, duration optionnelle)."""
    title = _ratio(core_title(a["title"]), core_title(b["title"]))
    art = artist_score(a.get("artist", ""), b.get("artist", ""))
    s = 0.6 * title + 0.4 * art
    if art < 0.7:  # un autre artiste (reprise, hommage…) : même titre ne suffit pas
        s -= 0.25
    if variants(a["title"]) != variants(b["title"]):
        s -= 0.4
    da, db = a.get("duration"), b.get("duration")
    if a.get("type") == "track" and da and db and abs(da - db) > 6:
        s -= 0.3
    return max(0.0, min(1.0, s))


def strip_brackets(title: str) -> str:
    """Titre sans (Remastered 2011), [Live], etc., accents et ponctuation conservés."""
    return re.sub(r"\s+", " ", _BRACKETS.sub(" ", title or "")).strip()