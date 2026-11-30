#!/usr/bin/env bash
# Se lanciato con "sh", rilancia con bash.
if [ -z "${BASH_VERSION:-}" ]; then exec bash "$0" "$@"; fi
# =====================================================================================================
#  CALIBRAZIONE ENDOSCOPIO IN OSPEDALE - menu unico (acquisizione + calibrazione), tutto su HARD DISK
#
#     bash ospedale_calibrazione.sh
#
#  Variabili opzionali:  CAM_LEFT=2 CAM_RIGHT=4   FOURCC=MJPG   DATA=<cartella dati, es. su hard disk esterno>
#                        CONDA_ENV=<ambiente conda con opencv>   (oppure metti questi valori in config.local.sh)
#                        WIDTH=1920 HEIGHT=1080 FPS=25   OUT_NAME=calibrazione_endoscopio   (prova_stereocamera.sh li cambia)
#  Uscita:  $DATA/<data di oggi>/calibrazione_endoscopio/
#             <bersaglio>_<ora>/          una sessione per bersaglio (video, viste PNG, sessione.json, report)
#             <bersaglio>_<ora>/calibrazione*/   CalibrationParameters.xml, stereoParams.json, report
#             unione_<ora>/               calibrazione con piu' sessioni insieme
#             log_<ora>.txt               tutto quello che compare nel terminale
# =====================================================================================================
set -uo pipefail
export PYTHONUNBUFFERED=1
CODE="$(cd "$(dirname "$0")" && pwd)"
# impostazioni locali non versionate (es. DATA="/media/<utente>/<disco>/dati")
# shellcheck disable=SC1091
[ -f "$CODE/config.local.sh" ] && source "$CODE/config.local.sh"
DATA=${DATA:-"$HOME/calibrazione_dati"}
CAM_LEFT=${CAM_LEFT:-2}
CAM_RIGHT=${CAM_RIGHT:-4}
FOURCC=${FOURCC-MJPG}   # MJPG = 1080p a 25-30 fps; FOURCC= usa il formato del converter (YUYV, 10 fps)
WIDTH=${WIDTH:-1920}
HEIGHT=${HEIGHT:-1080}
FPS=${FPS:-25}
OUT_NAME=${OUT_NAME:-calibrazione_endoscopio}
DAY=$(date +%Y-%m-%d)
OUT="$DATA/$DAY/$OUT_NAME"

# Bersagli: chiave | etichetta cartella | argomenti | descrizione
# (scacchiere: si indicano gli angoli INTERNI = quadrati - 1; ChArUco: i QUADRATI)
TARGETS=(
  "1|charuco_8x11_8mm|--charuco 8x11@8:6:DICT_4X4_50|ChArUco 8x11 quadrati, 8 mm, marker 6 mm, 4x4  (CONSIGLIATA, anche parziale)"
  #"2|scacchiera_8x11_8mm|--board 7x10@8|Scacchiera 8x11 quadrati, 8 mm   (7x10 angoli interni)"
  #"3|scacchiera_8x11_5mm|--board 7x10@5|Scacchiera 8x11 quadrati, 5 mm   (7x10 angoli interni)"
  #"4|scacchiera_8x11_10mm|--board 7x10@10|Scacchiera 8x11 quadrati, 10 mm  (7x10 angoli interni)"
  #"5|scacchiera_6x8_10mm|--board 5x7@10|Scacchiera 6x8 quadrati, 10 mm   (5x7 angoli interni)"
)

rosso() { printf '\033[1;31m%s\033[0m\n' "$*"; }
verde() { printf '\033[1;32m%s\033[0m\n' "$*"; }
giallo() { printf '\033[1;33m%s\033[0m\n' "$*"; }

# --- ambiente python -------------------------------------------------------------------------------
if ! python -c 'import cv2' 2>/dev/null; then
    # shellcheck disable=SC1091
    CONDA_BASE=$(conda info --base 2>/dev/null || echo "$HOME/anaconda3")
    source "$CONDA_BASE/etc/profile.d/conda.sh" && conda activate "${CONDA_ENV:-env}"
