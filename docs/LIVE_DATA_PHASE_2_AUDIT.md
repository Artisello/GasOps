# I.G.O.R. — Phase 2: Live Data Reliability & Operational Validation

## Stato: parziale, non accettazione operativa

Baseline GitHub: main `abaa2370aab946f8ca827ba0add2e20886adeda0`, merge PR #297. Il branch `hardening/live-data-root-cause` non contiene commit ancora da integrare. L'audit precedente resta il riferimento per le prove locali; i 2.074 test passati e il benchmark precedente non sono risultati di questa fase.

L'ambiente di questa revisione accede ai file GitHub ma non dispone del checkout locale, del database, della cartella GasOps-audit-2026-11-30 o della rete diretta ai provider. Il repository è pubblico. Nessuna credenziale, prezzo riservato o payload autenticato viene salvato qui. Nessuna API live è stata chiamata in questa revisione.

## P0 Terna — diagnosi da codice

`terna_forward.acquire` conserva la diagnostica per ciascun servizio mentre interroga Load Forecast e Wind Production Forecast con sessionType MSD1. Tuttavia, se una risposta è utilizzabile e l'altra fallisce, restituisce soltanto batch e note; il recupero automatico non riceve la diagnostica strutturata di successo parziale. Un HTTP 403 o 429 può così essere ridotto a un esito partial senza codice, perdendo il cooldown di sei ore previsto dal planner.

Correzione proposta: parametro keyword-only opzionale per trasmettere la diagnostica già sanitizzata; recupero automatico conserva l'esito per servizio nella sessione e riutilizza il codice HTTP esistente nel planner. Nessuna modifica alle richieste, ai valori, alla validazione DST, alla qualificazione o al contratto di ritorno (batch, notes). Non introduce persistenza di payload riservati.

Test deterministici aggiunti: successo parziale con 403/429 sul secondo servizio, mantenimento dei dati validi, distinzione degli esiti e cooldown anche in refresh forzato; compatibilità della firma per chiamanti precedenti. Test non eseguiti nell'ambiente della revisione; attendono la CI del commit e l'esecuzione locale. Non dichiarare PASS prima di aver osservato gli esiti.

## Configurazione e verifica privata Terna

Il recupero automatico ammette private_demo soltanto con bind loopback, oppure Workbench con identità autorizzata. I percorsi manuali di alcune pagine leggono invece le credenziali server in base alla configurazione: non assumere che il gate automatico protegga tutti i percorsi. Non configurare credenziali Terna o GME nella demo pubblica; l'audit trasversale dei gate resta P0 prima di qualsiasi deployment remoto.

Configurare nel file .env locale (ignorato da Git), con permessi restrittivi, senza sovrascrivere configurazioni già esistenti:

```dotenv
GASOPS_PROFILE=private_demo
GASOPS_TERNA_CLIENT_ID=<id-autorizzato>
GASOPS_TERNA_CLIENT_SECRET=<secret-autorizzato>
GASOPS_STATE_DIR=/percorso/locale/persistente
```

Le chiavi possono anche essere configurate in .streamlit/secrets.toml locale. Non inserirle in GitHub Actions o in file di audit. Ruotare le credenziali eventualmente esposte. Avviare dalla root del checkout privato:

```sh
python -m streamlit run app.py --server.address 127.0.0.1
```

Usare la diagnostica già esistente nella vista Terna per verificare separatamente OAuth, Actual Generation, Total Load, Load Forecast e Wind Production Forecast. MSD1 è il filtro della sessione nelle due previsioni, non un test di autorizzazione di ogni altro endpoint di mercato. HTTP 200 non prova automaticamente copertura completa: il probe esistente verifica almeno un aggregato valido; controllare separatamente tutti gli slot, metriche, zone, date e DST. Fermarsi in caso di rifiuto OAuth o quota raggiunta, rispettando le condizioni del provider. Conservare solo diagnostica consentita.

## Stato degli altri P0/P1

