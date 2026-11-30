"""dorobo — full-screen MangaDex → Kindle (KOReader) app."""
import asyncio
import io
import time
from collections import Counter
from dataclasses import dataclass

from PIL import Image as PILImage
from rich.markup import escape
from rich.text import Text
from textual.reactive import reactive
from textual_image.widget import Image as Cover  # import before App.run: it probes the terminal's image support
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.theme import Theme
from textual.widgets import (Button, DataTable, Footer, Input, Label, Markdown, OptionList, ProgressBar, RichLog,
                             Select, SelectionList, Static)
from textual.widgets.option_list import Option

from . import kindle, pack
from .api import Chapter, Client, Manga, folder_name, lang_name, merge_languages

HOST_PROMPT = ("Kindle IP address, or a Host alias from ~/.ssh/config\n"
               "[dim](find the IP in KOReader › Settings › Network › Network info)[/]")

STATUS_STYLE = {"ongoing": "green", "completed": "cyan", "hiatus": "yellow", "cancelled": "red"}

# Deep navy pages, paper-white panel borders, a royal blue accent.
INK = Theme(
    name="dorobo-royal", dark=True,
    primary="#4169E1", secondary="#F4F1EA", accent="#4169E1",
    foreground="#F4F1EA", background="#0A0F24", surface="#101833", panel="#1B2650",
    success="#8AC926", warning="#FFB703", error="#FF4D4D",
)

LOGO = """\
█▀▀▄ ▄▀▀▄ █▀▀▄ ▄▀▀▄ █▀▀▄ ▄▀▀▄
█  █ █  █ █▄▄▀ █  █ █▀▀▄ █  █
▀▀▀   ▀▀  ▀  ▀  ▀▀  ▀▀▀   ▀▀ """

GUIDE = """\
# Welcome to dorobo

dorobo finds manga on **MangaDex**, turns each chapter into a small grayscale `.cbz` made for e-ink,
and sends it to your Kindle running **KOReader**.

## ① Search

Type a title and press **enter**. Move with **↑ ↓** and press **enter** to open a series.

## ② Pick chapters

| Key | What it does |
|---|---|
| `space` | tick the chapter under the cursor |
| `a` | tick every chapter (press again to clear) |
| `r` | tick a range, like `1-10, 12` |

`● cached` is saved on this computer, `▲ kindle` is already on your Kindle, and `external`
chapters only live on the publisher's site, so they can't be downloaded.

## ③ Download or send

- **d** downloads the ticked chapters to `~/.cache/dorobo`.
- **s** sends them to your Kindle, downloading first if needed.

## Kindle setup (once)

1. Plug the Kindle in over USB and copy your SSH public key to `koreader/settings/SSH/authorized_keys`.
2. In KOReader, open **Tools › More tools › SSH server** and turn it on.
3. Find the Kindle's IP in **Settings › Network › Network info**, then press **k** (or click the top bar) to enter it.
   If you set up a `Host` alias for the Kindle in `~/.ssh/config` (with its own `IdentityFile`), enter the alias instead.

The top-right corner shows **▲ Kindle** when the Kindle is reachable and **○ Kindle offline** when it isn't.
It re-checks every 10 seconds.

> Keep KOReader open and the Kindle awake while sending. It turns Wi-Fi off when it sleeps.

**Folder covers (optional):** dorobo also sends each series' cover as a hidden `.cover.jpg`.
To show it on the folder, install a KOReader folder-cover patch (for example sebdelsol/KOReader.patches)
into `koreader/patches/`.

**esc** goes back from any screen. **ctrl+q** quits.
"""


class TopBar(Horizontal):
    """Title on the left, live Kindle status on the right. Replaces Header on every screen."""

    def __init__(self, label: str = ""):
        super().__init__()
        self.label = label

    def compose(self) -> ComposeResult:
        sep = " [dim]·[/] " if self.label else ""
        yield Static(f"[b $primary]dorobo[/]{sep}{escape(self.label)}", id="bar-title")
        yield Static("", id="job")
        yield Static("", id="badge")

    def on_mount(self):
        self.watch(self.app, "kindle_state", self._badge)
        self.watch(self.app, "job_line", lambda line: self.query_one("#job", Static).update(
            f"[b $success]{escape(line)}[/]" if line.startswith("✓") else escape(line)))  # finished = green

    def on_click(self):
        self.app.action_kindle()  # same as k, for screens where a text box has focus

    def _badge(self, state: str):
        host = escape(self.app.kindle_host or "")
        self.query_one("#badge", Static).update({
            "unset": "[dim]· Kindle not set up — press [b]k[/][/]",
            "checking": f"[dim]… checking Kindle {host}[/]",
            "online": f"[b $success]▲[/] Kindle [b]{host}[/]",
            "offline": f"[b $error]○[/] Kindle offline [dim]({host})[/]",
        }[state])


class WelcomeScreen(Screen):
    BINDINGS = [Binding("/", "start", "Search"), Binding("question_mark", "guide", "Guide")]

    def compose(self) -> ComposeResult:
        host = kindle.load_host()
        yield TopBar()
        with Vertical(id="welcome"):
            yield Static(LOGO, id="logo")
            yield Static("ド ロ ボ ー", id="kana")
            yield Static("Your manga, inked for e-ink.\n[dim]MangaDex → KOReader on your Kindle[/]", id="tagline")
            with Vertical(id="buttons"):
                yield Button("Start searching for your manga", id="start", variant="primary")
                yield Button("First time? Read the guide", id="guide")
            yield Static(f"[dim]Kindle: {host}[/]" if host else
                         "[dim]New here? The guide sets up your Kindle in 3 steps.[/]", id="first")
        yield Footer()

    @on(Button.Pressed, "#start")
    def action_start(self):
        self.app.push_screen(self.app.after_welcome())

    @on(Button.Pressed, "#guide")
    def action_guide(self):
        self.app.push_screen(GuideScreen())