fi
python -c 'import cv2, cv2.aruco' 2>/dev/null || { rosso "[ERRORE] python/cv2 non disponibili: conda activate env"; exit 1; }

# --- hard disk -------------------------------------------------------------------------------------
if [ ! -d "$DATA" ]; then
    if [[ "$DATA" == /media/* || "$DATA" == /mnt/* ]]; then
        rosso "[ERRORE] disco dati non trovato: $DATA"
        echo "Collega il disco e riprova. Montati ora:"; ls /media/"$USER" 2>/dev/null
        exit 1
    fi
    mkdir -p "$DATA" || exit 1
fi
mkdir -p "$OUT" || { rosso "[ERRORE] non riesco a scrivere in $OUT"; exit 1; }
FREE_GB=$(df -BG --output=avail "$DATA" | tail -1 | tr -dc 0-9)
LOG="$OUT/log_$(date +%H%M%S).txt"
exec > >(tee -a "$LOG") 2>&1
echo "=== Calibrazione stereo $(date '+%F %T')  ${WIDTH}x${HEIGHT}@${FPS}  -> $OUT  (liberi ${FREE_GB} GB)"
[ "${FREE_GB:-0}" -lt 50 ] && giallo "[ATTENZIONE] meno di 50 GB liberi sull'HDD (circa 1 GB/min di video)"

# copia del codice usato oggi (riproducibilita')
mkdir -p "$OUT/codice"
cp "$CODE"/*.py "$CODE"/*.sh "$CODE"/*.md "$OUT/codice/" 2>/dev/null

elenco_camere() {
    for d in /sys/class/video4linux/video*; do
        [ -e "$d" ] && printf '   /dev/%-8s %s\n' "$(basename "$d")" "$(cat "$d/name")"
    done
}

fourcc_arg() { echo "--capture-fourcc ${FOURCC:-default}"; }

test_camere() {
    echo; echo "Dispositivi video:"; elenco_camere
    echo "Test SX=/dev/video$CAM_LEFT DX=/dev/video$CAM_RIGHT a ${WIDTH}x${HEIGHT}@${FPS}${FOURCC:+ ($FOURCC)}:"
    python "$CODE/strumenti_ospedale.py" test-camere --cam-left "$CAM_LEFT" --cam-right "$CAM_RIGHT" \
        --width "$WIDTH" --height "$HEIGHT" --fps "$FPS" \
        --fourcc "${FOURCC:-default}" --out "$OUT" && verde "Camere OK" || rosso "Camere NON OK (vedi sopra)"
}

MIN_STEREO=10   # coppie stereo minime per calibrare (come --min-views di calibra_stereo.py)

conta() {   # $1 = sessione -> "viste stereo"
    python -c "import json,sys;s=json.load(open(sys.argv[1]))['samples'];print(len(s),sum(x['stereo'] for x in s))" \
        "$1/sessione.json" 2>/dev/null || echo "0 0"
}

calibra() {   # $@ = cartelle di sessione; CAL_OUT opzionale
    local base="${CAL_OUT:-$1}"
    echo; verde ">>> Calibrazione di: $(for s in "$@"; do printf '%s ' "$(basename "$s")"; done)"
    verde ">>> modello default k1k2k3 (circa 1-3 min) ..."
    python "$CODE/calibra_stereo.py" "$@" --out "$base/calibrazione" 2>&1 | grep -vE '^(File|      errori|Uso|NB)'
    if [ ! -f "$base/calibrazione/CalibrationParameters.xml" ]; then
        rosso "!!! Calibrazione NON riuscita: leggi la riga [ERRORE] qui sopra (es. troppe poche viste stereo)."
        return 1
    fi
    verde ">>> modello k1k2 (distorsione piu' semplice) ..."
    python "$CODE/calibra_stereo.py" "$@" --model k1k2 --out "$base/calibrazione_k1k2" 2>&1 | \
        grep -E 'ERRORE|RMS stereo|epipolare|scala|T = '
    echo; python "$CODE/strumenti_ospedale.py" riepilogo "$base"
}

acquisisci() {   # $1 = riga di TARGETS; $2 = "nocal" per non chiedere la calibrazione. Imposta LAST_SESS.
    IFS='|' read -r _ label args desc <<<"$1"
    local sess n
    while true; do
        sess="$OUT/${label}_$(date +%H%M%S)"
        LAST_SESS=""
        echo; verde ">>> $desc"
        echo "    sessione: $sess"
        echo "    GUI: muovi poco, fermati 1-2 s; servono almeno $MIN_STEREO viste STEREO (bersaglio in ENTRAMBE le camere)."
        echo "         Premi q quando compare VISTE SUFFICIENTI (o almeno 'Viste stereo' >= $MIN_STEREO)."
        # shellcheck disable=SC2086
        python "$CODE/acquisisci_calibrazione.py" --cam-left "$CAM_LEFT" --cam-right "$CAM_RIGHT" \
            --width "$WIDTH" --height "$HEIGHT" --fps "$FPS" $(fourcc_arg) $args --output-dir "$sess"
        if [ ! -f "$sess/sessione.json" ]; then rosso "Sessione non salvata (errore sopra)"; return 1; fi
        grep -E 'Frame registrati|Viste utili|COMPLETA' "$sess/report.txt"
        read -r _ n <<<"$(conta "$sess")"
        LAST_SESS="$sess"
        if [ "$n" -ge "$MIN_STEREO" ]; then
            verde "OK: $n viste stereo."
            break
        fi
        rosso "!!! Solo $n viste stereo: ne servono almeno $MIN_STEREO per calibrare (la sessione resta salvata)."
        read -r -p "Ripeto questo bersaglio adesso? [S/n] " yn
        [[ "${yn:-s}" =~ ^[sSyY]$ ]] || return 0
    done
    if [ "${2:-}" != nocal ]; then
        read -r -p "Calibro subito questa sessione? [S/n] " yn
        [[ "${yn:-s}" =~ ^[sSyY]$ ]] && calibra "$sess"
    fi
    return 0
}

sequenza() {   # ChArUco e poi tutte le scacchiere in fila; calibrazione alla fine
    local done_sess=() t desc yn
    giallo "SEQUENZA: ${#TARGETS[@]} bersagli in fila. Per ognuno: INVIO = inizia, s = salta, f = finisci la sequenza."
    for t in "${TARGETS[@]}"; do
        IFS='|' read -r _ _ _ desc <<<"$t"
        echo; giallo "Prossimo bersaglio: $desc"
        read -r -p "Prepara il bersaglio e premi INVIO (s salta, f fine) " yn
        case "$yn" in s|S) continue ;; f|F) break ;; esac
        acquisisci "$t" nocal
        [ -n "$LAST_SESS" ] && done_sess+=("$LAST_SESS")
    done
    [ ${#done_sess[@]} -eq 0 ] && return
    echo; verde "Sessioni acquisite:"
    local ok=() s v n
    for s in "${done_sess[@]}"; do
        read -r v n <<<"$(conta "$s")"
        if [ "$n" -ge "$MIN_STEREO" ]; then ok+=("$s"); printf '  OK   %-45s viste %s, stereo %s\n' "$(basename "$s")" "$v" "$n"
        else printf '  --   %-45s viste %s, stereo %s (troppo poche, esclusa)\n' "$(basename "$s")" "$v" "$n"; fi
    done
    [ ${#ok[@]} -eq 0 ] && { rosso "Nessuna sessione calibrabile."; return; }
    read -r -p "Calibro ora ogni sessione e poi l'unione di tutte? (qualche minuto) [S/n] " yn
    [[ "${yn:-s}" =~ ^[sSyY]$ ]] || { giallo "Puoi calibrare dopo con c."; return; }
    for s in "${ok[@]}"; do calibra "$s"; done
    if [ ${#ok[@]} -ge 2 ]; then
        local u; u="$OUT/unione_$(date +%H%M%S)"; mkdir -p "$u"
        printf '%s\n' "${ok[@]}" >"$u/sessioni.txt"
        CAL_OUT="$u" calibra "${ok[@]}"
    fi
    echo; verde "=== RIEPILOGO DI OGGI ==="; python "$CODE/strumenti_ospedale.py" riepilogo "$OUT"
}

scegli_sessioni() {
    mapfile -t SESS < <(find "$OUT" -mindepth 2 -maxdepth 2 -name sessione.json -printf '%h\n' | sort)
    if [ ${#SESS[@]} -eq 0 ]; then giallo "Nessuna sessione oggi in $OUT"; return 1; fi
    for i in "${!SESS[@]}"; do
        read -r v n <<<"$(conta "${SESS[$i]}")"
        printf '  %2d) %-45s viste %3s, stereo %3s%s\n' "$((i + 1))" "$(basename "${SESS[$i]}")" "$v" "$n" \
            "$([ "$n" -lt "$MIN_STEREO" ] && echo '   (troppo poche per calibrare)')"
    done
}

menu_calibra() {
    scegli_sessioni || return
    echo "Scrivi il NUMERO della sessione e premi INVIO (piu' numeri separati da spazio = calibrazione unita, es. 1 3)"
    read -r -p "numeri: " -a nums
    local sel=()
    for k in "${nums[@]}"; do
        [[ "$k" =~ ^[0-9]+$ ]] && [ "$k" -ge 1 ] && [ "$k" -le ${#SESS[@]} ] && sel+=("${SESS[$((k - 1))]}")
    done
    [ ${#sel[@]} -eq 0 ] && { giallo "Nessun numero valido inserito (es. scrivi 1 e premi INVIO)"; return; }
    if [ ${#sel[@]} -eq 1 ]; then
        calibra "${sel[0]}"
    else
        CAL_OUT="$OUT/unione_$(date +%H%M%S)"; mkdir -p "$CAL_OUT"
        printf '%s\n' "${sel[@]}" >"$CAL_OUT/sessioni.txt"
        CAL_OUT="$CAL_OUT" calibra "${sel[@]}"
    fi
}

test_camere
echo
read -r -p "Avvio la SEQUENZA completa (ChArUco, poi tutte le scacchiere in fila)? [S/n] " yn
[[ "${yn:-s}" =~ ^[sSyY]$ ]] && sequenza
while true; do
    echo
    echo "=================== MENU  (SX=/dev/video$CAM_LEFT  DX=/dev/video$CAM_RIGHT${FOURCC:+  $FOURCC}) ==================="
    echo "  a) SEQUENZA: ChArUco, poi tutte le scacchiere in fila, calibrazione alla fine"
    for t in "${TARGETS[@]}"; do IFS='|' read -r k _ _ desc <<<"$t"; echo "  $k) Acquisisci solo: $desc"; done
    echo "  c) Calibra sessioni gia' acquisite (singole o unite)"
    echo "  r) Riepilogo di tutte le calibrazioni di oggi"
    echo "  t) Test camere          s) Scambia SX/DX          m) MJPG on/off (velocita'/banda USB)"
    echo "  q) Esci"
    read -r -p "> " choice
    case "$choice" in
        a) sequenza ;;
        [1-5]) for t in "${TARGETS[@]}"; do [[ "$t" == "$choice|"* ]] && acquisisci "$t"; done ;;
        c) menu_calibra ;;
        r) python "$CODE/strumenti_ospedale.py" riepilogo "$OUT" ;;
        t) test_camere ;;
        s) tmp=$CAM_LEFT; CAM_LEFT=$CAM_RIGHT; CAM_RIGHT=$tmp; verde "Ora SX=/dev/video$CAM_LEFT DX=/dev/video$CAM_RIGHT" ;;
        m) if [ -n "$FOURCC" ]; then FOURCC=""; else FOURCC=MJPG; fi; verde "FOURCC=${FOURCC:-default}" ;;
        q) break ;;
        "") ;;
        *) giallo "Scelta non valida" ;;
    esac
done
echo; python "$CODE/strumenti_ospedale.py" riepilogo "$OUT"
verde "Tutto salvato in: $OUT"