| Perimetro | Stato di questa revisione |
| --- | --- |
| ENTSOG metadati e paginazione | Non riprodotto live; non modificata la semantica dei conteggi. |
| Piombino | HTTP 404 nel precedente audit; non equivale a zero eventi. Non ripetuto. |
| GIE AGSI/ALSI/IIP | Non testato; tolleranza 0,015 invariata; accesso e metodologia da verificare. |
| Terna | Difetto del recupero parziale identificato da codice; fix proposto, OAuth e servizi non verificati live. |
| GME | Accesso e autorizzazione allo specifico trattamento non verificati; nessuna acquisizione. |
| Persistenza | Istruzioni già in docs/PERSISTENT_STATE.md; nessun test redeploy/restore reale in questa revisione. |
| Produzione e linepack | Nessuna nuova evidenza; non promossi dati provvisori o proxy. |
| AI e sicurezza | Nessun cambiamento alle regole di grounding; verificare tutti i percorsi autenticati e di esportazione prima del deployment. |
| Rischio quantitativo | Roadmap RISK.6–10 sospesa; nessuna validazione empirica dichiarata. |

Non sono stati prodotti export live, benchmark prima/dopo, system status o briefing nuovi: senza stesso giorno gas e input verificati non sarebbero evidenze confrontabili.

## Prossime verifiche necessarie

1. Eseguire i test di regressione e la suite completa sul branch, pip check, assistant evaluation, readiness e release acceptance; registrare SHA e risultati effettivi.
2. Verificare in locale i cinque servizi Terna autorizzati con richieste limitate e senza payload nei log. Controllare completezza per metrica e giorno gas.
3. Audit dei gate manuali Terna e delle altre fonti riservate, isolamento UI, export e provider AI.
4. Riprodurre le incongruenze ENTSOG con parametri e metadati originali; consultare il supporto quando il contratto resta ambiguo. Non alterare soglie o interpretare 404 come assenza.
5. Validare GIE e GME nel perimetro consentito; validare persistenza su volume reale, confronti omogenei ed empirica dei modelli esistenti.

Definition of Done non raggiunta.

## P0 successivo — autorizzazione interattiva Terna

Base: `4b48829e49a1c59ba7abf94eea2694f0879313bc`, merge PR #298; il workflow 46347129320 sul precedente head è concluso con success.

Dalla revisione dei chiamanti di `terna_power.credentials` emerge che l'acquisizione automatica aveva un gate sul profilo/bind, mentre la pagina consuntivi e probe, la pagina MSD1, la pagina capacità/IMCEI, Connessioni, il refresh manuale e il briefing/assistente potevano leggere le credenziali server senza lo stesso gate. I due lettori CLI (monitoring e terna_history) sono distinti dai percorsi interattivi.

La correzione introduce `access.terna_session_allowed()` e `terna_power.session_credentials()`. Tutti e sette i percorsi interattivi individuati usano il lettore protetto. L'accesso è negato prima della lettura dei valori per public_demo, test, profili sconosciuti e private_demo senza bind loopback o conferma esplicita di rete/hosting privati. private_workbench continua a richiedere l'identità OIDC autorizzata. I percorsi CLI esplicitamente autorizzati conservano il lettore server preesistente. Nessun cambiamento a GIE, GME, parsing Terna o acquisizioni pubbliche.

Aggiunti 13 casi deterministici per matrice profilo/bind/identità, separazione CLI e fallback senza Secrets, e mancata lettura dei Secrets in pubblico. Aggiornata la regressione del gate automatico. I test attendono esecuzione CI; non si tratta di una prova end-to-end delle sessioni sul deployment. Non certifica la protezione del filesystem, il reverse proxy, gli export, il trasferimento ai provider AI o l'intero perimetro GME. Non configurare credenziali nella demo pubblica.

### Evidenze dell'archivio locale fornito