SETUP_STEPS = """\
dorobo sends chapters to KOReader over Wi-Fi. This is a one-time setup:

 [b $primary]1[/]  Plug the Kindle in over USB and copy your SSH public key to
    [b]koreader/settings/SSH/authorized_keys[/]
 [b $primary]2[/]  In KOReader, open [b]Tools › More tools › SSH server[/] and turn it on
 [b $primary]3[/]  Find its IP in [b]Settings › Network › Network info[/], enter it below
    [dim]A Host alias from ~/.ssh/config works too.[/]"""


class SetupScreen(Screen):
    """Shown after the welcome screen until a Kindle address is saved."""
    BINDINGS = [Binding("escape", "skip", "Skip for now")]

    def compose(self) -> ComposeResult:
        yield TopBar("Kindle setup")
        with Vertical(id="setup"):
            yield Static("[b]Connect your Kindle[/]", id="setup-title")
            yield Static(SETUP_STEPS, id="steps")
            yield Input(placeholder="192.168.1.40   or   kindle", id="host")
            yield Static("", id="setup-status")
            with Vertical(id="buttons"):
                yield Button("Save & connect", id="save", variant="primary")
                yield Button("Skip for now", id="skip")
        yield Footer()

    def on_mount(self):
        self.query_one("#host", Input).focus()

    @on(Input.Submitted, "#host")
    def _submitted(self):
        self.connect(self.query_one("#host", Input).value.strip())

    @on(Button.Pressed, "#save")
    def _save(self):
        self.connect(self.query_one("#host", Input).value.strip())

    @on(Button.Pressed, "#skip")
    def action_skip(self):
        self.app.switch_screen(SearchScreen())

    @work(exclusive=True)
    async def connect(self, host: str):
        status = self.query_one("#setup-status", Static)
        if not host:
            status.update("[$warning]Enter the Kindle's IP address, or skip for now.[/]")
            return
        kindle.save_host(host)  # saved either way: the top bar keeps checking it
        self.app.check_kindle()
        status.update(f"[dim]Connecting to {escape(host)}…[/]")
        try:
            await kindle.check(host)  # real ssh login, so a missing key shows up here, not at the first send
        except kindle.KindleError as e:
            head, _, fix = str(e).partition("\n")
            status.update(f"[b $error]○ {escape(head)}[/]\n{escape(fix)}\n"
                          "[dim]Address saved. Fix that and press Try again, or Continue — "
                          "the top bar keeps checking.[/]")
            self.query_one("#save", Button).label = "Try again"
            self.query_one("#skip", Button).label = "Continue"
            # after the new text is laid out, scroll so the buttons stay in view under the message
            self.call_after_refresh(self.query_one("#setup").scroll_end, animate=False)
            return
        status.update("[$success]▲ Connected. You're all set.[/]")
        await asyncio.sleep(0.8)
        self.app.switch_screen(SearchScreen())


class GuideScreen(Screen):
    BINDINGS = [Binding("escape", "app.pop_screen", "Back"), Binding("enter", "start", "Start searching")]

    def compose(self) -> ComposeResult:
        yield TopBar("Guide")
        with VerticalScroll(id="guide"):
            yield Markdown(GUIDE)
            yield Button("Got it, start searching", id="start", variant="primary")
        yield Footer()

    def on_mount(self):
        guide = self.query_one("#guide")
        guide.border_title = "GUIDE"
        guide.focus()  # arrows scroll; focusing the button would jump to the bottom

    @on(Button.Pressed, "#start")
    def action_start(self):
        self.app.switch_screen(self.app.after_welcome())


def _duration(s: float) -> str:
    return f"{s:.0f} s" if s < 90 else f"{s / 60:.0f} min" if s < 5400 else f"{s / 3600:.1f} h"


def _size(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def in_ranges(number: str | None, spec: str) -> bool:
    """Is chapter `number` inside a spec like '1-10, 12, 20.5-25'? Raises ValueError on a bad spec."""
    try:
        n = float(number)
    except (TypeError, ValueError):
        return False
    for part in spec.replace(" ", "").split(","):
        lo, _, hi = part.partition("-")
        if float(lo) <= n <= float(hi or lo):
            return True
    return False


class Prompt(ModalScreen[str | None]):
    BINDINGS = [("escape", "dismiss(None)", "Cancel")]

    def __init__(self, question: str, value: str = ""):
        super().__init__()
        self.question, self.value = question, value

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self.question)
            yield Input(value=self.value)

    @on(Input.Submitted)
    def _done(self, e: Input.Submitted):
        self.dismiss(e.value.strip() or None)


SORTS = [("Best match", "relevance"), ("Popular", "followedCount"), ("Latest updates", "latestUploadedChapter"),
         ("Newest", "createdAt"), ("Top rated", "rating")]


