"""Bersagli di calibrazione: scacchiera classica e ChArUco, con un'interfaccia comune.

Ogni rilevamento restituisce (corners Nx2 float32 in px, ids N int): gli ids indicizzano object_points(ids).
- scacchiera: ids = 0..cols*rows-1 (griglia completa, ordine di findChessboardCorners)
- ChArUco: ids degli angoli interni del ChArUco (vista anche parziale)

Specifiche (riga di comando):
  --board   COLxRIG[@mm]              angoli INTERNI della scacchiera (10x7 quadrati -> 9x6)
  --charuco QXxQY@mm:marker_mm[:DICT]  QUADRATI della ChArUco (es. 8x11@8:6, dizionario default DICT_4X4_50)
Per la ChArUco orientamento (QXxQY o QYxQX) e "legacy pattern" (vecchie board OpenCV < 4.6 con righe pari)
vengono riconosciuti in automatico al primo rilevamento sicuro e salvati in sessione.json (campo layout).
"""
import argparse

import cv2
import numpy as np

ARUCO = cv2.aruco


# ----------------------------------------------------------------------------- parsing
def parse_chessboard(text):
    spec, _, square = text.partition('@')
    try:
        cols, rows = (int(v) for v in spec.lower().split('x'))
        square_mm = float(square) if square else None
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f'scacchiera non valida "{text}": usa es. 9x6 oppure 9x6@5') from exc
    if cols < 3 or rows < 3:
        raise argparse.ArgumentTypeError('servono almeno 3x3 angoli interni')
    return {'type': 'chessboard', 'name': text, 'cols': cols, 'rows': rows, 'square_mm': square_mm}


def dict_name(text):
    name = text.upper()
    name = name if name.startswith('DICT_') else 'DICT_' + name
    if not hasattr(ARUCO, name):
        raise argparse.ArgumentTypeError(f'dizionario ArUco sconosciuto: {text} (es. DICT_4X4_50)')
    return name


def parse_charuco(text):
    try:
        size, _, rest = text.partition('@')
        sx, sy = (int(v) for v in size.lower().split('x'))
        parts = rest.split(':')
        square_mm, marker_mm = float(parts[0]), float(parts[1])
        dictionary = dict_name(parts[2]) if len(parts) > 2 else 'DICT_4X4_50'
    except (ValueError, IndexError) as exc:
        raise argparse.ArgumentTypeError(f'ChArUco non valida "{text}": usa QXxQY@lato_mm:marker_mm[:DICT_4X4_50], '
                                         'es. 8x11@8:6') from exc
    if marker_mm >= square_mm:
        raise argparse.ArgumentTypeError('il marker deve essere piu\' piccolo del quadrato')
    n_markers = (sx * sy) // 2
    dict_size = int(dictionary.rsplit('_', 1)[1]) if dictionary.rsplit('_', 1)[1].isdigit() else 10 ** 6
    if n_markers > dict_size:
        raise argparse.ArgumentTypeError(f'{n_markers} marker non stanno in {dictionary}')
    return {'type': 'charuco', 'name': text, 'squares_x': sx, 'squares_y': sy, 'square_mm': square_mm,
            'marker_mm': marker_mm, 'dict': dictionary, 'layout': None}


def make_board(spec):
    return ChessBoard(spec) if spec['type'] == 'chessboard' else CharucoTarget(spec)


# ----------------------------------------------------------------------------- scacchiera
class ChessBoard:
    type = 'chessboard'

    def __init__(self, spec):
        self._spec = dict(spec)
        self.name = spec['name']
        self.cols, self.rows = spec['cols'], spec['rows']
        self.square_mm = spec.get('square_mm')
        self.n_corners = self.cols * self.rows
        self.min_corners = self.n_corners
        sq = self.square_mm or 1.0
        j, i = np.mgrid[0:self.rows, 0:self.cols]
        self._obj = np.stack([i.ravel() * sq, j.ravel() * sq, np.zeros(i.size)], axis=1).astype(np.float32)
        self.last_info = ''

    def spec(self):
        return dict(self._spec)

    def detect(self, gray, analysis_width=960, accurate=False):
        pattern = (self.cols, self.rows)
        if accurate:
            flags = cv2.CALIB_CB_EXHAUSTIVE | cv2.CALIB_CB_ACCURACY | cv2.CALIB_CB_NORMALIZE_IMAGE
            ok, c = cv2.findChessboardCornersSB(gray, pattern, flags=flags)
            return (c.reshape(-1, 2).astype(np.float32), np.arange(self.n_corners)) if ok else None
        h, w = gray.shape
        s = min(1.0, analysis_width / w)
        small = cv2.resize(gray, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA) if s < 1 else gray
        flags = cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_NORMALIZE_IMAGE | cv2.CALIB_CB_FAST_CHECK
        ok, c = cv2.findChessboardCorners(small, pattern, flags)
        if not ok:
            self.last_info = 'scacchiera non trovata: deve essere TUTTA visibile e ben illuminata'
            return None
        c = ((c.reshape(-1, 2) + 0.5) / s - 0.5).astype(np.float32)
        grid = c.reshape(self.rows, self.cols, 2)
        spacing = min(np.linalg.norm(np.diff(grid, axis=1), axis=2).min(),
                      np.linalg.norm(np.diff(grid, axis=0), axis=2).min())
        win = int(np.clip(spacing * 0.3, 2, 15))
        c = cv2.cornerSubPix(gray, c.reshape(-1, 1, 2), (win, win), (-1, -1),
                             (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.01))
        return c.reshape(-1, 2), np.arange(self.n_corners)

    def object_points(self, ids):
        return self._obj[np.asarray(ids, int)]

    def pose_ok(self, ids):
        return len(ids) == self.n_corners

    def sharpness(self, gray, corners):
        try:
            return float(cv2.estimateChessboardSharpness(gray, (self.cols, self.rows),
                                                         corners.reshape(-1, 1, 2))[0][0])
        except cv2.error:
            return None

    def draw(self, img, corners, ids):
        cv2.drawChessboardCorners(img, (self.cols, self.rows), corners.reshape(-1, 1, 2).astype(np.float32), True)