Lo ZIP GasOps-audit-2026-11-30 è stato ispezionato localmente senza pubblicarne i contenuti. Verificati 17/17 hash rispetto a SHA256SUMS (integrità, non autenticità). La release acceptance offline riguarda il commit cb11415ef8670cf33c226750bd7e8a50caa0dd76: 2.074 passati, 1 saltato, assistente 35/35, readiness 8/8; nessuna certificazione operativa. Il report restart documenta 4 checkpoint prima dell'interruzione e 12 richieste alla ripresa per 16 checkpoint finali, su trasporto di test. Lo status del giorno gas 28 novembre conserva 5/9 componenti disponibili nella fotografia delle 04:00 CET. La validazione quantitativa riporta zero osservazioni GME autorizzate esaminate e vintage point-in-time non verificato.

Lo ZIP non contiene un checkout eseguibile o il database originale. Il runtime di revisione non risolve GitHub dalla shell e non dispone di Streamlit; nessun test locale completo o nuovo probe live è stato eseguito. Non copiare le credenziali nell'audit o nella CI.

### Requisito operatore: demo privata condivisa senza login

L'operatore richiede che gli utenti della demo privata possano consultare Terna senza registrazione o autenticazione individuale nell'applicazione. Si mantiene il profilo esistente `private_demo` e si introduce `GASOPS_PRIVATE_NETWORK_CONFIRMED=1` per l'hosting remoto effettivamente privato. Questa è una dichiarazione esplicita di configurazione server, non un meccanismo che rende privata una rete o un URL. La protezione deve essere assicurata a monte (rete interna, VPN, accesso di rete ristretto o equivalente), con assenza di accesso pubblico diretto. Un URL semplicemente non pubblicizzato non è privato.

```dotenv
GASOPS_PROFILE=private_demo
GASOPS_PRIVATE_NETWORK_CONFIRMED=1
GASOPS_TERNA_CLIENT_ID=<id-autorizzato>
GASOPS_TERNA_CLIENT_SECRET=<secret-autorizzato>
```

Il server gestisce OAuth; nessun login o password Terna richiesti ai visitatori della demo. Il profilo public_demo non riceve accesso nemmeno con il flag attivo. Il profilo private_workbench conserva il gate OIDC. Il bind loopback continua a funzionare senza flag. Aggiunti nove casi di test sulla modalità condivisa e sull'assenza di chiamate di login. Verifica CI e reale isolamento dell'hosting ancora necessari; non è stata modificata la configurazione del deployment né verificata l'autorizzazione contrattuale alla condivisione dei dati.

## P0 — verifica unica Terna a cinque servizi

Base: merge PR #299 d7721193c94abac62343de8ee7025d40a3f2e833. La precedente CI era ancora in corso al controllo. Il nuovo probe esplicito riutilizza un solo token per Actual Generation, Total Load e i due endpoint MSD1; interrompe le richieste successive su 401/429 e distingue 403 per servizio. Controlla copertura per le cinque categorie di generazione, il carico nazionale e le due previsioni con slot/zone validati dal parser, su un singolo giorno gas (D-2 consuntivi, giorno corrente previsioni). Non sostituisce la verifica osservata a 14 giorni. Esporta esclusivamente metadati, stato e copertura, non prezzi, valori energetici, token o payload. La UI condivide cooldown fra probe singolo e multiplo nella sessione, non fra processi o sessioni. Nessun login individuale aggiunto. Sette casi deterministici aggiunti; CI non ancora verificata. La risoluzione DNS di api.terna.it non riesce nel runtime di revisione, quindi nessuna chiamata live è stata effettuata e non è attestata la validità delle credenziali. Il deployment privato deve eseguire il probe e verificare termini/entitlement.

## P0 — live timestamp validation evidence (30 novembre 2026)