class SearchScreen(Screen):
    def compose(self) -> ComposeResult:
        yield TopBar("Search & browse")
        with Horizontal(id="searchbar"):
            yield Input(placeholder="Search MangaDex… (leave empty to browse)", id="q")
            yield Select(SORTS, value="relevance", allow_blank=False, id="sort")
        yield Static("Loading popular manga…", id="hint")
        with Horizontal(id="split"):
            yield DataTable(id="results", cursor_type="row", zebra_stripes=True)
            with VerticalScroll(id="detail"):
                yield Cover(id="cover")
                yield Static("[dim]Covers show up here as you browse.[/]", id="info")
        yield Footer()

    def on_mount(self):
        self.results: dict[str, Manga] = {}
        self.covers: dict[str, PILImage.Image | None] = {}
        self.query_one("#detail").border_title = "COVER"
        t = self.query_one(DataTable)
        t.border_title = "RESULTS"
        t.add_columns("Year", "Status", "Title")  # short columns first so long titles can't push them off
        self.search("", focus=False)  # open on Popular, so there's something to browse right away

    @on(Input.Submitted, "#q")
    def _submit(self, e: Input.Submitted):
        self.search(e.value.strip())  # empty = browse

    @on(Select.Changed, "#sort")
    def _sort(self):
        # never steal focus here: this also fires on mount, possibly while the user is already typing
        self.search(self.query_one("#q", Input).value.strip(), focus=False)

    @work(exclusive=True)
    async def search(self, q: str, focus: bool = True):
        """`focus`: move to the results when done. Only a typed search (enter) asks for that."""
        sort = self.query_one("#sort", Select).value
        label = dict((v, k) for k, v in SORTS)[sort]
        if not q and sort == "relevance":
            label = "Popular"  # what the API falls back to with nothing to match
        t = self.query_one(DataTable)
        t.loading = True
        # no `finally`: when this worker is cancelled because the screen closed, touching `t` raises NoScreen
        try:
            found = await self.app.client.search(q, sort, kindle.load_languages())
        except Exception as e:
            t.loading = False
            self.app.notify(f"Search failed: {e}", severity="error")
            return
        t.loading = False
        t.clear()
        self.results = {m.id: m for m in found}
        for m in found:
            t.add_row(str(m.year or "—"), Text(m.status, style=STATUS_STYLE.get(m.status, "")),
                      Text(m.title, style="bold"), key=m.id)
        hint = self.query_one("#hint", Static)
        if q:
            hint.update(f"{len(found)} result(s) for [b]{escape(q)}[/] · {label} — [b]enter[/] opens, "
                        "[b]esc[/] back to search" if found else f"Nothing found for [b]{escape(q)}[/].")
        else:
            langs = " / ".join(lang_name(x) for x in kindle.load_languages())
            hint.update(f"[b]{label}[/] on MangaDex in {langs} — type a title to search, or change the sort. "
                        "[b]enter[/] opens a series.")
        t.border_title = f"RESULTS · {label.upper()}"
        if found and focus:
            t.focus()

    @on(DataTable.RowSelected)
    def _open(self, e: DataTable.RowSelected):
        self.app.push_screen(ChaptersScreen(self.results[e.row_key.value]))

    @on(DataTable.RowHighlighted)
    def _highlight(self, e: DataTable.RowHighlighted):
        if e.row_key and (m := self.results.get(e.row_key.value)):
            self.show_detail(m)

    @work(exclusive=True, group="cover")
    async def show_detail(self, m: Manga):
        info = Text()
        info.append(m.title, style="bold")
        info.append(f"\n{m.year or '—'} · ", style="dim")
        info.append(m.status or "unknown", style=STATUS_STYLE.get(m.status, ""))
        if m.langs:
            pref = [x for x in kindle.load_languages() if x in m.langs]
            rest = len(m.langs) - len(pref)
            info.append("\n" + " · ".join(lang_name(x) for x in pref) + (f" +{rest} more" if rest else ""), style="dim")
        if m.tags:
            info.append("\n\n" + " · ".join(m.tags[:8]), style=f"italic {INK.primary}")
        if m.description:
            info.append("\n\n" + m.description)
        self.query_one("#info", Static).update(info)
        await asyncio.sleep(0.15)  # debounce: holding ↓ shouldn't fetch every cover on the way
        if m.id not in self.covers:
            try:
                img = PILImage.open(io.BytesIO(await self.app.client.get_bytes(m.cover)))
                img.load()
            except Exception:
                img = None  # no cover is fine; don't retry on every highlight
            self.covers[m.id] = img
        self.query_one(Cover).image = self.covers[m.id]

    def key_escape(self):
        self.query_one("#q", Input).focus()


