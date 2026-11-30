#!/usr/bin/env python
"""Video stereo SINTETICI con calibrazione nota, per provare tutto senza camere.

Genera camera_left.mp4 / camera_right.mp4 (1920x1080, 25 fps): un bersaglio (ChArUco o scacchiera) che si
muove tra pose casuali e si ferma ~0.5 s su ognuna, visto da due camere con distorsione forte, intrinseci
diversi e baseline 4.5 mm. Salva anche verita_a_terra.json con i parametri veri, da confrontare con
il report di calibra_stereo.py.

  python esempi/genera_video_sintetico.py --target charuco --out /tmp/sint_charuco
  python acquisisci_calibrazione.py --left-video /tmp/sint_charuco/camera_left.mp4 \
      --right-video /tmp/sint_charuco/camera_right.mp4 --charuco 8x11@8:6 --output-dir /tmp/sint_sessione
  python calibra_stereo.py /tmp/sint_sessione
"""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np

W, H, FPS = 1920, 1080, 25
PPM = 10   # px per mm nell'immagine del bersaglio
KL = np.array([[1100, 0, 955], [0, 1098, 545], [0, 0, 1.]])
KR = np.array([[1105, 0, 970], [0, 1103, 538], [0, 0, 1.]])
DL = np.array([-0.30, 0.12, 0.001, -0.0008, -0.02])
DR = np.array([-0.28, 0.10, -0.0006, 0.0009, -0.015])
RREL = cv2.Rodrigues(np.array([0.003, -0.006, 0.002]))[0]
TREL = np.array([-4.5, 0.1, 0.05])   # mm, X_dx = R X_sx + T


def target_image(kind):
    if kind == 'charuco':
        board = cv2.aruco.CharucoBoard((8, 11), 8.0, 6.0, cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50))
        return board.generateImage((8 * 8 * PPM + 80, 11 * 8 * PPM + 80), marginSize=40)
    sq = 4 * PPM                                   # scacchiera 10x7 quadrati da 4 mm -> 9x6 angoli interni
    img = np.kron((np.indices((9, 12)).sum(0) % 2), np.ones((sq, sq))).astype(np.uint8) * 255
    img[:sq], img[-sq:], img[:, :sq], img[:, -sq:] = 255, 255, 255, 255
    return img


def distortion_maps(K, D):
    u, v = np.meshgrid(np.arange(W, dtype=np.float32), np.arange(H, dtype=np.float32))
    p = cv2.undistortPoints(np.stack([u.ravel(), v.ravel()], 1).reshape(-1, 1, 2), K, D, P=K).reshape(H, W, 2)
    return p[..., 0].astype(np.float32), p[..., 1].astype(np.float32)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--target', choices=['charuco', 'chessboard'], default='charuco')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--poses', type=int, default=40)
    ap.add_argument('--seed', type=int, default=0)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(a.seed)
    board = target_image(a.target)
    bh, bw = board.shape
    src = np.float32([[0, 0], [bw, 0], [bw, bh], [0, bh]])
    obj = (np.array([[0, 0, 0], [bw, 0, 0], [bw, bh, 0], [0, bh, 0]], float) - [bw / 2, bh / 2, 0]) / PPM
    maps = [distortion_maps(KL, DL), distortion_maps(KR, DR)]

    def render(rvec, t, K, m):
        P = (cv2.Rodrigues(rvec)[0] @ obj.T).T + t
        p = (K @ P.T).T
        p = p[:, :2] / p[:, 2:]
        img = cv2.warpPerspective(board, cv2.getPerspectiveTransform(src, np.float32(p)), (W, H), borderValue=70)
        img = cv2.GaussianBlur(cv2.remap(img, m[0], m[1], cv2.INTER_LINEAR), (3, 3), 0)
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)

    def random_pose():
        ax = rng.uniform(-35, 35, 2)
        z = rng.uniform(60, 150) if a.target == 'charuco' else rng.uniform(45, 130)
        span = 0.6 if a.target == 'charuco' else 0.4          # la ChArUco puo' uscire in parte dal campo
        xy = rng.uniform(-span, span, 2) * z * np.array([1, 0.6])
        return np.deg2rad([ax[1], ax[0], rng.uniform(-40, 40)]), np.array([xy[0], xy[1], z])

    writers = [cv2.VideoWriter(str(a.out / f'camera_{e}.mp4'), cv2.VideoWriter_fourcc(*'mp4v'), FPS, (W, H))
               for e in ('left', 'right')]
    prev = random_pose()
    for _ in range(a.poses):
        nxt = random_pose()
        for k in range(1, 9):                       # movimento (8 frame) ...
            f = k / 8
            r, t = (1 - f) * prev[0] + f * nxt[0], (1 - f) * prev[1] + f * nxt[1]
            pair = (render(r, t, KL, maps[0]), render(cv2.Rodrigues(RREL @ cv2.Rodrigues(r)[0])[0].ravel(),
                                                      RREL @ t + TREL, KR, maps[1]))
            for w, im in zip(writers, pair):
                w.write(im)
        for _ in range(12):                         # ... poi fermo (~0.5 s)
            for w, im in zip(writers, pair):
                w.write(im)
        prev = nxt
    for w in writers:
        w.release()
    (a.out / 'verita_a_terra.json').write_text(json.dumps({
        'target': a.target, 'image_size': [W, H], 'cameraMatrixL': KL.tolist(), 'distCoeffsL': DL.tolist(),
        'cameraMatrixR': KR.tolist(), 'distCoeffsR': DR.tolist(), 'R': RREL.tolist(), 'T_mm': TREL.tolist(),
        'baseline_mm': float(np.linalg.norm(TREL)),
        'board': '--charuco 8x11@8:6:DICT_4X4_50' if a.target == 'charuco' else '--board 9x6@4'}, indent=1))
    print(f'Video in {a.out}  (bersaglio: {a.target}, {a.poses} pose)')


if __name__ == '__main__':
    main()
