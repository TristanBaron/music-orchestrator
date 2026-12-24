"""Protections HTTP communes à toutes les routes (l'application peut être publiée derrière un reverse proxy)."""
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse

from . import config

MAX_BODY = 64 * 1024  # octets : aucune requête légitime n'en approche

# Scripts : uniquement app.js. Styles, polices et images en https : thème Jellyfin (@import) et pochettes.
CSP = ("default-src 'self'; script-src 'self'; connect-src 'self'; object-src 'none'; form-action 'self'; "
       "style-src 'self' 'unsafe-inline' https:; font-src https: data:; img-src 'self' https: http: data:; "
       "media-src https:; frame-src https://www.youtube-nocookie.com")


def _csp() -> str:
    # Sites autorisés à afficher la page dans une iframe (Jellyfin). Vide = pas de restriction.
    return CSP + (f"; frame-ancestors 'self' {config.FRAME_ANCESTORS}" if config.FRAME_ANCESTORS else "")


def _same_site(request: Request) -> bool:
    """Requête émise par notre page ? En HTTPS le navigateur le dit lui-même (Sec-Fetch-Site), quel que soit le proxy.
    Sinon (HTTP sur le réseau local), on compare Origin et Host, sans le port que certains proxys retirent."""
    site = request.headers.get("sec-fetch-site")
    if site:
        return site in ("same-origin", "none")
    origin = request.headers.get("origin")
    if origin is None:
        return True  # pas un navigateur (ou très ancien) : le cookie SameSite reste la protection
    return urlsplit(origin).hostname == request.url.hostname


def _refuse(request: Request) -> JSONResponse | None:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    if not _same_site(request):
        return JSONResponse({"detail": "Requête refusée : origine inconnue"}, 403)
    size = request.headers.get("content-length")
    if "transfer-encoding" in request.headers or (size and (not size.isdigit() or int(size) > MAX_BODY)):
        return JSONResponse({"detail": "Requête trop volumineuse"}, 413)
    return None


async def middleware(request: Request, call_next):
    response = _refuse(request) or await call_next(request)
    response.headers["Content-Security-Policy"] = _csp()
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response