Il report privato di acceptance delle 10:20 CET conferma OAuth acquisito, HTTP 200 Actual Generation con 0/14 giorni termici, HTTP 200 Total Load con 14/14 giorni dal 15 al 28 novembre. Il messaggio UI non distingue offset incompatibile e granularità. La documentazione Actual Generation continua a descrivere serie orarie in GWh; non si assume automaticamente granularità 15 minuti né si modifica un offset. La correzione mantiene il contratto fail-closed e aggiunge contatori di motivi statici (timezone_label, timestamp_format, offset_format, invalid_datetime, rome_offset_mismatch, interval_alignment), senza record o valori energetici, ai report diagnostici. Il confronto ENTSOG sospende Pearson quando il refresh fallisce o i metadati sono discordanti; una cache valida da sola non equivale a errore. Nessuna modifica alla paginazione ENTSOG. Nove casi deterministici aggiunti. CI e nuovo report live necessari per la causa specifica; nessuna chiamata autenticata eseguita in sviluppo. Resta in vigore la modalità privata senza login individuale.

## P0 — Actual Generation: supporto rigoroso a granularità 15/60 minuti

I due nuovi report live delle 10:28 CET del 30 novembre confermano HTTP 200 Actual Generation e soli scarti interval_alignment: 720 nel probe e 5.400 nella finestra a 14 giorni (risposta su 15 date di calendario). Total Load resta 14/14. Il portale dati ufficiale https://dati.terna.it/en/generation descrive la produzione netta quartoraria; il catalogo https://developer.terna.it/docs/read/apis_catalog/generation/Actual_Generation parla ancora di dati orari e identifica il campo actual_generation_GWh. Il pattern dei conteggi è coerente con cinque categorie quartorarie ma non certifica da solo i valori energetici.

Il parser accetta solo timestamp validi sulla griglia a 15 minuti e riconosce la cadenza oraria storica quando non sono presenti timestamp suborari nella finestra. Se compare evidenza quartoraria, tutta la finestra richiede la copertura quartoraria; non si promuovono giorni sparsi a orari. GWh per intervallo sommati direttamente secondo il campo documentato; nessun fattore 0,25 per la generazione (resta invece per Total Load espresso in MW). Conservati offset Europe/Rome, intervalli DST 92/96/100 e 23/24/25, controlli conflitti e assenze. Estesa la compatibilità a probe, acceptance e archivio esistente senza cambiare schema. Una serie con soli timestamp orari indistinguibile da una serie quartoraria cui mancano tutti gli slot suborari resta un limite dell'inferenza; verificare la semantica dei valori con Terna o confronto indipendente prima dell'uso quantitativo. Nessuna certificazione operativa né prova live dopo la patch. Otto casi deterministici aggiunti. Wind Forecast (403 intermittente), Load Forecast e paginazione ENTSOG ancora aperti. Nessun dato grezzo o credenziale pubblicati.

## P0 — Terna API Manager, fase 1

PR #302 integrata, CI conclusa con successo. I report operatore delle 10:34 CET confermano copertura dei consuntivi: generazione termica e fabbisogno 14/14, cinque categorie generazione 5/5 sul giorno gas 28 novembre; acceptance 3,47 s. Semantica quantitativa indipendente non ancora validata. Load Forecast 403, Wind Forecast HTTP 200 con schema/copertura non validabile.

Il gestore condiviso nel processo è automatico nei profili privati, senza login aggiuntivi. Tutti gli scambi attraverso il trasporto comune sono serializzati, con distanza minima 1,1 s fra partenze e budget prudenziale di 270 tentativi (OAuth inclusa, errori inclusi) su finestra mobile di 24 ore; 30 richieste di margine rispetto al limite Bronze riferito dall'operatore. HTTP 429 sospende il processo per almeno 60 s rispettando Retry-After valido; HTTP 401 invalida il token corrispondente; recente rifiuto OAuth sospende ulteriori tentativi senza inventare un nuovo HTTP. Un solo token in RAM per credenziale corrente con scadenza anticipata di 15 s, nessun token persistito. Probe OAuth esplicito richiede nuova autenticazione salvo cooldown; nessuna modifica a vincoli di copertura, parser o accesso privato. Contatore UI indicato come locale e stimato. CLI separato richiede GASOPS_TERNA_MANAGER_ENABLED=1 o profilo privato; i processi distinti non condividono questo budget. Nessuna promessa di quota globale effettiva: riavvii azzerano contatore e cache, altre applicazioni o repliche non sono conteggiate. La fase successiva deve introdurre persistenza condivisa e cache dei soli aggregati validati, con timestamp originari e isolamento credenziale. Sei nuovi test deterministici, CI e live da verificare. Nessuna credenziale reale utilizzata o pubblicata.

