#!/usr/bin/env python
"""Acquisizione stereo per la calibrazione dell'endoscopio, con guida alla copertura delle viste.

Cosa fa (modalita' LIVE, default):
  * apre i due video converter / camere (V4L2, default /dev/video2 = SX e /dev/video4 = DX),
  * registra SEMPRE e SUBITO i due video completi a piena risoluzione (camera_left / camera_right)
    + camera_timestamps.csv; l'analisi non tocca mai i frame registrati,
  * in parallelo cerca la scacchiera, e quando la vista e' ferma e diversa da quelle gia' prese
    la aggiunge alle "viste utili" (salva anche la coppia PNG lossless in viste/),
  * la GUI mostra quanta copertura c'e' (posizione nell'immagine, distanza, inclinazione,
    viste stereo) e cosa manca.

Tasti GUI:  q / ESC = termina e salva   SPAZIO = salva a mano la coppia corrente in PNG
            g = griglia on/off          a = analisi on/off (la registrazione continua sempre)

Esempi:
  python calibrazione_endoscopio/acquisisci_calibrazione.py --board 9x6@5
  python calibrazione_endoscopio/acquisisci_calibrazione.py --cam-left 4 --cam-right 2 --board 9x6@5 --board 11x8@3
  # rivedere video gia' registrati (nessuna registrazione):
  python calibrazione_endoscopio/acquisisci_calibrazione.py --left-video L.mp4 --right-video R.mp4 --board 9x6@5

  # ChArUco 8x11 quadrati, lato 8 mm, marker 6 mm, dizionario 4x4:
  python calibrazione_endoscopio/acquisisci_calibrazione.py --charuco 8x11@8:6:DICT_4X4_50

--board COLONNExRIGHE = angoli INTERNI (una scacchiera 10x7 quadrati -> 9x6), @mm = lato del quadrato.
--charuco QXxQY@lato_mm:marker_mm[:DIZIONARIO] = QUADRATI della ChArUco; va bene anche vista in parte.
Piu' bersagli (--board/--charuco ripetuti): vengono provati tutti (prima quello trovato per ultimo).
"""
import argparse
import csv
import json
import math
import shutil
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from scacchiere import make_board, parse_charuco, parse_chessboard  # noqa: E402
WINDOW = 'Calibrazione endoscopio'
EYES = ('left', 'right')
EYE_IT = {'left': 'SX', 'right': 'DX'}

# ----------------------------------------------------------------------------- requisiti di copertura
GRID = 3                       # griglia GRIDxGRID sull'area utile dell'immagine
ROW_NAMES = ['in alto', 'al centro', 'in basso']
COL_NAMES = ['a sinistra', 'al centro', 'a destra']
SIZE_BINS = [  # (chiave, etichetta, min, max) su size = sqrt(area scacchiera / area utile)
    ('lontana', "LONTANA (piccola, < 30% dell'immagine)", 0.0, 0.30),
    ('media', 'a distanza MEDIA (30-50%)', 0.30, 0.50),
    ('vicina', "VICINA (grande, > 50% dell'immagine)", 0.50, 10.0),
]
TILT_MIN = 20.0                # gradi per contare come "inclinata"
FRONTAL_MAX = 12.0
TILT_BINS = [  # (chiave, etichetta, funzione)
    ('frontale', 'FRONTALE (parallela al sensore)', lambda lr, ud: max(abs(lr), abs(ud)) < FRONTAL_MAX),
    ('dx_lontano', "inclinata: lato DESTRO piu' lontano (>20 gradi)", lambda lr, ud: lr > TILT_MIN),
    ('sx_lontano', "inclinata: lato SINISTRO piu' lontano (>20 gradi)", lambda lr, ud: lr < -TILT_MIN),
    ('basso_lontano', "inclinata: lato in BASSO piu' lontano (>20 gradi)", lambda lr, ud: ud > TILT_MIN),
    ('alto_lontano', "inclinata: lato in ALTO piu' lontano (>20 gradi)", lambda lr, ud: ud < -TILT_MIN),
]


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--board', type=parse_chessboard, action='append', default=[],
                   help='scacchiera: angoli interni COLxRIG[@lato_mm], ripetibile')
    p.add_argument('--charuco', type=parse_charuco, action='append', default=[],
                   help='ChArUco: QUADRATI QXxQY@lato_mm:marker_mm[:DICT_4X4_50], es. 8x11@8:6, ripetibile')
    p.add_argument('--cam-left', type=int, default=2)
    p.add_argument('--cam-right', type=int, default=4)
    p.add_argument('--width', type=int, default=1920)
    p.add_argument('--height', type=int, default=1080)
    p.add_argument('--fps', type=float, default=25)
    p.add_argument('--capture-fourcc', default='MJPG',
                   help='formato chiesto ai converter (default MJPG: 1080p a 25-30 fps; YUYV su USB2 arriva a 10 fps). '
                        'Se non funziona si torna da soli al formato del converter; "default" = non chiederlo')
    p.add_argument('--codec', choices=['mp4v', 'MJPG', 'FFV1'], default='mp4v',
                   help='mp4v (.mp4, come la pipeline) | MJPG (.avi, meno compresso) | FFV1 (.avi lossless, pesante)')
    p.add_argument('--left-video', type=Path, help='modalita\' revisione: video sinistro gia\' registrato')
    p.add_argument('--right-video', type=Path)
    p.add_argument('--stride', type=int, default=3, help='revisione: analizza un frame ogni N')
    p.add_argument('--output-dir', type=Path, default=None,
                   help='default calibrazione_endoscopio/acquisizioni/<data_ora>')
    p.add_argument('--roi', type=int, nargs=4, metavar=('X', 'Y', 'W', 'H'),
                   help='area utile dell\'immagine per la copertura (default: automatica, esclude i bordi neri)')
    p.add_argument('--focal-px', type=float, default=None,
                   help='focale approssimata in px per stimare le inclinazioni (default 0.6*larghezza)')
    p.add_argument('--target-views', type=int, default=20, help='viste stereo minime (e per camera)')
    p.add_argument('--cell-views', type=int, default=3, help='viste minime per cella della griglia')
    p.add_argument('--novelty', type=float, default=0.2, help='diversita\' minima per accettare una nuova vista')
    p.add_argument('--still', type=float, default=0.04,
                   help='velocita\' massima degli angoli (frazione della larghezza al secondo) per dire "ferma"')
    p.add_argument('--max-blur', type=float, default=None,
                   help='scarta viste con sharpness (cv2.estimateChessboardSharpness, px) sopra questa soglia')
    p.add_argument('--analysis-width', type=int, default=960, help='larghezza usata per cercare la scacchiera')
    p.add_argument('--no-gui', action='store_true', help='solo revisione: niente finestra, stampa il report')
    args = p.parse_args()
    args.board = args.board + args.charuco
    if not args.board:
        p.error('indica il bersaglio: --board COLxRIG@mm (scacchiera) e/o --charuco QXxQY@mm:marker_mm')
    if len({b['name'] for b in args.board}) != len(args.board):
        p.error('bersagli ripetuti')
    args.review = args.left_video is not None or args.right_video is not None
    if args.review and (args.left_video is None or args.right_video is None):
        p.error('in revisione servono sia --left-video sia --right-video')
    if args.no_gui and not args.review:
        p.error('--no-gui solo in revisione: in live la GUI serve per fermare la registrazione')
    if not args.review and args.cam_left == args.cam_right:
        p.error('--cam-left e --cam-right devono essere diversi')
    return args


