# Data sources and software credits

**Before Ten distributes code and study summaries. The grid exports, prices, training tables, individual forecasts and generated browser pages stay outside this repository.** Links below lead to the publishers. Each source retains its own terms. The Apache licence for this project does not grant rights to the underlying data.

## Grid losses used by the agent

**Source 1.** German transmission system operator, [*Netzverluste*, section *Netzverlustvortagesprognose und IST-Werte*][grid]. Quarter-hourly CSV exports, German local time. Each period includes its first and last day. The links identify the publisher and exact export window. Records reviewed in December 2026.

| Source export | Use in the study | Local filename |
|---|---|---|
| [1 January to 31 December 2023][grid23] | First training year | `work/2023.csv` |
| [1 January to 31 December 2024][grid24] | Second training year | `work/2024.csv` |
| [1 January to 31 December 2025][grid25] | Select the comparison method and estimate historical error ranges | `work/2025.csv` |
| [1 January to 29 December 2026][grid26] | Evaluate the annual forecast and reconstruct three days for the demonstration | `work/2026.csv` |
| [30 December 2026][extra] | Separate follow-up after the annual study. Excluded from the 20-day comparison | No file needed for the demo |

The source fields are `Datum`, `Uhrzeit`, `Vortagesprognose aktualisiert`, `Istwert aktualisiert`, `Vortagesprognose [MW]` and `Istwert [MW]`. The [parser](lossdesk/table.py) checks the source format. [File fingerprints](proof/audit.json) identify the versions used for the annual study. The publisher can revise an export. A changed file stops reconstruction.

**What the buyer could know.** We combined the date and interval, checked the forecast update time and kept only completed morning intervals with measurement updates strictly before 09:45. A latest update cannot establish the value of an earlier version. Fifteen days had insufficient morning coverage and two had a clock change, leaving 346 days in the 2026 study.

For each delivery hour, we calculated the mean difference between measured losses and the day-ahead forecast. The second target describes how the error varies across the four quarters while keeping hourly energy fixed. The operational examples use simulated bookings and receipt times. They reveal no customer orders, trading instructions or executed prices.

## Additional sources used in separate checks

**Source 2.** Second German transmission system operator, [*Netzverluste*, 2021 hourly archive][hourly]. We checked the fields `Zeit_Berlin` and `Netzverluste [MW]`. The archive lacks day-ahead forecasts and update times. It supports a historical total but cannot reconstruct the morning forecast. No file from this archive is needed to run the agent.

