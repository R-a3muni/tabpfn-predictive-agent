# Recalculating the open position before IDA3

In a fictional unit test, at 09:45 a desk reviews the 12:00–12:15 delivery interval. The day-ahead forecast was 200 MW. A model correction of +12 MW brings demand to 212 MW. The current book already covers 208 MW. **Only 4 MW are open**, equivalent to 1 MWh for that quarter. When a new snapshot shows 212 MW covered at 09:50, the proposal drops to zero.

The example assumes a portfolio managed in SAP® software and an available IDA3 auction. All bookings are simulated. No private records or customer systems are involved.

## Reproduce the review

Run from the directory containing `lossdesk/` with Python 3.13. The first command shows the two reviews. The second prints all 48 intervals of the initial draft. The tests also supply an independently constructed SAP response.

```sh
python -B -m lossdesk.sap
python -B -m lossdesk.sap --day 2026-12-31 --json
python -B -m unittest -v tests.test_sap
```

[The adapter](../lossdesk/sap.py) works in memory. It connects to no SAP system or exchange. The JSON is a local trace. Each named request inside it contains the arguments for one BAPI call.

## Keep demand and procurement separate

[SAP Energy Portfolio Management](https://help.sap.com/saphelp_util-epm604/helpdata/en/7c/8952d034b44cc1aafa12ad1ab88332/content.htm?no_cache=true) determines the open position from forecast demand and energy already procured. [SAP’s position determination types](https://help.sap.com/saphelp_util-epm604/helpdata/en/4b/2e9be538464e49af4eb351580614ff/content.htm?no_cache=true) support two alternative paths. Choose one for the portfolio.

| Synthetic EDM profile | Role | How to use it |
|---|---|---|
| `000000000000000101` | Read current net procurement | Reconcile all relevant purchases and sales for this portfolio before each review. |
| `000000000000000102` | Draft full revised demand | With **OP Calculation**, let EPM offset the contracted deals against this demand. |
| `000000000000000103` | Draft signed position rounded to market increments | With **Profile**, read this residual directly from EDM. Subtracting deals again here would double count coverage. |

`revise(base, hourly_delta)` adds each of 12 hourly corrections to the four original quarter-hour values in MW. This preserves the quarter-hour shape. [SAP’s Profile Generator](https://help.sap.com/docs/SAP_ENERGY_PORTFOLIO_MANAGEMENT/b63681606b9e4a43861d48b0ac246296/29ee7fc9c7f84b47b142750f50920ac4.html) explains why power stays constant when the interval is split. Each quarter carries one fourth of the corresponding MW value in MWh.

`propose(day, forecast, booked)` expects a delivery day in `YYYY-MM-DD` and two absolute MW curves of length 48. It subtracts current net procurement from revised demand interval by interval, then rounds the gap to 0.1 MW, with ties away from zero. Positive means uncovered demand and negative means excess coverage. Rounding can leave a residual of up to 0.05 MW per interval. A draft never counts as a fill.

## IS-U Energy Data Management interface

SAP documents [profile import](https://help.sap.com/docs/SAP_ERP/35e865264f0d401cb9f1757d04ccdf8c/fe4a4bc03a514d10b9a21f8cf7d40262.html?version=6.06.latest) and [profile extraction and its application log](https://userapps.support.sap.com/sap/support/knowledge/en/2743060). The field names below follow public interface listings for the ABAP® programming language. Check the target release and profile configuration before any integration.

* `get_request(day, profile)` builds [BAPI_ISUPROFILE_GET](https://www.sapdatasheet.org/abap/func/bapi_isuprofile_get.html) arguments with `TIMEZONE="CET"` and `STATUSUPDATE=" "` to request extraction without changing value statuses.
* `read_profile(day, profile, result, status="01")` requires `PROFILEVALUES` and the `BAPIRET2` table `RETURN`. Only an empty return table or information and success messages pass. Missing, duplicated, misordered or misaligned intervals, wrong units, incorrect statuses and invalid decimal values stop the entire review.
* `import_request(day, profile, values, status="02")` builds [BAPI_ISUPROFILE_IMPORT](https://www.sapdatasheet.org/abap/func/bapi_isuprofile_import.html) arguments. `XNOCOMMIT="X"` requests no internal commit. Only local dictionaries are created. A real import would still require transaction controls.
* `review(day, forecast, result, at="09:45")` accepts a normalized GET response for profile 101. `exchange(day, forecast, booked, at="09:45")` simulates that response and reads both draft tables back locally. Supply `at` explicitly to `review`.

Each [BAPIISUPROVAL2](https://www.sapdatasheet.org/abap/tabl/bapiisuproval2.html) row carries `PROFILE` (18 digits), `DATEFROM`, `DATETO` (YYYYMMDD), `TIMEFROM`, `TIMETO` (HHMMSS), `FROMOFFSET`, `TOOFFSET`, `VALUE` (plain decimal, up to 31 characters), `STATUS` and `UNIT`. The simulation expects unpadded character fields, a decimal point, unit `MW` and an agreed mapping of `01` to confirmed and `02` to estimated. [Interface status codes depend on configuration](https://community.sap.com/t5/sap-for-utilities-discussions/edm-profile-upload-bapi-isuprofile-import/td-p/5819029).

The window runs from local noon to the next midnight. The [SAP time zone key](https://help.sap.com/docs/ABAP_PLATFORM_BW4HANA/b0529d1c9cc74825b5738b9ade9907dd/4d5921ea63e444b4e10000000a42189e.html) covers both seasons. Under [Germany’s current clock rules](https://www.ptb.de/cms/fileadmin/internet/publikationen/ptb_mitteilungen/mitt2019/PTB-Mitteilungen_2019_Heft_4.pdf#page=19), all 48 intervals use +01 in winter or +02 in summer. The changes on the last Sundays of March and October occur before noon.

## What the simulation cannot verify

The review rejects simulated German local times from 10:00 on delivery day, the [IDA3 gate closure](https://www.epexspot.com/sites/default/files/2025-02/EPEX%20SPOT%20Trading%20Brochure%202025%20February.pdf#page=7). The caller supplies the clock. The returned delivery timestamps cannot prove how recently the book was reconciled. A desk must check auction availability, outstanding orders, snapshot freshness and approvals. Discard obsolete drafts after book changes. No test establishes SAP tenant compatibility, execution or savings.

## Replay a booking change

`python -m lossdesk rebase --booked 228 --as-of 09:47 --at 09:48` uses the recorded demand profile and a simulated flat procurement snapshot. Inspect indices 16–19 for the four quarters from 16:00 to 17:00. Results depend on the locally generated forecast. The command also accepts `--response` instead of `--booked` for a local JSON object containing `RETURN` and `PROFILEVALUES`. This option is for synthetic fixtures only. The tool reads the object locally and never calls a model.

The `rebase` wrapper requires the declared book time to be between 09:45 and the review time and at most two minutes old. Those two minutes are a demonstration setting, not a market rule. The BAPI itself does not attest freshness. The tool emits two import drafts and totals the positive and negative open quarters separately in MWh. At the same total energy, exchanging 10 MW between alternating quarters can leave a zero net gap but 10 MWh of gross exposure. Supply `--as-of` with `--booked` for timestamped coverage. Only the 09:45 offline illustration can assume a booking time. A list in the hourly result represents four separate values when the original quarterly forecasts differ.

SAP and ABAP are trademarks or registered trademarks of SAP SE or its affiliates in Germany and in other countries.
