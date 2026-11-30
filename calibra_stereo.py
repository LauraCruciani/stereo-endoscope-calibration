#!/usr/bin/env python
"""Calibrazione stereo dell'endoscopio dalle acquisizioni di acquisisci_calibrazione.py.

Input: una o piu' cartelle di sessione (acquisizioni/<data_ora> oppure una revisione), ciascuna con
sessione.json (angoli subpixel gia' trovati sui frame originali) e viste/*.png.

Passi:
  1. intrinseci di ogni camera (cv2.calibrateCamera) su tutte le viste di quella camera,
     scartando iterativamente le viste con errore di riproiezione anomalo;
  2. stereo (cv2.stereoCalibrate) sulle coppie stereo con intrinseci fissi, poi (default)
     rifinitura congiunta di intrinseci + R,T; anche qui scarto delle coppie anomale;
  3. controlli: RMS, errore epipolare dopo rettifica (|y_sx - y_dx| in px), scala ricostruita
     (lato del quadrato triangolato vs mm nominali), immagine rettificata con linee orizzontali.

Uscita (default <prima sessione>/calibrazione/):
  CalibrationParameters.xml  stesse chiavi del file usato dalla pipeline (M_l, M_r, D_l, D_r, R, T in mm,
                             convenzione OpenCV X_dx = R X_sx + T) + E, F, R1, R2, P1, P2, Q, dimensioni, RMS
  stereoParams.json          stesso contenuto nel formato JSON della pipeline (cameraMatrixL, distCoeffsL, ...)
  report.txt / report.json   numeri e giudizio; errori_per_vista.png; rettifica_check.jpg

Esempi:
  python calibrazione_endoscopio/calibra_stereo.py calibrazione_endoscopio/acquisizioni/20261127_101500
  python calibrazione_endoscopio/calibra_stereo.py SESS1 SESS2 --model k1k2 --redetect
"""
import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import cv2
cv2.setNumThreads(8)
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scacchiere import make_board  # noqa: E402

EYES = ('left', 'right')
EYE_IT = {'left': 'SX', 'right': 'DX'}
MODELS = {
    'k1k2': cv2.CALIB_FIX_K3,
    'k1k2k3': 0,                                    # 5 coefficienti come CalibrationParameters.xml attuale
    'rational': cv2.CALIB_RATIONAL_MODEL,           # 8 coefficienti (grandangoli molto distorti)
}
CRIT = (cv2.TERM_CRITERIA_COUNT + cv2.TERM_CRITERIA_EPS, 200, 1e-9)


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('sessions', type=Path, nargs='+', help='cartelle di acquisizione (con sessione.json)')
    p.add_argument('--out', type=Path, default=None, help='default <prima sessione>/calibrazione')
    p.add_argument('--model', choices=list(MODELS), default='k1k2k3', help='modello di distorsione')
    p.add_argument('--square-mm', type=float, default=None,
                   help='lato del quadrato se non indicato con --board ...@mm in acquisizione (o per sovrascriverlo)')
    p.add_argument('--redetect', action='store_true',
                   help='ritrova gli angoli sui PNG con findChessboardCornersSB (accuratezza massima)')
    p.add_argument('--no-joint-refine', action='store_true',
                   help='stereo solo con intrinseci fissi (default: rifinitura congiunta finale)')
    p.add_argument('--outlier-factor', type=float, default=3.0, help='scarta viste con RMS > fattore x mediana')
    p.add_argument('--outlier-min-px', type=float, default=1.0, help='... e comunque > questa soglia in px')
    p.add_argument('--min-views', type=int, default=10)
    p.add_argument('--alpha', type=float, default=0.0, help='alpha di stereoRectify per il controllo')
    return p.parse_args()


