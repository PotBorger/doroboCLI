# dorobo

Search MangaDex from your terminal, download chapters as e-ink-ready CBZs, and send them to a Kindle running [KOReader](https://koreader.rocks) over Wi-Fi.

![Chapter list with two chapters downloaded](docs/img/chapters.svg)

- **Full-screen terminal UI.** Search, browse, tick chapters, and watch progress without remembering any flags.
- **Covers while you browse.** A side panel shows the cover, tags and description of the highlighted series. Covers are real images in terminals with image support (iTerm2, Kitty, WezTerm, Ghostty) and colored blocks everywhere else.
- **Made for e-ink.** Pages are converted to grayscale and shrunk to fit the Kindle Paperwhite's 1072×1448 screen. Files are smaller, transfers are faster, and pages turn faster.
- **Cache first, send second.** Chapters download to a local cache. If the Kindle drops off Wi-Fi mid-transfer, nothing has to be downloaded again.
- **Knows what's already there.** Each chapter shows whether it's cached locally and whether it's already on the Kindle. A send only transfers what's missing.
- **Polite to MangaDex.** Requests are rate-limited under MangaDex's published limits, with retries and backoff.

## Requirements

- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- `ssh` on your computer (preinstalled on macOS and Linux)
- A Kindle with [KOReader](https://github.com/koreader/koreader) installed, on the same Wi-Fi network as your computer

## Install

```bash
uv tool install git+https://github.com/PotBorger/doroboCLI
```

Or run it from a clone:

```bash
git clone https://github.com/PotBorger/doroboCLI && cd doroboCLI
uv run dorobo
```

## Set up the Kindle (once)

dorobo copies files with KOReader's built-in SSH server, using key-based login.

1. **Add your public key.** Plug the Kindle into your computer over USB and copy your key into KOReader's SSH folder:

   ```bash
   cp ~/.ssh/id_ed25519.pub /Volumes/Kindle/koreader/settings/SSH/authorized_keys
   ```

   No key yet? Create one with `ssh-keygen -t ed25519`. On Linux the Kindle mounts somewhere like `/media/$USER/Kindle`.

2. **Start the SSH server.** In KOReader, open **Tools › More tools › SSH server** and turn it on. It listens on port **2222**.

3. **Find the Kindle's IP address.** Open **Settings › Network › Network info** in KOReader. In dorobo, press `k` (or click the top bar) and enter it. If you skip this, dorobo asks the first time you send.

The top-right corner of dorobo shows whether the Kindle is reachable right now. It re-checks every 10 seconds:

| Badge | Meaning |
|---|---|
| `▲ Kindle 192.168.1.40` | KOReader's SSH server is answering, so you can send. |
| `○ Kindle offline` | Nothing answered. KOReader is closed, the SSH server is off, or the Kindle is asleep. |
| `· Kindle not set up` | No IP saved yet. Press `k`. |

The check opens a connection to port 2222 and reads the SSH greeting. It never logs in, so a missing SSH key still only shows up when you send.

The SSH server only runs while KOReader is open and Wi-Fi is on. The Kindle also turns Wi-Fi off when it sleeps, so wake it up before sending.

### Folder covers (optional)

With each series, dorobo also sends the volume 1 cover (original Japanese art when MangaDex has it, otherwise the series' main cover) as a hidden `.cover.jpg` file in that series' folder. It's converted to grayscale, sent once, and never overwritten. Stock KOReader doesn't show folder covers. To see them, install a folder-cover user patch such as the one in [sebdelsol/KOReader.patches](https://github.com/sebdelsol/KOReader.patches): copy its `.lua` file into `koreader/patches/` on the Kindle and restart KOReader. In Mosaic view, each series folder then shows its cover.

## Usage

```bash
dorobo
```

dorobo opens on a welcome screen. Choose **Start searching for your manga** (or press `/`). New users can choose **First time? Read the guide** (or press `?`) for a short walkthrough and the Kindle setup steps.

If no Kindle is saved yet, a **Connect your Kindle** screen comes next. It lists the three setup steps and asks for the Kindle's IP (or a `~/.ssh/config` alias). **Save & connect** saves it and tries a real SSH login, so a missing key or a sleeping Kindle shows up right away with the actual error. You can **Try again**, **Continue** anyway, or **Skip for now** (`esc`). Until a Kindle is saved, this screen appears each time you start searching.

![Welcome screen](docs/img/welcome.svg)

The search screen opens on **Popular** manga, so you can browse right away. Use the sort menu next to the search box to switch to **Latest updates**, **Newest** or **Top rated**. To search instead, type a title and press **enter**. The sort applies to searches too, and **Best match** ranks by how well titles match. Leave the box empty and press **enter** to go back to browsing. Only series with chapters in your languages are listed (see [Languages](#languages)).

As you move through the list, the cover panel on the right shows that series' cover, tags and description. Press **enter** to see its chapters.

![Browsing popular manga with the cover panel](docs/img/search.svg)

<sub>This screenshot uses the colored-block fallback. In terminals with image support, the cover is drawn at full resolution.</sub>

| Key | Action |
|---|---|
| `space` | Tick or untick the chapter under the cursor |
| `a` | Tick all chapters, or untick all if they're all ticked |
| `r` | Tick a range, e.g. `1-10, 12, 20.5` |
| `d` | Download the ticked chapters to the local cache |
| `s` | Send the ticked chapters to the Kindle (downloads first if needed) |
| `l` | Language filter for this series: tick languages in priority order (`p` in the picker saves it as your default) |
| `k` | Set or change the Kindle's IP address, and re-check it |
| `q` | Show the job queue; `x` removes a waiting job |
| `esc` | Go back |
| `ctrl+q` | Quit |

In the chapter list:

- `● cached` means the chapter is downloaded on this computer.
- `▲ kindle` means it's already on the Kindle.
- `[-]` with `external` means the chapter is only on the publisher's site (for example MangaPlus or Viz). These can't be downloaded and are skipped.

Downloads and sends keep running when you leave the chapter list. While a job runs, the top bar shows it on every screen. For example, `⇡ Ch 17 · file 14 of 94 · 8% of 1.1 GB` means Ch 17 is being sent, it's the 14th of 94 files in this send, and 8% of the data has gone. The file count can differ from chapter numbers: the folder cover goes first, and chapters already on the Kindle are skipped. The Activity log is kept for the whole session and comes back when you open any series.

When a job finishes, a **Transfer complete** notification says what was sent, how much data, and how long it took. When the whole queue is done, the top bar shows a green `✓ <series>: N sent` for 15 seconds and dorobo rings the terminal bell, so most terminals bounce the Dock icon or flash if you're in another app.

**Queueing several series.** One job runs at a time. If you press `d` or `s` on another series (or the same one) while a job is running, the new job joins a queue and starts automatically when the current one finishes. The top bar adds `· +2 queued`, the Activity panel lists what's up next, and `q` opens the queue, where `x` removes a job that hasn't started yet. If the Kindle goes to sleep or drops off Wi-Fi during a send, the job **pauses** instead of being dropped. The top bar shows `⏸ <series> · waiting for Kindle`, and chapters that already arrived stay on the Kindle. dorobo continues by itself as soon as the Kindle is reachable again. You can also press `s` on any screen (with nothing ticked) or `r` in the queue screen to retry right away. Only what's missing gets sent. Problems that waiting can't fix, like a rejected SSH key, stop that job with an explanation, and the queue moves on. The queue lasts while dorobo is open. While anything is running or queued, `ctrl+q` asks you to press it twice so you can't stop a long transfer by accident.

## Languages

dorobo uses English by default. Some series have no English chapters on MangaDex, often because they're officially licensed in English, but they do have other languages. One-Punch Man, for example, has Vietnamese, Turkish, Spanish and more.

- **Filter by language:** in a series' chapter list, press `l`. dorobo counts the chapters in every language that series has (MangaDex's own language list can be out of date) and lists them, largest first. Tick languages with **space**, and the order you tick them in is their priority. **enter** applies the filter to this series, and **p** also saves it as your default.
- **Every chapter from the chosen languages:** dorobo fetches all of them and keeps one version per chapter number, from the highest-priority language that has a readable copy. With Vietnamese → Spanish, One-Punch Man shows 182 chapters: 64 Vietnamese, with 118 Spanish ones filling the gaps. A **Lang** column shows where each chapter comes from, and fill-ins are highlighted.
- **One folder per series, with gap-fillers tagged:** the folder is named after your top-priority language that has chapters. English keeps the plain series name, and other languages add their code, for example `One-Punch Man (vi)`. Chapters from other languages go in the same folder with a tag, so they still sort in reading order:

  ```
  manga/One-Punch Man (vi)/
    Ch 001 [es].cbz
    Ch 002 [es].cbz
    …
    Ch 114.cbz
  ```

  If a chapter in your main language shows up later, it's added as `Ch 113.cbz` next to `Ch 113 [es].cbz`, and nothing is overwritten.
- **Your default languages** are an ordered list in `~/.config/dorobo/config.toml`. Each series opens with this filter. Browse and search show series that have chapters in **any** of these languages.

  ```toml
  languages = ["vi", "es"]
  ```

  Codes are MangaDex's: `en`, `vi`, `es`, `es-la`, `pt-br`, `fr`, `id`, `tr`, `ru`, …

If a series has nothing in your languages, its chapter list says so and points you to `l`.

## Where files go

| What | Where |
|---|---|
| Downloaded chapters | `~/.cache/dorobo/<Title>/Ch 001.cbz` (non-English: `<Title> (vi)/…`) |
| Settings (Kindle IP) | `~/.config/dorobo/config.toml` |
| On the Kindle | `/mnt/us/documents/manga/<Title>/Ch 001.cbz` |

To change the Kindle address, edit or delete `config.toml`. dorobo asks again the next time you send:

```toml
kindle_host = "192.168.1.40"
```

## How it works

- **Source.** dorobo uses the public [MangaDex API v5](https://api.mangadex.org/docs/) without an account. Searches show `safe` and `suggestive` titles. Chapters come in your preferred languages (English by default). Chapter lists are always requested per language, because MangaDex can return an empty list when you ask for every language at once.
- **Choosing a version.** When several scanlation groups have posted the same chapter number, dorobo uses the first group whose pages are actually hosted on MangaDex. Link-only copies are used only when nothing else exists, and they show as `external`.
- **Rate limits.** API calls are spaced at least 0.25 s apart, and page-server lookups at least 1.6 s apart, which keeps under MangaDex's ~5 requests/s and ~40/min limits. `429` and `5xx` responses are retried with backoff, honoring the server's retry header.
- **Conversion.** Each page is converted to grayscale, shrunk to fit 1072×1448 (never enlarged), and saved as JPEG quality 80. Pages are zipped in order as `001.jpg`, `002.jpg`, and so on. A chapter is written as `.part` and renamed only when complete.
- **Transfer.** The Kindle has no `rsync`, and `scp` isn't reliable, so dorobo builds a `tar` stream in Python and pipes it over `ssh` (`root@<kindle>`, port 2222) into the Kindle's own `tar`. While it sends, the progress bar shows MB sent and the transfer speed. Files unpack into a hidden `.incoming` folder and are moved into place only after the transfer finishes. A dropped connection never leaves a half-copied chapter where KOReader can see it.

## Troubleshooting

**"Can't reach Kindle at …"**
KOReader must be open with the SSH server on, and the Kindle must be awake and on the same network. Try `ssh -p 2222 root@<kindle-ip>` from a terminal to check.

**`No route to host`**
Your computer can't see the Kindle on the network at all. Usually the Kindle went to sleep and turned off Wi-Fi, or your router gave it a new IP. Wake it, check **Settings › Network › Network info**, and press `k` if the IP changed. A DHCP reservation in your router keeps the IP fixed.

**"The Kindle answered but rejected your SSH key"** (`Permission denied (publickey)`)
The Kindle is reachable, but it doesn't trust the key `ssh` offered. Either your public key isn't in `koreader/settings/SSH/authorized_keys`, or `ssh` is offering a different key than the one you put there.

A common trap: you made a separate key for the Kindle and an alias for it in `~/.ssh/config`:

```
Host kindle
  HostName 192.168.1.40
  Port 2222
  User root
  IdentityFile ~/.ssh/kindle
  IdentitiesOnly yes
```

`ssh` picks settings by the name you connect to. That block applies to `ssh kindle`, but **not** to `ssh 192.168.1.40`, even though it's the same device. If dorobo's Kindle address is the IP, `ssh` never offers `~/.ssh/kindle`. Any one of these fixes it:

1. **Use the alias in dorobo.** Press `k` and enter `kindle`. dorobo connects as `root@kindle`, and the status badge reads the real address and port from the same entry.
2. **Make the IP match too.** Change the first line to `Host kindle 192.168.1.40`, and the IP and the alias both use that key.
3. **Trust your default key.** Append `~/.ssh/id_ed25519.pub` to `koreader/settings/SSH/authorized_keys` on the Kindle, and no ssh config is needed.

**"The Kindle's SSH fingerprint changed"** (`Host key verification failed`)
Reinstalling or resetting KOReader gives the Kindle a new SSH fingerprint, and `ssh` refuses to connect in case it's a different device. If you trust it, forget the old one, then try again:

```bash
ssh-keygen -R '[192.168.1.40]:2222'
```

**A series shows every chapter as `external`**
That series is only officially licensed on MangaDex (it links out to MangaPlus, Viz, etc.). dorobo can't download it.

**Chapters downloaded but look tiny on the Kindle**
Double-page spreads are shrunk to fit the screen width. Rotate the Kindle in KOReader, or zoom.

## Limitations

- The target screen size is fixed to the Paperwhite (1072×1448).
- Only one oneshot per series is kept when several exist.
- There's no non-interactive mode yet (e.g. `dorobo get <id> --chapters 1-10`).

## Development

```bash
uv sync
uv run pytest
uv run dorobo
```

```
src/dorobo/
  api.py     MangaDex client, rate limiting, chapter de-duplication
  pack.py    page conversion and CBZ packing into the cache
  kindle.py  ssh + tar transfer to KOReader
  app.py     Textual screens
tests/test_core.py
```

`api.py`, `pack.py` and `kindle.py` don't depend on the UI, so a scriptable CLI could reuse them.

## Disclaimer

dorobo isn't affiliated with MangaDex, KOReader or Amazon. Chapters on MangaDex are uploaded by scanlation groups. Please support them, and buy the official release when one is available in your region. Use dorobo for personal reading, and follow MangaDex's [terms](https://mangadex.org/about) and your local laws.

## License

MIT. See [LICENSE](LICENSE).