# ----------------------------------------------------------------------------- sorgenti di frame
def fourcc_name(value):
    value = int(value)
    return ''.join(chr((value >> 8 * i) & 255) for i in range(4))


class LiveStereoSource:
    """Unico proprietario delle due VideoCapture: registra OGNI coppia, poi la pubblica."""

    def __init__(self, args, out_dir):
        self.devices = [f'/dev/video{args.cam_left}', f'/dev/video{args.cam_right}']
        for dev in self.devices:
            if not Path(dev).exists():
                present = sorted(str(p) for p in Path('/dev').glob('video*'))
                raise SystemExit(f'[ERRORE] {dev} non esiste. Dispositivi presenti: {present}')
        fourcc = None if str(args.capture_fourcc).lower() in ('', 'default', 'none') else args.capture_fourcc
        self.caps = self._open(cv2, args, fourcc)
        if fourcc:
            got = [fourcc_name(c.get(cv2.CAP_PROP_FOURCC)) for c in self.caps]
            frames_ok = all(c.read()[0] for c in self.caps)
            if not frames_ok or any(g.upper() != fourcc.upper() for g in got):
                print(f'[ATTENZIONE] formato {fourcc} non disponibile (ottenuto {got}, frame ok={frames_ok}): '
                      'uso il formato di default dei converter', flush=True)
                for c in self.caps:
                    c.release()
                self.caps = self._open(cv2, args, None)
        self.meta = []
        for dev, cap in zip(self.devices, self.caps):
            m = {'device': dev, 'width': int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                 'height': int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)), 'fps': cap.get(cv2.CAP_PROP_FPS),
                 'fourcc': fourcc_name(cap.get(cv2.CAP_PROP_FOURCC))}
            self.meta.append(m)
            print(f"[CAPTURE] {dev}: {m['width']}x{m['height']} @ {m['fps']:g} fps, formato {m['fourcc']}", flush=True)
            if (m['width'], m['height']) != (args.width, args.height):
                print(f'[ATTENZIONE] {dev} non fornisce {args.width}x{args.height}', flush=True)
        rates = [m['fps'] for m in self.meta]
        self.fps = rates[0] if all(0 < r < 1000 for r in rates) and abs(rates[0] - rates[1]) < 1e-3 else args.fps
        ext = '.mp4' if args.codec == 'mp4v' else '.avi'
        self.paths = [out_dir / f'camera_left{ext}', out_dir / f'camera_right{ext}']
        self.codec = args.codec
        self.ts_path = out_dir / 'camera_timestamps.csv'
        self.cond = threading.Condition()
        self.stop_event = threading.Event()
        self.latest = None
        self.finished = False
        self.error = None
        self.recorded = 0
        self.t_first = self.t_last = None
        self.thread = threading.Thread(target=self._run, name='recorder', daemon=True)

    def _open(self, cv2, args, fourcc):
        caps = []
        for dev in self.devices:
            cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
            if not cap.isOpened():
                raise SystemExit(f'[ERRORE] impossibile aprire {dev}')
            if fourcc:                     # il formato va chiesto PRIMA della risoluzione
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
            cap.set(cv2.CAP_PROP_FPS, args.fps)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            caps.append(cap)
        return caps

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        writers = []
        try:
            with self.ts_path.open('w', newline='') as fh:
                ts = csv.writer(fh)
                ts.writerow(['video_frame', 'left_grab_perf_counter_s', 'right_grab_perf_counter_s'])
                cap_l, cap_r = self.caps
                while not self.stop_event.is_set():
                    ok_l = cap_l.grab()
                    t_l = time.perf_counter()
                    ok_r = cap_r.grab()
                    t_r = time.perf_counter()
                    if not (ok_l and ok_r):
                        which = ' e '.join(d for d, ok in zip(self.devices, (ok_l, ok_r)) if not ok)
                        if self.recorded == 0:
                            raise RuntimeError(f'grab fallito su {which} al primo frame. Se da sole le camere funzionano '
                                               'e' "' probabilmente la banda USB: collega i due converter a porte/"
                                               'controller USB diversi (non allo stesso hub), oppure riduci '
                                               '--width/--height/--fps')
                        raise RuntimeError(f'grab fallito su {which} (converter scollegato?)')
                    ok_l, img_l = cap_l.retrieve()
                    ok_r, img_r = cap_r.retrieve()
                    if not (ok_l and ok_r) or img_l is None or img_r is None:
                        raise RuntimeError('retrieve fallito')
                    if not writers:
                        for path, img in zip(self.paths, (img_l, img_r)):
                            h, w = img.shape[:2]
                            wr = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*self.codec), self.fps, (w, h), True)
                            if not wr.isOpened():
                                raise RuntimeError(f'impossibile scrivere {path}')
                            writers.append(wr)
                            print(f'[REC] {path}  ({w}x{h}, {self.codec}, {self.fps:g} fps)', flush=True)
                    # Prima si scrive, poi si pubblica: l'analisi non puo' alterare i video.
                    writers[0].write(img_l)
                    writers[1].write(img_r)
                    with self.cond:
                        idx = self.recorded
                        self.recorded += 1
                        ts.writerow([idx, f'{t_l:.6f}', f'{t_r:.6f}'])
                        if idx % 25 == 0:
                            fh.flush()
                        self.t_first = t_l if self.t_first is None else self.t_first
                        self.t_last = t_l
                        self.latest = (idx, img_l, img_r, t_l)
                        self.cond.notify_all()
        except BaseException as exc:  # noqa: BLE001 - riportato al thread principale
            self.error = exc
            print(f'[ERRORE REGISTRAZIONE] {exc}', flush=True)
        finally:
            for wr in writers:
                wr.release()
            for cap in self.caps:
                cap.release()
            with self.cond:
                self.finished = True
                self.cond.notify_all()

    def wait_new(self, last_idx, timeout=0.5):
        with self.cond:
            self.cond.wait_for(lambda: self.finished or (self.latest is not None and self.latest[0] != last_idx), timeout)
            if self.latest is not None and self.latest[0] != last_idx:
                return self.latest
            return None

    def consume(self, idx):
        pass

    def peek(self):
        with self.cond:
            return self.latest

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=10)

    def summary(self):
        dur = (self.t_last - self.t_first) if self.t_first is not None and self.t_last is not None else 0.0
        return {'devices': self.devices, 'capture_metadata': self.meta, 'videos': [str(p) for p in self.paths],
                'codec': self.codec, 'fps_written': self.fps, 'frames_recorded': self.recorded,
                'duration_s': round(dur, 2), 'measured_fps': round((self.recorded - 1) / dur, 2) if dur > 0 else None}


