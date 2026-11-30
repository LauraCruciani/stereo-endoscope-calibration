# Stereo endoscope calibration

Tools to **record** a stereo endoscope (or any pair of V4L2 cameras) and **calibrate** it with a ChArUco board
or a chessboard. While you record, a live GUI shows which views are still missing.

![Live coverage GUI during an acquisition](docs/images/acquisizione.gif)

*The GUI on a synthetic stereo sequence (`esempi/genera_video_sintetico.py`). Each camera has a 3×3 grid
(red = no views, yellow = some, green = enough), the dots are corners from views already taken, and the
panel shows the coverage bars and the list of what is still missing.*

> The GUI, terminal messages and the field checklist are in **Italian**; this README is in English.

## What it does

- **Records the full stereo stream.** Both cameras are saved at full resolution (`camera_left.mp4`,
  `camera_right.mp4` + per-frame grab timestamps). Every frame is written before it is analysed, so the
  analysis can never alter or slow down the recording.
- **Guides the acquisition.** A view is kept automatically when the target is still and different enough
  from the views already kept. Each kept view is also saved as a lossless PNG pair. Coverage is tracked by:
  - image region (3×3 grid);
  - distance (far / medium / near);
  - tilt (frontal, and left / right / up / down side further away by more than 20°);
  - number of stereo views.

  The GUI then tells you what to do next, e.g. *"Scacchiera in alto a destra [DX]: 1/3"*.
- **Calibration targets:**
  - **ChArUco** boards, which can be *partially* visible: ideal for the image corners, where endoscope
    distortion is strongest. Orientation (e.g. 8×11 vs 11×8) and OpenCV's *legacy* pattern are detected
    automatically.
  - **Chessboards.** If you pass the number of squares instead of inner corners, it notices and fixes it.
- **Stereo calibration** (`calibra_stereo.py`):
  1. per-camera intrinsics with iterative outlier rejection;
  2. stereo with fixed intrinsics;
  3. joint refinement.

  It then runs quality checks:
  - RMS reprojection error;
  - epipolar error after rectification;
  - **metric scale check**: the triangulated square side compared with its nominal size in mm;
  - corner coverage.
- **Field workflow** (`ospedale_calibrazione.sh`): a menu-driven script for the operating room:
  - camera test (resolution, fps, USB bandwidth);
  - a **sequence** that records the ChArUco and then every chessboard in turn;
  - calibration of each session and of all sessions together;
  - a summary table and a full log.

## Example results

Synthetic data with known parameters (strong distortion, 4.5 mm baseline), ChArUco 8×11:

| | true | estimated |
|---|---|---|
| fx (left) | 1100.0 | 1100.0 |
| k1 (left) | −0.300 | −0.300 |
| baseline | 4.500 mm | 4.502 mm |
| stereo RMS / epipolar error | | 0.12 px / 0.04 px |
| scale (triangulated square side) | | +0.02 % |

Rectified pair: the same points lie on the same row in both images.

![Rectified pair](docs/images/rettifica.jpg)

Real ChArUco views from two USB webcams. A partial view still gives 35 of the 70 corners:

![ChArUco detection on real webcam views](docs/images/charuco_reale.jpg)

Per-view reprojection error; rejected views are shown in orange:

![Per-view errors](docs/images/errori_per_vista.png)

## Installation

Python ≥ 3.9 with OpenCV ≥ 4.8 (ChArUco detector API) and a Qt or GTK build of OpenCV for the GUI.

```bash
pip install -r requirements.txt     # or use your conda environment
```

Live capture uses V4L2, so it runs on Linux. Reviewing recorded videos and calibrating work on any platform.

## Quick start without cameras

```bash
# 1. synthetic stereo videos with known calibration (writes verita_a_terra.json with the true values)
python esempi/genera_video_sintetico.py --target charuco --out /tmp/sint

# 2. "acquire" from the videos (same GUI as live; add --no-gui to just print the report)
python acquisisci_calibrazione.py --left-video /tmp/sint/camera_left.mp4 \
    --right-video /tmp/sint/camera_right.mp4 --charuco 8x11@8:6 --output-dir /tmp/sessione

# 3. calibrate and compare with /tmp/sint/verita_a_terra.json
python calibra_stereo.py /tmp/sessione
```

## Live acquisition

```bash
python acquisisci_calibrazione.py --charuco 8x11@8:6:DICT_4X4_50          # /dev/video2 = left, /dev/video4 = right
python acquisisci_calibrazione.py --board 7x10@8 --cam-left 4 --cam-right 2
```