# ----------------------------------------------------------------------------- ChArUco
class CharucoTarget:
    type = 'charuco'

    def __init__(self, spec):
        self._spec = dict(spec)
        self.name = spec['name']
        self.square_mm = spec['square_mm']
        self.dictionary = ARUCO.getPredefinedDictionary(getattr(ARUCO, spec['dict']))
        params = ARUCO.DetectorParameters()
        self.aruco = ARUCO.ArucoDetector(self.dictionary, params)
        sx, sy = spec['squares_x'], spec['squares_y']
        self.n_corners = (sx - 1) * (sy - 1)
        self.min_corners = max(8, round(0.2 * self.n_corners))
        layout = spec.get('layout')
        if layout:
            self.candidates = [self._candidate(*layout['squares'], layout['legacy'])]
            self.locked = True
        else:
            sizes = [(sx, sy)] + ([(sy, sx)] if sx != sy else [])
            self.candidates = [self._candidate(a, b, legacy) for a, b in sizes for legacy in (False, True)]
            self.locked = False
        self.last_info = ''

    def _candidate(self, sx, sy, legacy):
        board = ARUCO.CharucoBoard((sx, sy), self.square_mm, self._spec['marker_mm'], self.dictionary)
        board.setLegacyPattern(bool(legacy))
        return {'squares': [sx, sy], 'legacy': bool(legacy), 'board': board,
                'detector': ARUCO.CharucoDetector(board), 'obj': board.getChessboardCorners().astype(np.float32)}

    @property
    def layout(self):
        c = self.candidates[0]
        return {'squares': c['squares'], 'legacy': c['legacy']} if self.locked else None

    def spec(self):
        s = dict(self._spec)
        s['layout'] = self.layout
        return s

    def detect(self, gray, analysis_width=960, accurate=False):
        h, w = gray.shape
        s = 1.0 if accurate else min(1.0, analysis_width / w)
        small = cv2.resize(gray, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA) if s < 1 else gray
        mc, mi, _ = self.aruco.detectMarkers(small)
        if mi is None or len(mi) < 2:
            self.last_info = 'ChArUco: nessun marker ArUco trovato (va bene anche vista in parte)'
            return None
        mc = tuple(((m + 0.5) / s - 0.5).astype(np.float32) for m in mc)
        results = []
        for cand in self.candidates:
            cc, ci, _, _ = cand['detector'].detectBoard(gray, markerCorners=mc, markerIds=mi)
            if ci is None or len(ci) < 4:
                continue
            ci = ci.ravel().astype(int)
            cc = cc.reshape(-1, 2).astype(np.float32)
            res = np.inf
            if len(ci) >= 6:
                H, _ = cv2.findHomography(cand['obj'][ci, :2], cc)
                if H is not None:
                    proj = cv2.perspectiveTransform(cand['obj'][ci, :2].reshape(-1, 1, 2), H).reshape(-1, 2)
                    res = float(np.median(np.linalg.norm(proj - cc, axis=1)))
            results.append((len(ci), -res, cand, cc, ci))
        if not results:
            self.last_info = f'ChArUco: {len(mi)} marker ma nessun angolo interpolato'
            return None
        results.sort(key=lambda r: (r[0], r[1]), reverse=True)
        n, neg_res, cand, cc, ci = results[0]
        if not self.locked:
            # varianti che danno lo stesso identico risultato (es. legacy con righe dispari) sono equivalenti
            others = [r for r in results[1:] if not (len(r[4]) == n and np.array_equal(r[4], ci)
                                                     and np.abs(r[3] - cc).max() < 0.5)]
            second = others[0] if others else None
            decisive = n >= 12 and (second is None or n >= 1.5 * second[0] or -neg_res * 3 < -second[1])
            if not decisive:
                self.last_info = 'ChArUco: riconoscimento orientamento... inquadra gran parte della scacchiera, frontale'
                return None
            self.candidates = [cand]
            self.locked = True
            print(f"[CHARUCO] layout riconosciuto: {cand['squares'][0]}x{cand['squares'][1]} quadrati, "
                  f"legacy={cand['legacy']} ({n} angoli, residuo omografia {-neg_res:.2f} px)", flush=True)
        if n < self.min_corners:
            self.last_info = f'ChArUco: solo {n} angoli (minimo {self.min_corners}): avvicinati o inquadra di piu\''
            return None
        return cc, ci

    def object_points(self, ids):
        return self.candidates[0]['obj'][np.asarray(ids, int)]

    def pose_ok(self, ids):
        ids = np.asarray(ids, int).reshape(-1, 1)
        if len(ids) < self.min_corners:
            return False
        return not self.candidates[0]['board'].checkCharucoCornersCollinear(ids)

    def sharpness(self, gray, corners):
        return None

    def draw(self, img, corners, ids):
        for (x, y), i in zip(corners, ids):
            cv2.circle(img, (int(round(x)), int(round(y))), 3, (0, 255, 0), -1)
        if len(corners) >= 3:
            cv2.polylines(img, [cv2.convexHull(corners.astype(np.float32)).astype(np.int32)], True, (0, 255, 255), 1)