class ReviewStereoSource:
    """Rilegge due video; ogni frame (con stride) viene analizzato prima di passare al successivo."""

    def __init__(self, args):
        self.caps = [cv2.VideoCapture(str(args.left_video)), cv2.VideoCapture(str(args.right_video))]
        if not all(c.isOpened() for c in self.caps):
            raise SystemExit('[ERRORE] impossibile aprire i video')
        self.fps = self.caps[0].get(cv2.CAP_PROP_FPS) or args.fps
        self.stride = max(1, args.stride)
        self.paths = [args.left_video, args.right_video]
        self.cond = threading.Condition()
        self.stop_event = threading.Event()
        self.latest = None
        self.consumed = -1
        self.finished = False
        self.error = None
        self.recorded = 0
        self.thread = threading.Thread(target=self._run, name='reader', daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        idx = -1
        try:
            while not self.stop_event.is_set():
                for _ in range(self.stride - 1):
                    if not (self.caps[0].grab() and self.caps[1].grab()):
                        return
                    idx += 1
                ok_l, img_l = self.caps[0].read()
                ok_r, img_r = self.caps[1].read()
                if not (ok_l and ok_r):
                    return
                idx += 1
                with self.cond:
                    self.recorded = idx + 1
                    self.latest = (idx, img_l, img_r, idx / self.fps)
                    self.cond.notify_all()
                    self.cond.wait_for(lambda: self.consumed >= idx or self.stop_event.is_set())
        finally:
            for c in self.caps:
                c.release()
            with self.cond:
                self.finished = True
                self.cond.notify_all()

    def wait_new(self, last_idx, timeout=0.5):
        return LiveStereoSource.wait_new(self, last_idx, timeout)

    def consume(self, idx):
        with self.cond:
            self.consumed = idx
            self.cond.notify_all()

    def peek(self):
        with self.cond:
            return self.latest

    def stop(self):
        self.stop_event.set()
        with self.cond:
            self.cond.notify_all()
        self.thread.join(timeout=10)

    def summary(self):
        return {'review_of': [str(p) for p in self.paths], 'frames_read': self.recorded, 'stride': self.stride}


# ----------------------------------------------------------------------------- geometria della scacchiera
def view_ids(view):
    """ids degli angoli di una vista salvata (le sessioni vecchie, solo scacchiera, non li hanno)."""
    return np.asarray(view['ids'], int) if 'ids' in view else np.arange(len(view['corners']))


def view_features(corners, ids, board, roi, K):
    x0, y0, w, h = roi
    pts = np.asarray(corners, np.float64).reshape(-1, 2)
    norm = (pts - [x0, y0]) / [w, h]
    area = cv2.contourArea(cv2.convexHull(pts.astype(np.float32)))
    feats = {'cx': float(norm[:, 0].mean()), 'cy': float(norm[:, 1].mean()),
             'size': float(math.sqrt(max(area, 0.0) / (w * h))), 'tilt_lr': 0.0, 'tilt_ud': 0.0, 'dist_mm': None}
    obj = board.object_points(ids).astype(np.float64)
    ok, rvec, tvec = cv2.solvePnP(obj, pts, K, None, flags=cv2.SOLVEPNP_IPPE)
    if ok:
        R = cv2.Rodrigues(rvec)[0]
        n = R[:, 2].copy()
        if n[2] > 0:           # normale verso la camera
            n = -n
        # tilt_lr > 0: lato destro piu' lontano; tilt_ud > 0: lato in basso piu' lontano
        feats['tilt_lr'] = float(math.degrees(math.atan2(n[0], -n[2])))
        feats['tilt_ud'] = float(math.degrees(math.atan2(n[1], -n[2])))
        if board.square_mm:
            feats['dist_mm'] = float(np.linalg.norm(R @ obj.mean(axis=0) + tvec.ravel()))  # al centro scacchiera
    return feats


def feature_vector(f):
    return np.array([f['cx'], f['cy'], 1.5 * f['size'], f['tilt_lr'] / 40.0, f['tilt_ud'] / 40.0])


def cells_hit(corners, roi):
    x0, y0, w, h = roi
    pts = np.asarray(corners).reshape(-1, 2)
    gx = np.clip(((pts[:, 0] - x0) / w * GRID).astype(int), 0, GRID - 1)
    gy = np.clip(((pts[:, 1] - y0) / h * GRID).astype(int), 0, GRID - 1)
    return set(zip(gy.tolist(), gx.tolist()))


def cell_name(r, c):
    if (r, c) == (1, 1):
        return "al CENTRO dell'immagine"
    if r == 1:
        return f"{COL_NAMES[c]} (a meta' altezza)"
    if c == 1:
        return f'{ROW_NAMES[r]} (al centro)'
    return f'{ROW_NAMES[r]} {COL_NAMES[c]}'


# ----------------------------------------------------------------------------- analisi e copertura
class CoverageAnalyzer:
    def __init__(self, args, source, out_dir):
        self.args = args
        self.source = source
        self.out_dir = out_dir
        self.views_dir = out_dir / 'viste'
        self.views_dir.mkdir(parents=True, exist_ok=True)
        self.boards = [make_board(spec) for spec in args.board]
        self.board_by_name = {b.name: b for b in self.boards}
        self.lock = threading.Lock()
        self.samples = []
        self.status = ('In attesa dei frame...', (200, 200, 200))
        self.last_detection = None       # (idx, {eye: (corners, ids)}, board)
        self.prev = {}                   # eye -> (t, board name, corners, ids)
        self.image_size = {}
        self.roi = {}
        self.roi_fixed = args.roi is not None
        self.roi_acc = {}
        self.roi_frames = 0
        self.K = {}
        self.coverage = None
        self.enabled = True
        self.stop_event = threading.Event()
        self.last_accept_t = -1e9
        self._last_squares_check = -1e9
        self._seen_boards = set()      # bersagli trovati almeno una volta in questa sessione
        self.analysis_ms = 0.0
        self.thread = threading.Thread(target=self._run, name='analyzer', daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=10)

    # --- area utile ---------------------------------------------------------
    def _init_geometry(self, eye, img):
        h, w = img.shape[:2]
        self.image_size[eye] = (w, h)
        f = self.args.focal_px or 0.6 * w
        self.K[eye] = np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1]], np.float64)
        self.roi[eye] = tuple(self.args.roi) if self.args.roi else (0, 0, w, h)

    def _update_auto_roi(self, eye, gray):
        if self.roi_fixed:
            return
        small = cv2.resize(gray, (gray.shape[1] // 8, gray.shape[0] // 8), interpolation=cv2.INTER_AREA)
        acc = self.roi_acc.get(eye)
        self.roi_acc[eye] = small if acc is None else np.maximum(acc, small)
        if self.roi_frames >= 40 and eye == 'right':
            for e, a in self.roi_acc.items():
                valid = a > 25
                rows = np.where(valid.mean(axis=1) > 0.15)[0]
                cols = np.where(valid.mean(axis=0) > 0.15)[0]
                if rows.size and cols.size:
                    x0, x1, y0, y1 = cols[0] * 8, (cols[-1] + 1) * 8, rows[0] * 8, (rows[-1] + 1) * 8
                    w, h = self.image_size[e]
                    self.roi[e] = (int(x0), int(y0), int(min(x1, w) - x0), int(min(y1, h) - y0))
                print(f'[ROI] area utile {EYE_IT[e]}: x,y,w,h = {self.roi[e]}', flush=True)
            self.roi_fixed = True
            self._recompute_coverage()

    # --- loop ---------------------------------------------------------------
    def _run(self):
        last = -1
        while not self.stop_event.is_set():
            item = self.source.wait_new(last, 0.5)
            if item is None:
                if self.source.finished:
                    break
                continue
            last = item[0]
            try:
                if self.enabled:
                    t0 = time.perf_counter()
                    self._process(*item)
                    self.analysis_ms = 0.8 * self.analysis_ms + 0.2 * (time.perf_counter() - t0) * 1e3
            except Exception as exc:  # noqa: BLE001 - l'analisi non deve mai fermare la registrazione
                self._set_status(f'Errore analisi: {exc}', (0, 0, 255))
            finally:
                self.source.consume(last)

    def _set_status(self, text, color):
        with self.lock:
            self.status = (text, color)

    def _process(self, idx, img_l, img_r, t):
        imgs = {'left': img_l, 'right': img_r}
        grays = {}
        for eye, img in imgs.items():
            if eye not in self.image_size:
                self._init_geometry(eye, img)
            grays[eye] = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        self.roi_frames += 1
        for eye in EYES:
            self._update_auto_roi(eye, grays[eye])

        found, board = {}, None
        for b in self.boards:
            for eye in EYES:
                res = b.detect(grays[eye], self.args.analysis_width)
                if res is not None and b.pose_ok(res[1]):
                    found[eye] = res
            if found:
                board = b
                self._seen_boards.add(b.name)
                if b is not self.boards[0]:            # prova prima l'ultimo trovato
                    self.boards.remove(b)
                    self.boards.insert(0, b)
                break
        with self.lock:
            self.last_detection = (idx, found, board)
        if not found:
            self.prev.clear()
            if t - self._last_squares_check > 1.5:
                self._last_squares_check = t
                if self._fix_squares_instead_of_corners(grays):
                    return
            info = '; '.join(dict.fromkeys(b.last_info for b in self.boards if b.last_info)) or 'bersaglio non trovato'
            self._set_status(info[:1].upper() + info[1:], (0, 165, 255))
            return

        # ferma? (spostamento medio degli angoli comuni con il rilevamento precedente)
        moving, unknown = False, False
        for eye, (c, ids) in found.items():
            p = self.prev.get(eye)
            if p is None or p[1] != board.name or not 0 < t - p[0] < 1.0:
                unknown = True
                continue
            common, ia, ib = np.intersect1d(ids, p[3], return_indices=True)
            if len(common) < 4:
                unknown = True
                continue
            disp = np.linalg.norm(c[ia] - p[2][ib], axis=1).mean()
            if board.type == 'chessboard' and len(c) == len(p[2]):   # numerazione ruotata di 180 gradi
                disp = min(disp, np.linalg.norm(c - p[2][::-1], axis=1).mean())
            if disp / (t - p[0]) > self.args.still * self.image_size[eye][0]:
                moving = True
        for eye in EYES:
            if eye in found:
                self.prev[eye] = (t, board.name, *found[eye])
            else:
                self.prev.pop(eye, None)
        stereo = False
        if len(found) == 2:
            common = np.intersect1d(found['left'][1], found['right'][1])
            stereo = len(common) >= board.min_corners and board.pose_ok(common)
        need = 'intera' if board.type == 'chessboard' else f'con >= {board.min_corners} angoli comuni'
        only = '' if stereo else (f" (solo {EYE_IT[next(iter(found))]}: per lo stereo serve {need} in ENTRAMBE)"
                                  if len(found) == 1 else f' (per lo stereo servono >= {board.min_corners} angoli comuni)')
        if moving:
            self._set_status('In movimento: tieni fermi endoscopio e scacchiera' + only, (0, 165, 255))
            return
        if unknown:
            self._set_status('Scacchiera trovata, tienila ferma un attimo...' + only, (0, 255, 255))
            return

        sharp = {eye: board.sharpness(grays[eye], c) for eye, (c, _) in found.items()}
        if self.args.max_blur is not None and any(v is not None and v > self.args.max_blur for v in sharp.values()):
            self._set_status(f'Immagine sfocata (sharpness {max(v for v in sharp.values() if v):.1f} px): '
                             'regola il fuoco/distanza', (0, 165, 255))
            return

        feats = {eye: view_features(c, ids, board, self.roi[eye], self.K[eye]) for eye, (c, ids) in found.items()}
        ref_eye = 'left' if 'left' in feats else 'right'
        with self.lock:
            others = [s for s in self.samples if (s['stereo'] if stereo else ref_eye in s['views'])]
        vec = feature_vector(feats[ref_eye])
        novelty = min((np.abs(vec - feature_vector(self._features(s, ref_eye))).sum() for s in others),
                      default=np.inf)
        if novelty < self.args.novelty:
            self._set_status('Vista simile a una gia\' presa: cambia posizione / distanza / inclinazione' + only,
                             (200, 200, 200))
            return
        if t - self.last_accept_t < 0.4:
            return
        self.last_accept_t = t
        self._accept(idx, imgs, found, board, feats, sharp, stereo)

    def _fix_squares_instead_of_corners(self, grays):
        """Errore tipico: --board con il numero di QUADRATI. Se la scacchiera si trova con una colonna
        e una riga in meno, la si corregge (stesso lato in mm) e lo si dice."""
        for b in list(self.boards):
            spec = b.spec()
            # solo se questo bersaglio non e' MAI stato trovato: una scacchiera vista in parte contiene
            # griglie piu' piccole, e "correggerla" darebbe sottogriglie diverse nelle due camere
            if (b.type != 'chessboard' or b.cols < 4 or b.rows < 4 or spec.get('corrected_from')
                    or b.name in self._seen_boards):
                continue
            name = f'{b.cols - 1}x{b.rows - 1}' + (f'@{b.square_mm:g}' if b.square_mm else '')
            fixed = make_board({**spec, 'name': name, 'cols': b.cols - 1, 'rows': b.rows - 1, 'corrected_from': b.name})
            if any(fixed.detect(g, self.args.analysis_width) is not None for g in grays.values()):
                self.boards[self.boards.index(b)] = fixed
                self.board_by_name[fixed.name] = fixed
                print(f"[SCACCHIERA] {b.name} non si trova ma {fixed.name} si': --board indica gli angoli "
                      f"INTERNI (quadrati - 1). Uso {fixed.name}. La prossima volta: --board {fixed.name}",
                      flush=True)
                self._set_status(f'Corretto --board {b.name} -> {fixed.name} (angoli INTERNI = quadrati-1)',
                                 (0, 255, 255))
                return True
        return False

    def _board(self, sample):
        return self.board_by_name[sample['board']]

    def _features(self, sample, eye):
        v = sample['views'][eye]
        return view_features(v['corners'], view_ids(v), self._board(sample), self.roi[eye], self.K[eye])

    def _accept(self, idx, imgs, found, board, feats, sharp, stereo):
        n = len(self.samples) + 1
        for eye, img in imgs.items():
            cv2.imwrite(str(self.views_dir / f'frame_{idx:06d}_{eye}.png'), img, [cv2.IMWRITE_PNG_COMPRESSION, 1])
        sample = {'id': n, 'frame': int(idx), 'board': board.name, 'stereo': bool(stereo),
                  'views': {eye: {'corners': np.round(c, 3).tolist(), 'ids': np.asarray(ids).tolist(),
                                  'sharpness_px': sharp.get(eye),
                                  **{k: (round(v, 3) if isinstance(v, float) else v) for k, v in feats[eye].items()}}
                            for eye, (c, ids) in found.items()}}
        with self.lock:
            self.samples.append(sample)
        self._recompute_coverage()
        tipo = 'STEREO' if stereo else f'solo {EYE_IT[next(iter(found))]}'
        self._set_status(f'+ Vista #{n} aggiunta ({tipo}, frame {idx})', (0, 255, 0))
        self.save_session()

    # --- copertura ----------------------------------------------------------
    def _recompute_coverage(self):
        with self.lock:
            samples = list(self.samples)
        a = self.args
        cov = {'stereo': sum(s['stereo'] for s in samples), 'eyes': {}}
        for eye in EYES:
            if eye not in self.roi:
                continue
            grid = np.zeros((GRID, GRID), int)
            sizes = {k: 0 for k, *_ in SIZE_BINS}
            tilts = {k: 0 for k, *_ in TILT_BINS}
            n = 0
            for s in samples:
                v = s['views'].get(eye)
                if v is None:
                    continue
                n += 1
                f = self._features(s, eye)
                for r, c in cells_hit(v['corners'], self.roi[eye]):
                    grid[r, c] += 1
                for k, _, lo, hi in SIZE_BINS:
                    sizes[k] += lo <= f['size'] < hi
                for k, _, fn in TILT_BINS:
                    tilts[k] += bool(fn(f['tilt_lr'], f['tilt_ud']))
            cov['eyes'][eye] = {'views': n, 'grid': grid.tolist(), 'sizes': sizes, 'tilts': tilts}

        need_size = {'lontana': 3, 'media': 4, 'vicina': 4}
        todo = []   # (frazione raggiunta, testo)

        def add(have, need, text):
            todo.append((min(1.0, have / need), have, need, text))

        add(cov['stereo'], a.target_views, "Viste STEREO (scacchiera intera in ENTRAMBE le camere)")
        for eye, e in cov['eyes'].items():
            add(e['views'], a.target_views, f'Viste totali camera {EYE_IT[eye]}')
        eyes = list(cov['eyes'])
        for r in range(GRID):
            for c in range(GRID):
                miss = [eye for eye in eyes if cov['eyes'][eye]['grid'][r][c] < a.cell_views]
                if miss:
                    have = min(cov['eyes'][eye]['grid'][r][c] for eye in miss)
                    add(have, a.cell_views, f"Scacchiera {cell_name(r, c)} [{'+'.join(EYE_IT[e] for e in miss)}]")
                else:
                    add(a.cell_views, a.cell_views, f'cella {cell_name(r, c)}')
        for k, label, *_ in SIZE_BINS:
            have = min((cov['eyes'][e]['sizes'][k] for e in eyes), default=0)
            add(have, need_size[k], f'Scacchiera {label}')
        for k, label, _ in TILT_BINS:
            have = min((cov['eyes'][e]['tilts'][k] for e in eyes), default=0)
            add(have, 3, f'Scacchiera {label}')
        cov['todo'] = sorted(todo, key=lambda x: x[0])
        cov['complete'] = all(x[0] >= 1.0 for x in todo) and len(eyes) == 2
        with self.lock:
            self.coverage = cov

    def snapshot(self):
        with self.lock:
            return (list(self.samples), self.status, self.last_detection, self.coverage, dict(self.roi))

    def save_session(self, extra=None):
        samples, _, _, cov, roi = self.snapshot()
        data = {'created': datetime.now().isoformat(timespec='seconds'), 'command': ' '.join(sys.argv),
                'boards': [b.spec() for b in self.board_by_name.values()], 'image_size': self.image_size, 'roi_xywh': roi,
                'tilt_convention': 'tilt_lr>0: lato destro piu\' lontano; tilt_ud>0: lato basso piu\' lontano '
                                   '(stima con focale approssimata)',
                'coverage': None if cov is None else {k: v for k, v in cov.items() if k != 'todo'},
                'missing': [] if cov is None else [f'{t} ({h}/{n})' for f, h, n, t in cov['todo'] if f < 1],
                'samples': samples}
        if extra:
            data.update(extra)
        tmp = self.out_dir / 'sessione.json.tmp'
        tmp.write_text(json.dumps(data, indent=1))
        tmp.replace(self.out_dir / 'sessione.json')
        return data


# ----------------------------------------------------------------------------- GUI
def put(img, text, org, scale=0.55, color=(230, 230, 230), thick=1):
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick + 2, cv2.LINE_AA)
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, thick, cv2.LINE_AA)