class ChaptersScreen(Screen):
    BINDINGS = [
        Binding("space", "toggle", "Toggle"),
        Binding("a", "all", "All"),
        Binding("r", "range", "Range"),
        Binding("d", "download", "Download"),
        Binding("s", "send", "Send to Kindle"),
        Binding("l", "language", "Language"),
        Binding("escape", "app.pop_screen", "Back"),
    ]

    def __init__(self, manga: Manga):
        super().__init__()
        self.manga = manga
        self.order: list[Chapter] = []
        self.selected: set[str] = set()
        self.on_kindle: set[str] = set()
        self._last_count: tuple[int, str] | None = None
        self.langs = kindle.load_languages()  # the language filter, in priority order
        self.lang = self.langs[0]  # main language (sets the folder); settled by load(): first one with chapters
        self.folder = folder_name(manga.title, self.lang)

    def compose(self) -> ComposeResult:
        yield TopBar(self.manga.title)
        yield DataTable(id="chapters", cursor_type="row", zebra_stripes=True)
        yield ActivityPanel(id="work")
        yield Footer()

    def on_mount(self):
        self.watch(self.app, "kindle_state", self._kindle_changed, init=False)
        self.app.activity.info("Loading chapters…")
        t = self.query_one(DataTable)
        t.border_title = f"CHAPTERS · {self.manga.title}"
        for label, key in [("", "sel"), ("Chapter", "ch"), ("Lang", "lang"), ("Title", "title"), ("Group", "group"),
                           ("Pages", "pages"), ("Status", "status")]:
            t.add_column(label, key=key)
        self.load()

    # --- rendering ---------------------------------------------------------
    def _sel(self, c: Chapter) -> Text:
        if c.external:
            return Text("[-]", style="dim")
        return Text("[x]", style="bold green") if c.id in self.selected else Text("[ ]")

    def _status(self, c: Chapter) -> Text:
        if c.external:
            return Text("external", style="dim italic")
        s = Text()
        if pack.cached(self.folder, c):
            s.append("● cached ", style="cyan")
        if c.filename in self.on_kindle:
            s.append("▲ kindle", style="bold green")
        return s

    def redraw(self, c: Chapter):
        t = self.query_one(DataTable)
        t.update_cell(c.id, "sel", self._sel(c))
        t.update_cell(c.id, "status", self._status(c), update_width=True)

    def say(self, msg: str):
        self.app.activity.say(msg)

    def current(self) -> Chapter | None:
        t = self.query_one(DataTable)
        return self.order[t.cursor_row] if self.order else None

    # --- loading -----------------------------------------------------------
    @work(exclusive=True, group="load")
    async def load(self, langs: list[str] | None = None):
        """Load every chapter in the chosen languages (default: your preferred list), one per chapter number."""
        t = self.query_one(DataTable)
        t.loading = True
        order = langs or kindle.load_languages()
        # no `finally`: when this worker is cancelled because the screen closed, touching `t` raises NoScreen
        try:
            by_lang = {code: await self.app.client.chapters(self.manga.id, code) for code in order}
        except Exception as e:
            t.loading = False
            self.app.notify(f"Couldn't load chapters: {e}", severity="error")
            return
        t.loading = False
        chapters, main = merge_languages(by_lang, order)
        self.langs, self.lang = order, main or order[0]
        self.folder = folder_name(self.manga.title, self.lang)
        self.order, self.selected, self.on_kindle, self._last_count = chapters, set(), set(), None
        mix = " + ".join(lang_name(x) for x in order if by_lang.get(x)) or lang_name(order[0])
        t.border_title = f"CHAPTERS · {self.manga.title} · {mix}"
        t.clear()
        if not chapters:
            names = " or ".join(lang_name(x) for x in order)
            self.app.activity.info(f"[$warning]No {names} chapters for this series on MangaDex.[/] "
                                   "Press [b]l[/] to see which languages it has.")
            return
        for c in self.order:
            dim = "dim" if c.external else ""
            t.add_row(self._sel(c), Text(c.label, style=dim or "bold"),
                      Text(c.lang, style="bold yellow" if c.tag else "dim"), Text(c.title, style=dim),
                      Text(c.group, style="dim italic" if c.external else "italic"), str(c.pages or "—"),
                      self._status(c), key=c.id)
        per = Counter(c.lang for c in self.order)
        mix = " + ".join(f"{per[x]} {lang_name(x)}" for x in order if per[x])
        self.app.activity.info(
            f"{len(self.order)} chapters ({mix}). Select with [b]space[/], [b]a[/] or [b]r[/] · "
            "[b]l[/] picks languages.")
        t.focus()
        if host := kindle.load_host():
            self.refresh_kindle(host)

    def _kindle_changed(self, state: str):
        if self.app.sending:
            return  # the send itself keeps the ▲ markers current
        if state == "online" and self.order and self.app.kindle_host:
            self.refresh_kindle(self.app.kindle_host)  # Kindle just woke up: refresh ▲ markers

    @work(exclusive=True, group="kindle")
    async def refresh_kindle(self, host: str):
        try:
            await kindle.check(host)
            self.on_kindle = await kindle.listing(host, self.folder)
        except kindle.KindleError as e:
            self.say(f"Skipping the on-device check. {e}")  # e carries ssh's reason, e.g. "No route to host"
            return
        n = sum(f.endswith(".cbz") for f in self.on_kindle)
        has_cover = " (folder cover ✓)" if pack.COVER in self.on_kindle else ""
        if (n, has_cover) != self._last_count:  # only say it when something changed
            self._last_count = (n, has_cover)
            self.say(f"Kindle at {host}: {n} chapter(s) already in this series{has_cover}.")
        for c in self.order:
            self.redraw(c)

    # --- selection ---------------------------------------------------------
    def action_toggle(self):
        if not (c := self.current()):
            return
        if c.external:
            self.notify("That chapter is only on the publisher's site.", severity="warning")
        else:
            self.selected ^= {c.id}
            self.redraw(c)
        self.query_one(DataTable).action_cursor_down()

    def action_all(self):
        readable = {c.id for c in self.order if not c.external}
        self.selected = set() if readable <= self.selected else readable
        for c in self.order:
            self.redraw(c)

    def action_range(self):
        def apply(spec: str | None):
            if not spec:
                return
            try:
                hits = {c.id for c in self.order if not c.external and in_ranges(c.number, spec)}
            except ValueError:
                self.notify(f"Can't read range '{spec}'. Try 1-10, 12", severity="error")
                return
            self.selected |= hits
            self.notify(f"Selected {len(hits)} chapter(s).")
            for c in self.order:
                self.redraw(c)
        self.app.push_screen(Prompt("Chapters to select (e.g. 1-10, 12, 20.5):"), apply)

    # --- jobs (run by the app, so they survive leaving this screen) ---------
    def _picked(self) -> list[Chapter]:
        picked = [c for c in self.order if c.id in self.selected]
        if not picked and self.app.activity.paused:  # nothing ticked here: s means "continue the paused send"
            self.notify(f"Retrying the paused send ({self.app.activity.queue[0].name}) now…")
            self.app.resume()
        elif not picked:
            self.notify("Select chapters first: space, a (all) or r (range).", severity="warning")
        return picked

    def action_language(self):
        def chosen(langs: list[str] | None):
            if langs and langs != self.langs:
                self.load(langs)
        self.app.push_screen(LanguageScreen(self.manga, self.langs), chosen)

    def action_download(self):
        if picked := self._picked():
            self.app.start_job(self.manga, self.lang, picked, None)

    def action_send(self):
        if not (picked := self._picked()):
            return
        if host := kindle.load_host():
            self.app.start_job(self.manga, self.lang, picked, host)
            return

        def got(h: str | None):
            if h:
                kindle.save_host(h)
                self.app.check_kindle()
                self.app.start_job(self.manga, picked, h)
        self.app.push_screen(Prompt(HOST_PROMPT), got)


