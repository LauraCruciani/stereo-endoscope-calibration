# Copia in config.local.sh (non versionato) e adatta. Letto da ospedale_calibrazione.sh;
# le variabili passate da riga di comando (es. DATA=... bash ospedale_calibrazione.sh) hanno la precedenza.
DATA=${DATA:-"/media/$USER/<nome_disco>/calibrazioni"}   # dove salvare video e calibrazioni
CONDA_ENV=${CONDA_ENV:-env}                               # ambiente conda con opencv
# CAM_LEFT=${CAM_LEFT:-2}
# CAM_RIGHT=${CAM_RIGHT:-4}