# ----------------------------------------------------------------------------- dati
def fix_right_order(cl, cr, cols, rows):
    """Stessa numerazione degli angoli in SX e DX (findChessboardCorners puo' ruotarla di 180 gradi).
    La corrispondenza giusta ha disparita' quasi costante: si sceglie la permutazione con minima dispersione."""
    grid = np.arange(cols * rows).reshape(rows, cols)
    perms = [grid.ravel(), grid[::-1, ::-1].ravel()]
    if cols == rows:
        perms += [grid.T.ravel(), grid.T[::-1, ::-1].ravel(), grid[::-1].T.ravel(), grid[:, ::-1].T.ravel()]
    scores = [np.linalg.norm((cl - cr[p]) - np.median(cl - cr[p], axis=0), axis=1).mean() for p in perms]
    return cr[perms[int(np.argmin(scores))]], int(np.argmin(scores)) != 0


def load_views(args):
    """Ogni vista: corners/ids/obj per camera; per le coppie stereo gli angoli COMUNI (stereo_obj/l/r)."""
    views = []
    sizes = set()
    for sess in args.sessions:
        data = json.loads((sess / 'sessione.json').read_text())
        boards = {}
        for spec in data['boards']:
            spec = dict(spec)
            spec.setdefault('type', 'chessboard')
            if args.square_mm and spec['type'] == 'chessboard':
                spec['square_mm'] = args.square_mm
            if not spec.get('square_mm'):
                raise SystemExit(f"[ERRORE] scacchiera {spec['name']} senza lato in mm: usa --square-mm")
            if spec['type'] == 'charuco' and not spec.get('layout'):
                continue   # layout mai riconosciuto -> nessuna vista con questo bersaglio
            boards[spec['name']] = make_board(spec)
        for eye in EYES:
            if eye in data.get('image_size', {}):
                sizes.add((eye, tuple(data['image_size'][eye])))
        for s in data['samples']:
            b = boards[s['board']]
            v = {'session': sess.name, 'frame': s['frame'], 'board': b, 'square': float(b.square_mm),
                 'corners': {}, 'ids': {}, 'obj': {}, 'png': {}}
            for eye, sv in s['views'].items():
                png = sess / 'viste' / f"frame_{s['frame']:06d}_{eye}.png"
                c = np.asarray(sv['corners'], np.float32)
                ids = np.asarray(sv['ids'], int) if 'ids' in sv else np.arange(len(c))
                if args.redetect:
                    gray = cv2.imread(str(png), cv2.IMREAD_GRAYSCALE)
                    res = None if gray is None else b.detect(gray, accurate=True)
                    if res is not None and b.pose_ok(res[1]):
                        c, ids = res
                if not b.pose_ok(ids):
                    continue
                v['corners'][eye], v['ids'][eye], v['obj'][eye] = c, ids, b.object_points(ids)
                v['png'][eye] = png
            if not v['corners']:
                continue
            v['stereo'] = False
            if len(v['corners']) == 2:
                cl, cr = v['corners']['left'], v['corners']['right']
                if b.type == 'chessboard':
                    cr, v['right_reordered'] = fix_right_order(cl, cr, b.cols, b.rows)
                    v['corners']['right'] = cr
                    common, il, ir = v['ids']['left'], v['ids']['left'], v['ids']['left']
                else:
                    common, il, ir = np.intersect1d(v['ids']['left'], v['ids']['right'], return_indices=True)
                if len(common) >= b.min_corners and b.pose_ok(common):
                    v['stereo'] = True
                    v['stereo_ids'], v['stereo_obj'] = common, b.object_points(common)
                    v['stereo_l'], v['stereo_r'] = cl[il], cr[ir]
            views.append(v)
    size = {}
    for eye, wh in sizes:
        if eye in size and size[eye] != wh:
            raise SystemExit(f'[ERRORE] dimensioni diverse tra sessioni per {eye}: {size[eye]} vs {wh}')
        size[eye] = wh
    return views, size


# ----------------------------------------------------------------------------- calibrazione
def reject(errors, keep, args, label):
    med = float(np.median(errors[keep]))
    thr = max(args.outlier_factor * med, args.outlier_min_px)
    bad = keep & (errors > thr)
    if not bad.any() or keep.sum() - bad.sum() < args.min_views:
        return keep, None
    print(f'[{label}] scarto {int(bad.sum())} viste con RMS > {thr:.2f} px (mediana {med:.2f})', flush=True)
    return keep & ~bad, thr


