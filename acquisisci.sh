#!/usr/bin/env bash
# Se lanciato con "sh", rilancia con bash.
if [ -z "${BASH_VERSION:-}" ]; then exec bash "$0" "$@"; fi
# Acquisizione video stereo per calibrare l'ENDOSCOPIO (piena risoluzione 1920x1080, 25 fps) + GUI copertura viste.
#
#   conda activate env
#   bash acquisisci.sh                         # ChArUco 8x11, 8 mm, marker 6 mm, DICT_4X4_50
#   TARGET="--board 7x10@8" bash acquisisci.sh # scacchiera 8x11 quadrati = 7x10 angoli interni
#   TARGET="--charuco 8x11@8:6 --board 7x10@8" bash ...                # entrambe nella stessa sessione
#   CAM_LEFT=4 CAM_RIGHT=2 bash acquisisci.sh  # camere invertite
#   bash acquisisci.sh --capture-fourcc MJPG   # se errore di banda USB
#
# Poi:  python calibra_stereo.py acquisizioni/<data_ora>
set -euo pipefail
cd "$(dirname "$0")"

CAM_LEFT=${CAM_LEFT:-2}
CAM_RIGHT=${CAM_RIGHT:-4}
TARGET=${TARGET:-"--charuco 8x11@8:6:DICT_4X4_50"}

# shellcheck disable=SC2086
python acquisisci_calibrazione.py \
    --cam-left "$CAM_LEFT" --cam-right "$CAM_RIGHT" \
    --width 1920 --height 1080 --fps 25 \
    $TARGET "$@"
