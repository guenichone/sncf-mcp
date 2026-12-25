"""Téléchargements : délais bornés, nouvelles tentatives, erreurs explicites."""

import asyncio
import random
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from sncf_mcp.errors import SourceError

RETRYABLE = {429, 500, 502, 503, 504}


@dataclass(frozen=True)
class Download:
    content: bytes
    etag: str | None


class Downloader:
    def __init__(self, *, timeout: float = 15.0, attempts: int = 3, backoff: float = 0.5) -> None:
        self._attempts = attempts
        self._backoff = backoff
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5.0)), follow_redirects=True
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get(self, url: str, etag: str | None = None) -> Download | None:
        """Contenu de l'URL, ou None si `etag` est toujours la version en ligne."""
        headers = {"If-None-Match": etag} if etag else {}
        failure = ""
        for attempt in range(1, self._attempts + 1):
            try:
                response = await self._http.get(url, headers=headers)
            except httpx.TimeoutException:
                failure = "délai dépassé"
            except httpx.TransportError:
                failure = "connexion impossible"
            else:
                if response.status_code == 304 and etag:
                    return None
                if response.status_code == 200:
                    return Download(response.content, response.headers.get("ETag"))
                failure = f"code HTTP {response.status_code}"
                if response.status_code not in RETRYABLE:
                    break
            if attempt < self._attempts:
                await asyncio.sleep(self._backoff * 2 ** (attempt - 1) * random.uniform(0.75, 1.25))
        raise SourceError(f"{urlsplit(url).hostname} : {failure}")
