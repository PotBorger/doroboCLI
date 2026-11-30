"""Talk to KOReader's SSH server on the Kindle using the system ssh + tar."""
import asyncio
import contextlib
import json
import shlex
import subprocess
import tarfile
import tomllib
from pathlib import Path
from typing import Callable

from .api import safe_name

CONFIG = Path.home() / ".config" / "dorobo" / "config.toml"
REMOTE = "/mnt/us/documents/manga"
PORT = 2222  # KOReader's SSH server
SSH = ["ssh", "-p", str(PORT), "-o", "ConnectTimeout=5", "-o", "BatchMode=yes",
       "-o", "StrictHostKeyChecking=accept-new"]


class KindleError(Exception):
    def __init__(self, msg: str, retryable: bool = True):
        super().__init__(msg)
        self.retryable = retryable  # False when waiting won't help (key rejected, fingerprint changed)


def _needs_user(err: str) -> bool:
    return any(s in err for s in ("Permission denied", "Host key verification failed", "IDENTIFICATION HAS CHANGED"))


def resolve(host: str) -> tuple[str, int]:
    """Real address and port for `host`, honoring ~/.ssh/config aliases. `ssh -G` only prints config, never connects."""
    try:
        out = subprocess.run(["ssh", "-G", "-p", str(PORT), host],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return host, PORT
    cfg = dict(line.split(" ", 1) for line in out.splitlines() if " " in line)
    return cfg.get("hostname", host), int(cfg.get("port", PORT))


async def probe(host: str, timeout: float = 2.0) -> bool:
    """Cheap liveness check: is an SSH server answering on the KOReader port? Never logs in."""
    addr, port = await asyncio.to_thread(resolve, host)  # so an alias like "kindle" works too
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(addr, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        return (await asyncio.wait_for(reader.readline(), timeout)).startswith(b"SSH-")
    except (OSError, asyncio.TimeoutError):
        return False
    finally:
        writer.close()


def load_config() -> dict:
    try:
        return tomllib.loads(CONFIG.read_text())
    except (FileNotFoundError, tomllib.TOMLDecodeError):
        return {}


def save_config(**changes):
    """Merge `changes` into the config file. Values are strings or lists of strings (JSON == TOML for those)."""
    cfg = {**load_config(), **changes}
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text("".join(f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in cfg.items()))


def load_host() -> str | None:
    return load_config().get("kindle_host")


def save_host(host: str):
    save_config(kindle_host=host)


def load_languages() -> list[str]:
    """Preferred chapter languages, most preferred first. MangaDex codes like "en", "vi", "pt-br"."""
    langs = load_config().get("languages")
    langs = [x for x in langs if isinstance(x, str) and x] if isinstance(langs, list) else []
    return langs or ["en"]


def save_languages(langs: list[str]):
    save_config(languages=langs)


def remote_dir(manga_title: str) -> str:
    return f"{REMOTE}/{safe_name(manga_title)}"


async def _ssh(host: str, cmd: str) -> tuple[int, str, str]:
    p = await asyncio.create_subprocess_exec(*SSH, f"root@{host}", cmd,
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = await p.communicate()
    return p.returncode, out.decode(errors="replace"), err.decode(errors="replace")


def explain(host: str, err: str) -> str:
    """Turn ssh's stderr into what the user should actually do. Reached-but-refused is not 'is it awake?'."""
    # Headline first, then one "what to do" line each: the UI shows these in narrow panels.
    last = err.strip().splitlines()[-1] if err.strip() else "no response"
    reason = last.rsplit(": ", 1)[-1].rstrip(".")  # "ssh: connect to host … port 2222: No route to host" → the cause
    if "Permission denied" in err:
        return (f"The Kindle at {host} answered but rejected your SSH key.\n"
                "• Put your public key in koreader/settings/SSH/authorized_keys.\n"
                "• Using a separate key with a Host alias in ~/.ssh/config? Enter the alias as the Kindle "
                "address (press k), or add this IP to that Host line. ssh only uses an alias's key "
                "when you connect by its name.")
    if "Host key verification failed" in err or "IDENTIFICATION HAS CHANGED" in err:
        addr, port = resolve(host)
        return ("The Kindle's SSH fingerprint changed (KOReader reinstalled or reset?).\n"
                f"• If you trust it, run  ssh-keygen -R '[{addr}]:{port}'  and try again.")
    return (f"Can't reach the Kindle at {host}: {reason}.\n"
            "• Is KOReader open with Tools › SSH server on, and the Kindle awake on Wi-Fi?")


async def check(host: str):
    code, _, err = await _ssh(host, "true")
    if code:
        raise KindleError(explain(host, err), retryable=not _needs_user(err))


async def listing(host: str, manga_title: str) -> set[str]:
    _, out, _ = await _ssh(host, f"ls -a {shlex.quote(remote_dir(manga_title))} 2>/dev/null")  # -a: see .cover.jpg
    return set(filter(None, out.splitlines())) - {".", ".."}


class _Counting:
    """File-like wrapper that reports bytes written, at most every 256 KB."""

    def __init__(self, out, total: int, on_bytes: Callable[[int, int], None]):
        self.out, self.total, self.on_bytes, self.sent, self.last = out, total, on_bytes, 0, 0

    def write(self, b) -> int:
        self.out.write(b)
        self.sent += len(b)
        if self.sent - self.last >= 256 * 1024:
            self.last = self.sent
            self.on_bytes(min(self.sent, self.total), self.total)  # tar headers make sent run slightly past total
        return len(b)


def _owned_by_root(info: tarfile.TarInfo) -> tarfile.TarInfo:
    # Kindle's tar runs as root on a FAT32 volume: don't make it chown to a Mac user id
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    info.mode = 0o644
    return info


def _send(host: str, manga_title: str, files: list[Path], on_bytes: Callable[[int, int], None]):
    r = shlex.quote(remote_dir(manga_title))
    inc = shlex.quote(remote_dir(manga_title) + "/.incoming")
    # extract into a hidden dir, then move: a dropped connection never leaves a truncated .cbz in view
    # `*` skips dotfiles, so move `.[!.]*` (e.g. .cover.jpg) too; a pattern that matches nothing stays literal, hence -e
    remote = (f"rm -rf {inc} && mkdir -p {inc} && tar -xf - -C {inc} && "
              f'for f in {inc}/* {inc}/.[!.]*; do if [ -e "$f" ]; then mv -f "$f" {r}/ || exit 1; fi; done && '
              f"rmdir {inc}")
    total = sum(f.stat().st_size for f in files)
    ssh = subprocess.Popen([*SSH, f"root@{host}", remote], stdin=subprocess.PIPE,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    with contextlib.suppress(BrokenPipeError):  # ssh quit early; its stderr says why
        with tarfile.open(fileobj=_Counting(ssh.stdin, total, on_bytes), mode="w|",
                          format=tarfile.USTAR_FORMAT) as tar:
            for f in files:
                tar.add(f, arcname=f.name, filter=_owned_by_root)
        ssh.stdin.close()
    err = ssh.stderr.read().decode(errors="replace").strip()
    if ssh.wait():
        raise KindleError(f"Transfer failed: {err or 'connection closed'}", retryable=not _needs_user(err))
    on_bytes(total, total)


async def send(host: str, manga_title: str, files: list[Path],
               on_bytes: Callable[[int, int], None] = lambda sent, total: None):
    """Stream `files` to the Kindle. `on_bytes(sent, total)` is called from a worker thread."""
    await asyncio.to_thread(_send, host, manga_title, files, on_bytes)