## P0 — Terna API Manager, fase 2: registro persistente e cache osservati

Il gestore privato usa ora `terna-quota.sqlite3` nella `GASOPS_STATE_DIR` (default `.gasops`), con lock host-local POSIX separato. Le prenotazioni sono committate prima del trasporto e conteggiano OAuth, errori e interruzioni. Il cooldown 429 e la distanza minima 1,1 s dopo la risposta sono persistiti; un registro non accessibile sospende nuove richieste. Budget di 270 tentativi in 24 ore mobili; non viene dichiarata la quota ufficiale residua. Più processi devono usare lo stesso volume locale e lo stesso file di lock. Non è un coordinatore multi-host, non protegge da collector non gestiti e la perdita del volume azzera la storia. Il token resta solo in RAM. Nessun dato grezzo o segreto nel registro.

La cache RAM dei consuntivi condivide solo finestre esatte, per chiave derivata dalle credenziali, fra recupero automatico e assistente dei profili privati. TTL 10 minuti, massimo otto finestre, copia difensiva, aggregati completi con griglie DST verificate e diagnostiche HTTP 200; le risposte parziali non sono inserite. Conserva acquisizione originaria, non registra una nuova risposta HTTP su un riuso. Verifiche esplicite e refresh forzato restano live (rispettando il budget). Nessuna cache condivisa per forecast non ancora qualificati. Il cache store non persiste dopo riavvio: si conserva il budget, non il payload. Nessuna modifica al parsing, alle soglie di qualità o alla politica senza login individuale.

Sette regressioni deterministiche aggiunte per persistenza, prenotazione interrotta, concorrenza, cooldown, storage non disponibile, isolamento e riuso cache. La CI e la persistenza effettiva del volume Streamlit devono essere verificate; il runtime di sviluppo non ha effettuato chiamate Terna. Non usare dati autenticati in artefatti pubblici.

## P0 — MSD1: schema e copertura delle previsioni

PR #304 integrata con CI conclusa con successo, PR #305 integrata (CI ancora in corso al controllo). La documentazione Terna Load Forecast e Wind Production Forecast indica per entrambi l'array forecast_load e il campo load_MW; per l'eolico pubblicazione e prevision_date, per il carico offset esplicito. Non assumiamo alias non documentati. Nuova evidenza aggregata e redatta: forma envelope/array, conteggi dei campi documentati mancanti, motivi di scarto, istogramma dei minuti ammessi, conflitti, slot validi per le sette zone per giorno gas. Nessun record, quantità o chiave arbitraria del provider nel JSON. Preservato HTTP 200 quando il parsing fallisce, separando trasporto da validazione. Non si promuove una serie quartoraria sparsa a oraria se si osservano intervalli suborari con quantità non valide. Nessuna modifica ai consuntivi, nessuna imputazione di zone o intervalli, nessun bypass di 403. Sei casi di regressione aggiunti; CI e nuova evidenza live necessari. I 403 intermittenti non sono spiegati dal solo schema. La deduzione della cadenza rimane limitata ai timestamp riconosciuti; non si certificano né semantica temporale né previsioni future prima della verifica reale.

## P0 — MSD1: conservazione dell'ultimo tentativo e distinzione trasporto/validazione

