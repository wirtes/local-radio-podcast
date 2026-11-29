# Local Radio Podcast

A small Python app that turns a root folder of MP3 directories into private podcast RSS feeds for your local network.

## Docker Quick Start

Install Docker with the Compose plugin on your host, then run these commands from this repository:

```sh
cp config.example.toml config.toml
```

Edit `config.toml`. Set `server.base_url` to the host's LAN address and published port, and set `feed.root_directory` to the **container** path `/podcasts`:

```toml
[server]
base_url = "http://192.168.1.25:8020"

[feed]
root_directory = "/podcasts"
timezone = "America/Denver"
```

Keep any other title, author, password, or feed settings you want from the example. Start the container with the absolute path to your existing podcast library:

```sh
export PODCAST_DIRECTORY="/absolute/path/to/Local Podcasts"
docker compose up -d --build
docker compose logs -f
```

Open `http://YOUR_HOST_LAN_IP:8020/`. Allow TCP port 8020 through the host firewall if needed. The container restarts automatically when Docker starts. Set `PODCAST_DIRECTORY` in your shell for subsequent Compose commands, or save `PODCAST_DIRECTORY="/absolute/path/to/Local Podcasts"` in a `.env` file beside `compose.yaml`.

Required host mounts:

| Host path | Container path | Access | Purpose |
| --- | --- | --- | --- |
| `./config.toml` (existing file) | `/config/config.toml` | Read only | Server and feed configuration |
| `$PODCAST_DIRECTORY` (existing directory) | `/podcasts` | Read only | Show folders, audio, artwork, and `_info.yaml` metadata |

Every immediate directory under the library becomes a show, as in the example below. No database or additional persistent volume is required. Library updates on the host are visible automatically; restart after changing configuration with `docker compose restart`. The process runs as UID/GID `10001:10001`; make sure that user can read the mounted files and traverse their directories. On Linux you can run with your host user's IDs using `docker compose run --rm --user "$(id -u):$(id -g)" --service-ports podcast` if the library is private to that user.

The image uses Gunicorn and listens on container port 8020; `server.host` and `server.port` apply only to the Python development server. To publish a different host port, change the Compose mapping (for example, `8080:8020`) and update `server.base_url` to match.

To run without Compose:

```sh
docker build -t local-radio-podcast:local .
docker run -d --name local-radio-podcast --restart unless-stopped \
  -p 8020:8020 \
  --mount "type=bind,source=$(pwd)/config.toml,target=/config/config.toml,readonly" \
  --mount "type=bind,source=$PODCAST_DIRECTORY,target=/podcasts,readonly" \
  local-radio-podcast:local
```

Run read-only maintenance commands through the same mounts:

```sh
docker compose run --rm podcast python app.py diagnose --podcast "Morning Show"
docker compose run --rm podcast python app.py repair-tags
docker compose run --rm podcast python scripts/create_info_yaml.py --config /config/config.toml --dry-run
```

To write tags or create metadata, first change the `/podcasts` mount to `read_only: false` in `compose.yaml` and ensure the container user has write permission. Then run the appropriate command with `--write` (tag repair) or without `--dry-run` (metadata creation). Restore the read-only mount afterward and run `docker compose up -d` to apply it to the server.

Stop and remove the container with `docker compose down`; the host library and configuration remain in place.

If your library uses symlinks, mount their targets at the paths those links resolve to inside the container as well. Podcast IDs and episode GUIDs are derived from absolute paths: moving an existing installation to `/podcasts` changes those IDs and feed URLs, so clients may need to resubscribe and may download episodes again. To preserve IDs, mount the library at its previous absolute path inside the container and use that path for `feed.root_directory` and the Compose mount target instead of `/podcasts`.

## Mount a Network Library Persistently on Debian

Mount the remote share on the Debian Docker host first, then bind that directory into the container. This example uses an SMB/CIFS share from a NAS, Windows server, or Samba server. Replace `192.168.1.50` and `Radio` with your server address and share name. The server must grant the account read access to the library.

Install the mount helper and create a mount point:

```sh
sudo apt update
sudo apt install -y cifs-utils
sudo mkdir -p /mnt/radio-library
sudo install -m 600 /dev/null /etc/radio-library.credentials
sudo nano /etc/radio-library.credentials
```

