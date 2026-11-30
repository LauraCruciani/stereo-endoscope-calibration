# Checklist: calibrazione dell'endoscopio stereo in ospedale

Lo script da usare è uno solo, a menu. All'avvio propone la **SEQUENZA** (ChArUco, poi tutte le scacchiere in fila, calibrazione alla fine); il tasto `a` la rilancia dal menu:

```bash
bash ospedale_calibrazione.sh
```

Tutto finisce in `$DATA/<data>/calibrazione_endoscopio/` (imposta `DATA` in `config.local.sh`, es. un hard disk esterno):
video, viste PNG, calibrazioni, il log del terminale e una copia del codice usato.

---

## A. Prima di partire (in laboratorio)

### Materiale
- [ ] PC con alimentatore e mouse
- [ ] Hard disk esterno (quello indicato in `DATA`) con il suo cavo
- [ ] I **2 video converter**, i cavi USB (meglio USB3) e i cavi/adattatori video verso il processore dell'endoscopio
- [ ] Calibro o righello di precisione
- [ ] Nastro biadesivo e un panno per pulire l'ottica
- [ ] Bersagli, **tutti incollati su un supporto rigido e piano** (plexiglass, forex, cartone spesso), senza bolle
      né pieghe. Se possibile in stampa opaca: quella lucida riflette la luce dell'endoscopio.

| menu | bersaglio | argomento usato dallo script |
|---|---|---|
| 1 | **ChArUco** 8x11 quadrati, quadrato 8 mm, marker 6 mm, DICT 4x4 (*consigliata*) | `--charuco 8x11@8:6:DICT_4X4_50` |
| 2 | Scacchiera 8x11 quadrati, 8 mm | `--board 7x10@8` (angoli interni) |
| 3 | Scacchiera 8x11 quadrati, 5 mm | `--board 7x10@5` |
| 4 | Scacchiera 8x11 quadrati, 10 mm | `--board 7x10@10` |
| 5 | Scacchiera 6x8 quadrati, 10 mm | `--board 5x7@10` |

### Controlli sui bersagli
- [ ] **Misura col calibro 5 quadrati in fila** su ogni bersaglio e dividi per 5. Le stampanti scalano spesso
      dell'1–3 %, e un lato sbagliato fa sbagliare la baseline e quindi tutte le profondità.
      Lato misurato: 8 mm ______ · 5 mm ______ · 10 mm ______ · 6x8 ______ · ChArUco ______ (marker ______)
      Se è diverso dal valore nominale, correggi la riga `TARGETS` in `ospedale_calibrazione.sh` (es. `--board 7x10@7.92`).
- [ ] Conta i **quadrati** della scacchiera 6x8: se 6x8 sono gli angoli interni e non i quadrati, nello script
      va `--board 6x8@10`.
- [ ] Prova lo script con le webcam: il menu deve comparire e i bersagli devono essere trovati.

## B. Montaggio in sala

- [ ] Hard disk collegato e montato nel percorso indicato in `DATA`
- [ ] I 2 converter su **porte USB diverse del PC** (meglio USB3, blu), **non sullo stesso hub**
- [ ] Endoscopio e processore accesi. Uscita a **1920x1080 nativa**. Se si può, togli overlay, menu e TilePro.
- [ ] Bilanciamento del bianco fatto
- [ ] **Messa a fuoco e zoom fissati alla distanza di lavoro**: la calibrazione vale solo per queste impostazioni.
      Annotali: fuoco ______ zoom ______. Dopo la calibrazione non vanno più toccati, e non va staccata
      né ruotata la testa camera rispetto all'ottica.
- [ ] Annota modello e seriale dell'endoscopio, processore, quale uscita va in quale converter: ______________________

## C. Avvio e test delle camere (automatico all'avvio dello script)

- [ ] Risoluzione **1920x1080** su entrambe, circa **25 fps**, nessun errore di grab
- [ ] Il formato di default è **MJPG** (circa 25 fps). Se il test dice YUYV e circa 10 fps, MJPG non è disponibile:
      va bene lo stesso per la calibrazione. Se c'è un errore di grab: cambia porta USB, oppure `m` e poi `t`
- [ ] Immagini non nere (sorgente giusta sul converter?)
- [ ] **SX e DX giuste**: avvicina la punta di una penna all'endoscopio. Nell'immagine **destra** la penna deve
      apparire **più a sinistra** che nell'immagine sinistra. Se è al contrario premi `s` (scambia), poi `t`.

## D. Acquisizioni (una sessione per bersaglio)