def ratio_color(f):
    return (0, 200, 0) if f >= 1 else ((0, 200, 255) if f > 0 else (90, 90, 255))


def draw_preview(img, eye, analyzer, samples, detection, cov, roi, show_grid, pw):
    h, w = img.shape[:2]
    s = pw / w
    view = cv2.resize(img, (pw, round(h * s)), interpolation=cv2.INTER_AREA)
    if eye in roi:
        x0, y0, rw, rh = roi[eye]
        if show_grid and cov and eye in cov['eyes']:
            overlay = view.copy()
            grid = cov['eyes'][eye]['grid']
            for r in range(GRID):
                for c in range(GRID):
                    p0 = (int((x0 + c * rw / GRID) * s), int((y0 + r * rh / GRID) * s))
                    p1 = (int((x0 + (c + 1) * rw / GRID) * s), int((y0 + (r + 1) * rh / GRID) * s))
                    f = grid[r][c] / analyzer.args.cell_views
                    cv2.rectangle(overlay, p0, p1, ratio_color(f), -1)
                    put(view, str(grid[r][c]), (p0[0] + 6, p0[1] + 22), 0.6, ratio_color(f), 2)
            cv2.addWeighted(overlay, 0.18, view, 0.82, 0, view)
            for k in range(1, GRID):
                x = int((x0 + k * rw / GRID) * s)
                y = int((y0 + k * rh / GRID) * s)
                cv2.line(view, (x, int(y0 * s)), (x, int((y0 + rh) * s)), (180, 180, 180), 1)
                cv2.line(view, (int(x0 * s), y), (int((x0 + rw) * s), y), (180, 180, 180), 1)
        cv2.rectangle(view, (int(x0 * s), int(y0 * s)), (int((x0 + rw) * s) - 1, int((y0 + rh) * s) - 1), (255, 255, 0), 1)
    if show_grid:
        for smp in samples:
            v = smp['views'].get(eye)
            if v is not None:
                for x, y in np.asarray(v['corners'])[:: 3] * s:
                    cv2.circle(view, (int(x), int(y)), 1, (255, 200, 0), -1)
    if detection is not None and eye in detection[1]:
        c, ids = detection[1][eye]
        detection[2].draw(view, c * s, ids)
    return view