Enter the share credentials in that root-only file:

```ini
username=YOUR_SHARE_USERNAME
password=YOUR_SHARE_PASSWORD
# Optional, if required by your server:
# domain=YOUR_DOMAIN
```

Edit `/etc/fstab` with `sudo nano /etc/fstab` and add this as **one line**:

```fstab
//192.168.1.50/Radio /mnt/radio-library cifs credentials=/etc/radio-library.credentials,ro,uid=10001,gid=10001,forceuid,forcegid,file_mode=0440,dir_mode=0550,_netdev,nofail,x-systemd.automount 0 0
```

This mounts the share read-only, presents ownership matching the container user, and makes systemd mount it on access after reboot. `nofail` allows Debian to boot if the server is unavailable. Server-side permissions still apply. For share names containing spaces, use `\040` in the fstab entry. See Debian's [mount.cifs documentation](https://manpages.debian.org/trixie/cifs-utils/mount.cifs.8.en.html) for credentials and permission options.

Load and test the mount before starting Docker containers:

```sh
sudo systemctl daemon-reload
sudo systemctl start 'mnt-radio\x2dlibrary.automount'
sudo ls -la /mnt/radio-library/
findmnt -t cifs --target /mnt/radio-library
```

Confirm `findmnt` shows the remote CIFS source, then check that the expected show directories are present. From the project directory, add or update this entry in `.env`:

```dotenv
PODCAST_DIRECTORY=/mnt/radio-library
```

If the share contains a `Podcasts` subdirectory holding the shows, use `/mnt/radio-library/Podcasts` instead. Keep `feed.root_directory = "/podcasts"` in `config.toml`; that is the path inside the container. Start the app:

```sh
docker compose up -d --build
docker compose logs -f
```

If you previously exported `PODCAST_DIRECTORY` in your shell, run `unset PODCAST_DIRECTORY` first so the `.env` value takes effect.

### Ensure the Share Mounts Before Docker Starts

The Compose restart policy starts the container automatically on boot. To ensure Docker waits for the actual share mount before restoring containers, run `sudo systemctl edit docker.service` and add:

```ini
[Unit]
RequiresMountsFor=/mnt/radio-library
```

Then apply the dependency:

```sh
sudo systemctl daemon-reload
```

