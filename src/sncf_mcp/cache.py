"""Fichier distant gardé en mémoire et sur disque, relu seulement quand il change."""

import asyncio
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from sncf_mcp.download import Downloader
from sncf_mcp.errors import SourceError

RETRY_AFTER_FAILURE = 300.0


class CachedSource[T]:
    def __init__(
        self,
        downloader: Downloader,
        url: str,
        path: Path,
        parse: Callable[[bytes], T],
        *,
        label: str,
        check_every: float,
        describe: Callable[[T], str] = lambda _: "dernière copie",
    ) -> None:
        self._downloader = downloader
        self._url = url
        self._path = path
        self._etag_file = path.with_suffix(".etag")
        self._parse = parse
        self._label = label
        self._check_every = check_every
        self._describe = describe
        self._value: T | None = None
        self._etag: str | None = None
        self._next_check = 0.0
        self._problem: str | None = None
        self._lock = asyncio.Lock()

    async def get(self) -> tuple[T, str | None]:
        """La donnée, et un avertissement si sa mise à jour a échoué."""
        async with self._lock:
            if self._value is None:
                await self._load_from_disk()
            if self._value is None or time.monotonic() >= self._next_check:
                await self._refresh()
            assert self._value is not None
            return self._value, self._problem

    async def _load_from_disk(self) -> None:
        try:
            self._value = await asyncio.to_thread(lambda: self._parse(self._path.read_bytes()))
            self._etag = self._etag_file.read_text() or None
        except (OSError, SourceError):
            self._etag = None

    async def _refresh(self) -> None:
        try:
            found = await self._downloader.get(self._url, self._etag if self._value else None)
            if found is not None:
                self._value = await asyncio.to_thread(self._parse, found.content)
                self._etag = found.etag
                await asyncio.to_thread(self._save, found.content, found.etag or "")
        except SourceError as error:
            if self._value is None:
                raise SourceError(f"{self._label} indisponibles : {error}. Réessayez.") from error
            self._problem = (
                f"Mise à jour impossible ({self._label}, {error}) : "
                f"{self._describe(self._value)} utilisée."
            )
            self._next_check = time.monotonic() + RETRY_AFTER_FAILURE
        else:
            self._problem = None
            self._next_check = time.monotonic() + self._check_every

    def _save(self, content: bytes, etag: str) -> None:
        """Écriture atomique : une coupure ne laisse jamais un fichier à moitié écrit."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # L'etag est vidé d'abord : au pire, on retélécharge pour rien.
            _replace(self._etag_file, b"")
            _replace(self._path, content)
            _replace(self._etag_file, etag.encode())
        except OSError:
            pass  # Le cache disque est un confort : la mémoire suffit.


def _replace(path: Path, content: bytes) -> None:
    handle, name = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(handle, "wb") as file:
        file.write(content)
    Path(name).replace(path)