def calibrate_mono(eye, views, size, args):
    idx = [i for i, v in enumerate(views) if eye in v['corners']]
    if len(idx) < args.min_views:
        raise SystemExit(f'[ERRORE] camera {EYE_IT[eye]}: solo {len(idx)} viste (< {args.min_views})')
    obj = [views[i]['obj'][eye].reshape(-1, 1, 3) for i in idx]
    img = [views[i]['corners'][eye].reshape(-1, 1, 2) for i in idx]
    keep = np.ones(len(idx), bool)
    flags = MODELS[args.model]
    for _ in range(4):
        sel = np.where(keep)[0]
        rms, K, D, rv, tv, std_in, _, per = cv2.calibrateCameraExtended(
            [obj[k] for k in sel], [img[k] for k in sel], size, None, None, flags=flags, criteria=CRIT)
        errors = np.full(len(idx), np.nan)
        # errore di tutte le viste (anche scartate) con gli intrinseci correnti
        for k in range(len(idx)):
            ok, r, t = cv2.solvePnP(obj[k], img[k], K, D)
            proj = cv2.projectPoints(obj[k], r, t, K, D)[0]
            errors[k] = math.sqrt(np.mean(np.sum((proj - img[k]) ** 2, axis=2)))
        new_keep, thr = reject(errors, keep, args, f'MONO {EYE_IT[eye]}')
        if thr is None:
            break
        keep = new_keep
    std = std_in.ravel()
    return {'K': K, 'D': D, 'rms': float(rms), 'view_index': idx, 'errors': errors, 'used': keep,
            'std': {'fx': float(std[0]), 'fy': float(std[1]), 'cx': float(std[2]), 'cy': float(std[3]),
                    'dist': [float(x) for x in std[4:4 + D.size]]}}


def calibrate_stereo(views, size, mono, args):
    usable = {mono[e]['view_index'][k] for e in EYES for k in np.where(~mono[e]['used'])[0]}
    idx = [i for i, v in enumerate(views) if v['stereo'] and i not in usable]
    if len(idx) < args.min_views:
        raise SystemExit(f'[ERRORE] solo {len(idx)} coppie stereo valide (< {args.min_views})')
    obj = [views[i]['stereo_obj'].reshape(-1, 1, 3) for i in idx]
    il = [views[i]['stereo_l'].reshape(-1, 1, 2) for i in idx]
    ir = [views[i]['stereo_r'].reshape(-1, 1, 2) for i in idx]
    keep = np.ones(len(idx), bool)
    stages = [cv2.CALIB_FIX_INTRINSIC] + ([] if args.no_joint_refine else
                                          [cv2.CALIB_USE_INTRINSIC_GUESS | MODELS[args.model]])
    Kl, Dl, Kr, Dr = mono['left']['K'], mono['left']['D'], mono['right']['K'], mono['right']['D']
    R, T = np.eye(3), np.zeros((3, 1))
    for stage, flags in enumerate(stages):
        for _ in range(4):
            sel = np.where(keep)[0]
            out = cv2.stereoCalibrateExtended([obj[k] for k in sel], [il[k] for k in sel], [ir[k] for k in sel],
                                              Kl.copy(), Dl.copy(), Kr.copy(), Dr.copy(), size, R.copy(), T.copy(),
                                              flags=flags | (cv2.CALIB_USE_EXTRINSIC_GUESS if stage else 0),
                                              criteria=CRIT)
            rms, Kl2, Dl2, Kr2, Dr2, R2, T2, E, F, _, _, per = out
            errors = np.full(len(idx), np.nan)
            errors[sel] = per.max(axis=1)
            for k in np.where(~keep)[0]:   # coppie scartate: errore stimato con la soluzione corrente
                errors[k] = pair_error(obj[k], il[k], ir[k], Kl2, Dl2, Kr2, Dr2, R2, T2)
            new_keep, thr = reject(errors, keep, args, 'STEREO')
            if thr is None:
                break
            keep = new_keep
        Kl, Dl, Kr, Dr, R, T = Kl2, Dl2, Kr2, Dr2, R2, T2
    return {'Kl': Kl, 'Dl': Dl, 'Kr': Kr, 'Dr': Dr, 'R': R, 'T': T, 'E': E, 'F': F, 'rms': float(rms),
            'view_index': idx, 'errors': errors, 'used': keep}


