import asyncio
import io
import os
import zipfile

import pytest
from PIL import Image

from dorobo import kindle, pack
from dorobo.api import (Chapter, Manga, dedupe, first_paragraph, folder_name, lang_name, merge_languages,
                        pick_first_cover, pick_title, safe_name)
from dorobo.app import in_ranges


def ch(num, external=False, cid=None):
    return Chapter(cid or f"{num}-{external}", num, "", "g", 0 if external else 20, external)


def test_filenames():
    assert ch("1").filename == "Ch 001.cbz"
    assert ch("10.5").filename == "Ch 010.5.cbz"
    assert ch("120").filename == "Ch 120.cbz"
    assert ch(None).filename == "Oneshot.cbz"
    assert ch(None).label == "Oneshot" and ch("3").label == "Ch 3"


def test_safe_name():
    s = safe_name('Re:Zero / "x"?')
    assert not set('/:"?') & set(s) and s


def test_pick_title():
    assert pick_title({"ja-ro": "Chainsaw Man"}, [{"uk": "x"}]) == "Chainsaw Man"
    assert pick_title({"ja": "チェンソーマン"}, [{"en": "Chainsaw Man"}]) == "Chainsaw Man"


def test_first_paragraph():
    assert first_paragraph({"en": "Denji is broke.\n\n---\n**Links:** x"}) == "Denji is broke."
    assert first_paragraph({"fr": "Bonjour.\n---\nx"}) == "Bonjour."
    assert first_paragraph({}) == ""


def test_dedupe_prefers_readable():
    ext1, read1, ext2 = ch("1", True), ch("1"), ch("2", True)
    assert dedupe([ext1, read1, ext2]) == [read1, ext2]
    one = ch(None)
    assert dedupe([one, ch("1")])[-1] is one  # oneshot sorts last


def test_ranges():
    assert in_ranges("5", "1-10") and in_ranges("10.5", "10-11") and in_ranges("7", "1-3,7")
    assert not in_ranges("11", "1-10") and not in_ranges(None, "1-10")


def test_convert():
    for size, expect_max in [((2000, 3000), (1072, 1448)), ((500, 500), (500, 500))]:
        buf = io.BytesIO()
        Image.new("RGB", size, "red").save(buf, "PNG")
        out = Image.open(io.BytesIO(pack.convert(buf.getvalue())))
        assert out.format == "JPEG" and out.mode == "L"
        assert out.width <= expect_max[0] and out.height <= expect_max[1]
    assert out.size == (500, 500)


def test_probe(monkeypatch):
    async def run():
        async def serve(greeting):
            async def handle(_, w):
                w.write(greeting)
                await w.drain()
                w.close()
            srv = await asyncio.start_server(handle, "127.0.0.1", 0)
            return srv, srv.sockets[0].getsockname()[1]

        ssh, port = await serve(b"SSH-2.0-dropbear_2022.83\r\n")
        monkeypatch.setattr(kindle, "PORT", port)
        assert await kindle.probe("127.0.0.1")
        ssh.close()
        await ssh.wait_closed()
        assert not await kindle.probe("127.0.0.1", timeout=0.5)  # nothing listening

        http, port = await serve(b"HTTP/1.1 400 Bad Request\r\n")
        monkeypatch.setattr(kindle, "PORT", port)
        assert not await kindle.probe("127.0.0.1")  # listening, but not SSH
        http.close()

    asyncio.run(run())


