"""MangaDex API v5 client (unauthenticated, rate-limited)."""
import asyncio
import re
import time
from dataclasses import dataclass, field

import httpx

API = "https://api.mangadex.org"
UA = {"User-Agent": "dorobo/0.1"}
ALL_RATINGS = ["safe", "suggestive", "erotica", "pornographic"]


def safe_name(s: str) -> str:
    """Strip characters that break FAT32 (Kindle) or shell paths."""
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", s).strip(" .") or "untitled"


LANG_NAMES = {
    "en": "English", "vi": "Vietnamese", "es": "Spanish", "es-la": "Spanish (Latin America)", "fr": "French",
    "pt-br": "Portuguese (Brazil)", "pt": "Portuguese", "it": "Italian", "de": "German", "ru": "Russian",
    "uk": "Ukrainian", "pl": "Polish", "tr": "Turkish", "id": "Indonesian", "th": "Thai", "ar": "Arabic",
    "fa": "Persian", "he": "Hebrew", "hi": "Hindi", "ja": "Japanese", "ko": "Korean", "zh": "Chinese",
    "zh-hk": "Chinese (Traditional)", "ms": "Malay", "tl": "Filipino", "hu": "Hungarian", "cs": "Czech",
    "ro": "Romanian", "el": "Greek", "sr": "Serbian", "nl": "Dutch", "sv": "Swedish", "ne": "Nepali",
    "ta": "Tamil", "bn": "Bengali", "my": "Burmese", "ca": "Catalan", "bg": "Bulgarian", "lt": "Lithuanian",
}


def lang_name(code: str) -> str:
    return LANG_NAMES.get(code, code)


def folder_name(title: str, lang: str) -> str:
    """Cache + Kindle folder for a series in a language. English keeps the plain title (existing folders stay put);
    other languages get a suffix so an English and a Vietnamese 'Ch 001.cbz' never overwrite each other."""
    return title if lang == "en" else f"{title} ({lang})"


def pick_title(titles: dict, alt: list[dict]) -> str:
    if "en" in titles:
        return titles["en"]
    for a in alt:
        if "en" in a:
            return a["en"]
    return next(iter(titles.values()), "untitled")


@dataclass
class Manga:
    id: str
    title: str
    year: int | None
    status: str
    cover: str = ""  # 256px thumbnail URL
    description: str = ""
    tags: list[str] = field(default_factory=list)
    langs: list[str] = field(default_factory=list)  # MangaDex's list; can be stale, so the picker counts chapters


def first_paragraph(desc: dict) -> str:
    text = desc.get("en") or next(iter(desc.values()), "")
    return re.split(r"\n\s*\n|\n---", text.strip(), maxsplit=1)[0].strip()


@dataclass
class Chapter:
    id: str
    number: str | None
    title: str
    group: str
    pages: int
    external: bool
    lang: str = "en"
    tag: str = ""  # set by merge_languages when this chapter isn't in the series' main language

    @property
    def label(self) -> str:
        return f"Ch {self.number}" if self.number else "Oneshot"

    @property
    def filename(self) -> str:
        """'Ch 001.cbz'; a chapter filled in from another language is 'Ch 113 [en].cbz' (still sorts in order)."""
        t = f" [{self.tag}]" if self.tag else ""
        if not self.number:
            return f"Oneshot{t}.cbz"
        whole, dot, frac = self.number.partition(".")
        whole = whole.zfill(3) if whole.isdigit() else safe_name(whole)
        return f"Ch {whole}{dot}{safe_name(frac) if frac else ''}{t}.cbz"


def _chapter_key(c: Chapter) -> tuple:
    try:
        return (0, float(c.number))
    except (TypeError, ValueError):
        return (1, 0.0)  # oneshots / odd numbers last


def merge_languages(by_lang: dict[str, list[Chapter]], order: list[str]) -> tuple[list[Chapter], str | None]:
    """One chapter per number across languages: the first language in `order` with a readable version wins
    (an external-only version only if no language has a readable one). Returns (chapters, main language),
    where the main language is the first in `order` that has any chapters; others are tagged."""
    main = next((code for code in order if by_lang.get(code)), None)
    best: dict[str | None, Chapter] = {}
    for code in order:
        for c in by_lang.get(code, []):
            cur = best.get(c.number)
            if cur is None or (cur.external and not c.external):
                best[c.number] = c
    out = sorted(best.values(), key=_chapter_key)
    for c in out:
        c.tag = "" if c.lang == main else c.lang
    return out, main


COVER_LOCALES = {"ja": 0, "en": 1}  # original art first, then English, then anything


def pick_first_cover(covers: list[dict]) -> str | None:
    """fileName of the earliest volume's cover from a /cover list sorted by volume."""
    # ponytail: only sees the page it's given (limit 10); fine unless a series has 10+ volume-less covers
    numbered = [c for c in covers if c["attributes"]["volume"]] or covers
    if not numbered:
        return None
    vol = numbered[0]["attributes"]["volume"]
    same = [c for c in numbered if c["attributes"]["volume"] == vol]
    return min(same, key=lambda c: COVER_LOCALES.get(c["attributes"]["locale"], 9))["attributes"]["fileName"]


