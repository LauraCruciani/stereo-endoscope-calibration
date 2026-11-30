#!/usr/bin/env bash
# Se lanciato con "sh", rilancia con bash.
if [ -z "${BASH_VERSION:-}" ]; then exec bash "$0" "$@"; fi
# =====================================================================================================
#  PROVA GENERALE in laboratorio con una stereocamera USB (es. due webcam affiancate):
#  stesso identico script dell'ospedale (ospedale_calibrazione.sh), solo con parametri da webcam.
#
#     bash prova_stereocamera.sh
#
#  - 640x480 @ 15 fps: due webcam USB2 sullo stesso hub a risoluzione piena non stanno nella banda
#  - SX=/dev/video4, DX=/dev/video2 (cambiali con CAM_LEFT/CAM_RIGHT). Se il riepilogo mostra
#    "!! T_x>0" le camere sono invertite: premi s nel menu e rifai.
#  - Uscita in $DATA/<data>/prova_stereocamera/ (separata dalle acquisizioni vere)
#
#  Cosa provare (circa 15 min):
#    1) test camere all'avvio OK (640x480, nessun errore di grab)
#    2) menu 1  ChArUco          -> fino a VISTE SUFFICIENTI, q, calibra S
#    3) menu 2  scacchiera 8 mm  -> idem (anche solo poche viste)
#    4) c  "1 2"                 -> calibrazione unita
#    5) r  riepilogo, q esci     -> controlla T_x negativo, baseline ~45 mm, epipolare <= 0.5 px
# =====================================================================================================
export CAM_LEFT=${CAM_LEFT:-4}
export CAM_RIGHT=${CAM_RIGHT:-2}
export WIDTH=${WIDTH:-640}
export HEIGHT=${HEIGHT:-480}
export FPS=${FPS:-15}
export OUT_NAME=${OUT_NAME:-prova_stereocamera}
exec bash "$(dirname "$0")/ospedale_calibrazione.sh" "$@"
