# UX simplification (P3.8)

Five everyday routes are shown first: overview, assistant, market, network/supply, balancing. Existing specialist routes (ledger, risk, documents, operational KPIs, connections where enabled) remain real page links inside "Altri strumenti"; the group opens for the active specialist route. New unassigned routes remain discoverable. No route, function, permission or direct URL is removed.

The live overview presents its existing KPI section before the map, with one render per rerun. The assistant retains its default chat, local report mode and analyst mode; the existing briefing action stays visible, and example buttons and command help share one popover. Existing widget keys and launch policies remain unchanged. Relevant source evidence is not repeated in agent details; the complete original payload remains in technical trace and JSON export. Warnings, stale/partial labels and review controls remain visible.

Source health defaults to seven useful columns and offers an explicit technical-details checkbox to reveal the previous full table. All original diagnostic fields remain in the full export regardless of filter or checkbox. No underlying validation, data acquisition or calculations are changed.

Two new focused regression tests and updated navigation coverage verify discoverability and unchanged underlying diagnostic rows/exports. Existing assistant interaction tests still exercise the same widget keys. Browser/mobile visual verification and full CI are required; this change does not claim fewer Streamlit computations simply because controls are collapsed.

## Panoramica: consultazione immediata

La prima vista mantiene KPI, mappa e dati del punto. Il selettore Infrastruttura è diretto e utilizzabile da tastiera; la mappa completa si apre sotto la mappa, conservando punto, direzione e giorno. I prezzi GME già acquisiti compaiono accanto alla mappa, prima dei dettagli del punto, senza duplicare la chiamata al componente o cambiare il worker automatico.

«Da sapere» riusa le segnalazioni raggruppate e mostra evidenze, anziché istruzioni da eseguire. Le segnalazioni analitiche ripetute e la qualità dettagliata sono in Dettagli operativi; bilancio, esportazioni, cronologie e fonti restano consultabili. Guida, versioni, accuratezza e licenze cartografiche sono raccolte in «Guida e fonti della mappa». Nel Workbench le analisi aggiuntive sono chiuse per impostazione iniziale e non caricano il contesto mercato finché non viene scelto.

I controlli −1/+1 giorno mantengono il calendario gas e i limiti esistenti. «Ultimo dato» apre l’ultimo giorno osservato; è disabilitato se non ci sono osservazioni o se quel giorno è già visualizzato. Non sostituisce le date richieste e non nasconde i dati mancanti. Nessuna nuova fonte, dipendenza, mappa o acquisizione automatica è aggiunta da queste modifiche.
