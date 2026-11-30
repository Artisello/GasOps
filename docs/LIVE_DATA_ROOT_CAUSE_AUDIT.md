# I.G.O.R. · Audit dell’acquisizione operativa

## 1. Sintesi

Audit del giorno gas **28 novembre 2026**, con acquisizioni in ora italiana il 30 novembre. Base `main` `9cac92f626ad9675810b7e55acbc943ad691d011`. Codice verificato `cb11415ef8670cf33c226750bd7e8a50caa0dd76` sul branch `hardening/live-data-root-cause`.

Il ciclo completa le richieste dovute per tutte le 16 direzioni anche quando si lascia la Panoramica. Il registro riprende dai checkpoint dopo un arresto. La diagnostica include 128 serie ENTSOG attese e dieci serie principali anche a cache vuota. L’ultimo export locale contiene 5/9 componenti disponibili, 0/9 qualificate e 15/16 risposte di interruzione con copertura verificata. Il test live di Piombino ha restituito HTTP 404.

## 2. Evidenze riprodotte

- I tre allegati concordano sul giorno gas e sulla fotografia `845747fd48e94f39592eb434f0c74184b6831ab8ac44d3bf48a8470e4747eb28` delle 02:38:47 CET. Il JSON e il Markdown del bollettino riportano lo stesso ID di proiezione.
- I 42 record diagnostici dell’allegato sono dieci serie principali, 4 direzioni per sette indicatori e 4 serie di avvisi. Le quattro direzioni sono ingresso e uscita di Melendugno e Tarvisio. L’export precedente da 122 righe è citato nella richiesta. Il relativo file e il database di produzione erano indisponibili, quindi la differenza esatta del suo perimetro resta da verificare.
- L’allegato mostra 7/9 componenti disponibili e 0/9 qualificate. Importazioni 2/6, esportazioni 2/5, prelievi SRG 7/14, avvisi ENTSOG 4/16, revisioni 0/48 e confronti nomine/rinomine 0/32. L’ultima copia IIP contiene 26 record con finestra 30 novembre–7 dicembre e lascia indeterminato il totale degli eventi attivi per il giorno richiesto.
- Nei due checkout locali precedenti, SQLite aveva rispettivamente tre righe e zero righe in `source_cache`. Nessuna delle due copie aveva la tabella delle edizioni ENTSOG. Sono state aperte in sola lettura. Il contatore delle copie precedenti dell’export ha un perimetro più stretto del contenuto dell’intero database.
- Sul codice base, l’avvio UI a cache vuota esponeva i dati mancanti. Con le copie ENTSOG della prova reale, la stessa pagina mostrava i prelievi SRG 3/3 da verificare. Il replay controllato ha riprodotto il ciclo fermo a quattro direzioni dopo una sola partenza e la variazione da 10 a 121 righe diagnostiche tra cache vuota e popolata.

## 3. Cause confermate

| Problema | Causa ed evidenza |
| --- | --- |
| Tranche ferme | `schedule()` passava al worker quattro interruzioni e terminava al completamento. La tranche successiva dipendeva dal rerun della pagina. Il test senza renderer ha riprodotto 4/16. |
| Ritardi tra fonti | I recuperi mensili e secondari precedevano tutte le richieste operative nello stesso worker. Il giorno selezionato poteva inoltre impedire di pianificare mensili, secondarie e rinnovo IIP. |
| Perdita di osservazioni a cache calda | La pagina HTTP sostituiva immediatamente la chiave raw. Una pagina successiva fallita lasciava una sequenza incompleta. La lettura selezionava finestre attraverso le date richieste e la recenza globale. Una finestra recente con lacune poteva oscurare una copia precedente. |
| Denominatore variabile | Le serie della mappa erano create raggruppando le sole righe ricevute. I punti assenti non avevano una serie diagnostica. |
| AGSI+ | Il journal applicava `flow_review` alla rilevazione di ricezione dei tre campi. Il test con valori 688, 103,76 e 584,3 riproduce uno scostamento Decimal di −0,06 GWh/d e conserva la classificazione di discrepanza. La tolleranza resta 0,015 GWh/d. La griglia 0,1 / 0,01 osservata è un’ipotesi di precisione, da confermare con GIE. |
| ENTSOG | Il catalogo live conferma 16/16 identità. I 16 endpoint punto restituiscono righe in kWh/d con conteggi `meta.total` discordanti da `meta.count`. Sono presenti Physical Flow e Allocation provvisori su 16 punti, Renomination su 12 e nessuna Nomination nella prima pagina dei 16 punti. Per Tarvisio ingresso, la richiesta Nomination separata ha risposto 404. Physical Flow separato ha fornito 1 riga su 2 dichiarate. La pagina a offset 6 ha fornito 3 righe su 6 dichiarate. Il significato del totale variabile e l’esaustività della paginazione restano da verificare con ENTSOG. |
| SRG | La risposta dal 15 al 28 novembre contiene 42 valori sui 42 slot giorno/settore richiesti. Tutti i 14 giorni restano in revisione. L’aggregazione mantiene i tre settori e i controlli di cronologia e pubblicazione indipendenti dalla presenza dei valori. |
| Terna | L’export aveva `profile_not_authorized`. La verifica locale ha trovato il profilo pubblico effettivo e credenziali Terna assenti. La presenza di un profilo e l’esito di OAuth sono controlli distinti. |
| SARIMAX | Su `main` locale entrambe le stime L-BFGS sul prefisso del test non convergevano. Il test conservava 14 previsioni finali e zero punti di backtest. Powell sul medesimo prefisso e sulla stessa specifica ha convergito in 16 iterazioni. |

