# Twenty extreme mornings in the 2026 annual batch

TabPFN-4 beat hourly ridge regression on **11 of 20 days**. Across 960 quarter-hours its total absolute error was **18,946.08 MWh**, compared with 19,207.98 MWh for ridge and 21,634.53 MWh for the unchanged plan. On the largest morning miss, the model's corrections pointed in the wrong direction in **47 of 48 quarters**.

This is a retrospective subset of one annual prediction covering 4,152 hours. We selected the ten largest positive and ten most negative morning errors among 346 eligible days. The ranking uses the mean of the last four consecutive quarter-hour errors available strictly before 09:45 German local time, with earlier dates first on ties. The result cannot establish an advantage on new days or savings from trading.

## Score your own annual prediction

Use CPython 3.13 from `industry/`. Place the authorised [grid-loss exports](../../NOTICE.md) for 2023, 2024 and 2026 through 29 December in `work/2023.csv`, `work/2024.csv` and `work/2026.csv`. Both modes need `proof/audit.json` and a local annual prediction in `proof/2026-full.json`. The prediction file is excluded from the download.

For a new prediction, follow the project setup instructions for `python -B predictions.py annual --live`. This separate step sends data to the model provider and may incur charges. Once the file exists, run the following offline.

```sh
python -B examples/annual/annual.py score
```

`score` checks the archive fingerprints, input features, labels, hour order and model version. It refits the local alternatives and computes fresh results, which may differ from the figures above. Hourly corrections are rounded to 0.1 MW. Each absolute quarter-hour error contributes its magnitude times 0.25 hours.

## Verify the archived study

Only if you already have the original prediction and `proof/scores.json`, use the stricter offline check.

```sh
python -B examples/annual/annual.py verify
```

`verify` also checks the archived file fingerprints, all seven annual totals and the reported subset results. Both modes print only study aggregates.
