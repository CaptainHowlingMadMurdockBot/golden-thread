- **Fixed: blank thumbnails for 3D visualizations.** About one render in three was shot before the 3D scene had drawn,
  so the Visualizations page showed an empty grid. The renderer now asks Chrome to finish drawing first
  (`--run-all-compositor-stages-before-draw`), checks that the scene area has something in it, and tries again up to
  three times; if every try is blank it writes no thumbnail, so the page shows none and tries again later instead of
  keeping an empty picture. A thumbnail the check cannot decode here is kept. [tests: test_row_visthumb]
