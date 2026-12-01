# Sonata CAN Dashboard

Live vehicle data for a **2017 Hyundai Sonata Limited (LF, 2.4L, no ADAS)** on an **NVIDIA Jetson Orin Nano Super**.

A Python service passively sniffs the C-CAN broadcast (500 kbps, SocketCAN) via OBD-II pins 6/14, decodes the opendbc `hyundai_2015_ccan` signal set, and serves a mobile-first web dashboard on the local network.

## Architecture

```text
  ┌─────────┐   OBD-II 6/14    ┌──────────────┐   SocketCAN    ┌────────────┐
  │  Sonata │ ───────────────► │ CAN adapter  │ ─────────────► │   Jetson   │
  │  C-CAN  │   500 kbps RX    │ (SPI or J17) │    can0 RX     │            │
  └─────────┘                  └──────────────┘                │ can_reader │
                                                                │     │      │
                                                                │     ▼      │
                                                                │ dashboard  │
                                                                │  :8080     │
                                                                └─────┬──────┘
                                                                      │ Wi-Fi
                                                                      ▼
                                                               ┌────────────┐
                                                               │   Phone    │
                                                               │  browser   │
                                                               └────────────┘
```

**Listen-only:** the reader never transmits CAN frames to the vehicle bus.

## Quickstart (simulator — no car needed)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run.py --simulate
```

Open **http://127.0.0.1:8080** (or `http://<host-ip>:8080` from your phone on the same network). Values update live; the layout targets ~390px phone width.

## On-car

1. Wire OBD-II per [docs/wiring.md](docs/wiring.md).
2. Bring up SocketCAN per [docs/jetson-setup.md](docs/jetson-setup.md) (`listen-only on`, 500000).
3. Confirm traffic: `candump can0`
4. Run:

```bash
python run.py --channel can0 --bitrate 500000
```

5. On your phone (same Wi-Fi as the Jetson, or phone hotspot): **http://\<jetson-ip\>:8080**

## Driving data recorder

On the Jetson, the same `run.py` service records **hardware-encoded UVC video** and **decoded CAN** to the SSD when speed goes above **45 mph** and stops below **35 mph** (configurable, persisted on eMMC). Monitor and tweak at **http://\<jetson-ip\>:8080/record** — the web UI is optional; recording runs without it. Browse, sync, and delete segments at **http://\<jetson-ip\>:8080/files**.

See [docs/recording.md](docs/recording.md) for SSD mount, `chrony`, systemd units, and pulling segments home with `scripts/pull_recordings.sh`.

Built-in gear maps cover Sonata LF (`TCU11`/`TCU12`). Optional override if labels are wrong:

```bash
python -m can_reader.calibrate_gear --channel can0
```

Writes `gear_map.json` in the repo root. The dashboard **CAN IDs (age)** strip shows which IDs are present (`TCS13` is miss on this car’s OBD tap).

Brake: TCS13 is miss on this OBD tap; dashboard uses **EMS12 `BRAKE_ACT == 2`** (1 = released). Re-probe if needed:

```bash
python -m can_reader.probe_brake --channel can0 --duration 25
```

See [docs/RESEARCH-brake-signal.md](docs/RESEARCH-brake-signal.md).

## What the dashboard shows

- Vehicle speed (mean of wheel speeds, km/h)
- Four wheel speeds, steering angle + rate
- Brake indicator, turn signals L/R, gear, throttle %
- Health: interface name, frames/sec, last-frame age, checksum error count

## Ego lane tracking (local video)

A CULane-trained row-anchor network (Ultra-Fast-Lane-Detection, ResNet-18) finds lane points in the image. Each ego edge is smoothed onto its own points, so both sides stay on the paint together. Each line has its own certainty, which drops when that line jiggles: the overlay draws both edges electric blue and shifts a line toward gray as its certainty falls. The shaded lane between them is the near-field region. Homography is only used afterward to fill meter fields (`d0`, width, heading).

Place footage at `media/dash_footage.mp4` (gitignored; see `media/README.md`). Weights live at `lanes/models/culane_res18.pth` (gitignored, ~170MB). If that file is missing:

```bash
pip install gdown
gdown 1zXBRTw50WOzvUp6XKsi8Zrk3MUC3uFuq -O lanes/models/culane_res18.pth
```

```bash
# Overlay on the footage. Lines are in image space.
python -m lanes.tools.run_video \
  --video media/dash_footage.mp4 \
  --save-overlay out/overlay.mp4

# Optional: set the ground plane so d0 / width are in meters
python -m lanes.tools.bev_calibrator
# open http://127.0.0.1:8090 — drag trapezoid corners, Save
```

## Layout

| Path | Role |
|---|---|
| `can_reader/` | SocketCAN listen-only reader, data-driven decode table, simulator, gear calibrator |
| `dashboard/` | FastAPI + plain HTML/CSS/JS (WebSocket live updates) |
| `lanes/` | Ego lane tracker, BEV calibrator, offline video runner |
| `run.py` | Starts reader + recorder + dashboard |
| `recorder/` | Speed-gated segments (video + CAN JSONL) |
| `docs/recording.md` | SSD, speed gate, sync, Jetson video pipeline |
| `docs/jetson-setup.md` | JetPack, SPI vs J17/MTTCAN, systemd |
| `docs/wiring.md` | OBD pins, termination, polarity |
| `docs/RESEARCH-*.md` | Signal table and Jetson research this build is based on |

## Known gaps (out of scope)

- **Yaw rate** — not in `hyundai_2015_ccan` for this car; see `can_reader/yaw_stub.py` for a future derived-yaw / IMU hook.
- **Radar / FCW vision** — this car has no SCC radar; not part of this build.
- **LDW / CAN fusion / Docker** — lane tracker is video-only for now; CAN warn logic and Jetson packaging come later.

## License / provenance

Signal layouts come from comma.ai [opendbc](https://github.com/commaai/opendbc) `hyundai_2015_ccan.dbc`, validated against a 2017 LF Sonata. See the research docs for citations.