def dedupe(chapters: list[Chapter]) -> list[Chapter]:
    """One chapter per number: first readable group wins, external only as fallback."""
    # ponytail: all oneshots share number None, so only one survives; key on id if that matters
    best: dict[str | None, Chapter] = {}
    for c in chapters:
        cur = best.get(c.number)
        if cur is None or (cur.external and not c.external):
            best[c.number] = c
    return sorted(best.values(), key=lambda c: c.number is None)  # stable: oneshots last


def _retry_after(r: httpx.Response, attempt: int) -> float:
    if v := r.headers.get("X-RateLimit-Retry-After"):
        return max(1.0, float(v) - time.time())
    if (v := r.headers.get("Retry-After", "")).isdigit():
        return float(v)
    return 2.0**attempt


class Client:
    def __init__(self):
        self.http = httpx.AsyncClient(headers=UA, timeout=30, follow_redirects=True)
        self._next = {"api": 0.0, "home": 0.0}
        self._lock = asyncio.Lock()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.http.aclose()

    async def _wait(self, kind: str, gap: float):
        async with self._lock:
            now = time.monotonic()
            at = max(now, self._next[kind])
            self._next[kind] = at + gap
        await asyncio.sleep(at - now)

    async def _get(self, url: str, params=None, *, api=True, home=False) -> httpx.Response:
        for attempt in range(6):
            if home:
                await self._wait("home", 1.6)  # at-home: ~40/min
            if api:
                await self._wait("api", 0.25)  # global: ~5/s
            try:
                r = await self.http.get(url, params=params)
            except httpx.TransportError:
                if attempt == 5:
                    raise
                await asyncio.sleep(2.0**attempt)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                if attempt == 5:
                    r.raise_for_status()
                await asyncio.sleep(_retry_after(r, attempt))
                continue
            r.raise_for_status()
            return r
        raise AssertionError("unreachable")

    async def search(self, q: str = "", sort: str = "relevance", langs: list[str] = ("en",)) -> list[Manga]:
        """Search by title, or browse when `q` is empty. `sort` is a MangaDex order key (see app.SORTS).
        `langs`: only series with chapters in ANY of these languages."""
        if sort == "relevance" and not q:
            sort = "followedCount"  # nothing to be relevant to: browse what's popular
        params = {
            "limit": 40, f"order[{sort}]": "desc",
            "contentRating[]": ["safe", "suggestive"], "includes[]": ["cover_art"],
            "availableTranslatedLanguage[]": list(langs), "hasAvailableChapters": "true",
        }
        if q:
            params["title"] = q
        r = await self._get(f"{API}/manga", params)
        out = []
        for m in r.json()["data"]:
            a = m["attributes"]
            cover = next((f"https://uploads.mangadex.org/covers/{m['id']}/{rel['attributes']['fileName']}.256.jpg"
                          for rel in m["relationships"] if rel["type"] == "cover_art" and "attributes" in rel), "")
            tags = [t["attributes"]["name"].get("en", "") for t in a.get("tags", [])]
            out.append(Manga(m["id"], pick_title(a["title"], a["altTitles"]), a.get("year"), a.get("status") or "",
                             cover, first_paragraph(a.get("description") or {}), [t for t in tags if t],
                             a.get("availableTranslatedLanguages") or []))
        return out

    async def chapter_count(self, manga_id: str, lang: str) -> int:
        """Distinct chapter numbers in one language. Must be asked per language: an unfiltered feed can be empty."""
        vols = (await self._get(f"{API}/manga/{manga_id}/aggregate", {"translatedLanguage[]": [lang]})).json()
        vols = vols.get("volumes") or {}
        return sum(len(v["chapters"]) for v in vols.values()) if isinstance(vols, dict) else 0

    async def chapters(self, manga_id: str, lang: str = "en") -> list[Chapter]:
        out, offset = [], 0
        while True:
            d = (await self._get(f"{API}/manga/{manga_id}/feed", {
                "translatedLanguage[]": [lang], "order[chapter]": "asc", "limit": 500, "offset": offset,
                "includes[]": ["scanlation_group"], "contentRating[]": ALL_RATINGS,
            })).json()
            for c in d["data"]:
                a = c["attributes"]
                group = next((r["attributes"]["name"] for r in c["relationships"]
                              if r["type"] == "scanlation_group" and "attributes" in r), "no group")
                out.append(Chapter(c["id"], a["chapter"], a["title"] or "", group, a["pages"],
                                   bool(a["externalUrl"]) or a["pages"] == 0, a.get("translatedLanguage") or lang))
            offset += 500
            if offset >= d["total"]:
                return dedupe(out)

    async def first_volume_cover(self, manga_id: str) -> str | None:
        """512px URL of the volume 1 cover (or earliest volume), None if the series has no volume covers."""
        d = (await self._get(f"{API}/cover", {"manga[]": [manga_id], "order[volume]": "asc", "limit": 10})).json()
        name = pick_first_cover(d["data"])
        return f"https://uploads.mangadex.org/covers/{manga_id}/{name}.512.jpg" if name else None

    async def page_urls(self, chapter_id: str) -> list[str]:
        d = (await self._get(f"{API}/at-home/server/{chapter_id}", home=True)).json()
        base = f"{d['baseUrl']}/data/{d['chapter']['hash']}"
        return [f"{base}/{f}" for f in d["chapter"]["data"]]

    async def get_bytes(self, url: str) -> bytes:
        return (await self._get(url, api=False)).content  # MD@Home nodes aren't API-rate-limited