PR #306 integrata con CI conclusa con successo. Nessun nuovo report live disponibile dopo la modifica del parser. Il recupero manuale nella pagina Previsioni elettriche conserva ora i record diagnostici in sessione, anche quando entrambe le richieste falliscono, mantenendo l'archivio precedente. L'export igor-terna-msd1-diagnostics.json contiene intervallo gas, sessione MSD1, timestamp di verifica, esito HTTP, codici motivo, businessID quando disponibile e contatori redatti della PR #306. La diagnostica è mostrata soltanto con credenziali autorizzate disponibili. Il probe distingue HTTP 200 con risposta non validabile (JSON/schema/dimensione) dall'assenza di una risposta; un token non valido non autorizza chiamate ai servizi. Non sono aggiunte richieste, modifiche al parser o workaround per 403. Cinque nuovi casi di test, CI e validazione live ancora da effettuare. Persistenza del report solo nella sessione, non nel database; nessuna certificazione operativa.

## P0 — ENTSOG: integrità della paginazione e qualificazione SRG

Baseline PR #307 integrata, CI ancora in corso al controllo. Il precedente audit live documentava pagine con totale variabile e conteggi discordanti, senza prova della semantica del totale. Non è stato ricevuto un nuovo export live in questo passaggio. Per i punti mappati, il controllo ora distingue conteggi mancanti, totale variabile, record identici ripetuti, pagina corta con totale discordante, totale non raggiunto e refresh fallito. Le impronte dei record sono calcolate sul JSON canonico; l'ordine della pagina non può nascondere la ripetizione. Il manifest conserva solo conteggi aggregati e hash della pagina, non nuovi payload. Il raggiungimento del totale dichiarato arresta le richieste anche quando duplicati impediscono la qualificazione. I limiti di tre pagine e la separazione fra cache valida e review rimangono invariati. Nessun recupero speculativo con offset non documentato, nessuna promozione delle revisioni parziali.

Per gli aggregati SRG, metadati mancanti, record identici e totale discordante impediscono la qualificazione pur conservando i valori documentari disponibili. I conteggi booleani, frazionari o incompatibili con il limite vengono rifiutati. I flag sono propagati alla verifica delle fonti e alla cronologia SRG; non sono alterate le unità, il calendario gas o le soglie. Nove nuovi casi di regressione; CI e nuova verifica live ancora necessarie. La causa lato provider di meta.total discordante, la disponibilità delle nomination e il 404 Piombino rimangono aperti. Il controllo dei duplicati riguarda record JSON identici e non dimostra l'assenza di altre revisioni non pubblicate.

## P0 — ENTSOG: recupero mirato dei programmi pubblicati

PR #308 integrata con CI conclusa con successo. Nessun nuovo report live allegato. Il desk Interconnessioni gas offre una verifica esplicita sul punto/direzione confermato e sull'ultimo giorno gas selezionato. Due richieste indipendenti (Nomination e Renomination), un solo giorno concluso, limit 200 e offset 0; nessun retry su HTTP 404, che resta errore e non assenza certificata. Una risposta 404 non impedisce la verifica dell'altro indicatore. HTTP 401/403/429 o Retry-After rinviano le richieste successive. Cache separata per punto/giorno/indicatore, TTL 12 ore, limitazione UI per sessione; la verifica non è automatica e non modifica il worker. Il parser canonico conserva revisioni, unità, direzione e intervallo; metadati discordanti mantengono lo stato parziale. Valore zero distinto da assenza e conflitto. L'export igor-entsog-programmes-recovery.json contiene pubblicazioni e provenienza, non combina copie separate per qualificare scostamenti o sbilanciamenti; il confronto operativo esistente resta invariato. Il recupero non promette di ricostruire il programma originario e non abilita automaticamente dati alla Panoramica. Sette casi deterministici, CI e verifica live da effettuare. Restano aperti disponibilità nomination lato provider, semantica dei totali e Piombino 404.

## P0 — Piombino: confronto controllato dell'endpoint interruzioni

