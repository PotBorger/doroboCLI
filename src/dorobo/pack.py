"""Download a chapter, convert pages for e-ink, zip as CBZ in the local cache."""
import asyncio
import io
import zipfile
from pathlib import Path
from typing import Callable

from PIL import Image

from .api import Chapter, Client, Manga, safe_name

CACHE = Path.home() / ".cache" / "dorobo"
SCREEN = (1072, 1448)  # Kindle Paperwhite
COVER = ".cover.jpg"  # folder-cover filename read by KOReader folder-cover patches


def convert(data: bytes) -> bytes:
    im = Image.open(io.BytesIO(data)).convert("L")
    # ponytail: double-page spreads shrink to 1072 wide; rotate landscape pages if that bites
    im.thumbnail(SCREEN, Image.LANCZOS)  # keeps aspect, never upscales
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80, optimize=True)
    return buf.getvalue()


def chapter_path(manga_title: str, ch: Chapter) -> Path:
    return CACHE / safe_name(manga_title) / ch.filename


def cached(manga_title: str, ch: Chapter) -> bool:
    return chapter_path(manga_title, ch).exists()


async def save_cover(client: Client, manga: Manga, folder: str | None = None) -> Path | None:
    """Volume 1 cover (else the main cover) as an e-ink-ready `.cover.jpg` in the series cache folder.
    `folder`: the series' per-language folder name (see api.folder_name); defaults to the plain title."""
    dest = CACHE / safe_name(folder or manga.title) / COVER
    if dest.exists():
        return dest
    url = await client.first_volume_cover(manga.id) or manga.cover.replace(".256.jpg", ".512.jpg")
    if not url:
        return None
    data = await client.get_bytes(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    part.write_bytes(await asyncio.to_thread(convert, data))
    part.replace(dest)
    return dest


async def download_chapter(client: Client, manga_title: str, ch: Chapter,
                           on_page: Callable[[int, int], None]) -> Path:
    dest = chapter_path(manga_title, ch)
    if dest.exists():
        return dest
    urls = await client.page_urls(ch.id)
    sem, done = asyncio.Semaphore(4), 0

    async def one(url: str) -> bytes:
        nonlocal done
        async with sem:
            img = await asyncio.to_thread(convert, await client.get_bytes(url))
        done += 1
        on_page(done, len(urls))
        return img

    pages = await asyncio.gather(*(one(u) for u in urls))
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED) as z:  # JPEGs don't compress further
        for i, img in enumerate(pages, 1):
            z.writestr(f"{i:03}.jpg", img)
    part.replace(dest)  # only complete files get the real name
    return dest