| option | meaning |
|---|---|
| `--charuco QXxQY@square_mm:marker_mm[:DICT]` | ChArUco, number of **squares** (e.g. `8x11@8:6`, default dictionary `DICT_4X4_50`) |
| `--board COLxROW@square_mm` | chessboard, number of **inner corners** (a board of 8×11 squares is `7x10`) |
| `--width/--height/--fps` | capture format (default 1920×1080 @ 25) |
| `--capture-fourcc MJPG\|default` | pixel format asked to the grabbers. Default MJPG: 1080p at 25–30 fps, where raw YUYV over USB2 is limited to about 10 fps. If a grabber can't deliver MJPG, both fall back to their default format |
| `--codec mp4v\|MJPG\|FFV1` | video codec (kept views are always saved as lossless PNG) |
| `--roi X Y W H` | useful image area for the coverage grid (default: automatic, black borders excluded) |
| `--target-views`, `--cell-views` | stereo views required (20) and views per grid cell (3) |

GUI keys: `q`/Esc save and quit · Space save the current pair as PNG · `g` toggle grid ·
`a` pause analysis (recording continues).

Output in `acquisizioni/<timestamp>/`:
- `camera_left.mp4` and `camera_right.mp4`;
- `camera_timestamps.csv`;
- `viste/*.png` (the kept views);
- `sessione.json` (per view: frame, corners with IDs, pose features, coverage);
- `report.txt`.

## Calibration

```bash
python calibra_stereo.py acquisizioni/<timestamp> [more sessions ...] [--model k1k2|k1k2k3|rational]
```

Several sessions (e.g. ChArUco + chessboards) can be calibrated together. Output in `<session>/calibrazione/`:

| file | content |
|---|---|
| `CalibrationParameters.xml` | `M_l, M_r, D_l, D_r, R, T` (T in mm, OpenCV convention `X_right = R·X_left + T`) + `E, F, R1, R2, P1, P2, Q` |
| `stereoParams.json` | the same parameters in JSON |
| `report.txt`, `report.json` | numbers + verdict (BUONO / ACCETTABILE / DA RIFARE = good / acceptable / redo) |
| `errori_per_vista.png`, `rettifica_check.jpg` | per-view errors and rectified pair with horizontal lines |

Things to check in the report:
- **T_x must be negative.** If it is positive, left and right are swapped.
- **The baseline must be plausible** for your hardware.
- **The scale error should be ≤ 1 %.** If it isn't, measure the printed squares with a caliper: printers often
  scale by 1–3 %.

## Field workflow (operating room)

```bash
cp config.local.example.sh config.local.sh    # set DATA (e.g. an external drive) and CONDA_ENV
bash ospedale_calibrazione.sh                 # full menu, sequence of all targets, everything saved under DATA
bash prova_stereocamera.sh                    # same script with webcam settings (640x480@15) for a dry run
```

The checklist used on site is [CHECKLIST_OSPEDALE.md](CHECKLIST_OSPEDALE.md) (Italian). It covers equipment,
setup, the left/right check, how to move the target, and acceptance thresholds. The list of targets is the
`TARGETS` array in `ospedale_calibrazione.sh`.

## Files

| file | role |
|---|---|
| `acquisisci_calibrazione.py` | recording + live coverage GUI (also reviews recorded videos) |
| `calibra_stereo.py` | mono + stereo calibration, checks, XML/JSON export |
| `scacchiere.py` | chessboard and ChArUco targets behind a common interface (corners + IDs) |
| `strumenti_ospedale.py` | camera test and calibration summary used by the field script |
| `ospedale_calibrazione.sh`, `prova_stereocamera.sh`, `acquisisci.sh` | launchers |
| `esempi/genera_video_sintetico.py` | synthetic stereo videos with ground truth |

## Notes and limitations

- **Software-synchronised frames.** The two grabbers are read one after the other (time offsets are in
  `camera_timestamps.csv`). That is why views are only kept while the target is still.
- **Approximate tilts.** The GUI estimates tilt with an approximate focal length (0.6 × image width,
  `--focal-px`). This is enough to judge coverage, but it is not a calibration.
- **Fixed focus and zoom.** A calibration is only valid for the focus and zoom used while recording, and as
  long as the camera head is not rotated on the optics.

## License

[MIT](LICENSE)
