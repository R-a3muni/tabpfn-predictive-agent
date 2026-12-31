# Before Ten

**Will the power we booked cover grid losses at 16:00?**

At 09:45 a buyer has fifteen minutes left before the intraday auction closes. Yesterday's plan suggests there is power to spare. Morning measurements suggest the same purchase might fall short. Which figure should the buyer use?

Before Ten asks which comparison the buyer wants. It keeps the published plan, the updated estimate and the power already booked separate. The buyer can then see which change turned a surplus into a possible shortfall.

## Watch Before Ten in 80 seconds

https://github.com/user-attachments/assets/641d568c-bcef-4306-bb4d-3df0b0b9deca

[Download the film (WebM)](media/Before-Ten.webm) · [English captions](media/Before-Ten.en.vtt) · [German captions](media/Before-Ten.de.vtt) · [Run locally](industry/README.md) · [Data sources and credits](industry/NOTICE.md)

## One table, three questions

| What the buyer asks | What the agent does |
|---|---|
| What was the last known loss forecast error? | Reads the last measurement available before the review and compares it with the plan. |
| How far off will the 16:00 forecast be? | Selects the missing error as the target. TabPFN-4 estimates the difference between actual losses and the plan. |
| How much is still open? | Asks which forecast to use. It subtracts existing coverage and checks each quarter-hour. |

A revision sent at 09:42 can change the answer. In the simulation, a buyer who received it at 09:43 can use it in the 09:45 review. A buyer who received it at 09:46 cannot. If the receipt time is missing, the agent asks for it. No order is sent.

## How often did the correction help?

On 346 days in 2026, the total absolute error fell from **271,489 MWh** for the unchanged plan to **234,422 MWh** with TabPFN-4. A simpler hourly regression reached **236,186 MWh**. The study could not establish a reliable advantage over that regression.

On the morning with the largest deviation from plan, the model raised every hourly forecast from noon onward. Actual losses fell below plan in **47 of 48 quarter-hours**. A buyer following the correction alone would have moved in the wrong direction for most of the afternoon.

[Study results and limits](industry/README.md#what-the-study-measured) · [The 20 extreme mornings](industry/examples/annual/README.md) · [Aggregate results](industry/proof/scores.json)

## Try it without a model key

From the repository root, use CPython 3.13. The first command after changing directories runs a fictional booking example. The second runs the offline tests. Tests that require local data report a skip until those files are available.

```sh
cd industry
python -B -m lossdesk.sap
python -B -m unittest discover
```

The study used published grid measurements and simulated purchases. The film illustrates the decision without displaying source records. To rebuild the interactive review, obtain the [cited exports](industry/NOTICE.md) and follow the [local instructions](industry/README.md). The repository includes no meter readings, price files or individual model predictions.

[Codex and Claude Code plugins](industry/packaging/before-ten/README.md) · [Simulated booking interface](industry/docs/sap.md) · [Apache 2.0 for the code](LICENSE)