def draw_panel(width, height, analyzer, source, samples, status, cov, live, t_start, paused):
    panel = np.full((height, width, 3), 30, np.uint8)
    a = analyzer.args
    x2 = width // 2 + 10
    put(panel, 'COPERTURA', (12, 26), 0.7, (255, 255, 255), 2)
    rows = []
    if cov:
        rows.append(('Viste stereo', cov['stereo'], a.target_views))
        for eye, e in cov['eyes'].items():
            rows.append((f'Viste {EYE_IT[eye]}', e['views'], a.target_views))
        for eye, e in cov['eyes'].items():
            rows.append((f'Celle griglia {EYE_IT[eye]}', int((np.array(e['grid']) >= a.cell_views).sum()), GRID * GRID))
        eyes = list(cov['eyes'])
        if eyes:
            need = {'lontana': 3, 'media': 4, 'vicina': 4}
            rows.append(('Distanze (lont/med/vic)', sum(min(cov['eyes'][e]['sizes'][k] for e in eyes) >= need[k]
                                                         for k in need), 3))
            rows.append(('Inclinazioni', sum(min(cov['eyes'][e]['tilts'][k] for e in eyes) >= 3
                                             for k, *_ in TILT_BINS), len(TILT_BINS)))
    y = 56
    bar_x, bar_w = 230, width // 2 - 330
    for label, have, need in rows:
        f = min(1.0, have / need)
        put(panel, label, (12, y))
        cv2.rectangle(panel, (bar_x, y - 14), (bar_x + bar_w, y + 2), (80, 80, 80), -1)
        cv2.rectangle(panel, (bar_x, y - 14), (bar_x + int(bar_w * f), y + 2), ratio_color(f), -1)
        put(panel, f'{have}/{need}', (bar_x + bar_w + 10, y))
        y += 28
    if cov and cov['complete']:
        put(panel, 'VISTE SUFFICIENTI - puoi terminare (q)', (12, height - 44), 0.75, (0, 255, 0), 2)

    text, color = status
    if paused:
        text, color = 'Analisi in pausa (a per riprendere) - la registrazione continua', (0, 200, 255)
    put(panel, text[:95], (x2, 26), 0.6, color, 2 if color == (0, 255, 0) else 1)
    put(panel, 'COSA MANCA (prima le piu\' scoperte):', (x2, 58), 0.6, (255, 255, 255), 1)
    y = 84
    if cov:
        missing = [x for x in cov['todo'] if x[0] < 1][:7]
        for f, have, need, t in missing:
            put(panel, f'- {t}: {have}/{need}'[:92], (x2, y), 0.5, ratio_color(f))
            y += 24
        if not missing:
            put(panel, 'niente: copertura completa', (x2, y), 0.55, (0, 255, 0))
    else:
        put(panel, '(nessuna vista ancora)', (x2, y), 0.5)
    el = time.perf_counter() - t_start
    if live:
        rec = f'REC {int(el // 60):02d}:{int(el % 60):02d}  frame {source.recorded}'
        cv2.circle(panel, (x2 + 6, height - 16), 6, (0, 0, 255), -1)
        put(panel, rec, (x2 + 20, height - 10), 0.55, (0, 0, 255))
    else:
        put(panel, f'REVISIONE  frame {source.recorded}', (x2, height - 10), 0.55, (0, 200, 255))
    put(panel, f'analisi {analyzer.analysis_ms:.0f} ms   q/ESC esci  SPAZIO salva PNG  g griglia  a analisi',
        (x2 + 300, height - 10), 0.45, (170, 170, 170))
    put(panel, f'{len(samples)} viste utili', (12, height - 10), 0.55, (200, 200, 200))
    return panel