@dataclass
class Job:
    """One download or send for one series. Runs now, or waits in Activity.queue."""
    manga: Manga
    lang: str
    chapters: list[Chapter]
    host: str | None  # None = download only

    @property
    def name(self) -> str:
        """Series name as used for its cache and Kindle folder, e.g. 'One-Punch Man (vi)'."""
        return folder_name(self.manga.title, self.lang)

    @property
    def label(self) -> str:
        return f"{self.name} · {len(self.chapters)} ch · {'send' if self.host else 'download'}"


class Activity:
    """App-wide log, status line, progress and job queue. Jobs report here; ActivityPanels show it.

    Lives on the app, so a transfer and its log keep going when you leave the screen that started it.
    """

    def __init__(self, app: "Dorobo"):
        self.app = app
        self.lines: list[str] = []
        self.status = ""
        self.progress: tuple[float, float | None] = (1, 1)
        self.panels: set[ActivityPanel] = set()
        self.busy = False
        self.paused = False  # a send hit an unreachable Kindle; queue[0] is that job, waiting to resume
        self.last_done = ""  # top-bar text for the job that just completed, shown once the queue is idle
        self.current: Job | None = None
        self.queue: list[Job] = []  # waiting jobs, run one after another
        self._short = ""

    def say(self, msg: str):
        self.lines = (self.lines + [msg])[-500:]
        for p in self.panels:
            p.query_one(RichLog).write(msg)

    def set_status(self, text: str, short: str = ""):
        """`text` goes in the Activity panel; `short` in the top bar on every screen while a job runs."""
        self.status = text
        for p in self.panels:
            p.query_one("#now", Static).update(text)
        self._short = short
        self.queue_changed()

    def queue_text(self) -> str:
        if not self.queue:
            return ""
        more = f" · +{len(self.queue) - 3} more" if len(self.queue) > 3 else ""
        return "[dim]Up next:[/] " + " · ".join(
            f"{escape(j.name)} [dim]({len(j.chapters)} ch, {'send' if j.host else 'download'})[/]"
            for j in self.queue[:3]) + more

    def queue_changed(self):
        n = len(self.queue) - self.paused  # a paused job sits in queue[0] but is shown as the current one
        self.app.job_line = self._short + (f" · +{n} queued" if n and self._short else "")
        for p in self.panels:
            p.query_one("#queue", Static).update(self.queue_text())

    def info(self, text: str):
        if not self.busy:  # a screen's hint must not overwrite a running job's status
            self.set_status(text)

    def set_progress(self, progress: float, total: float | None):
        self.progress = (progress, total)
        for p in self.panels:
            p.query_one(ProgressBar).update(total=total, progress=progress)


class ActivityPanel(Vertical):
    """A view of app.activity: replays the log when it appears, then follows along."""

    def compose(self) -> ComposeResult:
        yield Static("", id="now")
        yield Static("", id="queue")
        yield ProgressBar(id="bar", show_eta=False)
        yield RichLog(id="log", max_lines=500, wrap=True, markup=False)  # wraps long errors

    def on_mount(self):
        self.border_title = "ACTIVITY"
        act = self.app.activity
        log = self.query_one(RichLog)
        for line in act.lines:
            log.write(line)
        self.query_one("#now", Static).update(act.status)
        self.query_one("#queue", Static).update(act.queue_text())
        self.query_one(ProgressBar).update(total=act.progress[1], progress=act.progress[0])
        act.panels.add(self)

    def on_unmount(self):
        self.app.activity.panels.discard(self)


class QueueScreen(ModalScreen):
    """q: see what's running and waiting; x removes a waiting job; r retries a paused queue now."""
    BINDINGS = [Binding("escape,q", "dismiss", "Close"), Binding("x,delete", "remove", "Remove job"),
                Binding("r", "resume", "Retry now")]

    def action_resume(self):
        self.app.resume()
        self.refresh_list()

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("[b $primary]Queue[/]")
            yield Static("", id="queue-now")
            yield OptionList(id="queue-list")
            yield Static("[dim]x removes the highlighted job · r retries a paused queue · esc closes[/]")

    def on_mount(self):
        self.watch(self.app, "job_line", lambda _: self.refresh_list())  # jobs start and finish while open

    def refresh_list(self):
        act = self.app.activity
        self.query_one("#queue-now", Static).update(
            f"Running: [b]{escape(act.current.label)}[/]" if act.current else
            "[$warning]⏸ Paused — waiting for the Kindle.[/] It resumes by itself, or press [b]r[/] (or [b]s[/]) "
            "to retry now."
            if act.paused else "Nothing running.")
        ol = self.query_one(OptionList)
        keep = ol.highlighted
        ol.clear_options()
        if act.queue:
            ol.add_options([Option(f"{i}. {escape(j.label)}") for i, j in enumerate(act.queue, 1)])
            ol.highlighted = min(keep or 0, len(act.queue) - 1)
        else:
            ol.add_option(Option("[dim]Nothing waiting.[/]", disabled=True))

    def action_remove(self):
        act, i = self.app.activity, self.query_one(OptionList).highlighted
        if i is None or i >= len(act.queue):
            return
        job = act.queue.pop(i)
        act.say(f"✗ removed from queue: {job.label}")
        if act.paused:  # the paused job is queue[0]; whatever is first now waits instead, or nothing does
            act.paused = bool(act.queue)
            act._short = f"⏸ {act.queue[0].name} · waiting for Kindle" if act.queue else ""
        act.queue_changed()
        self.refresh_list()