La revisione delle PR #283–296 ha confrontato i rispettivi commit finali. #283 e #285 hanno esito associato fallito nei run 649 e 651. Gli altri dodici commit finali hanno esito positivo, incluso #296 nel run 679. La cronologia rilevante comprende GME progressivo e isolato (#283, #287, #290, #294–296), conferme, retry, edizioni ENTSOG (#284–285, #293), recupero mensile e secondario (#286, #289), protezione AGSI/ALSI e gate Terna (#288, #292), e verifica a coppie degli export (#291). I risultati CI descrivono quei commit. La prova dei provider è documentata separatamente. [Pull request GasOps](https://github.com/Artisello/GasOps/pulls?q=is%3Apr+is%3Amerged)

## 4. File modificati

- Orchestrazione e avvio: `app.py`, `operational_acquisition.py`, `event_recovery.py`, `italian_network_page.py`, `public_data.py`, `terna_recovery_page.py`.
- SQLite e validazione: `store.py`, `gas_data.py`, `italian_network.py`, `italian_network_sources.py`, `entsog.py`, `operational_sources.py`.
- Qualità, UI ed export: `source_health.py`, `source_health_page.py`, `system_status.py`, `system_status_page.py`, `operational_reporting.py`, `morning_briefing.py`.
- Calibrazione numerica: `econometrics.py`. Regressioni mirate: `test_operational_acquisition.py`, `test_event_recovery.py`, `test_data_1_3_recovery.py`.

## 5. Soluzioni

- L’executor esistente usa corsie per ENTSOG, GIE, mensili e secondarie. Per ENTSOG si elaborano prima i dati recenti, poi gli avvisi dovuti e infine il backfill. Ogni richiesta acquisita aggiorna il suo checkpoint. Una visita storica mantiene il recupero corrente. Il perimetro del ciclo interrotto viene riletto anche all’apertura di un’altra pagina.
- Deduplicazione per percorso SQLite risolto nel processo Streamlit. Checkpoint con stato, finestra, tentativi, esiti e durata. Il blocco per quota ENTSOG/GIE conserva `Retry-After` e la sua scadenza in SQLite. I retry distinguono timeout, limiti, errore di accesso, schema e pubblicazione vuota.
- Le pagine verificate si salvano in una transazione SQLite. Le nuove risposte parziali con una copia già presente hanno chiavi di revisione separate. I campi mancanti da una risposta incompleta conservano l’ultima evidenza valida con timestamp originario. L’indisponibilità esplicita nella stessa cella sostituisce il valore precedente. AGSI+ e ALSI conservano una copia precedente quando una risposta più recente omette giorni.
- Le letture usano indici e quote per punto e sorgente. Rimangono i tetti complessivi di 96 estrazioni e 8 MB per la cache generale, più la lettura ALSI nazionale già separata. Il filtro prende in considerazione un numero limitato di edizioni sovrapposte.
- Ogni direzione verificata espone sette indicatori e gli avvisi con ID stabili. Quattro indicatori giornalieri hanno una finestra di 14 gas day. Capacità e avvisi sono controllati sul giorno selezionato. La copertura degli avvisi è copertura della risposta. Il campo `published` conta le date di pubblicazione documentate. La qualifica è separata dai confronti numerici D−1, che richiedono stessa unità, stesso punto/direzione e stessa durata del giorno gas. Le esclusioni e l’inapplicabilità di `flowStatus` restano visibili nei dettagli.
- Il JSON della fotografia e il bollettino conservano lo stato del ciclo al momento della cattura. L’export CSV serializza la diagnostica strutturata. Il recupero Terna del profilo `private_demo` richiede un bind loopback. Il percorso OIDC del Workbench continua a usare le verifiche esistenti.
- SARIMAX aggiunge un solo tentativo Powell quando i tentativi precedenti falliscono. Stessa specifica, stesso prefisso di addestramento, limite di 80 iterazioni e controllo di convergenza, parametri e log-verosimiglianza finiti.