# ----------------------------------------------------------------------------- report
def write_report(analyzer, source, out_dir, live):
    data = analyzer.save_session({'acquisition': source.summary()})
    lines = [f"Calibrazione endoscopio - sessione {out_dir.name}", '']
    acq = data['acquisition']
    if live:
        lines += [f"Video: {acq['videos'][0]}", f"       {acq['videos'][1]}",
                  f"Frame registrati: {acq['frames_recorded']}  durata {acq['duration_s']} s  "
                  f"fps misurati {acq['measured_fps']} (scritti a {acq['fps_written']:g})"]
        if acq['measured_fps'] and abs(acq['measured_fps'] / acq['fps_written'] - 1) > 0.1:
            lines.append('ATTENZIONE: le camere hanno dato meno/piu\' frame del nominale: i video si riproducono a velocita\' '
                         'sbagliata (i frame sono tutti presenti; per i tempi veri usa camera_timestamps.csv)')
        lines.append('')
    n = len(data['samples'])
    ns = sum(s['stereo'] for s in data['samples'])
    lines.append(f'Viste utili: {n} (stereo {ns}); PNG lossless in {analyzer.views_dir}')
    lines.append(f"Area utile (x,y,w,h): {data['roi_xywh']}")
    cov = data['coverage']
    if cov:
        for eye, e in cov['eyes'].items():
            g = np.array(e['grid'])
            lines.append(f"Camera {EYE_IT[eye]}: {e['views']} viste; griglia (viste per cella):")
            lines += ['    ' + ' '.join(f'{v:3d}' for v in row) for row in g]
            lines.append(f"    distanze {e['sizes']}  inclinazioni {e['tilts']}")
    lines.append('')
    if data['missing']:
        lines.append('MANCA ANCORA:')
        lines += [f'  - {m}' for m in data['missing']]
    else:
        lines.append('Copertura COMPLETA.')
    text = '\n'.join(lines) + '\n'
    (out_dir / 'report.txt').write_text(text)
    print('\n' + text, flush=True)