PR #309 integrata, CI in corso al primo controllo. Il catalogo conservato associa Piombino a IT-TSO-0001LNG-00069entry e Ravenna a IT-TSO-0001LNG-00082entry. Snam conferma il terminale Italis LNG a Piombino (https://www.snam.it/it/noi-snam/chi-siamo/le-nostre-infrastrutture/i-terminali-di-rigassificazione/piombino.html); la conferma geografica non dimostra l'effettiva disponibilità del servizio interruzioni ENTSOG. L'apertura diretta dell'endpoint pubblico nel runtime di revisione non ha restituito una risposta utilizzabile; nessun nuovo esito HTTP live attestato. Il recupero automatico esistente alterna finestra esatta e due giorni dopo 404 con cooldown di sei ore; resta invariato.

La verifica esplicita nella pagina Interconnessioni gas, solo quando è selezionato Piombino, richiede un catalogo fresco e identità esatte, poi Physical Flow Piombino, interruptions Piombino e interruptions Ravenna nello stesso giorno gas. Al massimo quattro richieste senza retry; le richieste diagnostiche di flusso e interruzioni hanno cache separata dalle serie operative. Rispetta embargo ENTSOG persistente e interrompe la sequenza su 401/403/429 o Retry-After. Report con esiti, timestamp, conteggi e copertura, senza sostituire i dati operativi o qualificare l'assenza di eventi. Il parser interruzioni rifiuta envelope/metadati/record malformati e segnala record identici ripetuti come risposta parziale. Nove casi deterministici aggiunti. Il confronto non dimostra la causa del 404 lato provider, né che tutti gli eventi siano pubblicati. CI e prova live ancora necessarie.

## P0 — Terna quantity quarantine