class LanguageScreen(ModalScreen[list[str] | None]):
    """l: the language filter for one series. Tick languages in priority order; chapters are merged across them.
    Counts chapters per language first (MangaDex's own language list can be stale)."""
    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel"),
                Binding("enter", "apply", "Use for this series", priority=True),  # SelectionList would toggle on enter
                Binding("p", "prefer", "Use + make default")]

    def __init__(self, manga: Manga, current: list[str]):
        super().__init__()
        self.manga, self.chosen = manga, list(current)  # chosen = tick order = priority

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(f"[b $primary]Languages[/] · {escape(self.manga.title)}")
            yield Static("Counting chapters per language…", id="lang-status")
            yield SelectionList(id="lang-list")
            yield Static("", id="lang-order")
            yield Static("[dim]space: tick (tick order = priority) · enter: use for this series · "
                         "p: use and make it your default · esc: cancel[/]")

    def on_mount(self):
        self.count()

    @work(exclusive=True)
    async def count(self):
        codes = list(dict.fromkeys([*self.chosen, *kindle.load_languages(), *self.manga.langs]))
        status, counts = self.query_one("#lang-status", Static), {}
        for i, code in enumerate(codes, 1):  # one request each; the client's throttle spaces them out
            status.update(f"Counting chapters per language… {i}/{len(codes)}")
            try:
                counts[code] = await self.app.client.chapter_count(self.manga.id, code)
            except Exception:
                counts[code] = 0
        found = sorted(((c, n) for c, n in counts.items() if n), key=lambda cn: -cn[1])
        self.chosen = [c for c in self.chosen if counts.get(c)]  # drop ticks for languages with nothing
        sl = self.query_one(SelectionList)
        sl.add_options([(f"{lang_name(c)} [dim]({c})[/] — {n} chapters", c, c in self.chosen) for c, n in found])
        status.update(f"{len(found)} language(s) with chapters on MangaDex." if found
                      else "[$warning]MangaDex has no chapters for this series in any language.[/]")
        self._show_order()
        sl.focus()

    @on(SelectionList.SelectionToggled, "#lang-list")
    def _toggled(self, e: SelectionList.SelectionToggled):
        code = e.selection.value
        self.chosen = [c for c in self.chosen if c != code] if code in self.chosen else [*self.chosen, code]
        self._show_order()

    def _show_order(self):
        self.query_one("#lang-order", Static).update(
            "Priority: [b]" + " → ".join(lang_name(c) for c in self.chosen) + "[/]  [dim](first has the folder; "
            f"others fill gaps, tagged like {escape('[en]')})[/]" if self.chosen
            else "[$warning]Tick at least one language.[/]")

    def action_apply(self):
        if self.chosen:
            self.dismiss(self.chosen)

    def action_prefer(self):
        if not self.chosen:
            return
        kindle.save_languages(self.chosen)
        self.app.notify("Default languages: " + " → ".join(lang_name(c) for c in self.chosen))
        self.dismiss(self.chosen)


