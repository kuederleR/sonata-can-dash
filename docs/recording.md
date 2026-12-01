# Driving data recorder

Speed-gated collection of UVC dash video and decoded CAN on the Jetson SSD, with an optional phone UI at `/record`. Recording does **not** require the web app; thresholds and paths persist in `~/.config/sonata-recorder/config.json` on the Jetson eMMC.

## What gets stored

Each **segment** (one speed-gated drive burst, or a forced test) is a directory:

```text
/mnt/ssd/sonata/recordings/2026-11-30/20261130T154200Z/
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

Simulator mode (`python run.py --simulate`) uses a null video backend and writes segments under `./recordings` unless the SSD mount exists.

## SSD and time

1. Mount the 2 TB SSD (example):

```bash
sudo mkdir -p /mnt/ssd
# /etc/fstab entry (adjust UUID and fs type):
# UUID=xxxx  /mnt/ssd  ext4  defaults,nofail  0  2
sudo mkdir -p /mnt/ssd/sonata/recordings
sudo chown jetson:jetson /mnt/ssd/sonata/recordings
```

2. Enable **chrony** so segment folder names use sensible wall time:

```bash
sudo apt install -y chrony
sudo systemctl enable --now chrony
```

The systemd unit does **not** require the SSD mount. If `/mnt/ssd/sonata/recordings` is missing, the recorder logs a warning and uses `./recordings` relative to the service working directory (avoid filling eMMC in production).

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

1. On the Mac: **System Settings → General → Sharing → Remote Login** (note your Mac’s LAN IP).
2. On the Jetson (as the service user, e.g. `jetson`):

```bash
ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519   # if needed
ssh-copy-id YOUR_USER@MAC_LAN_IP
```

3. On **/files**, set **Host**, **SSH user**, and **Destination path** (default `~/sonata-recordings`), then **Save sync target**.

4. Use **Send** for selected segments (or **Select not synced** first). Progress appears on the page. Successfully sent segments are recorded in `~/.config/sonata-recorder/synced.json`.

5. If you copied data earlier with `pull_recordings.sh`, tap **Refresh sync** so those segments show as **Synced** (dry-run rsync against the Mac).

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