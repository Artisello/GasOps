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
