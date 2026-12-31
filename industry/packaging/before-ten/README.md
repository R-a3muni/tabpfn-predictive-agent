# Before Ten for Codex and Claude Code

The plugin helps a buyer compare a published loss forecast or an updated estimate with a simulated booking. Both hosts use the same local calculator. The plugin cannot send orders or write to a production system.

## Prepare a private catalogue

The source package contains no grid records or daily prediction files. To use the grid example, first follow the source and access instructions in the repository's `industry/NOTICE.md`. The plugin needs a local copy of the reviewed export and five local TabPFN-4 responses. Keep the catalogue, generated files and host caches private. A host may send prompts and tool results, including the rows returned by **read_grid**, to its model. Only use a host authorised for that data.

Run the preparation commands from the source directory `industry/` with CPython 3.13. Place the original exports for 2023, 2024 and 2026 under `work/YYYY.csv`. The 2026 export ends on 29 December. The first command requests predictions from Prior Labs and can incur charges. Use it only with explicit permission for those inputs and destinations and a protected credential. Skip it if you already have the five matching responses.

```sh
python -B predictions.py demo --live
python -B prepare.py work/2026.csv
```

The following checks and export run locally. Use a new directory directly under `work/` for each export.

```sh
python -B -m unittest -v tests.test_package
python -I -S -B export_plugins.py work/catalogue
python -I -S -B tests/verify_hosts.py work/catalogue
```

The exporter checks the complete local snapshot and the input descriptors and response fields for each run. It excludes the original archives and the file with later measurements. The verifier checks the catalogue inventory and prints its digest. These checks cannot authenticate the publisher or prove who produced a prediction. Tests that need the local files are marked as skipped if preparation is incomplete.

## Install in one host

Replace `/absolute/path/to/catalogue` with the full path of the private directory just verified. Run the two commands for your chosen host. Registration and installation change that host's profile. For Claude Code, run both in the project where the plugin should be available.

| Host | Register | Install |
|---|---|---|
| Codex | `codex plugin marketplace add "/absolute/path/to/catalogue" --json` | `codex plugin add before-ten@bt-local --json` |
| Claude Code | `claude plugin marketplace add "/absolute/path/to/catalogue" --scope local --json` | `claude plugin install before-ten@bt-local --scope local --json` |

Open a new session and select the Before Ten skill. In Claude Code, use `/before-ten:before-ten`. Try the question below with a simulated flat booking.

> Using the published loss plan, how much is still open at 16:00 on 22 December 2026 if 228 MW was covered in all four quarters as of 09:45?

Replace “published loss plan” with “updated estimate”. The agent reads the plan from your local table for the first question. For the second, it adds the local model's estimate of the forecast error to the plan. It subtracts your booking once in each case. With no reference, the agent should ask which forecast you mean. Both answers use German local time.

Use one flat MW amount per question. If a number written in MW differs from the book, the tool stops. Put multiple values in typed profiles instead. Ask for the published value and the expected error separately. An explicit reference to the original plan without a clear error comparison can block a proposed `delta` call. These checks cover a limited set of German and English expressions. The host must preserve the question and verify the booking.

Use **read_grid** before **review_grid**. A supplied revision needs both its issue time and the time it became available to the reviewer. Set the book time explicitly. A two-minute age limit is a simulation assumption. The historical error range cannot establish the probability of a particular outcome.

**compare_profiles** compares a loss curve with the electricity already booked. Provide average MW for equal intervals, a delivery start and timestamps with UTC offsets. In a synthetic example, a flat 40 MW plan against bookings of 30, 50, 30 and 50 MW in four consecutive quarters balances over the hour but leaves 10 MWh of gross differences. The tool uses no model. The exported plugin includes a simulated exchange with portfolio software in `docs/sap.md`.

## Cite the comparison basis

For any gap against a booking, copy a short exact reference phrase from the question into `basis_quote`. For example, “How much is open against the published plan at 16:00?” supplies `published plan` for `plan_gap`. “What remains against your updated estimate at 16:00?” supplies `updated estimate` for `position`. If the wording does not identify a supported reference, ask the user to specify one. The tool recognises a limited set of English and German phrases. The host must pass the question unchanged.

## Two revisions of the same hour

For **review_grid** set `metric=position`, `basis=updated`, `basis_quote="Published revision"` and `revision_request=fact`. Include the book and date above. Supply this simulated `versions` array with the question "Published revision only at 16:00, minus my coverage."

```json
[
  {"update_MW":205,"update_at":"09:42","received_at":"09:43","revision_evidence":"verified"},
  {"update_MW":305,"update_at":"09:44","received_at":"09:46","revision_evidence":"verified"}
]
```

At 09:45 the gap is −23 MWh. At 09:46 it is +77 MWh. Neither calculation requires a prediction. A single revision may instead use the same fields at the top level. Only an explicit `revision_request=estimate` can use the model when all supplied revisions are pending. With an original plan, revisions are irrelevant. Updated profiles in **compare_profiles** also require `revision_evidence` and `received_at`. Missing, unknown, denied or conflicting evidence blocks the requested update. These attestations come from the caller. A real adapter must enforce access before sending anything to a host.

## Check another table offline

Use **review_table** with rows you may share. The following example is entirely synthetic. To keep a file off the host, use the local command below instead of pasting rows.

```json
{
  "target": "delta",
  "rows": [
    {"time_id": 1, "plan": 10, "delta": 4},
    {"time_id": 2, "plan": 20, "delta": -2},
    {"time_id": 3, "plan": 30, "delta": 1},
    {"time_id": 4, "plan": 40, "delta": 4},
    {"time_id": 5, "plan": 50, "delta": null}
  ]
}
```

The check reports four labelled rows, one query, the feature `plan` and a digest. It does not open a data file, request predictions or return the original rows. Use at most 1,000 rows and keep the full request under 1 MiB. Use 1–100 numeric features, at least four labelled rows with three distinct target values, then rows with null targets. Optional `time_id` values must increase strictly and are excluded from the features. The check cannot establish when a feature became known.

To check a local UTF-8 CSV, leave those target cells empty and run `python -B -m lossdesk.portable check path.csv --target delta`. Review the columns and the timing of the values. Prediction is a separate CLI action. It requires explicit authorisation and the digest from the local check. A digest identifies the data and settings. It cannot grant consent.

## Run locally

Use CPython 3.13 on PATH. No additional libraries are required. The MCP entry is `scripts/server.py` and the synchronous PreToolUse check is `scripts/hook.py`. Review the hook before enabling it. Core checks also run with hooks disabled.

The installed plugin replays the predictions you generated. To prepare an optional fresh estimate in an authorised installation, place the four reviewed annual archives in `work/2023.csv` through `work/2026.csv` and run `python -B -m lossdesk.table` from the installed plugin directory. This separate step checks each file against `proof/audit.json`. The original archives stay outside the catalogue.

Only **review_grid** can request a fresh estimate for the supported dates. Approve the target, input hashes and destinations first. It requires `BEFORE_TEN_LIVE=1` and `TABPFN_TOKEN` through protected environment settings. The caller must also explicitly request live mode. Never paste credentials into a question or manifest. Numeric features and labels go to Prior Labs and its signed storage endpoint. A revision or quota error stops the request. The model receives no positions or questions through this tool.

The exported plugin includes the source and licensing notes in `NOTICE.md`. Do not redistribute local inputs, host transcripts or generated files.