def pair_error(obj, il, ir, Kl, Dl, Kr, Dr, R, T):
    ok, r, t = cv2.solvePnP(obj, il, Kl, Dl)
    pl = cv2.projectPoints(obj, r, t, Kl, Dl)[0]
    Rl = cv2.Rodrigues(r)[0]
    rr = cv2.Rodrigues(R @ Rl)[0]
    pr = cv2.projectPoints(obj, rr, R @ t + T, Kr, Dr)[0]
    el = math.sqrt(np.mean(np.sum((pl - il) ** 2, axis=2)))
    er = math.sqrt(np.mean(np.sum((pr - ir) ** 2, axis=2)))
    return max(el, er)


# ----------------------------------------------------------------------------- controlli
def checks(views, st, size, args):
    R1, R2, P1, P2, Q, roi1, roi2 = cv2.stereoRectify(st['Kl'], st['Dl'], st['Kr'], st['Dr'], size, st['R'], st['T'],
                                                      flags=cv2.CALIB_ZERO_DISPARITY, alpha=args.alpha)
    dy_all, scale_err, depths = [], [], []
    per_pair = []
    for k, i in enumerate(st['view_index']):
        if not st['used'][k]:
            continue
        v = views[i]
        ul = cv2.undistortPoints(v['stereo_l'].reshape(-1, 1, 2), st['Kl'], st['Dl'], R=R1, P=P1).reshape(-1, 2)
        ur = cv2.undistortPoints(v['stereo_r'].reshape(-1, 1, 2), st['Kr'], st['Dr'], R=R2, P=P2).reshape(-1, 2)
        dy = np.abs(ul[:, 1] - ur[:, 1])
        dy_all.append(dy)
        X = cv2.triangulatePoints(P1, P2, ul.T.astype(np.float64), ur.T.astype(np.float64))
        X = (X[:3] / X[3]).T
        # coppie di angoli adiacenti sul bersaglio (distanza nominale = lato del quadrato)
        O = v['stereo_obj'].astype(np.float64)
        dO = np.linalg.norm(O[:, None] - O[None], axis=2)
        a, b = np.where(np.triu(np.abs(dO - v['square']) < 1e-3 * v['square'], 1))
        d = np.linalg.norm(X[a] - X[b], axis=1)
        se = float(np.median(d) / v['square'] - 1.0)
        scale_err.append(se)
        depths.append(float(np.median(X[:, 2])))
        per_pair.append({'frame': v['frame'], 'session': v['session'], 'dy_med_px': float(np.median(dy)),
                         'scale_err_pct': 100 * se, 'depth_mm': depths[-1]})
    dy = np.concatenate(dy_all)
    return {'R1': R1, 'R2': R2, 'P1': P1, 'P2': P2, 'Q': Q, 'roi1': roi1, 'roi2': roi2,
            'epipolar_px': {'median': float(np.median(dy)), 'p95': float(np.percentile(dy, 95)), 'max': float(dy.max())},
            'scale_err_pct': {'median': 100 * float(np.median(scale_err)),
                              'max_abs': 100 * float(np.max(np.abs(scale_err)))},
            'depth_mm': {'min': float(min(depths)), 'median': float(np.median(depths)), 'max': float(max(depths))},
            'per_pair': per_pair}


