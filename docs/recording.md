# Driving data recorder

Speed-gated collection of UVC dash video and decoded CAN on the Jetson, with an optional phone UI at `/record`. Recording does **not** require the web app; thresholds and paths persist in `~/.config/sonata-recorder/config.json`.

## What gets stored

Each **segment** (one speed-gated drive burst, or a forced test) is a directory:

```text
~/sonata/recordings/2026-11-30/20261130T154200Z/
  segment.json
  video.mp4          # fragmented H.264 (1 s fragments)
  can.jsonl          # decoded vehicle state @ 50 Hz
  frames.jsonl       # video PTS ↔ monotonic time index
```

Alignment uses `time.monotonic_ns()`. Match a video frame to CAN by taking the latest `can.jsonl` row with `t_mono_ns ≤` the frame’s `t_mono_ns` from `frames.jsonl`.

Power loss: if `RECORDING` is still present in a folder on the next boot, the service marks `segment.json` with `"clean": false` and removes the marker.

## Speed gate (defaults)

| Setting | Default |
|---------|---------|
| Start recording | speed **> 45 mph** for 0.5 s |
| Stop recording | speed **< 35 mph** for 3 s |
| Between 35–45 mph | keep recording if already active (hysteresis) |

Thresholds are configurable on `/record` and saved to the config file. Force **on/off** modes override the gate until set back to **Auto** (force mode is **not** saved across reboot).

Simulator mode (`python run.py --simulate`) uses a null video backend and the same default output path as on the Jetson.

## Storage and time

**Default output directory** (when `output_dir` is blank in config):

1. `SONATA_RECORDINGS_DIR` if set in the environment
2. `/mnt/ssd/sonata/recordings` if that directory exists (optional extra data disk)
3. Otherwise **`~/sonata/recordings`** (typical when you boot the Jetson from the SSD — no separate `/mnt/ssd` needed)

One-time setup as the user that runs the service (e.g. `jetson`):

```bash
mkdir -p ~/sonata/recordings
```

To use another path, set it on `/record` or in `~/.config/sonata-recorder/config.json` (`output_dir`), or export `SONATA_RECORDINGS_DIR` in the systemd unit.

Enable **chrony** so segment folder names use sensible wall time:

```bash
sudo apt install -y chrony
sudo systemctl enable --now chrony
```

## Boot services

```bash
sudo cp systemd/can0-listenonly.service /etc/systemd/system/
sudo cp systemd/sonata-can-dash.service /etc/systemd/system/
sudo systemctl edit --full sonata-can-dash.service   # paths / user
sudo systemctl daemon-reload
sudo systemctl enable --now can0-listenonly.service
sudo systemctl enable --now sonata-can-dash.service
```

Optional custom config path:

```text
ExecStart=.../python run.py --channel can0 --bitrate 500000 --recorder-config /home/jetson/.config/sonata-recorder/config.json
```

## Web UI

- Dashboard (existing): `http://<jetson-ip>:8080/`
- Recorder: `http://<jetson-ip>:8080/record`
- **Files:** `http://<jetson-ip>:8080/files` — browse segments, thumbnails, sync filters, delete, download, rsync push

### Mac push setup (fast LAN transfer)

The Jetson **pushes** to your Mac over SSH. There is **no password prompt** from the web UI (`BatchMode=yes`), so you need **SSH keys** once; after that Send/Refresh sync work unattended.

1. On the Mac: **System Settings → General → Sharing → Remote Login** ON. Note your Mac’s **LAN IP** (e.g. `192.168.1.42`), not `localhost`.

2. On the Jetson, as the **same Linux user that runs systemd** (check `User=` in `sonata-can-dash.service`):

```bash
whoami
ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519   # if ~/.ssh/id_ed25519 missing
ssh-copy-id YOUR_MAC_USER@MAC_LAN_IP
ssh YOUR_MAC_USER@MAC_LAN_IP "echo ok"    # should print ok without asking for a password
```

If `ssh-copy-id` is not installed: `sudo apt install openssh-client`.

3. On **/files**, set **Host** = Mac IP or hostname only (e.g. `192.168.1.42`, not `ryan@192.168.1.42`), **SSH user** = your Mac login, **Destination** = `~/sonata-recordings`. **Save**, then **Test SSH**.

4. **rsync error 255** almost always means SSH failed (no key, wrong user/IP, Remote Login off, Mac asleep, different Wi‑Fi). Fix with the `ssh` test above before using Send.

**Don’t want keys?** Run **`scripts/pull_recordings.sh` on the Mac** instead — the Mac pulls from the Jetson using *your* SSH key to the Jetson (opposite direction).

5. Use **Send** for selected segments (or **Select not synced** first). Progress appears on the page. Successfully sent segments are recorded in `~/.config/sonata-recorder/synced.json`.

6. If you copied data earlier with `pull_recordings.sh`, tap **Refresh sync** so those segments show as **Synced** (dry-run rsync against the Mac).

**Download** (browser on the Mac): one segment → `video.mp4`; multiple → one uncompressed `.tar`. Still-recording segments cannot be deleted, sent, or downloaded.

API (recorder + files enabled):

- `GET /api/recorder`, `PUT /api/recorder/config`, `POST /api/recorder/mode`
- `GET /api/files?synced=all|yes|no`
- `DELETE /api/files` body `{"segments":["day/stamp",…]}`
- `POST /api/files/download`, `POST /api/files/transfer`, `GET /api/files/transfer`
- `POST /api/files/sync-refresh`, `PUT /api/files/sync-config`
- `GET /api/files/{segment_id}/thumb`

## Video backend

On Jetson (aarch64), **GStreamer** + `nvv4l2h264enc` when available. Else **PyAV** + `libx264` (dev Mac). Override with:

```bash
export SONATA_VIDEO_BACKEND=gst   # or pyav, null
```

## Sync at home

On your Mac (same LAN as the Jetson):

```bash
export JETSON_HOST=192.168.x.x
chmod +x scripts/pull_recordings.sh
./scripts/pull_recordings.sh
```

Incomplete segments (still have `RECORDING`) are excluded.

## Local test (no car)

```bash
python run.py --simulate
# Open http://127.0.0.1:8080/record → Force on
# Segment appears under ./recordings/
```

Unit tests:

```bash
python -m unittest tests.test_recorder_trigger -v
```