## 6. Verifiche

- Suite completa con Python 3.12.11: **2.074 passati, 1 saltato** perché una rotta demo è assente nel Workbench. `pip check` positivo. Valutazione assistente offline 35/35. Readiness 8/8. Release acceptance offline **PASS**, vincolata al commit applicativo.
- P4 eseguito su 730 osservazioni JRC 2020–2021 dalla serie pubblica revisionata. P6 sintetico **PASS**. I report specificano il proprio perimetro. Il P4 misura un backtest retrospettivo e lascia aperta la validazione point-in-time.
- Arresto effettivo di un processo di prova dopo 4 richieste simulate. SQLite riaperto in un nuovo processo, 12 richieste residue e 16 checkpoint finali. Test di contesa, stesso worker per sessioni concorrenti, ripresa su data storica, DST, cache dopo HTTP 429, pagine parziali, risposta vuota e gate privato.
- Nel browser locale con cache pubblica: avvio a freddo e a caldo, selezione del 27 novembre e ritorno al 28, apertura del bollettino, download delle evidenze e navigazione verso Rete e forniture. Il wrapper di verifica disabilitava le chiamate ai provider.
- Audit a coppie P7 riuscito per allegato, replay base, replay corretto e nuova fotografia. Le priorità dell’allegato provengono dal blocco già incorporato nel suo JSON. I nuovi JSON e il Markdown condividono ID, giorno gas e istante di cattura.

## 7. Confronto sul giorno gas 28 novembre

| Misura | Allegato 02:38 CET | Replay `main` 03:20 CET | Replay corretto 03:20 CET | Export locale 04:00 CET |
| --- | ---: | ---: | ---: | ---: |
| Righe diagnostiche | 42 | 121 | 138 | 138 |
| Direzioni di rete rappresentate | 4 | 16 | 16 | 16 |
| Importazioni coperte | 2/6 | 6/6 | 6/6 | 6/6 |
| Copertura avvisi ENTSOG | 4/16 | 15/16 | 15/16 | 15/16 |
| Bilancio disponibile | 7/9 | 5/9 | 5/9 | 5/9 |
| Bilancio qualificato | 0/9 | 0/9 | 0/9 | 0/9 |
| Revisioni confrontabili | 0/48 | 0/48 | 0/48 | 0/48 |

I due replay leggono la stessa copia SQLite ENTSOG. La colonna dell’allegato usa lo snapshot originale e include GIE. L’export locale usa inoltre una seconda acquisizione di Tarvisio e le cinque fonti pubbliche aggiuntive. Il passaggio da 7 a 5 componenti riflette il diverso insieme di input disponibile. Le richieste di prova ENTSOG sono registrate nel report fonti. Le chiamate dirette del probe non sono tentativi del journal del worker.

La seconda edizione live di Tarvisio è stata acquisita alle 03:35:55 CET. La copia precedente, inclusi timestamp e payload, è rimasta presente. La nuova edizione è leggibile come parziale e il flusso è ancora provvisorio. I metadati discordanti impediscono il confronto tra edizioni qualificate. Il test di regressione con due copie complete verifica la persistenza e la riconciliazione dei casi idonei.

## 8. Prestazioni

| Misura locale | Prima | Dopo |
| --- | ---: | ---: |
| Proiezione a cache vuota, P50 / P95 | 8,37 / 30,41 ms | 14,25 / 28,61 ms |
| Proiezione a cache calda, P50 / P95 | 187,25 / 232,17 ms | 56,71 / 59,48 ms |
| Proiezione dopo riapertura DB, P50 / P95 | 174,58 / 187,93 ms | 56,52 / 63,72 ms |
| Rendering lato server a caldo, P50 / P95 | 741,46 / 779,29 ms | 314,68 / 342,62 ms |
| Prima renderizzazione lato server, import inclusi | 1.639,33 ms | 1.022,19 ms |
| SELECT per proiezione a caldo | 116 | 134 |
| SQLite a cache fredda / calda | 73.728 / 458.752 byte | 73.728 / 458.752 byte |
| RSS di picco dei processi di replay | 132.907.008 byte | 131.465.216 byte |