class Dorobo(App):
    TITLE = "dorobo"
    SUB_TITLE = "MangaDex → Kindle"
    BINDINGS = [Binding("k", "kindle", "Kindle"), Binding("q", "queue", "Queue")]
    kindle_state = reactive("unset")  # unset | checking | online | offline
    job_line = reactive("")  # short running-job text shown in every TopBar
    PROBE_EVERY = 10  # seconds; the probe is one TCP connect + banner read, no login
    CSS = """
    TopBar { dock: top; height: 1; background: $panel; padding: 0 1; }
    #bar-title { width: 1fr; }
    #badge { width: auto; }
    #job { width: auto; color: $primary; text-style: bold; margin-right: 3; }
    /* manga panels: heavy paper-white frames, royal blue when focused */
    WelcomeScreen, SetupScreen { align: center middle; }
    #welcome, #setup { width: 84; max-width: 100%; height: auto; padding: 1 4;
                       border: heavy $foreground; background: $surface; align-horizontal: center; }
    #welcome > Static, #setup-title { width: 100%; text-align: center; }
    #setup-status { width: 100%; }
    #setup { padding: 0 3; max-height: 100%; overflow-y: auto; }  /* scrolls in short terminals */
    #setup-title { color: $primary; margin: 1 0; }
    #steps { width: 100%; margin-bottom: 1; }
    #host { width: 100%; border: heavy $panel-lighten-2; }
    #host:focus { border: heavy $primary; }
    #setup-status { height: auto; margin-top: 1; }
    #logo { color: $primary; text-style: bold; }
    #kana { color: $foreground; text-style: bold; margin-bottom: 1; }
    #buttons { width: 100%; height: auto; margin: 1 0 0 0; align-horizontal: center; }
    #buttons Button { width: 38; margin-bottom: 1; }
    #guide { margin: 1 2; padding: 0 2; border: heavy $foreground; border-title-color: $primary; }
    #guide Button { margin: 1 0 1 1; }
    #searchbar { height: auto; margin: 1 2 0 2; }
    #q { width: 1fr; border: heavy $panel-lighten-2; }
    #q:focus { border: heavy $primary; }
    #sort { width: 24; margin-left: 1; }
    #sort > SelectCurrent { border: heavy $panel-lighten-2; }
    #sort:focus > SelectCurrent { border: heavy $primary; }
    #hint { margin: 0 3 1 3; color: $text-muted; }
    DataTable { height: 1fr; margin: 0 2; border: heavy $panel-lighten-2;
                border-title-color: $foreground; border-title-style: bold; }
    DataTable:focus { border: heavy $primary; }
    #split { height: 1fr; }
    #split DataTable { width: 1fr; margin: 0 1 0 2; }
    #detail { width: 42; margin: 0 2 0 0; padding: 0 1; border: heavy $panel-lighten-2;
              border-title-color: $primary; }
    #cover { width: 22; height: auto; margin: 0 0 1 7; }
    #work { height: 11; border: heavy $panel-lighten-2; border-title-color: $primary;
            margin: 0 2 1 2; padding: 0 1; }
    #bar Bar { width: 1fr; }
    #bar Bar > .bar--bar, #bar Bar > .bar--complete { color: $primary; background: $panel; }
    #bar Bar > .bar--indeterminate { color: $primary; background: $panel; }
    #bar PercentageStatus { color: $primary; text-style: bold; }
    #bar { width: 100%; }
    #log { height: 1fr; border: none; overflow-x: hidden; }
    Prompt, QueueScreen, LanguageScreen { align: center middle; }
    #lang-list { height: auto; max-height: 16; margin: 1 0; }
    #dialog { width: 64; height: auto; border: thick $accent; background: $surface; padding: 1 2; }
    #dialog Input { margin-top: 1; }
    #queue-list { height: auto; max-height: 12; margin: 1 0; }
    #queue { height: auto; }
    """

    def on_mount(self):
        self.register_theme(INK)
        self.theme = "dorobo-royal"
        self.client = Client()
        self.kindle_host: str | None = None
        self.sending = False
        self.activity = Activity(self)
        self._quit_armed = False
        self.set_interval(self.PROBE_EVERY, self.check_kindle)
        self.check_kindle()
        self.push_screen(WelcomeScreen())

    # --- jobs: owned by the app, so leaving a screen doesn't stop them -------
    def start_job(self, manga: Manga, lang: str, picked: list[Chapter], host: str | None):
        job, act = Job(manga, lang, list(picked), host), self.activity
        if act.busy or act.paused:  # one transfer at a time: MangaDex rate limits and the Kindle's Wi-Fi prefer it
            act.queue.append(job)
            act.say(f"⋯ queued {job.label}")
            act.queue_changed()
            if act.paused:  # pressing s/d is a good moment to try the Kindle again
                self.notify(f"Queued {job.label}. Retrying the paused send first…")
                self.resume()
                return
            self.notify(f"Queued {job.label}. {len(act.queue)} waiting — press q to see the queue.")
            return
        act.busy = True  # set now, not in the worker, so a fast double-press can't start two
        self.run_job(job)

    def _chapter_changed(self, folder: str, c: Chapter | None, on_kindle: str | None = None):
        """Update any open chapter screen for this series + language. There may be none: the user left."""
        for s in self.screen_stack:
            if isinstance(s, ChaptersScreen) and s.folder == folder and s.order:
                if on_kindle:
                    s.on_kindle.add(on_kindle)
                if c:
                    s.redraw(c)

    @work(group="jobs")
    async def run_job(self, job: Job):
        act = self.activity
        act.current = job
        act.say(f"▶ {job.label}")
        paused = False
        try:
            paused = await self._job(act, job.manga, job.name, job.chapters, job.host)
        except Exception as e:  # one broken job must not stall the rest of the queue
            act.say(f"✗ {job.label} stopped: {e}")
            self.notify(f"{job.name}: {e}", severity="error")
        finally:
            self.sending = False
            act.current = None
            if paused:  # keep it first in line; the Kindle coming back online resumes it (see watch_kindle_state)
                act.queue.insert(0, job)
                act.paused, act.busy = True, False
                act._short = f"⏸ {job.name} · waiting for Kindle"
            elif act.queue:
                self.run_job(act.queue.pop(0))  # busy stays True: the next job starts right away
            else:
                act.busy = False
                act._short = ""
            act.queue_changed()
            if not act.busy and not act.paused and act.last_done:  # everything finished: make it hard to miss
                self.job_line = act.last_done
                self.bell()  # most terminals bounce the Dock icon / flash when you're in another window
                done = act.last_done
                self.set_timer(15, lambda: self.job_line == done and setattr(self, "job_line", ""))
            act.last_done = ""

    def _finished(self, short: str, message: str):
        """A job completed: toast now; the top-bar checkmark and bell come when the whole queue is done."""
        self.activity.say(short)
        self.activity.last_done = short
        self.notify(message, title="Transfer complete", timeout=10)

    def resume(self):
        """Restart a paused queue. Re-running a job is safe: chapters already cached or on the Kindle are skipped."""
        act = self.activity
        if not act.paused or act.busy or not act.queue:
            return
        act.paused, act.busy = False, True
        act.say("▶ Kindle is reachable — resuming")
        self.run_job(act.queue.pop(0))

    def watch_kindle_state(self, state: str):
        if state == "online" and hasattr(self, "activity"):  # the watcher can fire before on_mount
            self.resume()

    def action_queue(self):
        self.push_screen(QueueScreen())

    async def _job(self, act: Activity, manga: Manga, title: str, picked: list[Chapter], host: str | None) -> bool:
        """Run one job. Returns True if it paused (Kindle unreachable) and should be retried later."""
        todo = [c for c in picked if not pack.cached(title, c)]
        pages_total, pages_done = sum(c.pages for c in todo) or 1, 0
        act.set_progress(0 if todo else 1, pages_total)
        failed = set()
        for i, c in enumerate(todo, 1):
            act.set_status(f"Downloading [b]{c.label}[/] of {escape(title)} ({i} of {len(todo)})…",
                           f"↓ {c.label} · {i} of {len(todo)}")

            def page(_d: int, _n: int):
                nonlocal pages_done
                pages_done += 1
                act.set_progress(pages_done, pages_total)

            try:
                await pack.download_chapter(self.client, title, c, page)
                act.say(f"✓ {title} {c.label} saved")
            except Exception as e:
                failed.add(c.id)
                act.say(f"✗ {title} {c.label}: {e}")
            self._chapter_changed(title, c)
        if failed:
            self.notify(f"{len(failed)} chapter(s) failed to download — see Activity.", severity="error")
        if not host:
            got = len(todo) - len(failed)
            act.set_status(f"[b $success]✓ Done[/] — {got} chapter(s) of {escape(title)} downloaded, "
                           f"{len(picked) - len(todo)} were already cached.")
            act.set_progress(1, 1)
            self._finished(f"✓ {title}: {got} downloaded", f"{got} chapter(s) of {title} downloaded.")
            return False

        act.set_status(f"Connecting to Kindle at [b]{escape(host)}[/]…", "⇡ connecting…")
        act.set_progress(0, None)
        sent: list[str] = []
        self.sending = True  # pause the background probe: a busy Kindle can miss it and flap the badge
        try:
            await kindle.check(host)
            self.kindle_state = "online"
            on_kindle = await kindle.listing(host, title)
            for name in on_kindle:
                self._chapter_changed(title, None, name)
            queue = [(c, pack.chapter_path(title, c)) for c in picked
                     if c.id not in failed and c.filename not in on_kindle]
            n_ch = len(queue)
            if pack.COVER not in on_kindle:  # folder cover: sent once per series, even for older folders
                try:
                    if cover := await pack.save_cover(self.client, manga, title):
                        queue.insert(0, (None, cover))  # tiny, and the folder shows its cover right away
                except Exception as e:
                    act.say(f"No folder cover this time: {e}")
            total = sum(f.stat().st_size for _, f in queue) or 1
            done, started = 0, time.monotonic()
            for i, (c, f) in enumerate(queue, 1):
                label = c.label if c else "folder cover"

                def progress(s: int, _t: int, base=done, label=label, i=i):
                    rate = (base + s) / max(time.monotonic() - started, 0.001) / 1e6
                    act.set_progress(base + s, total)
                    act.set_status(f"Sending [b]{label}[/] of {escape(title)} (file {i} of {len(queue)}) to {host} · "
                                   f"{(base + s) / 1e6:.1f} / {total / 1e6:.1f} MB · {rate:.1f} MB/s",
                                   f"⇡ {label} · file {i} of {len(queue)} · {(base + s) / total:.0%} of {_size(total)}")

                progress(0, 0)
                # one transfer per chapter: a dropped connection keeps everything that already landed
                # ponytail: one ssh login per chapter (~1 s on a Kindle); ControlMaster could reuse one if it matters
                await kindle.send(host, title, [f], lambda s, t: self.call_from_thread(progress, s, t))
                done += f.stat().st_size
                act.say(f"▲ {title} {label} on Kindle")
                self._chapter_changed(title, c, f.name)
                if c:
                    sent.append(c.label)
            already = len(picked) - n_ch - len(failed)
            if sent:
                took = f"{_size(done)} in {_duration(time.monotonic() - started)}"
                act.set_status(f"[b $success]✓ Done[/] — {len(sent)} chapter(s) of {escape(title)} sent to your "
                               f"Kindle ({took})" + (f"; {already} were already there." if already else "."))
                self._finished(f"✓ {title}: {len(sent)} sent", f"{len(sent)} chapter(s) of {title} sent to your "
                                                               f"Kindle ({took}).")
            else:
                act.set_status(f"[b $success]✓ Up to date[/] — all {already} chapter(s) of {escape(title)} "
                               "were already on your Kindle.")
                self._finished(f"✓ {title}: up to date", f"Nothing new to send: {title} is already on your Kindle.")
        except kindle.KindleError as e:
            self.kindle_state = "offline"
            if e.retryable:  # asleep / Wi-Fi dropped: keep the job and pick it up again when the Kindle is back
                kept = f"{len(sent)} chapter(s) arrived and are kept. " if sent else "Downloads are cached. "
                act.set_status(f"[$warning]⏸ Paused — Kindle unreachable.[/] {kept}dorobo continues by itself "
                               "when the Kindle is reachable again, or press [b]s[/] to retry now.")
                act.say(f"⏸ {title}: paused — {str(e).splitlines()[0]}")
                self.notify(f"Kindle unreachable — {title} is paused and continues when it's back.",
                            severity="warning", timeout=8)
                return True
            act.set_status(f"[$error]Couldn't send {escape(title)}.[/] The message explains how to fix it.")
            act.say(str(e))
            self.notify(str(e), severity="error", timeout=12)
        finally:
            act.set_progress(1, 1)
        return False

    async def action_quit(self):
        if (self.activity.busy or self.activity.queue) and not self._quit_armed:  # don't lose work by accident
            self._quit_armed = True
            self.notify("A transfer is running or waiting. Press ctrl+q again to quit and drop it.",
                        severity="warning", timeout=4)
            self.set_timer(4, lambda: setattr(self, "_quit_armed", False))
            return
        self.exit()

    def after_welcome(self) -> Screen:
        """Kindle setup first if no Kindle is saved yet, otherwise straight to search."""
        return SearchScreen() if kindle.load_host() else SetupScreen()

    @work(exclusive=True, group="probe")
    async def check_kindle(self):
        if self.sending:
            return  # data is flowing, so it's online; probing a busy Kindle only produces false "offline"
        host = kindle.load_host()  # re-read each time: it can be set from any screen
        if host != self.kindle_host:
            self.kindle_host = host
            self.kindle_state = "checking" if host else "unset"
            self.mutate_reactive(Dorobo.kindle_state)  # redraw badge text even if the state name is unchanged
        if host:
            self.kindle_state = "online" if await kindle.probe(host) else "offline"

    def action_kindle(self):
        def got(h: str | None):
            if h:
                kindle.save_host(h)
                self.check_kindle()
        self.push_screen(Prompt(HOST_PROMPT,
                                self.kindle_host or ""), got)

    async def on_unmount(self):
        await self.client.http.aclose()


def main():
    Dorobo().run()
