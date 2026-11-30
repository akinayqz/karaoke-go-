# Karaoke

Self-hosted karaoke. One screen plays the queue; any phone on the same network adds, reorders and controls songs.

## Run

```sh
./start
```

The first run sets up a private Python environment in `.venv/`. It then prints two links:

| Link | For |
| --- | --- |
| `http://<this machine>:8686/` | the remote, on phones or a laptop |
| `http://localhost:8686/display` | the big screen |

The display also works from another computer: open `http://<this machine>:8686/display` there.

Needs Python 3.11+, `ffmpeg`, and Node or Deno (YouTube only).

## Use

**Display.** Open it on the screen that has the speakers and click once; browsers will not play sound before a click. When nothing is queued it shows a QR code for the remote. Keys: `Space` pause, `N` or `→` skip, `F` full screen.

**Remote.** The page is the search: look on Bilibili or YouTube, or paste a video link or BV id, and tap a result to queue it. Songs you have played before are listed under the empty search box.

The queue is a panel on the left, with the playing song and its controls at the top. The button in the top-left corner hides or shows it; on a phone it starts hidden and slides over the page. Drag a row by its grip to reorder. The button in the top-right corner switches between the light and dark theme. Until you press it, the page follows the device.

- **Key** shifts the pitch up or down by up to 6 semitones, live. It resets for each song.
- **Vocals** sets how much of the original voice is left: 100%, 75%, 50%, 25% or Off. It stays set between songs.
- **Bullet comments** scrolls Bilibili's viewer comments across the top of the picture. The switch appears for Bilibili songs that have any, and is off until you turn it on.

## Options

| Flag | Default | |
| --- | --- | --- |
| `--port` | `8686` | moves up to the next free port if taken |
| `--host` | `0.0.0.0` | `127.0.0.1` keeps it on this machine only |
| `--data` | `data` | where songs and the queue are kept |
| `--max-height` | `1080` | largest video to fetch |
| `--cookies-from-browser` | | e.g. `chrome`; uses that browser's logins. Without a Bilibili login some videos only come in 480p |
| `--no-stems` | | skip vocal separation |
| `--share` | | also give the remote a public link (see below) |

Anyone on the network can reach the remote; there is no login.

## Share

```sh
./start --share
```

This prints a third link, `https://<random words>.trycloudflare.com/`, and puts it in the display's QR code. It opens the remote from anywhere: a phone on mobile data, another Wi-Fi, or an app that will not open a plain `http://192.168…` address.

- Anyone who has the link can search, queue songs and control playback.
- Only the remote is shared. The display and the song files still answer only on your own network.
- The link is different on every start, and stops working when the server stops.
- It needs `cloudflared` (`brew install cloudflared`) but no Cloudflare account. The server keeps running on this machine; Cloudflare only relays visits to it.

## How it works

Each song is fetched once into `data/media/<site>/<id>/` and replayed from disk:

| File | |
| --- | --- |
| `video.mp4` | the video, played muted by the display |
| `audio.m4a` | the original soundtrack |
| `instrumental.m4a`, `vocals.m4a` | the soundtrack split in two by Demucs, a few seconds after download |
| `comments.json` | Bilibili only: the bullet comments Bilibili serves for the video when it is fetched (not its full history), as `[seconds, colour, text]` |
| `meta.json`, `thumb.jpg` | title, uploader, thumbnail |

The display decodes the audio itself and the video follows the audio clock. The vocal level is the volume of `vocals.m4a`. Until the split is ready, a centre-channel cut stands in; it is rougher, and does nothing on mono recordings. Key change is a time-domain pitch shifter (`karaoke/web/js/pitch.js`). At `localhost` it runs on the browser's audio thread. At any other address browsers do not allow that, so it runs on the page instead, which adds a little delay that the picture is shifted to match.

Searches drop anything shorter than 30 seconds or longer than 20 minutes.

## Layout

```
karaoke/
  cli.py        start-up and flags
  server.py     the room: queue, playback state, WebSocket, routes
  sources.py    Bilibili and YouTube search, Bilibili bullet comments
  share.py      the public link (Cloudflare quick tunnel)
  media.py      download, cache, vocal separation jobs
  stems.py      the Demucs worker (its own process)
  web/          the two pages, no build step
tests/
  pitch.test.mjs  numeric checks for the key changer: node tests/pitch.test.mjs
```
