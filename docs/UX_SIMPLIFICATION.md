# UX simplification (P3.8)

Five everyday routes are shown first: overview, assistant, market, network/supply, balancing. Existing specialist routes (ledger, risk, documents, operational KPIs, connections where enabled) remain real page links inside "Altri strumenti"; the group opens for the active specialist route. New unassigned routes remain discoverable. No route, function, permission or direct URL is removed.

The live overview presents its existing KPI section before the map, with one render per rerun. The assistant retains its default chat, local report mode and analyst mode; the existing briefing action stays visible, and example buttons and command help share one popover. Existing widget keys and launch policies remain unchanged. Relevant source evidence is not repeated in agent details; the complete original payload remains in technical trace and JSON export. Warnings, stale/partial labels and review controls remain visible.

Source health defaults to seven useful columns and offers an explicit technical-details checkbox to reveal the previous full table. All original diagnostic fields remain in the full export regardless of filter or checkbox. No underlying validation, data acquisition or calculations are changed.

Two new focused regression tests and updated navigation coverage verify discoverability and unchanged underlying diagnostic rows/exports. Existing assistant interaction tests still exercise the same widget keys. Browser/mobile visual verification and full CI are required; this change does not claim fewer Streamlit computations simply because controls are collapsed.
