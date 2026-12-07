# LIBERO Studio design

The reference is the Mosaico homepage, particularly its navigation, SDK examples and terminal. Its stylesheet defines Manrope for interface text, JetBrains Mono for code, a near-black canvas, muted zinc labels, translucent white borders and a multicolor technical palette. The dashboard uses the homepage wordmark and two locally served Manrope weights. [Mosaico homepage](https://mosaico.dev/)

## Workspace

Keep the selected recording at the center of the workflow. On wide screens the recording library occupies a narrow left column. Search controls and matching recordings stay together so researchers can switch demonstrations while keeping the playback layout stable. At 900 px and below, the library becomes a disclosure above the recording and starts closed.

Use the task in natural language as the replay console heading. Keep source details in the metadata disclosure. Give the orbitable 3D scene the largest surface. Dock the scene and wrist cameras in a vertical rail on its right, including on narrow screens. Place a shared time cursor, sample steps and playback button immediately beneath the footage. Keep selectable movement intervals inside the same console. The two telemetry plots follow in reading order, with raw metadata in a final disclosure.

## Visual system

| Role | Treatment |
| --- | --- |
| Canvas and surfaces | Use the site background #0c0c0c and foreground #fafafa. Use #141414 for consoles, #303034 for boundaries and #a1a1aa for supporting text. |
| Typography | Use Manrope 700 for titles and 400 for controls and prose. Use a local monospace stack for predicates, source facts, seconds, intervals and vectors. |
| Emphasis | White filled controls mark search and playback. Cyan #3bc8d0 identifies the active interval, focus and timeline. Yellow #eae95a identifies measured speed. |
| Signals | Cyan, orange, purple and yellow come from the site's lighter technical palette. Every series also has a named axis or indexed value. |
| Media | Keep camera aspect ratios intact. Give each view its own caption below the image. Keep telemetry outside the footage. |
| Spacing | Use compact 6–12 px gaps within controls, 14–18 px panel insets and larger breaks between playback and telemetry. |

## Interaction

Preserve keyboard search with Enter, native list selection, arrow-key sample scrubbing and visible focus. An interval constrains the shared transport and highlights the corresponding region in both plots. Full episode restores the complete range. Show camera preparation in its caption. Keep connection errors, empty searches and unavailable previews visible where the researcher can act on them.

## LIBERO library

Browse by suite, task and demonstration. Suite availability comes from the Mosaico archive and the official LIBERO task map. Keep long instructions readable and show one selected demo with previous and next controls. Place event selection beneath browsing and explain the measured condition next to it. Name the moving object and show the exact replay time in each result.

## Search and Groups

Search opens on a working example. Keep the preset tabs visible immediately above the applied question. Preserve the recording scope when switching presets. Show the measured suite counts on the result list so a presenter can move between suites without editing a query. Keep the recording title, suite and exact bounds together. Batch selection exposes checkboxes only while the user is choosing clips.

In the evidence panel, pair the two recorded cameras with plots using the same time axis. Show stills until the user presses Play moment. During playback, both cameras and the plot cursors follow source time. Label the sample time, units, highlighted interval and matching sample count. On a narrow screen, use a horizontally scrollable preset strip and give the selected interval a direct route back to the results.

Groups starts with the saved clips that still need a decision. Keep and exclude advance the review queue. Restoring an excluded clip returns it to review. Display how many clips an export includes before downloading. Use the warm accent for review decisions and mint for search and replay. The shared loading circle takes focus while a native query or stream read is in progress.