def corner_coverage(views, mono, eye, size, n=8):
    """Frazione di celle nxn dell'immagine toccate da almeno un angolo usato."""
    w, h = size
    hit = np.zeros((n, n), bool)
    for k, i in enumerate(mono['view_index']):
        if mono['used'][k]:
            c = views[i]['corners'][eye]
            hit[np.clip((c[:, 1] / h * n).astype(int), 0, n - 1), np.clip((c[:, 0] / w * n).astype(int), 0, n - 1)] = True
    return float(hit.mean()), hit


# ----------------------------------------------------------------------------- output
def write_xml(path, st, chk, size, extra):
    fs = cv2.FileStorage(str(path), cv2.FILE_STORAGE_WRITE)
    for key, val in [('M_l', st['Kl']), ('M_r', st['Kr']), ('D_l', st['Dl'].reshape(-1, 1)),
                     ('D_r', st['Dr'].reshape(-1, 1)), ('R', st['R']), ('T', st['T'].reshape(3, 1)),
                     ('E', st['E']), ('F', st['F']), ('R1', chk['R1']), ('R2', chk['R2']),
                     ('P1', chk['P1']), ('P2', chk['P2']), ('Q', chk['Q'])]:
        fs.write(key, np.asarray(val, np.float64))
    fs.write('image_width', int(size[0]))
    fs.write('image_height', int(size[1]))
    for k, v in extra.items():
        fs.write(k, v)
    fs.release()


def save_error_plot(path, views, mono, st):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(3, 1, figsize=(11, 8), constrained_layout=True)
    for ax, (label, res) in zip(axes, [('SX (mono)', mono['left']), ('DX (mono)', mono['right']),
                                        ('Stereo (max SX/DX)', st)]):
        frames = [views[i]['frame'] for i in res['view_index']]
        colors = ['#0072B2' if u else '#D55E00' for u in res['used']]
        ax.bar(range(len(frames)), res['errors'], color=colors)
        ax.set_xticks(range(len(frames)))
        ax.set_xticklabels(frames, rotation=90, fontsize=6)
        ax.set_ylabel('RMS [px]')
        ax.set_title(f'{label}: blu = usate, arancio = scartate')
    axes[-1].set_xlabel('frame del video')
    fig.savefig(path, dpi=120)
    plt.close(fig)