def test_send_stream(tmp_path, monkeypatch):
    src = tmp_path / "cache"
    src.mkdir()
    files = []
    for name, size in [("Ch 001.cbz", 600_000), ("Ch 002.cbz", 300_000), (".cover.jpg", 100_000)]:
        (f := src / name).write_bytes(os.urandom(size))
        files.append(f)
    monkeypatch.setattr(kindle, "REMOTE", str(tmp_path / "kindle"))
    monkeypatch.setattr(kindle, "SSH", ["sh", "-c", 'eval "$2"', "sh"])  # run the Kindle-side command locally
    seen = []
    asyncio.run(kindle.send("x", "Some: Title", files, lambda s, t: seen.append((s, t))))
    dest = tmp_path / "kindle" / "Some Title"
    # dotfile cover moved too, and no .incoming left behind
    assert sorted(p.name for p in dest.iterdir()) == [".cover.jpg", "Ch 001.cbz", "Ch 002.cbz"]
    assert all((dest / f.name).read_bytes() == f.read_bytes() for f in files)
    assert len(seen) >= 3 and seen[-1] == (1_000_000, 1_000_000)
    assert all(s <= t for s, t in seen)

    monkeypatch.setattr(kindle, "SSH", ["sh", "-c", "echo 'Connection reset' >&2; exit 255", "sh"])
    with pytest.raises(kindle.KindleError, match="Connection reset"):
        asyncio.run(kindle.send("x", "T", files))


def test_save_cover(tmp_path, monkeypatch):
    monkeypatch.setattr(pack, "CACHE", tmp_path)
    buf = io.BytesIO()
    Image.new("RGB", (512, 800), "blue").save(buf, "PNG")

    class FakeClient:
        def __init__(self, vol1):
            self.vol1, self.urls = vol1, []

        async def first_volume_cover(self, manga_id):
            return self.vol1

        async def get_bytes(self, url):
            self.urls.append(url)
            return buf.getvalue()

    c = FakeClient("https://uploads.mangadex.org/covers/id/v1.jpg.512.jpg")
    m = Manga("id", "Re:Zero", 2014, "ongoing", cover="https://uploads.mangadex.org/covers/id/main.jpg.256.jpg")
    p = asyncio.run(pack.save_cover(c, m))
    assert p == tmp_path / "ReZero" / ".cover.jpg" and Image.open(p).mode == "L"
    assert c.urls == ["https://uploads.mangadex.org/covers/id/v1.jpg.512.jpg"]  # volume 1 preferred
    asyncio.run(pack.save_cover(c, m))
    assert len(c.urls) == 1  # cached, not fetched again

    c = FakeClient(None)  # no volume covers: fall back to the main cover
    asyncio.run(pack.save_cover(c, Manga("id3", "Oneshot Only", None, "", cover=m.cover)))
    assert c.urls == ["https://uploads.mangadex.org/covers/id/main.jpg.512.jpg"]
    assert asyncio.run(pack.save_cover(c, Manga("id2", "No Cover", None, ""))) is None


def test_pick_first_cover():
    cov = lambda vol, loc, name: {"attributes": {"volume": vol, "locale": loc, "fileName": name}}
    assert pick_first_cover([cov("1", "en", "en1"), cov("1", "ja", "ja1"), cov("2", "ja", "ja2")]) == "ja1"
    assert pick_first_cover([cov("1", "kk", "kk1"), cov("1", "en", "en1")]) == "en1"
    assert pick_first_cover([cov(None, "ja", "x"), cov("1", "fr", "fr1")]) == "fr1"  # numbered beats volume-less
    assert pick_first_cover([cov(None, "ja", "only")]) == "only"
    assert pick_first_cover([]) is None


def test_check_explains_ssh_errors(monkeypatch):
    def fail_with(stderr):
        monkeypatch.setattr(kindle, "SSH", ["sh", "-c", f"printf '{stderr}' >&2; exit 255", "sh"])
        with pytest.raises(kindle.KindleError) as e:
            asyncio.run(kindle.check("192.168.1.40"))
        return str(e.value)

    msg = fail_with("root@192.168.1.40: Permission denied (publickey).\\n")
    assert "rejected your SSH key" in msg and "authorized_keys" in msg and "alias" in msg
    assert "awake" not in msg  # reached it: don't send people to wake the Kindle

    msg = fail_with("ssh: connect to host 192.168.1.40 port 2222: No route to host\\n")
    assert "Can't reach" in msg and "No route to host" in msg and "awake" in msg

    msg = fail_with("@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\\nHost key verification failed.\\n")
    assert "ssh-keygen -R '[192.168.1.40]:2222'" in msg


