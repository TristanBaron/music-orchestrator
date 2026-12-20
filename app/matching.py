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
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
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


def artist_score(a: str, b: str) -> float:
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb or na in nb or nb in na:
        return 1.0
    ta, tb = set(na.split()), set(nb.split())
    overlap = len(ta & tb) / max(1, min(len(ta), len(tb)))
    return max(_ratio(na, nb), overlap)


def score(a: dict, b: dict) -> float:
    """Score 0..1 entre deux résultats du même type (title, artist, duration optionnelle)."""
    title = _ratio(core_title(a["title"]), core_title(b["title"]))
    art = artist_score(a.get("artist", ""), b.get("artist", ""))
    s = 0.6 * title + 0.4 * art
    if variants(a["title"]) != variants(b["title"]):
        s -= 0.4
    da, db = a.get("duration"), b.get("duration")
    if a.get("type") == "track" and da and db and abs(da - db) > 6:
        s -= 0.3
    return max(0.0, min(1.0, s))
