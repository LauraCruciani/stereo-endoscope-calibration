#!/usr/bin/env python
"""Strumenti per ospedale_calibrazione.sh.

  test-camere  --cam-left 2 --cam-right 4 --out DIR [--fourcc MJPG|default]
      apre le due camere a 1920x1080@25 per 4 s: risoluzione/fps reali, grab falliti, anteprima JPG
  riepilogo    DIR
      tabella di tutte le calibrazioni (report.json) trovate sotto DIR
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path


def fourcc_str(v):
    v = int(v)
    return ''.join(chr((v >> 8 * i) & 255) for i in range(4))


def test_camere(a):
    import cv2
    import numpy as np
    def apri(fourcc, verbose):
        caps = []
        for cam in (a.cam_left, a.cam_right):
            dev = f'/dev/video{cam}'
            name = Path(f'/sys/class/video4linux/video{cam}/name')
            label = name.read_text().strip() if name.exists() else '?'
            cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
            if not cap.isOpened():
                print(f'  [ERRORE] {dev} ({label}) non si apre')
                return None
            if fourcc:
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, a.width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, a.height)
            cap.set(cv2.CAP_PROP_FPS, a.fps)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if verbose:
                print(f'  {dev:12s} {label:40s} {int(cap.get(3))}x{int(cap.get(4))} @ {cap.get(5):g} fps  '
                      f'formato {fourcc_str(cap.get(cv2.CAP_PROP_FOURCC))}')
            caps.append(cap)
        return caps

    fourcc = None if str(a.fourcc).lower() in ('', 'default', 'none') else a.fourcc
    caps = apri(fourcc, verbose=not fourcc)
    if caps is None:
        return 1
    if fourcc:
        got = [fourcc_str(c.get(cv2.CAP_PROP_FOURCC)) for c in caps]
        if not all(c.read()[0] for c in caps) or any(g.upper() != fourcc.upper() for g in got):
            print(f'  [ATTENZIONE] formato {fourcc} non disponibile (ottenuto {got}): uso il default dei converter')
            for c in caps:
                c.release()
            caps = apri(None, verbose=True)
        else:
            for c in caps:
                c.release()
            caps = apri(fourcc, verbose=True)
        if caps is None:
            return 1
    fail = None
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 1.5 and fail is None:   # riscaldamento (auto-esposizione)
        ok = [c.grab() for c in caps]
        fail = None if all(ok) else ok
    t0, n = time.perf_counter(), 0
    while fail is None and time.perf_counter() - t0 < 4:
        ok = [c.grab() for c in caps]
        if not all(ok):
            fail = ok
            break
        n += 1
    dt = time.perf_counter() - t0
    if fail is not None:
        bad = [f'video{c}' for c, o in zip((a.cam_left, a.cam_right), fail) if not o]
        print(f'  [ERRORE] grab fallito su {bad} dopo {n} coppie: probabile BANDA USB -> porte USB diverse '
              f'oppure prova un altro formato (tasto m)')
        return 1
    imgs = [c.retrieve()[1] for c in caps]
    for c in caps:
        c.release()
    fps = n / dt
    print(f'  coppie lette: {n} in {dt:.1f} s = {fps:.1f} fps' + ('' if fps > 0.8 * a.fps else
                                                                   f'   [ATTENZIONE] meno di {a.fps:g} fps'))
    for eye, im in zip(('SX', 'DX'), imgs):
        if (im.shape[1], im.shape[0]) != (a.width, a.height):
            print(f'  [ATTENZIONE] {eye}: {im.shape[1]}x{im.shape[0]} invece di {a.width}x{a.height}')
        if im.mean() < 10:
            print(f'  [ATTENZIONE] {eye}: immagine quasi nera (endoscopio acceso? sorgente giusta sul converter?)')
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    h = 360
    prev = [cv2.resize(im, (round(im.shape[1] * h / im.shape[0]), h)) for im in imgs]
    for p, lab in zip(prev, (f'SX video{a.cam_left}', f'DX video{a.cam_right}')):
        cv2.putText(p, lab, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 255), 2)
    path = out / f"test_camere_{datetime.now().strftime('%H%M%S')}.jpg"
    cv2.imwrite(str(path), np.hstack(prev))
    print(f'  anteprima: {path}')
    print('  CONTROLLA: a sinistra deve esserci l\'occhio SINISTRO (chiudi/copri un canale per verificare).')
    return 0


def riepilogo(a):
    root = Path(a.dir)
    reports = sorted(root.glob('**/report.json'))
    reports = [r for r in reports if (r.parent / 'CalibrationParameters.xml').exists()]
    if not reports:
        print('  nessuna calibrazione trovata')
        return 0
    head = f"{'sessione / calibrazione':58s} {'mod':8s} {'stereo':>6s} {'RMS':>6s} {'epip':>6s} {'scala%':>7s} " \
           f"{'base mm':>8s}  giudizio"
    print(head)
    print('-' * len(head))
    for r in reports:
        d = json.loads(r.read_text())
        st, ch = d['stereo'], d['checks']
        n_used = sum(v['used'] for v in st['per_view'])
        rel = f'{r.parent.parent.name}/{r.parent.name}'
        v = d['verdicts']
        verdict = 'DA RIFARE' if 'DA RIFARE' in v.values() else ('ACCETTABILE' if 'ACCETTABILE' in v.values() else 'BUONO')
        swap = '  !! T_x>0: SX/DX invertite' if st['T_mm'][0] > 0 else ''
        print(f"{str(rel)[:58]:58s} {d['model']:8s} {n_used:6d} {st['rms']:6.3f} {ch['epipolar_px']['median']:6.3f} "
              f"{ch['scale_err_pct']['median']:+7.2f} {st['baseline_mm']:8.3f}  {verdict}{swap}")
    print('\nRMS/epip in px (buono <= 0.5), scala = lato triangolato vs nominale (buono <= 1 %).')
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    t = sub.add_parser('test-camere')
    t.add_argument('--cam-left', type=int, default=2)
    t.add_argument('--cam-right', type=int, default=4)
    t.add_argument('--width', type=int, default=1920)
    t.add_argument('--height', type=int, default=1080)
    t.add_argument('--fps', type=float, default=25)
    t.add_argument('--fourcc', default='MJPG', help='"default" = formato del converter')
    t.add_argument('--out', required=True)
    r = sub.add_parser('riepilogo')
    r.add_argument('dir')
    a = p.parse_args()
    return test_camere(a) if a.cmd == 'test-camere' else riepilogo(a)


if __name__ == '__main__':
    sys.exit(main())
