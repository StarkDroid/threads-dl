# threads-dl

A command-line downloader for **Threads** and **X (Twitter)** videos and images that grabs the **highest-quality rendition the platform actually serves** — not the low-res file the web player hands your browser.

[![ci](https://github.com/StarkDroid/threads-dl/actions/workflows/ci.yml/badge.svg)](https://github.com/StarkDroid/threads-dl/actions/workflows/ci.yml)
[![license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![python](https://img.shields.io/badge/python-3.9%2B-blue.svg)](pyproject.toml)

```
$ threads-dl https://www.threads.com/share/FFTcRYbBm
-> https://www.threads.com/share/FFTcRYbBm
  resolved: https://www.threads.com/@artha1335h3/post/DUdIwZsgduZ
  post: DUdIwZsgduZ - 2 item(s): 2 video, 0 image
  [1] video - DASH 1200x1600 @ 2416 kb/s
    saved artha1335h3_DUdIwZsgduZ_01_1200x1600.mp4 (1.1 MB)
  [2] video - DASH 1080x1920 @ 6146 kb/s
    saved artha1335h3_DUdIwZsgduZ_02_1080x1920.mp4 (2.9 MB)

$ threads-dl https://x.com/RikkiAje__/status/2123666185245827287
-> https://x.com/RikkiAje__/status/2123666185245827287
  resolved: https://x.com/RikkiAje__/status/2123666185245827287
  post: 2123666185245827287 (@RikkiAje__) - 1 item(s): 1 video, 0 image
  [1] video <- MP4 1920x1080 @ 10368 kb/s
    saved RikkiAje___2123666185245827287_01_1920x1080.mp4 (19.8 MB)
```

## Why this exists

The `<video>` element on a Threads post plays a **progressive MP4 that is often 360×480**, regardless of the upload quality. The same page also embeds a **DASH manifest** with renditions up to the original resolution. Most "Threads downloader" sites and generic tools stop at the first file and hand you the 360p version.

`threads-dl` reads the manifest, sorts the renditions, and downloads the best one — video and audio as separate tracks, muxed with `ffmpeg`.

X posts work the same way: the public embed payload exposes a ladder of MP4 renditions up to the original upload, and the tool takes the highest-bitrate one instead of whatever the player chose. Image-only posts download their photos automatically; `--images` adds photos from posts that also contain video.

It also handles the annoying parts:

- `/share/XXXX` links are resolved to real posts (they only redirect for mobile user agents)
- the post data is only server-rendered when the request carries `Sec-Fetch-*` headers, so a plain `curl` just gets an empty JS shell
- Threads serves VP9, which QuickTime and Safari cannot open, so output is re-encoded to H.264 by default
- X videos are already H.264, so they are saved untouched unless you trim, drop audio, or ask for an encode
- image-only posts download automatically at original size; `--images` adds images from posts that also contain video

## Install

Requires **Python 3.9+** on Linux, macOS or Windows. `ffmpeg` is optional but strongly recommended (see [below](#ffmpeg)).

```bash
# recommended: isolated install, exposes the `threads-dl` command
pipx install git+https://github.com/StarkDroid/threads-dl

# or with uv
uv tool install git+https://github.com/StarkDroid/threads-dl

# or plain pip
python3 -m pip install --user git+https://github.com/StarkDroid/threads-dl
```

From a local clone:

```bash
git clone https://github.com/StarkDroid/threads-dl
cd threads-dl
python3 -m pip install --user .
```

No install at all — it is a single file with no third-party dependencies:

```bash
git clone https://github.com/StarkDroid/threads-dl
python3 threads-dl/threads_dl.py <url>
```

### ffmpeg

Used to mux split audio/video, to produce H.264, and to download HLS-only X videos. Without it, Threads VP9 downloads still work but may not open in QuickTime/Safari, videos with a separate audio track will be saved without sound, and X posts that only expose HLS cannot be downloaded.

| OS | Command |
|---|---|
| macOS | `brew install ffmpeg` |
| Debian/Ubuntu | `sudo apt install ffmpeg` |
| Fedora | `sudo dnf install ffmpeg` |
| Arch | `sudo pacman -S ffmpeg` |
| Windows | `winget install Gyan.FFmpeg` (or `choco install ffmpeg`) |

## Updating

```bash
# pipx (the recommended install)
pipx reinstall threads-dl

# uv tool
uv tool upgrade threads-dl --reinstall

# pip --user
python3 -m pip install --user --force-reinstall --no-deps \
  git+https://github.com/StarkDroid/threads-dl

# local clone or symlink
git pull --ff-only
```

`threads-dl` is installed from git rather than PyPI, so `pipx upgrade threads-dl` can report "already at latest version" without changing anything. `pipx reinstall` re-clones the repository and reliably picks up the newest commit.

To stay on a specific release instead of the tip of `main`, install its tag:

```bash
pipx install --force "git+https://github.com/StarkDroid/threads-dl@v1.7.0"
```

Then confirm the version with `threads-dl --version`.

Maintainers cut a release by bumping `__version__` in `threads_dl.py`, committing, then tagging the version:

```bash
git commit -am "chore: release v1.7.0"
git tag -a v1.7.0 -m "v1.7.0"
git push origin main --tags
```

## Usage

```bash
# one Threads post
threads-dl https://www.threads.com/@user/post/ABC123

# a /share/ link works too - it gets resolved for you
threads-dl https://www.threads.com/share/FFTcRYbBm

# one X (Twitter) post - x.com and twitter.com links both work
threads-dl https://x.com/user/status/1234567890
threads-dl https://twitter.com/user/status/1234567890

# mix platforms in one run
threads-dl https://www.threads.com/@user/post/ABC123 https://x.com/user/status/1234567890

# several posts in one run
threads-dl URL1 URL2 URL3 -o ~/Videos

# a file of links, one per line, '#' starts a comment
threads-dl -f links.txt -o ~/Videos

# links from the clipboard (macOS shown; use xclip/xsel on Linux, Get-Clipboard on Windows)
pbpaste | threads-dl -f -

# inspect the renditions without downloading anything
threads-dl URL --list

# a carousel with several videos: grab only the second one
threads-dl URL --video 2

# or a few of them (numbers as shown by --list)
threads-dl URL --video 1,3-4

# video only: skip the audio track entirely
threads-dl URL --no-audio

# image-only posts download automatically; this also adds images to video posts
threads-dl URL --images

# or only chosen image positions (same [N] numbering as --video/--list)
threads-dl URL --images 2,3-4

# trim to a time range (SS, MM:SS or HH:MM:SS[.mmm])
threads-dl URL --start 00:12 --end 00:34.5

# start-only or end-only also work
threads-dl URL --start 00:05
threads-dl URL --end 00:20

# save under a custom name (extension is added for you)
threads-dl URL --name my-clip
```

```
  [1] video - DASH 1200x1600 @ 2416 kb/s
         720x960     235 kb/s  vp09.00.31.08.00.06.06.06.00
         720x960    1595 kb/s  vp09.00.31.08.00.06.06.06.00
         1200x1600  2416 kb/s  vp09.00.40.08.00.06.06.06.00
```

For X the ladder is listed from the embed payload:

```
  [1] video <- MP4 1920x1080 @ 10368 kb/s
          480x270     256 kb/s  avc1
          640x360     832 kb/s  avc1
         1280x720    2176 kb/s  avc1
         1920x1080  10368 kb/s  avc1
```

### Options

| Flag | Description |
|---|---|
| `URLS...` | One or more Threads post / `/share/` links or X post links |
| `-f, --file FILE` | Read links from a file, one per line (`-` for stdin) |
| `-o, --output-dir DIR` | Where to save files (default: current directory) |
| `--name NAME` | Save the video under this name (`.mp4` added automatically). One post at a time |
| `--max-height N` | Cap vertical resolution, e.g. `1080` (default: no cap) |
| `--video N[,N...]` | Download only these videos, by the `[N]` number shown by `--list` (`2`, `1,3-4`). Applies to every post in a batch |
| `--start TIME` | Trim from this timestamp (`SS`, `MM:SS` or `HH:MM:SS[.mmm]`) |
| `--end TIME` | Trim to this timestamp (same formats as `--start`) |
| `--list` | Print the available video and image renditions and exit |
| `--images [N...]` | Download all images, or only the listed `[N]` positions (`--images 2,3-4`). Image-only posts are automatic |
| `--force` | Re-download even when the output file already exists |
| `--h264` | Force an H.264 re-encode (already the default for Threads VP9 sources) |
| `--copy` | Threads: keep the original VP9 bitstream — much faster, VLC/IINA only |
| `--no-audio` | Video only: do not download or mux audio (silent, smaller) |
| `--crf N` | H.264 quality, lower is better (default `15`, `0` = lossless) |
| `--preset NAME` | x264 preset (default `slow`, `veryslow` for maximum efficiency) |
| `--progressive` | Threads: ignore DASH, take the player's MP4 (usually lower resolution) |
| `--cookies FILE` | Netscape `cookies.txt` for Threads private/login-only posts |
| `--cookie STRING` | Raw `Cookie:` header value |
| `--cookies-from-browser NAME` | `chrome`, `firefox`, `edge`, `brave`, `arc`, `safari` |
| `-V, --version` | Print version |

Trimming needs `ffmpeg`. Cuts are frame-accurate by default because they are folded into an H.264 encode. With `--copy` the streams are copied instead, which is faster but cuts snap to the nearest keyframe at or before the requested timestamp.

X support reads public posts through X's embed/syndication endpoint. It does not need cookies, and it does not cover private or protected accounts.

Browser cookie import needs one optional dependency:

```bash
pipx inject threads-dl browser_cookie3
# or: python3 -m pip install --user "browser_cookie3"
```

## How it works

1. **Resolve** — Threads `/share/` links are fetched with an iPhone user agent, which returns a `302` to the canonical `/@user/post/CODE` URL. X post IDs are read directly from `/status/<id>` URLs.
2. **Parse** — the Threads page is fetched with `Sec-Fetch-*` headers so it server-renders the post JSON; the media object is extracted from the embedded `<script type="application/json">` payloads and duplicate fragments are merged by media `pk`. For X, the public embed payload from `cdn.syndication.twimg.com` is read, including `mediaDetails` and `photos`.
3. **Select** — for each Threads carousel item the `video_dash_manifest` is parsed, the representation with the largest frame (then highest bitrate) is picked, and the highest-bitrate audio track is chosen. For X the highest-bitrate MP4 variant is picked, respecting `--max-height`; HLS is used only when no MP4 is offered.
4. **Fetch** — downloads with HTTP range resume; interrupted runs continue from a `.part` file. HLS-only X videos are fetched with `ffmpeg`.
5. **Mux/encode** — `ffmpeg -c copy` merges Threads tracks, then VP9 is re-encoded to H.264 at CRF 15 / preset slow unless `--copy` is given. X MP4s are already H.264 and are saved untouched; trims and `--h264` trigger an encode.

## Quality and file size

Threads only publishes a fixed ladder per post. `--list` shows it, and `threads-dl` always takes the top rung; there is nothing higher to request. X posts expose a similar ladder (for example 480×270, 640×360, 1280×720 and 1920×1080); `--max-height` caps it and the default is the largest available.

For Threads, because sizes are not the constraint here, the default encode is **visually lossless** (CRF 15, `-preset slow`, `yuv420p`, `+faststart`), which typically costs 2–5× the source bitrate. A 5-second 1200×1600 clip lands around 5–6 MB.

If you want the original Threads bitstream exactly, byte for byte, use `--copy` — the file stays VP9 and needs VLC, IINA, mpv, or a browser to play. X downloads are already the original H.264 MP4, so no re-encode happens unless you trim or pass `--h264`.

For images, Threads publishes several candidates per photo; `threads-dl` picks the one matching the original upload dimensions. X photos are requested with `name=orig`. Files keep their native extension (`.jpg`, `.png`, `.webp`), so nothing is re-encoded or converted to a smaller rendition.

## Output files

```
<username>_<post-id>_<index>_<WxH>.mp4
artha1335h3_DUdIwZsgduZ_01_1200x1600.mp4
RikkiAje___2123666185245827287_01_1920x1080.mp4
```

Carousel images and X photos become `<username>_<post-id>_<index>.<ext>`, where the extension matches the source (`.jpg`, `.png`, or `.webp`). Existing files are skipped, so re-running the same command only fetches what is missing.

Carousel items keep their post order in the `[N]` listing and in the filename index, so `--video 2` always means the second item and saves `..._02_...mp4`. Images are unaffected by `--video`; they download automatically in image-only posts and with `--images` in posts that also contain video. Use `--images 2,3` to keep only those image positions, and `--list` to inspect them.

Trimmed files include the window in the name, e.g. `<username>_<post-id>_01_1080x1920_trim_12s-34.5s.mp4`, so different trims of the same post do not overwrite or skip each other. Trim windows apply to videos only; images are unaffected.

With `--name myclip`, a single video is saved as `myclip.mp4`. If the post has more than one selected video, the item index is appended (`myclip_01.mp4`, `myclip_02.mp4`). Names are sanitized, a trailing `.mp4` is accepted, and the automatic trim suffix is dropped because you chose the name. `--name` applies to videos and is limited to one post per run; images keep their default names.

Exit codes: `0` success, `1` at least one post failed, `2` bad invocation. Failures are reported per post at the end, and one bad link never aborts the rest of the batch.

## Limitations

- **Threads: public posts by default.** Private, deleted, or age-gated posts need cookies (`--cookies-from-browser`). Even then, Threads may refuse.
- **X: public posts only.** X support uses the public embed/syndication endpoint; private, protected, or deleted posts and age-gated media are not available, with or without cookies.
- **One post at a time.** Pointing it at a profile URL does not walk a timeline. For X, only the linked post's own media is included; videos or photos in a quoted tweet or the rest of a thread are not.
- **Signed URLs expire.** Links are fetched fresh on every run, so just re-run rather than saving old URLs.
- **Rate limits.** Posts are processed sequentially on purpose; hammering either endpoint gets you throttled.
- **X HLS fallback.** A small number of X videos expose only HLS; those need `ffmpeg`, and `--max-height` cannot be applied to the HLS ladder.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| File will not open in QuickTime or Safari | It is Threads VP9. Install `ffmpeg` and re-run (or drop `--copy`). |
| `! failed: 404` | Post deleted, private, or the URL is wrong. For Threads, try `--cookies-from-browser`. |
| `no media data in the page` | Threads login wall. Supply cookies. |
| `no media in this X post` | Text-only post, deleted/protected account, or the media lives in a quoted tweet. |
| X download says HLS needs `ffmpeg` | That post has no direct MP4 variant. Install `ffmpeg`. |
| No audio in the output | `ffmpeg` missing — Threads audio is a separate stream and needs muxing. |
| Encoding is slow | Expected at CRF 15 / `slow`. Use `--preset medium` or `--copy`. |

## Development

```bash
python3 -m unittest discover -s tests -v
```

CI runs the suite plus a CLI smoke test on Ubuntu, Windows, and macOS (Python 3.9 and 3.12), and verifies the packaged `threads-dl` console script installs and runs.

## Legal

For personal and archival use. Respect copyright and the Terms of Service of the platforms involved; do not redistribute other people's content. This project is not affiliated with Meta, Threads, X Corp, or Twitter.

## License

[MIT](LICENSE)