def save_rectified_check(path, views, st, chk, size):
    used = [i for k, i in enumerate(st['view_index']) if st['used'][k]]
    best = min(used, key=lambda i: st['errors'][st['view_index'].index(i)])
    v = views[best]
    imgs = [cv2.imread(str(v['png'][e])) for e in EYES]
    if any(im is None for im in imgs):
        return None
    out = []
    for im, K, D, Rr, P in [(imgs[0], st['Kl'], st['Dl'], chk['R1'], chk['P1']),
                            (imgs[1], st['Kr'], st['Dr'], chk['R2'], chk['P2'])]:
        mx, my = cv2.initUndistortRectifyMap(K, D, Rr, P, size, cv2.CV_32FC1)
        out.append(cv2.remap(im, mx, my, cv2.INTER_LINEAR))
    pair = np.hstack(out)
    for y in range(0, pair.shape[0], 40):
        cv2.line(pair, (0, y), (pair.shape[1] - 1, y), (0, 255, 0) if (y // 40) % 2 else (0, 0, 255), 1)
    cv2.imwrite(str(path), pair, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return v['frame']


def verdict(value, good, ok):
    return 'BUONO' if value <= good else ('ACCETTABILE' if value <= ok else 'DA RIFARE')


def main():
    args = parse_args()
    out = args.out or (args.sessions[0] / 'calibrazione')
    out.mkdir(parents=True, exist_ok=True)
    views, sizes = load_views(args)
    if set(sizes) != set(EYES) or sizes['left'] != sizes['right']:
        raise SystemExit(f'[ERRORE] dimensioni immagine SX/DX mancanti o diverse: {sizes}')
    size = sizes['left']
    n_st = sum(v['stereo'] for v in views)
    print(f'[DATI] {len(views)} viste ({n_st} stereo) da {len(args.sessions)} sessioni, immagine {size[0]}x{size[1]}, '
          f'modello {args.model}{", angoli ritrovati (SB)" if args.redetect else ""}', flush=True)
    reord = sum(v.get('right_reordered', False) for v in views)
    if reord:
        print(f'[DATI] numerazione angoli DX riallineata a SX in {reord} coppie', flush=True)

    mono = {eye: calibrate_mono(eye, views, size, args) for eye in EYES}
    for eye in EYES:
        m = mono[eye]
        print(f"[MONO {EYE_IT[eye]}] RMS {m['rms']:.3f} px su {int(m['used'].sum())}/{len(m['used'])} viste  "
              f"fx {m['K'][0, 0]:.1f} fy {m['K'][1, 1]:.1f} cx {m['K'][0, 2]:.1f} cy {m['K'][1, 2]:.1f}", flush=True)
    st = calibrate_stereo(views, size, mono, args)
    chk = checks(views, st, size, args)
    baseline = float(np.linalg.norm(st['T']))
    rot_deg = float(np.degrees(np.linalg.norm(cv2.Rodrigues(st['R'])[0])))
    cov = {eye: corner_coverage(views, mono[eye], eye, size)[0] for eye in EYES}

    v_rms = verdict(st['rms'], 0.5, 1.0)
    v_epi = verdict(chk['epipolar_px']['median'], 0.5, 1.0)
    v_scale = verdict(abs(chk['scale_err_pct']['median']), 1.0, 3.0)
    v_cov = verdict(1 - min(cov.values()), 0.35, 0.55)

    stamp = datetime.now().isoformat(timespec='seconds')
    extra = {'created': stamp, 'model': args.model, 'rms_stereo_px': st['rms'],
             'rms_left_px': mono['left']['rms'], 'rms_right_px': mono['right']['rms'],
             'epipolar_median_px': chk['epipolar_px']['median'], 'units_T': 'mm',
             'sessions': ';'.join(str(s) for s in args.sessions)}
    write_xml(out / 'CalibrationParameters.xml', st, chk, size, extra)
    (out / 'stereoParams.json').write_text(json.dumps({
        'cameraMatrixL': st['Kl'].tolist(), 'distCoeffsL': st['Dl'].reshape(1, -1).tolist(),
        'cameraMatrixR': st['Kr'].tolist(), 'distCoeffsR': st['Dr'].reshape(1, -1).tolist(),
        'R': st['R'].tolist(), 'T': st['T'].ravel().tolist(), 'imageSize': list(size), 'units_T': 'mm'}, indent=1))
    save_error_plot(out / 'errori_per_vista.png', views, mono, st)
    rect_frame = save_rectified_check(out / 'rettifica_check.jpg', views, st, chk, size)

    def kline(K, D):
        return (f"fx {K[0, 0]:.2f}  fy {K[1, 1]:.2f}  cx {K[0, 2]:.2f}  cy {K[1, 2]:.2f}\n"
                f"      D = {np.array2string(D.ravel(), precision=4, max_line_width=200)}")

    rejected = {lab: [views[res['view_index'][k]]['frame'] for k in np.where(~res['used'])[0]]
                for lab, res in [('SX', mono['left']), ('DX', mono['right']), ('stereo', st)]}
    lines = [
        f'Calibrazione stereo endoscopio - {stamp}',
        f"Sessioni: {', '.join(str(s) for s in args.sessions)}",
        f'Immagine {size[0]}x{size[1]}, modello distorsione {args.model}, '
        f"rifinitura congiunta {'no' if args.no_joint_refine else 'si'}",
        '',
        f"Viste: SX {int(mono['left']['used'].sum())}/{len(mono['left']['used'])}, "
        f"DX {int(mono['right']['used'].sum())}/{len(mono['right']['used'])}, "
        f"stereo {int(st['used'].sum())}/{len(st['used'])} usate",
        f"Scartate (frame): {rejected}",
        '',
        f"MONO SX  RMS {mono['left']['rms']:.3f} px   {kline(mono['left']['K'], mono['left']['D'])}",
        f"         std fx {mono['left']['std']['fx']:.2f}  cx {mono['left']['std']['cx']:.2f}  cy {mono['left']['std']['cy']:.2f} px",
        f"MONO DX  RMS {mono['right']['rms']:.3f} px   {kline(mono['right']['K'], mono['right']['D'])}",
        f"         std fx {mono['right']['std']['fx']:.2f}  cx {mono['right']['std']['cx']:.2f}  cy {mono['right']['std']['cy']:.2f} px",
        '',
        f"STEREO (finale)",
        f"  SX    {kline(st['Kl'], st['Dl'])}",
        f"  DX    {kline(st['Kr'], st['Dr'])}",
        f"  T = {np.array2string(st['T'].ravel(), precision=4)} mm   baseline {baseline:.3f} mm   "
        f"rotazione SX->DX {rot_deg:.3f} gradi",
        '',
        'CONTROLLI',
        f"  RMS stereo               {st['rms']:.3f} px              -> {v_rms}  (buono <= 0.5, accettabile <= 1)",
        f"  errore epipolare rettif. mediana {chk['epipolar_px']['median']:.3f} px, p95 {chk['epipolar_px']['p95']:.3f}, "
        f"max {chk['epipolar_px']['max']:.3f}   -> {v_epi}",
        f"  scala (lato triangolato) {chk['scale_err_pct']['median']:+.2f} % (max |{chk['scale_err_pct']['max_abs']:.2f}| %)"
        f"   -> {v_scale}  (buono <= 1 %)",
        f"  copertura angoli 8x8     SX {100 * cov['left']:.0f} %, DX {100 * cov['right']:.0f} %   -> {v_cov}",
        f"  profondita' delle viste  {chk['depth_mm']['min']:.0f}-{chk['depth_mm']['max']:.0f} mm "
        f"(mediana {chk['depth_mm']['median']:.0f})",
        '',
        f"File: {out / 'CalibrationParameters.xml'} (+ stereoParams.json)",
        f"      errori_per_vista.png, rettifica_check.jpg (frame {rect_frame}: le linee devono passare sugli stessi punti)",
        '',
        'Uso nella pipeline: --calibration <file>.xml --calibration-width/--calibration-height = dimensioni sopra;',
        "NB: i parametri valgono per l'immagine intera; se nella pipeline usi un crop, sposta cx,cy di conseguenza.",
    ]
    text = '\n'.join(lines) + '\n'
    (out / 'report.txt').write_text(text)
    (out / 'report.json').write_text(json.dumps({
        'created': stamp, 'sessions': [str(s) for s in args.sessions], 'image_size': list(size), 'model': args.model,
        'mono': {EYE_IT[e]: {'rms': mono[e]['rms'], 'K': mono[e]['K'].tolist(), 'D': mono[e]['D'].ravel().tolist(),
                             'std': mono[e]['std'],
                             'per_view': [{'frame': views[i]['frame'], 'session': views[i]['session'],
                                           'rms_px': float(mono[e]['errors'][k]), 'used': bool(mono[e]['used'][k])}
                                          for k, i in enumerate(mono[e]['view_index'])]} for e in EYES},
        'stereo': {'rms': st['rms'], 'baseline_mm': baseline, 'rotation_deg': rot_deg, 'T_mm': st['T'].ravel().tolist(),
                   'per_view': [{'frame': views[i]['frame'], 'session': views[i]['session'],
                                 'rms_px': float(st['errors'][k]), 'used': bool(st['used'][k])}
                                for k, i in enumerate(st['view_index'])]},
        'checks': {k: chk[k] for k in ('epipolar_px', 'scale_err_pct', 'depth_mm', 'per_pair')},
        'coverage_8x8': cov,
        'verdicts': {'rms': v_rms, 'epipolar': v_epi, 'scale': v_scale, 'coverage': v_cov}}, indent=1))
    print('\n' + text, flush=True)


if __name__ == '__main__':
    sys.exit(main())