**Source 3.** German transmission system operators, [Netztransparenz, *Index Ausgleichsenergiepreis*](https://www.netztransparenz.de/de-de/Regelenergie/Ausgleichsenergiepreis/Index-Ausgleichsenergiepreis) and [*regelzonenübergreifender einheitlicher Bilanzausgleichsenergiepreis*](https://www.netztransparenz.de/de-de/Regelenergie/Ausgleichsenergiepreis/reBAP). The separate historical cost study used the ID-AEP index and quality-assured reBAP prices for shortages and surpluses in EUR/MWh at 15-minute intervals for 2021 and 2022. We matched UTC timestamps to German delivery intervals. The index is retrospective and cannot prove an available trade price at 09:45.

That cost study also used annual grid-loss exports from [source 1][grid] for 2018 and 2020 for training, 2021 for calibration and 2022 for evaluation. Two versions of the 2019 export differed, so we excluded that year. The price study did not supply features to the main forecast. The price files and simulated settlements stay outside the repository.

**Market context.** [ENTSO-E, 2024 CACM cost report, p. 7](https://eepublicdownloads.entsoe.eu/clean-documents/nc-tasks/2024_CACM_cost_report.pdf#page=7) and [EPEX SPOT, February 2025 trading guide, p. 7](https://www.epexspot.com/sites/default/files/2025-02/EPEX%20SPOT%20Trading%20Brochure%202025%20February.pdf#page=7) describe the auction and trading intervals. We chose the 15-minute review window. No operator is represented as using this workflow.

## Local use

Obtain authorised copies from the publisher. Keep exported files, generated tables, predictions and plug-in catalogues private. Check permission for the intended processing separately before sending any inputs to a hosted model. The offline checks do not download data.


[grid]: https://www.amprion.net/Strommarkt/Marktplattform/Netzverluste/
[grid23]: https://www.amprion.net/api/grid-data/items/csv/NETZVERLUSTE/2023-01-01/2023-12-31
[grid24]: https://www.amprion.net/api/grid-data/items/csv/NETZVERLUSTE/2024-01-01/2024-12-31
[grid25]: https://www.amprion.net/api/grid-data/items/csv/NETZVERLUSTE/2025-01-01/2025-12-31
[grid26]: https://www.amprion.net/api/grid-data/items/csv/NETZVERLUSTE/2026-01-01/2026-12-29
[extra]: https://www.amprion.net/api/grid-data/items/csv/NETZVERLUSTE/2026-12-30/2026-12-30
[hourly]: https://www.50hertz.com/de/Transparenz/Kennzahlen/Netzdaten/Netzverluste

## Software and licences

The [Apache License 2.0](LICENSE) covers the original Before Ten code, including the browser demo, command-line tools, plug-in server and hooks. It grants no rights to third-party data, trademarks, model weights or hosted services.

The demo uses JavaScript and system fonts. The Python tools use the standard library. We tested with [CPython 3.13.17](https://github.com/python/cpython/blob/v3.13.17/LICENSE). The repository bundles no Python runtime, third-party packages, web fonts or browser libraries.

The plug-in implements a subset of the [Model Context Protocol](https://modelcontextprotocol.io/specification/2026-07-28) over standard input and output using JSON-RPC. It includes no MCP SDK. [OpenAI Codex CLI](https://github.com/openai/codex) and [Anthropic Claude Code](https://github.com/anthropics/claude-code) are separate applications. Installation checks used versions 0.155.1 and 2.1.332 respectively. A host may send prompts and tool results to its model during replay.

The profile example simulates an exchange with SAP® software using published interfaces in the ABAP® programming language. It includes no vendor software and makes no connection to a live system. All bookings, profile identifiers and trading outcomes are simulated.

## Data, predictions and narration

The study summaries are our calculations. No operator dataset is licensed or redistributed here.

[Prior Labs](https://docs.priorlabs.ai/models/selecting-model-version) supplied hosted TabPFN-4 predictions. New predictions require authorised access under the [Prior Labs terms](https://priorlabs.ai/general-terms-and-conditions) and [Acceptable Use Policy](https://priorlabs.ai/aup). Check the model improvement settings before sending data. Charges or usage limits may apply.

OpenAI Codex assisted with development, testing and editing. Google Gemini generated example plans and test questions. The optional `ask` command sends the question, selected date, column names and a flag indicating whether a booking was supplied to Gemini, even when it uses a saved forecast. The [Gemini API terms](https://ai.google.dev/gemini-api/terms) apply separately.

The film illustrates a simulated purchase. Its graphics and instrumental score were created for Before Ten. Gemini 3.1 Flash TTS Preview generated the English narration. Captions are available in English and German.

The GitHub player uses an MP4 copy (H.264 and AAC) made with [FFmpeg 7.1](https://ffmpeg.org/) and [x264](https://www.videolan.org/developers/x264.html). The downloadable WebM uses VP9 and Opus, encoded with Chromium WebCodecs. The two versions share the same edit and timing. No encoding software is bundled.

Before Ten is independent of the companies and organisations mentioned here. References identify sources and interfaces. They do not imply endorsement.

Python is a registered trademark of the Python Software Foundation. SAP and ABAP are trademarks or registered trademarks of SAP SE or its affiliates in Germany and in other countries.
