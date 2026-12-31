# Run Before Ten

Use CPython 3.13 in this directory (`industry/`). All commands use the standard library. The [source register](NOTICE.md) lists the original titles, export dates, fields, links and the role of each series.

## Check the decision without any source data

```sh
python -B -m lossdesk.sap
python -B -m unittest discover
```

In the [fictional booking example](docs/sap.md), the forecast rises by 12 MW. Part of that increase was already covered. The desk needs just 4 MW more for the first quarter-hour, or 1 MWh. A later booking closes the gap. This example runs offline. It has no connection to a trading desk or SAP system.

## Rebuild the three study days locally

1. Create a private `work/` directory here. Obtain the 2026 export through 29 December from [source 1](NOTICE.md#grid-losses-used-by-the-agent) and save it unchanged as `work/2026.csv`. Leave the original encoding and line endings intact. The tools check the file against the [study fingerprints](proof/audit.json). If the publisher has revised the file, the historical reconstruction stops.
2. Run the following commands offline.

```sh
python -B prepare.py work/2026.csv
python -B -m examples.replay
python -B -m lossdesk.portable check examples/grid.csv --target delta
```

The first command builds a morning snapshot, a separate file with later measurements and a small regression example. The second scores two simple alternatives over twelve hours. The last checks the example and prints a digest of its model inputs. This example illustrates the file format. The full study uses a separate training set and 346 evaluation days.

### Forecasts and browser review

Add the authorised 2023 and 2024 exports as `work/2023.csv` and `work/2024.csv`. This check lists the missing predictions without contacting a provider.

```sh
python -B predictions.py demo
```

**The next step uses a paid or quota-limited service.** Only proceed if you have permission to send the numeric inputs to Prior Labs and its upload service. Set `TABPFN_TOKEN` through your local secret manager. Keep credentials out of the checkout. The first command requests up to five TabPFN-4 predictions, three for hourly corrections and two for changes within the hour. It reuses matching local results. A fresh prediction may differ from the study.

```sh
python -B predictions.py demo --live
python -B prepare.py work/2026.csv
python -B -m lossdesk demo
```

Open the generated `desk.html` locally. The browser review covers two days. The terminal walkthrough adds a cancellation on the third. It replays the first two [proposed routes](proof/plans.json) and uses the predictions stored locally. Keep all generated pages, tables, prediction files and plugin exports private.

**Why check the proposed route?** In the third example, the language model proposes a forecast for “What is the remaining open position for 16:00?” Even with a booking in hand, the buyer has yet to say which forecast to compare it with. The [routing test](tests/test_source.py) shows that the agent asks for that choice before calling TabPFN.

### Ask a new question

For Codex or Claude Code, [build a private plugin catalogue](packaging/before-ten/README.md). The host chooses a tool. The [local server](packaging/before-ten/scripts/server.py) checks the request and reads the prepared files. Check the host's data settings before using it.

Alternatively, after preparing the local files, `python -B -m lossdesk ask "What was the last known loss forecast error?"` uses Gemini to select a route. This optional command requires `GEMINI_API_KEY` and sends the question, day, column names and booking flag to Gemini. It can incur costs even without `--live`. The latter flag controls fresh TabPFN predictions only.

### Check your own regression table

Use a UTF-8 CSV with a header, numeric features and a numeric target. Supply at least four labelled rows with three distinct target values. Leave the target empty only on the final rows to predict. An optional integer `time_id` must increase strictly and stays out of the features.

```sh
python -B -m lossdesk.portable check work/my-table.csv --target delta
```

Replace `delta` with your target name. The check runs locally. Review whether every feature was available at prediction time. The tool cannot infer that from numbers alone. For an authorised new prediction, use `predict` in place of `check` and add `--live --approve DIGEST` with the exact digest printed by the check. This sends numeric values to Prior Labs. The grid-specific booking logic applies only to the reviewed grid exports.

## What the study measured

The model learned from 8,232 hourly examples in 2023 and 2024. The 2025 validation year selected hourly ridge regression for comparison. The 2026 evaluation covered 4,152 delivery hours on 346 eligible days through 29 December. We took the absolute error for each quarter-hour in MW, multiplied it by 0.25 hours and summed the results.

| Forecast | Total absolute error in MWh |
|---|---:|
| Published plan | 271,489.13 |
| Hourly ridge regression | 236,185.60 |
| Boosted trees | 235,025.67 |
| TabPFN-4 with morning measurements | 234,422.43 |

The difference against ridge was 1,763.17 MWh in favour of TabPFN-4. The paired 95% interval ran from −3,395.8 to +6,993.2 MWh. Either method could have the advantage. The [aggregate results](proof/scores.json) also record how often corrections made the original plan worse.

The annual run grouped all unlabelled hours in one request. It included features from later dates. We selected the demonstration days and [20 extreme mornings](examples/annual/README.md) retrospectively. Neither test establishes how a sequence of live daily requests would perform.

For a separate annual run, check the inputs with `python -B predictions.py annual`. With the same permissions and cost considerations as above, `python -B predictions.py annual --live` requests one annual prediction. Then run `python -B examples/annual/annual.py score` offline to compare it with six alternatives.

**Costs.** In a separate simulation over 104 days in 2022, the hourly ridge rule finished €34,851.53 ahead of the TabPFN-4 rule after assumed costs. The [price indices](NOTICE.md#additional-sources-used-in-separate-checks) were retrospective. They do not establish which prices a buyer could have secured. This historical cost comparison is reported for context. The annual scoring command does not reproduce it.