This affects the **entire Docker daemon**: at subsequent starts, Docker requires the share to mount successfully. Debian can still boot without the share, but Docker will fail to start until it becomes available. Restarting Docker now would interrupt running containers, so apply it at your next planned restart or reboot. systemd documents this ordering in [RequiresMountsFor](https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html#RequiresMountsFor=).

After reboot, verify with `sudo ls /mnt/radio-library/`, `findmnt -t cifs --target /mnt/radio-library`, and `docker compose ps`. If the share was unavailable during boot, restore network/server access, then run:

```sh
sudo systemctl start 'mnt-radio\x2dlibrary.mount'
sudo systemctl start docker
```

If you unmount and remount the share while the container is running, recreate the container afterward with `docker compose up -d --force-recreate` so its bind mount uses the current filesystem. The host mount is read-only as well as the Compose mount; maintenance that writes metadata or tags requires making both writable and granting write access on the server.

## Setup

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp config.example.toml config.toml
```

Edit `config.toml`:

- Set `server.base_url` to this computer's LAN URL, such as `http://192.168.1.25:8020`.
- Set `feed.root_directory` to the folder that contains your podcast folders.
- Adjust the library title, description, and author.
- Optionally set `server.main_page_password` to require a shared password for the homepage only.

Every immediate directory inside `feed.root_directory` becomes a separate podcast. For example:

```text
/Users/you/Music/Local Podcasts/
  Morning Show/
    cover.jpg
    Morning Show 2026/
      2026-03-04 episode-1.mp3
  Interviews/
    artwork.jpg
    Interviews 2026/
      2026-04-12 guest-a.mp3
```

Find your LAN IP on macOS with:

```sh
ipconfig getifaddr en0
```

## Run

```sh
.venv/bin/flask --app app run --host 0.0.0.0 --port 8020
```

Then open:

```text
http://YOUR_LAN_IP:8020/
```

The homepage shows podcast cards. Click a podcast title to open a pretty HTML episode page with audio players, or copy the raw `feed.xml` URL from the card.

If `server.main_page_password` is set, the homepage prompts for that password. Podcast detail pages, RSS feeds, audio files, and cover images stay reachable so podcast clients continue to work.

## Subscribe in Apple Podcasts

On the same local network, open Apple Podcasts and choose:

```text
File -> Follow a Show by URL...
```

Enter:

```text
http://YOUR_LAN_IP:8020/podcasts/PODCAST_ID/feed.xml
```

The homepage lists the feed URL for each podcast folder.

For Apple Podcasts and iPod syncing, subscribe to the specific podcast feed URL, not the homepage URL.
Each episode includes a stable non-permalink GUID, an item link, and an MP3 enclosure URL for better compatibility with older sync paths.

## Fix Podcast Covers

If podcast folders do not already have cover images, extract embedded MP3 artwork into each podcast root:

```sh
./podcast-cover-fixer.sh --dry-run
```

Write the artwork files:

```sh
./podcast-cover-fixer.sh --write
```

The script reads `config.toml`, scans each immediate podcast directory under `feed.root_directory`, and writes:

```text
artist.jpg
```

It skips any podcast directory that already has a top-level `.jpg` file. It searches MP3s recursively, so artwork inside year subdirectories is fine.
If no flag is specified, it prints usage and does not change files.

## Create Show Info Stubs

Create missing `_info.yaml` files for podcast folders. Run this through the project virtualenv so the script can import the app dependencies:

```sh
.venv/bin/python scripts/create_info_yaml.py --config config.toml
```

Preview without writing:

```sh
.venv/bin/python scripts/create_info_yaml.py --config config.toml --dry-run
```

Existing `_info.yaml` files are left unchanged.

The generated file looks like this:

```yaml
show: Morning Show
station: TBD

tags:
  - To Be Cataloged

# Local publish time for date-only episode filenames, in 24-hour HH:MM format.
publish_time: "07:00"

notes: |
  Free text.
```

Tags from `_info.yaml` appear on the homepage and can be used to filter the podcast list.
Set `publish_time` in each podcast's `_info.yaml` to that show's local airtime, such as `"07:00"` for a 7am show or `"21:00"` for a 9pm show.

## Repair MP3 Tags

Apple Podcasts may display the RSS feed correctly while iPod sync still reads stale embedded MP3 tags.
If sync shows repeated or wrong episode names, write filename-derived ID3 tags into the files.

Diagnose one podcast before changing files:

```sh
.venv/bin/python app.py diagnose --config config.toml --podcast "Gracyn Your Eardrums" --limit 3
```

This reports duplicate feed titles, GUIDs, enclosure URLs, and the current-vs-target ID3 tag status for the first few episodes.

Preview the changes:

```sh
.venv/bin/python app.py repair-tags --config config.toml
```

Preview one podcast only, using either the podcast title, slug, or full podcast ID:

```sh
.venv/bin/python app.py repair-tags --config config.toml --podcast "Modern Jetset"
.venv/bin/python app.py repair-tags --config config.toml --podcast modern-jetset
```

The preview reports each tag as `ADD`, `CHANGE`, or `OK`:

```text
DRY /path/to/Modern Jetset 2026/2026-03-04 Modern Jetset.mp3
  CHANGE Title (TIT2): old title -> 2026-03-04 Modern Jetset
  OK     Artist (TPE1): Modern Jetset
  ADD    Album (TALB): Modern Jetset 2026
  ADD    Date (TDRC): 2026-03-04
  ADD    Comment (COMM): 2026-03-04 Modern Jetset
```

Write the tags:

```sh
.venv/bin/python app.py repair-tags --config config.toml --write
```

Write tags for one podcast only:

```sh
.venv/bin/python app.py repair-tags --config config.toml --podcast "Modern Jetset" --write
```

Files that do not start with `YYYY-MM-DD` are reported as `SKIP no filename date` and are not modified, even when `--write` is used.

For files named like `2026-03-04 Modern Jetset.mp3`, this writes:

- Title: `2026-03-04 Modern Jetset`
- Date: `2026-03-04`
- Legacy date frames for older iPod/iTunes sync: year `2026`, day/month `0403`, track `20260304`
- Artist: the podcast folder name
- Album: the immediate parent folder name, such as `Modern Jetset 2026`

Tags are saved as ID3v2.3 for better compatibility with older iPods.
After tags are written, the feed's MP3 enclosure URLs include an updated file-version query string so podcast clients are encouraged to download the repaired file instead of reusing a cached copy.
Feed enclosure URLs also end with a readable episode filename, such as `2026-03-04-Modern-Jetset.mp3`, for better compatibility with older iPod/iTunes import paths.

## Run on Debian Startup

These commands assume the code lives at:

```text
/home/YOUR_USER/code/local-radio-podcast
```

Install Python tooling:

```sh
sudo apt update
sudo apt install -y python3 python3-venv python3-pip
```

Set up the app:

```sh
cd /home/YOUR_USER/code/local-radio-podcast
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.toml config.toml
```

Edit `config.toml`:

```sh
nano config.toml
```

Set `server.base_url` to the Debian machine's LAN URL and `feed.root_directory` to your podcast root:

```toml
[server]
base_url = "http://YOUR_DEBIAN_LAN_IP:8020"
host = "0.0.0.0"
port = 8020

[feed]
root_directory = "/path/to/your/podcast/root"
```

Create missing show metadata stubs:

```sh
.venv/bin/python scripts/create_info_yaml.py --config config.toml
```

Test it manually:

```sh
cd /home/YOUR_USER/code/local-radio-podcast
.venv/bin/flask --app app run --host 0.0.0.0 --port 8020
```

Then open:

```text
http://YOUR_DEBIAN_LAN_IP:8020/
```

Stop the manual server with `Ctrl+C`.

Create the systemd service:

```sh
sudo nano /etc/systemd/system/local-radio-podcast.service
```

Paste:

```ini
[Unit]
Description=Local Radio Podcast Server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=YOUR_USER
Group=YOUR_USER
WorkingDirectory=/home/YOUR_USER/code/local-radio-podcast
ExecStart=/home/YOUR_USER/code/local-radio-podcast/.venv/bin/flask --app app run --host 0.0.0.0 --port 8020
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Enable and start it:

```sh
sudo systemctl daemon-reload
sudo systemctl enable local-radio-podcast
sudo systemctl start local-radio-podcast
```

Check status:

```sh
sudo systemctl status local-radio-podcast
```

Follow logs:

```sh
journalctl -u local-radio-podcast -f
```

If a firewall is enabled, allow the app port:

```sh
sudo ufw allow 8020/tcp
```

## Behavior

- Every immediate directory inside `feed.root_directory` is exposed as a separate podcast.
- Hidden folders, virtualenv/cache folders, and folders without any `.mp3` files are ignored.
- Podcast folders can include `_info.yaml` metadata. Homepage tags are read from its `tags` section.
- Parsed `_info.yaml` tags are cached by the file's modified time and refreshed when the file changes.
- If `server.main_page_password` is set, only the homepage is password-protected.
- `/robots.txt` returns `User-agent: *` and `Disallow: /`.
- Each podcast recursively scans its own directory and year subdirectories for `.mp3` files.
- The first `.jpg` file in each podcast directory's top level is used as that podcast's cover image.
- Episode dates are read first from filenames that start with `YYYY-MM-DD`, such as `2026-03-04 Modern Jetset.mp3`.
- RSS `pubDate` values use `feed.timezone` from `config.toml`; set it to `America/Denver` for Mountain Time.
- Date-only episode filenames use each podcast's `_info.yaml` `publish_time` as their local RSS `pubDate` time. If a podcast does not set one, `feed.publish_time` is used as a fallback, defaulting to midnight.
- RSS items are sorted newest-first by filename date, then ID3 date metadata, then file modification time.
- Episode title, artist, album, date, comment/description, duration, and file size are read from MP3 metadata.
- When MP3 title metadata is missing or only repeats the filename, the filename becomes the episode title.
- MP3 files are served only when they were found inside the requested podcast directory.
- Feed and MP3 responses include no-store cache headers, and feeds are rebuilt from the podcast directories on every request.
- Artwork URLs include a file modified-time version query string and are cacheable for clients/CDNs.
