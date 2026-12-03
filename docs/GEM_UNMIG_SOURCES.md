# GEM offshore e produzione UNMIG

## GEM: estratto geografico offline

Fonte: [Global Gas Infrastructure Tracker, Global Energy Monitor](https://globalenergymonitor.org/projects/global-gas-infrastructure-tracker/download-data/).
Licenza [CC BY 4.0](https://globalenergymonitor.org/creative-commons-license): attribuzione, collegamento alla fonte/licenza e modifiche conservati nel GeoJSON, nella scheda e nella legenda.

Le geometrie provengono dal [repository ufficiale GEM](https://github.com/GlobalEnergyMonitor/goit-ggit-pipeline-routes/tree/7c8c40496950bdb05e9a7c8625452f1d6fb713c7), commit `7c8c40496950bdb05e9a7c8625452f1d6fb713c7` del 19/11/2026. Questa è la versione delle **route**, non una dichiarazione di equivalenza all'intera release GGIT di ottobre 2026. Nessun dato di una mappa provvisoria o di un distributore terzo.

| Asset verificato il 03/12/2026 | Esito |
| --- | --- |
| [Greenstream](https://www.gem.wiki/Greenstream_Pipeline), `P0439` | Tracciato marino disponibile; stato `Operating` nella fonte e nella scheda GEM. |
| [TAP](https://www.gem.wiki/Trans-Adriatic_Gas_Pipeline), `P0724` | Solo la feature `location=underwater` della main line, `operating` nella scheda GEM. Tratti terrestri ed espansione proposta esclusi. La fonte marca la geometria marina come approssimativa. |
| [Transmed](https://www.gem.wiki/Trans-Mediterranean_Gas_Pipeline) | Verificato, ma non importato. Il file `P6649` esaminato ha tre vertici ed è marcato `underground`, senza una classificazione marina verificabile nel file; gli altri segmenti esaminati sono terrestri. Non ricostruiamo la traversata da estremi, immagini o collegamenti SciGRID. Serve un estratto GEM con tratto marino identificabile senza ambiguità. |

`data/italian-network/offshore-gem.geojson` contiene due geometrie approssimative WGS84. Accuratezza metrica non dichiarata: non sono tracciati certificati o rilievi. Il 19/11 indica il commit, non una data di rilevamento. Lo stato GEM è un criterio documentale di inclusione, non disponibilità attuale o telemetria. Nessuna capacità, pressione, lunghezza calcolata, flusso o binding ENTSOG aggiunto.

Riproduzione offline, con i due file originali del commit indicato:

```sh
python -m scripts.build_gem_offshore /percorso/file-gem --retrieved-at DATA_ORIGINALE_ACQUISIZIONE
```

L'ETL verifica gli SHA-256 dei file originali, seleziona il tratto marino TAP, arrotonda a cinque decimali e deduplica linee identiche anche inverse rispetto a SciGRID e tra asset. Non interpola, non completa parti mancanti e non sposta gli approdi. SciGRID è già ritagliato sul perimetro italiano; nessuna sua geometria viene sostituita. Il supplemento mantiene la selezione, i filtri e la scheda esistenti, con un tratto ciano e legenda terra/mare nella stessa mappa PyDeck. Le vecchie directory asset senza supplemento restano compatibili. Nessuna chiamata cartografica a runtime.

## MASE–UNMIG: serie mensile nativa

Fonte e licenza: [produzione nazionale di idrocarburi](https://unmig.mase.gov.it/ricerca-e-coltivazione-di-idrocarburi/produzione-nazionale-di-idrocarburi/), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
CSV ufficiale verificato: [produzione-2026.csv](https://unmig.mase.gov.it/wp-content/uploads/dati/produzione/produzione-2026.csv), copertura 2004–agosto 2026, pubblicazione 27/10/2026. L'indice pubblicato, non l'ultimo valore non nullo, determina la copertura.

Il parser riusa `mase_archive.py`: schema esplicito, solo `Minerale=Gas`, aggregazione delle concessioni `Ub=Terra` / `Ub=Mare`, totale nazionale calcolato come somma. Non importa olio, gasolina o GPL. Unità `Sm3`, mesi civili, estremi di periodo `[primo giorno, primo giorno successivo)`, `gas_day=null`. Nessuna conversione energetica, ripartizione giornaliera o interpolazione. Zeri nei mesi pubblicati restano zeri; colonne successive alla data dichiarata sono escluse. Duplicati, valori mancanti/negativi, totali di concessione discordanti, schemi cambiati e incongruenze indice/CSV invalidano l'intero aggiornamento.

Il worker mensile esistente acquisisce al massimo indice HTML (250 KB) e CSV (2 MB; file attuale circa 502 KB), una richiesta per file, timeout limitati, TTL 24 ore. Nessun download nella pagina o al cambio filtro. Si riusano `public_data.retrieve`, `Store.source_cache`, il journal e il backoff di `monthly_recovery`; nessun database, tabella, servizio, pagina o dipendenza aggiuntivo. Recupero errori dopo un'ora, attese più lunghe per rifiuti/quota e rispetto di `Retry-After`, con l'ultima copia valida conservata.

Date di pubblicazione (solo data, nessun orario inventato), acquisizione UTC, cutoff, URI, licenza e digest del CSV restano distinti. Si mantengono le ultime edizioni nella cache con letture limitate; cambi di valore sono mostrati con valore precedente, nuovo, unità e fonte. Una semplice rilettura uguale non crea revisioni. Le edizioni storiche già incluse restano disponibili. La vista Produzione e il contesto MASE dell'Assistente leggono la stessa proiezione validata dalla cache, senza chiamate HTTP. Lo storico annuale/regionale dei report resta attribuito separatamente dalla serie mensile nativa; i dati mensili non alimentano il saldo energetico giornaliero né il settlement.

Limiti: file e indice sono URL modificabili dal produttore; uno schema o una copertura non verificabili attivano il fallback, non un parser euristico. Le revisioni antecedenti alla prima acquisizione sono ricostruibili solo per le edizioni già archiviate; nessuna storia artificiale. La completezza delle concessioni dipende dalla pubblicazione UNMIG. La disponibilità degli aggiornamenti dipende dal provider e dal worker dell'app in esecuzione. ENTSOG/GIE e le loro acquisizioni non sono modificati.