Nove proiezioni per condizione. Cinque rendering AppTest a caldo per codice, successivi alla singola prima renderizzazione. P95 lineare su campioni piccoli. SQLite riaperto senza cancellare i file. Il tempo di rendering riguarda il server locale. La pittura browser e il carico produttivo restano fuori dalla misura. Le letture aggiuntive coprono copie parziali e backup. Nel microbenchmark isolato da 40.000 chiavi, l’indice BINARY già presente riduce la mediana da 2,983 a 0,079 ms rispetto a `substr`.

Prima prova ENTSOG con 34 richieste in 62,82 secondi, attese di cortesia incluse. Recuperi pubblici successivi in secondi: Eurostat 0,68, ARERA 0,54, ACER 0,27, ERA5 0,40, previsione Open-Meteo 0,13. Le 16 direzioni richiedono ora un solo avvio del ciclo. Le prove non hanno misurato una distribuzione di latenze provider.

## 9. Punti aperti

- Piombino ha restituito HTTP 404 nella richiesta per il giorno selezionato. Gorizia ha risposto e rientra nelle 15 copie coperte. La prova mantiene separati gli avvisi positivi, la copertura della risposta e il totale degli eventi attivi.
- L’aggregato SRG di produzione ENTSOG ha risposto con **1/1 osservazione provvisoria** e paginazione non verificata per il 28 novembre. L’identità è presente nel catalogo live. Il perimetro resta SRG e la produzione nazionale resta N/D.
- Il linepack fisico richiede misure energetiche ai due estremi dello stesso giorno gas. L’audit non ha ottenuto il file nativo Jarvis con unità, perimetro e cronologia sufficienti a chiudere questo controllo. Restano disponibili le viste documentali esistenti.
- Le prove di concorrenza e ripresa riguardano un singolo processo Streamlit per database. La concorrenza fra più repliche e la persistenza dopo redeploy restano in attesa di un ambiente verificabile.
- Streamlit registra un avviso preesistente sul valore iniziale e lo stato del selettore giorno gas. Il cambio di giorno e il ritorno al giorno gas concluso sono riusciti nella prova browser.

## 10. Limiti delle fonti e dei modelli

