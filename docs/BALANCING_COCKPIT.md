# Bilanciamento · consultazione del sistema gas

Bilanciamento è una vista di sola consultazione, anche nel layout privato precedentemente chiamato Demo. L’utente sceglie giorno gas, punto/direzione e informazioni da leggere. Non sono richiesti upload, importazioni, conferme sui diritti dei file, inserimenti di quantità o prezzi, né esportazioni. Le credenziali e le acquisizioni automatiche restano nei componenti server esistenti.

## Percorso di lettura

- **Confronto per punto**: nomina, rinomina, allocazione e flusso fisico pubblicati. Grafico e differenze descrittive vengono prima della tabella completa, raccolta in un dettaglio espandibile. Nei punti bidirezionali ingresso e uscita restano separati. Il collegamento apre lo stesso punto, direzione e giorno nella mappa esistente.
- **Pubblicazioni**: valori, date di pubblicazione e acquisizione, revisioni e qualità. Identificativi tecnici e versioni rimangono consultabili nella stessa tabella. Una sola versione non genera una revisione; un’acquisizione invariata non diventa una nuova pubblicazione. Archivi portabili e pubblicazioni Jarvis già disponibili conservano provenienza, hash e limiti di validazione.
- **Eventi**: soltanto eventi documentati associati a infrastrutture verificate. L’assenza di eventi nella copia consultata non prova l’assenza di interruzioni.
- **Bilancio e fonti**: componenti giornalieri, copertura e Source Health esistente, senza un secondo motore qualità.
- **Prezzi e interventi GME**, se configurato: dati acquisiti automaticamente dal worker GME esistente, entro quote e TTL. La finestra segue il giorno selezionato; non richiede un secondo intervallo o una valorizzazione manuale. Credenziali, isolamento di sessione e vincoli sull’uso AI restano invariati.

La progressione Nomina → Rinomina → Allocazione → Riconciliazione → Settlement è una spiegazione espandibile della disponibilità dei dati, non una lista di attività da completare. Le vecchie selezioni di sessione e gli intenti settlement aprono la consultazione del sistema; non riaprono moduli operativi. Gli Stress Test restano nella pagina esistente **Simulazione rischi**, con punto e giorno conservati nel collegamento dalla mappa.

## Perimetro e significato dei dati

La prima apertura usa l’ultimo giorno con flusso fisico utilizzabile nella finestra locale; una data scelta viene conservata. I conteggi indicano le direzioni del catalogo verificato con dati e con tutti e quattro gli indicatori confrontabili, non l’intero mercato italiano. Cache storica, osservazioni parziali e dati da aggiornare restano riconoscibili. L’assenza di una misura rimane N/D, mai zero.

I confronti richiedono stesso punto/direzione, GWh/d, fonte identificabile e periodo esattamente coincidente con il giorno gas 06:00–06:00 Europe/Rome. Il calendario comune conserva i giorni da 23 e 25 ore. Non si sommano dati commerciali e fisici o direzioni diverse; le differenze R−N, A−R e F−A sono descrittive, non calcoli di settlement.

Nessun adattatore attuale attesta un saldo ufficiale Snam. **Estimated System Position — I.G.O.R.** appare soltanto con immissioni e prelievi SRG compatibili per report, giorno, fase, pubblicazione e unità: è il residuo del perimetro dichiarato, non il SAS ufficiale o il DS di uno shipper. Input mancanti, conflitti, perimetri diversi o unità non verificabili rendono la posizione **Non calcolabile**. Dati pubblici aggregati non alimentano posizioni individuali.

I motori `portfolio_day`, settlement, rettifiche, riconciliazione, vintage e linepack sono conservati. I registri già presenti non vengono cancellati o promossi a dati pubblici; la pagina non offre un percorso di importazione o calcolo individuale. Le misure fisiche di linepack e le stime da revisioni restano distinte.

## Prestazioni e verifiche

Nessun nuovo fetch, job, database o dipendenza. Il cockpit riusa `source_context`, Store e dataset normalizzato condiviso; le viste eventi/fonti e GME vengono elaborate solo quando selezionate. Limiti di caricamento e gestione delle revisioni restano quelli esistenti. Il cambio di vista non avvia acquisizioni ENTSOG aggiuntive.

I test della pagina coprono navigazione privata e Workbench, stato legacy, assenza di moduli/upload/calcoli manuali, giorno e punto persistenti, GME automatico e isolamento dei registri. I test dei modelli mantengono duplicati, revisioni, direzioni, unità, DST, dati mancanti/zero e distinzione sistema/shipper. Sono previste la suite completa e i controlli di accettazione del repository. La verifica locale nel browser usa la cache pubblica storica inclusa, a larghezza desktop e 390 px, senza overflow orizzontale della pagina; non certifica la disponibilità live dei provider autenticati.