def test_retryable_only_when_waiting_helps(monkeypatch):
    def err(stderr):
        monkeypatch.setattr(kindle, "SSH", ["sh", "-c", f"printf '{stderr}' >&2; exit 255", "sh"])
        with pytest.raises(kindle.KindleError) as e:
            asyncio.run(kindle.check("192.168.1.40"))
        return e.value

    assert err("ssh: connect to host x port 2222: No route to host\\n").retryable  # asleep: resume later
    assert err("ssh: connect to host x port 2222: Operation timed out\\n").retryable
    assert not err("root@x: Permission denied (publickey).\\n").retryable  # waiting won't fix a key
    assert not err("Host key verification failed.\\n").retryable


def test_merge_languages_fills_gaps_in_order():
    def chs(lang, *nums, external=()):
        return [Chapter(f"{lang}{n}", n, "", "g", 0 if n in external else 20, n in external, lang) for n in nums]

    by_lang = {"en": chs("en", "1", "2", "10.5", "114", "5"),
               "vi": chs("vi", "114", "115", "5", "10", external=("5",)),
               "es": chs("es", "3", "11", None)}
    out, main = merge_languages(by_lang, ["vi", "en", "es"])
    assert main == "vi"  # first chosen language that has chapters
    assert [(c.number, c.lang) for c in out] == [
        ("1", "en"), ("2", "en"), ("3", "es"), ("5", "en"),  # vi's Ch 5 is external-only: readable en wins
        ("10", "vi"), ("10.5", "en"), ("11", "es"), ("114", "vi"), ("115", "vi"), (None, "es")]  # oneshot last
    files = {c.number: c.filename for c in out}
    assert files["114"] == "Ch 114.cbz" and files["1"] == "Ch 001 [en].cbz" and files["10.5"] == "Ch 010.5 [en].cbz"
    assert files[None] == "Oneshot [es].cbz"
    assert sorted(files.values())[:3] == ["Ch 001 [en].cbz", "Ch 002 [en].cbz", "Ch 003 [es].cbz"]  # reading order

    out, main = merge_languages({"en": [], "vi": chs("vi", "1")}, ["en", "vi"])
    assert main == "vi" and out[0].filename == "Ch 001.cbz"  # empty first choice: vi becomes the folder's language
    assert merge_languages({}, ["en"]) == ([], None)


def test_language_folders_and_names():
    assert folder_name("One-Punch Man", "en") == "One-Punch Man"  # existing English folders keep their name
    assert folder_name("One-Punch Man", "vi") == "One-Punch Man (vi)"
    assert safe_name(folder_name("Re:Zero", "pt-br")) == "ReZero (pt-br)"
    assert lang_name("vi") == "Vietnamese" and lang_name("xx") == "xx"


def test_language_config_keeps_other_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(kindle, "CONFIG", tmp_path / "config.toml")
    assert kindle.load_languages() == ["en"]  # default
    kindle.save_host("kindle")
    kindle.save_languages(["vi", "en"])
    assert kindle.load_languages() == ["vi", "en"] and kindle.load_host() == "kindle"  # neither overwrote the other
    kindle.CONFIG.write_text('languages = "vi"\n')  # hand-edited wrong type: fall back, don't crash
    assert kindle.load_languages() == ["en"]
    kindle.CONFIG.write_text("not = [valid toml")
    assert kindle.load_languages() == ["en"] and kindle.load_host() is None


def test_part_file_not_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(pack, "CACHE", tmp_path)
    c = ch("1")
    p = pack.chapter_path("T", c)
    p.parent.mkdir(parents=True)
    p.with_name(p.name + ".part").write_bytes(b"x")
    assert not pack.cached("T", c)
    with zipfile.ZipFile(p, "w"):
        pass
    assert pack.cached("T", c)