- ENTSOG indica di limitare finestre, indicatori e banda di richieste e di usare backoff. Il risultato della continuazione a Tarvisio richiede chiarimenti sul significato del totale variabile prima di promuovere la versione. `flowStatus` ha un ambito specifico. Flussi e allocazioni provvisori conservano tale stato. [Manuale API ENTSOG](https://transparency.entsog.eu/api/archiveDirectories/8/api-manual/ENTSOG_TP_API_UserManual_v3.0.pdf) · [Manuale di pubblicazione](https://www.entsog.eu/sites/default/files/2021-07/ENTSOG%20-%20TP%20User%20Manual_v_4.5.pdf)
- GIE richiede chiave personale. L’accesso alla documentazione tecnica IIP richiede registrazione. Il contratto di interrogazione storica IIP resta da verificare. Le copie prospettiche con stato attivo valgono per il proprio periodo. AGSI+ e ALSI nell’allegato coprono 13/14 giorni. Il send-out stimato resta tale. I payload originali GIE non erano disponibili localmente e la causa della differenza di precisione resta aperta. [Documentazione GIE AGSI/ALSI](https://www.gie.eu/transparency-platform/GIE_API_documentation_v007.pdf) · [Accesso API IIP](https://iip.gie.eu/account)
- Terna richiede OAuth 2.0. Generazione termica e carico hanno servizi e granularità distinti. Il controllo DST del gas day usa gli slot orari per la generazione e i quartorari per il carico. MSD1 è nel servizio di mercato e ha autorizzazione propria. In questa esecuzione mancavano le credenziali per verificare token o singoli servizi. [Access token Terna](https://developer.terna.it/docs/read/Access_Token) · [Actual Generation](https://developer.terna.it/docs/read/apis_catalog/generation/Actual_Generation) · [Total Load](https://developer.terna.it/docs/read/apis_catalog/load/Total_Load) · [Offerte accettate MSD](https://developer.terna.it/docs/read/apis_catalog/market/Accepted_Offers)
- Snam indica in Jarvis dati giornalieri, bilanci e GAS STOCK. I fogli operativi riportano anche stime e consuntivi con basi diverse. MASE pubblica la produzione concessoria nazionale in Sm³ con granularità mensile. Per il bilancio giornaliero servono copertura, periodo, energia e provenienza verificati. [Catalogo Snam](https://www.snam.it/it/i-nostri-business/trasporto/informazioni-commerciali.html) · [Jarvis pubblico](https://jarvis.snam.it/public-data?lang=it) · [Produzione UNMIG](https://unmig.mase.gov.it/ricerca-e-coltivazione-di-idrocarburi/produzione-nazionale-di-idrocarburi/)
- GME distingue IGI per prodotto e parametri di sbilanciamento per giorno gas, tra cui `WeightedAveragePrice`, `MaxPurchaseSRGPrice` e `MinSaleSRGPrice`. Autenticazione, quote, segmenti, copertura D−1, mancanze e revisioni empiriche restano da verificare per l’utenza autorizzata. Le condizioni limitano l’uso alla finalità informativa privata e prevedono all’art. 6 bis autorizzazione scritta per raccolta sistematica e analisi automatizzata nell’ambito della riserva. L’audit non ha trovato una configurazione GME locale utilizzabile. [Manuale tecnico GME](https://gme.mercatoelettrico.org/Portals/0/Documents/it-IT/20251015Manuale_tecnico_API.pdf) · [Condizioni GME](https://www.mercatoelettrico.org/Portals/0/Documents/it-IT/20261013CONDIZIONI_GENERALI_API.pdf)
- Monte Carlo, Student-t, bootstrap congiunto, EVT, walk-forward, VaR/ES, Kupiec, Christoffersen, EWMA e GARCH sono **non valutabili empiricamente su GME in questa esecuzione**. Occorrono serie autorizzate, prodotto e unità stabili, prezzi datati per l’origine della previsione, finestre cronologiche e campioni adeguati. Le variazioni IGI misurano rischio di prezzo e hanno perimetro diverso dal costo effettivo di un portafoglio. Il report quantitativo consegna soltanto metadati e stati.

## 11. Configurazione locale

Per l’esecuzione privata con accesso locale, impostare `GASOPS_PROFILE=private_demo` e avviare Streamlit su loopback. Il Workbench con esposizione controllata continua ad applicare OIDC e la lista di soggetti autorizzati.

```sh
GASOPS_PROFILE=private_demo GASOPS_STATE_DIR=/percorso/locale/persistente \
  python -m streamlit run app.py --server.address 127.0.0.1
```

Le credenziali dei provider vanno mantenute nei Secrets già autorizzati sul server. Per GIE usare la chiave canonica `GASOPS_GIE_API_KEY` o l’alias esistente. Per Terna servono `GASOPS_TERNA_CLIENT_ID` e `GASOPS_TERNA_CLIENT_SECRET`. Per GME usare la sezione `[gme]` esistente e verificare l’autorizzazione allo specifico trattamento prima di acquisizioni sistematiche o analisi. L’audit ha utilizzato il profilo pubblico con soli dati keyless. La prova locale del gate ha verificato che il bind su tutte le interfacce lo lasci chiuso per `private_demo`.

## 12. Deployment ed evidenze

- Per persistenza tra release, usare una directory SQLite montata e sottoposta a backup con `GASOPS_STATE_DIR`. Eseguire la verifica di backup/ripristino su copia prima della promozione. Streamlit Community Cloud dichiara il filesystem locale privo di garanzia di persistenza. Se si mantiene quel tipo di hosting, visualizzare la copertura a cache fredda dopo reboot e accettare il recupero per checkpoint quando il file è disponibile. [Persistenza su Streamlit Community Cloud](https://docs.streamlit.io/develop/concepts/connections/connecting-to-data)
- Il ciclo lavora mentre il processo applicativo è attivo. La prova locale documenta il recupero all’avvio successivo con lo stesso file. La cadenza effettiva dipende dalla disponibilità dell’hosting e dalle finestre dei provider.
- Verificare sul deployment previsto la configurazione autorizzata, il percorso SQLite, l’isolamento delle sessioni, l’esito delle fonti riservate e la ripresa su un disco persistente. Le prove offline e live locali coprono il branch in consegna.
- La cartella locale `GasOps-audit-2026-11-30` contiene i quattro export, i due status del replay, `source-audit.json`, `quantitative-validation.json`, `performance.json`, il test di riavvio e le evidenze P4, P6 e di release. Gli script di replay richiedono una copia SQLite pubblica separata. I tre allegati originali sono identificati dai rispettivi SHA-256. Il materiale consegnato contiene soltanto proiezioni pubbliche e diagnostica.