Ordine consigliato, circa 5 minuti per bersaglio:
1. [ ] **1 ChArUco**: la principale. Va bene anche vista in parte, quindi usala per riempire angoli e bordi.
2. [ ] **3 Scacchiera 5 mm**: da vicino.
3. [ ] **2 Scacchiera 8 mm**: alla distanza di lavoro.
4. [ ] **4 Scacchiera 10 mm** e/o **5 Scacchiera 6x8 10 mm**: più lontano. Facoltative, se c'è tempo.

Durante ogni sessione:
- [ ] Prima di muovere, controlla che compaia la registrazione **REC** (in rosso, in basso)
- [ ] Muovi poco, poi **fermati 1–2 s**: le viste si prendono solo da fermo
- [ ] Porta il bersaglio in **tutte le 9 celle**, soprattutto negli **angoli** dell'immagine
- [ ] Varia la **distanza** (vicina, media, lontana) restando dentro il campo nitido
- [ ] **Inclina il bersaglio di 20–40°** in tutte e 4 le direzioni (non oltre 45°)
- [ ] Evita i riflessi: se il bersaglio "brilla", inclinalo un po' o abbassa la luce
- [ ] Segui **COSA MANCA** nella GUI; quando compare **VISTE SUFFICIENTI** premi `q`
- [ ] Servono almeno **10 viste stereo** per bersaglio (barra "Viste stereo" nella GUI). Se sono meno, lo script propone di ripetere quel bersaglio
- [ ] Nella SEQUENZA la calibrazione si fa alla fine, su tutte le sessioni e sulla loro unione. Con i tasti 1–5 lo script chiede "Calibro subito?"

## E. Controllo della calibrazione (dopo ogni sessione)

| controllo | buono | accettabile | cosa fare se non va |
|---|---|---|---|
| RMS stereo | ≤ 0.5 px | ≤ 1 px | guarda `errori_per_vista.png`; rifai con il bersaglio più fermo/piano |
| errore epipolare (mediana) | ≤ 0.5 px | ≤ 1 px | idem |
| scala (lato triangolato) | ≤ 1 % | ≤ 3 % | ricontrolla il lato misurato col calibro |
| copertura angoli | ≥ 65 % | ≥ 45 % | più viste negli angoli (con la ChArUco) |
| **T_x** | **negativo** | | se positivo (`!! T_x>0`): `s`, poi rifai l'acquisizione |
| baseline | plausibile (endoscopi stereo: pochi mm) | | se assurda: SX/DX scambiate o lato sbagliato |

- [ ] Apri `rettifica_check.jpg`: gli stessi punti devono stare sulla **stessa riga** nelle due immagini
- [ ] Con 2 o più sessioni buone: `c`, poi i numeri separati da spazio (es. `1 2`) per una **calibrazione unita**
- [ ] `r` mostra il riepilogo di tutte le calibrazioni di oggi, per confrontarle

## F. Fine

- [ ] `r` (riepilogo), poi `q` (esci): il riepilogo finale resta nel log
- [ ] Foto del setup (endoscopio, processore, converter, impostazioni)
- [ ] **Smonta l'HDD in modo sicuro** prima di scollegarlo (espelli dal file manager)

## G. In laboratorio

- [ ] Scegli la calibrazione migliore: di solito ChArUco o unione, con modello `k1k2k3`, oppure `k1k2` se la
      distorsione k3 esce enorme
- [ ] Copia `CalibrationParameters.xml` (o `stereoParams.json`) dove lo legge la tua pipeline. I parametri valgono
      per l'immagine intera a piena risoluzione: se usi un crop, sposta cx e cy di conseguenza.

---

### Problemi frequenti

| sintomo | causa probabile | rimedio |
|---|---|---|
| `grab fallito ... al primo frame` | banda USB | porte USB diverse; `m` (MJPG) |
| fps misurati molto sotto 25 | banda o CPU | MJPG; chiudi altri programmi |
| "Scacchiera non trovata" sempre | argomento sbagliato, riflessi, bersaglio tagliato | controlla la tabella in A; inclina; la scacchiera deve essere intera |
| ChArUco: "riconoscimento orientamento..." | inquadrata troppo poco | inquadra quasi tutta la ChArUco, frontale, per 1 s |
| "In movimento" | mano o endoscopio non fermi | appoggia il bersaglio o l'endoscopio |
| T_x > 0 | SX/DX invertite | `s` e rifai l'acquisizione |
| RMS alto su una sola camera | quella camera è sfocata | fuoco/distanza; pulisci l'ottica |