def main():
    args = parse_args()
    live = not args.review
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    out_dir = args.output_dir or (HERE / 'acquisizioni' / (stamp if live else f'revisione_{stamp}'))
    out_dir.mkdir(parents=True, exist_ok=False)
    print(f'[OUT] {out_dir}', flush=True)
    free_gb = shutil.disk_usage(out_dir).free / 1e9
    if live and free_gb < 30:
        print(f'[ATTENZIONE] solo {free_gb:.0f} GB liberi sul disco di uscita', flush=True)

    source = LiveStereoSource(args, out_dir) if live else ReviewStereoSource(args)
    source.start()
    analyzer = CoverageAnalyzer(args, source, out_dir).start()
    t_start = time.perf_counter()
    show_grid = True
    try:
        if args.no_gui:
            while not source.finished:
                time.sleep(0.5)
            analyzer.thread.join()
            return
        cv2.namedWindow(WINDOW, cv2.WINDOW_NORMAL)
        pw, panel_h = 800, 300
        cv2.resizeWindow(WINDOW, 2 * pw, 450 + panel_h)
        manual = 0
        while True:
            if source.error is not None:
                raise SystemExit(f'[ERRORE] registrazione interrotta: {source.error}')
            item = source.peek()
            samples, status, detection, cov, roi = analyzer.snapshot()
            if item is not None:
                idx, img_l, img_r, _ = item
                if detection is not None and idx - detection[0] > 15:
                    detection = None
                views = [draw_preview(img, eye, analyzer, samples, detection, cov, roi, show_grid, pw)
                         for eye, img in zip(EYES, (img_l, img_r))]
                hh = max(v.shape[0] for v in views)
                views = [cv2.copyMakeBorder(v, 0, hh - v.shape[0], 0, 0, cv2.BORDER_CONSTANT) for v in views]
                for v, eye in zip(views, EYES):
                    put(v, f'{EYE_IT[eye]}  {getattr(source, "devices", source.paths)[EYES.index(eye)]}', (10, 26), 0.7,
                        (255, 255, 255), 2)
                top = np.hstack(views)
            else:
                top = np.zeros((450, 2 * pw, 3), np.uint8)
                put(top, 'In attesa delle camere...', (20, 40), 0.8)
            panel = draw_panel(top.shape[1], panel_h, analyzer, source, samples, status, cov, live, t_start,
                               not analyzer.enabled)
            cv2.imshow(WINDOW, np.vstack([top, panel]))
            key = cv2.waitKey(20) & 0xFF
            if key in (ord('q'), 27):
                break
            if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break
            if key == ord('g'):
                show_grid = not show_grid
            elif key == ord('a'):
                analyzer.enabled = not analyzer.enabled
            elif key == ord(' ') and item is not None:
                manual += 1
                snap = out_dir / 'manuali'
                snap.mkdir(exist_ok=True)
                for eye, img in zip(EYES, (item[1], item[2])):
                    cv2.imwrite(str(snap / f'frame_{item[0]:06d}_{eye}.png'), img, [cv2.IMWRITE_PNG_COMPRESSION, 1])
                print(f'[PNG] coppia manuale frame {item[0]} salvata in {snap}', flush=True)
            if not live and source.finished and not analyzer.thread.is_alive() and key == 255:
                pass  # revisione finita: la finestra resta aperta finche' non premi q
    except KeyboardInterrupt:
        print('\n[STOP] Ctrl+C', flush=True)
    finally:
        source.stop()
        analyzer.stop()
        cv2.destroyAllWindows()
        write_report(analyzer, source, out_dir, live)


if __name__ == '__main__':
    main()