Operator report 01d3d8937a, gas day 28 Nov: total five generation categories 2472.24 GWh vs load 775.235 GWh. API catalog describes hourly production (https://developer.terna.it/docs/read/apis_catalog), actual_generation_GWh field (https://developer.terna.it/docs/read/apis_catalog/generation/Actual_Generation), while public portal describes quarter-hourly production (https://dati.terna.it/generazione). Factor 1/4 is a hypothesis, NOT a validated conversion. Preserve original acquisition and temporal coverage; exclude quarter-hour generation from assistant, daily chart/export quantities, analytical catalog, forecast covariates, historical training joins, KPI and new history batches. Existing archives remain readable/exportable; their quarter-hour generation is not used in those consumers. Load and hourly observations remain usable under existing controls. Acceptance and five-service probe now separately report pending quantity days, no factor applied. No live verification or independent numeric reference yet; request provider confirmation and matching day/boundary export before enabling. No new API calls. CI pending.

## P0.9 — Common D−2 live briefing anchor

PR #313 merged after synchronization with current main; its combined workflow was still in progress at the initial check. Panoramica used calendar D−2 but the assistant and morning projection used the latest closed gas day. A common Rome calendar helper fixes the anchor once at launch. Live overview can freeze and share the D−2 projection with the assistant and morning report under the existing five-minute reuse, policy identity and exact consecutive-day checks; explicit latest-closed overview remains supported. Older or future days are not eligible for this daily briefing reuse. Full briefings select SRG, GIE inventory and observed Terna evidence for the same gas day, preserving monthly Eurostat/ARERA references, independently dated ACER quotes, IIP request windows and forward forecasts. Missing daily observations do not become values from another day in the AI context. The operational snapshot may still document previous-period observations with their original date and non-comparability, as before. The AI receives the explicit operational day; the selected analytical series retains its own period. No change to source qualifications or gas day boundaries; no extra inference calls. Existing acquisition windows are retained. Nine additional regression cases; integration CI and deployment evidence pending.

## P0.10 — Local GME briefing retrieval

PR #317 merged, head CI successful. Existing assistant briefing sidecar used only previously acquired session cache, explaining missing IGI and remuneration price even when GME was configured. A fresh essential briefing in the authorized private deployment now attempts the two existing headline datasets for the report's exact gas day, reusing the 31-day bounded windows, TTL, client quota checks, single shared worker and account token. At most two dataset submissions per launch (not two HTTP requests); stop on acquisition error. UI waits at most 15 seconds for submitted jobs; a pending job remains in existing market refresh state, rather than issuing duplicates. New automatic path requires configured GME, private network/access policy and network permission. Historical report views do not acquire. The sidecar has its own explicit observation cutoff, separate from the already frozen public gas snapshot, because a newly acquired market quote cannot be dated earlier. No changes to Run, exports, external AI inputs, GME license constraints or public-report evidence. Morning overview's existing opt-in cache-only readout is unchanged. Five additional deterministic regression cases; integration CI and deployment evidence pending. No new dependencies. Actual provider availability, entitlement and remaining quotas not verified.

## P0.11 — National production vintage and physical-boundary review

PR #318 merged with passing head CI. On 30 November 2026 the official UNMIG landing page (https://unmig.mase.gov.it/ricerca-e-coltivazione-di-idrocarburi/produzione-nazionale-di-idrocarburi/) declared data through 31 August, updated 27 October; direct CSV retrieval failed and cached PDF text and rendered edition disagreed. The rendered page of https://unmig.mase.gov.it/wp-content/uploads/dati/produzione/produzione-2026.pdf explicitly showed data through 31 March, updated 13 July 2026. Only the nine visually verified national, onshore and offshore monthly values from that edition were transcribed (Sm3), not later zero placeholders. January and February were revised; the older February edition remains accessible as a distinct source ID for historical ingestion. The active series uses the March edition without duplicate months (126 rows). This does not claim that the archive is current through August. The existing physical-source review now displays an independently dated monthly national reference before the selected gas day and the daily SRG candidate separately, retaining the original units. A clean candidate is only ready for a perimeter check, not qualified national production. Imported linepack stock rows do not prove physical opening/closing stocks at 06:00 Europe/Rome; the two exact boundary values and physical delta remain null. No conversion by assumed calorific value, monthly allocation, operational residual, promotion to physical balance, private data export or extra API requests. Five new regression cases; integration CI pending. Remaining blockers: verify the current native CSV, confirm complete SRG perimeter and actual boundary-stock publication or obtain authorized evidence. No live ENTSOG or Jarvis acquisition performed for this change.

## P0.12 — Terna quantity reference comparison

PR #319 merged with passing head CI. On 30 November, the official API catalog (https://developer.terna.it/docs/read/apis_catalog/generation/Actual_Generation) used actual_generation_GWh and an hourly example; the data portal (https://dati.terna.it/generazione) described quarter-hourly national net generation including self-consumption. Neither resolved the API field's quantity basis or category mapping for the live quarter-hour rows. The earlier report's five-source sum 2472.24 versus load 775.235 GWh was a plausibility anomaly, not a balance identity or proof of a factor. 2472.24 × 0.25 = 618.06 GWh, a hypothesis only. An attempted public Energy-Charts date-window API retrieval was inaccessible in the research environment. No matching numeric reference acquired. The Terna Download Center (https://dati.terna.it/download-center) supports public export; the operator must normalize an independently obtained comparable series into CSV (interval_start,metric,value,unit). Exact timezone-aware 15-minute interval grid, five matching categories, 2–14 gas days, no duplicate/missing values; MW means interval-average power, MWh/GWh interval energy. Compare each day/category independently with hypotheses 1 and 0.25, exploratory fixed tolerance max(0.1 GWh, 1% reference); require a unique common factor and discriminating evidence every day. Tolerance is an engineering choice, not Terna-certified. No native export parser or automatic provenance authentication; scope, autoconsumption and timestamp basis explicitly confirmed by operator. Local session-only comparison under existing Terna credentials, diagnostic export excludes numerical rows, contains hash, coverage and conclusion. No factor applied, no automatic qualification, no additional API calls. Quarter-hour generation remains quarantined in all operational consumers. CI and real reference test pending. To enable any correction, obtain provider confirmation and independently check matching full grids and revisions, then implement versioned conversion with explicit archive migration. Thirteen new regression cases.
