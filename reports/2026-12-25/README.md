<!-- Written by `d2c report` from the results. Do not edit by hand. -->
# Report, 25 December 2026

How well 4 Claude models turned the documentation of 14 public APIs into working Python connectors, small modules that fetch data from an API.

**105 of 112 connectors passed every check.** Connectors per API: 3 each for Haiku 5.5 and Sonnet 5.6, 1 each for Opus 5.5 and Opus 5.6. Blue marks the lowest average cost.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/scoreboard-dark.svg">
  <img alt="Bar charts of pass rate, cost and time per model" src="charts/scoreboard-light.svg">
</picture>

## Model by model

Each square is one connector.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/models-dark.svg">
  <img alt="Every connector of each model: passed, fixed or failed" src="charts/models-light.svg">
</picture>

- **Haiku 5.5:** 38 of 42 connectors passed, 36 on the first try. One takes 2m 25s and costs $0.019 on average, the lowest cost of the 4 models. Failed on USGS Earthquakes (3 of 3) and PokeAPI (1 of 3).
- **Sonnet 5.6:** 39 of 42 connectors passed, 30 on the first try. One takes 2m 00s and costs $0.24 on average, the shortest time of the 4 models. Failed on JSONPlaceholder (3 of 3).
- **Opus 5.5:** 14 of 14 connectors passed, 13 on the first try. One takes 2m 56s and costs $0.47 on average, the longest time of the 4 models. None failed.
- **Opus 5.6:** 14 of 14 connectors passed, 12 on the first try. One takes 2m 36s and costs $0.52 on average, the highest cost of the 4 models. None failed.

## API by API

7 failed connectors across 3 of 14 APIs.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/builds-dark.svg">
  <img alt="Grid of every connector: passed, fixed or failed" src="charts/builds-light.svg">
</picture>

Why they failed, as recorded by the checks:

| API | Model | Failed check and reason |
| --- | --- | --- |
| JSONPlaceholder | Sonnet 5.6, 3 of 3 connectors | get\_user\_1: connector has no endpoint for https://jsonplaceholder.typicode.com/users/1 |
| USGS Earthquakes | Haiku 5.5, 3 of 3 connectors | list\_catalogs: got 1 records, need 5; list\_contributors: got 1 records, need 5 |
| PokeAPI | Haiku 5.5, 1 of 3 connectors | natures\_pagination\_stops: connector has no endpoint for https://pokeapi.co/api/v2/nature |

## Cost and time

Each dot is one connector. The average per model is $0.019 (Haiku 5.5) to $0.52 (Opus 5.6). They took 1m 06s to 10m 47s.

**Cost per connector**, on a log scale

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/cost-dark.svg">
  <img alt="Dot plot of the cost of every connector by model" src="charts/cost-light.svg">
</picture>

**Time per connector**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/time-dark.svg">
  <img alt="Dot plot of the time of every connector by model" src="charts/time-light.svg">
</picture>

## All numbers

| Model | Passed | First try | Checks passed | Held-out passed | Cost / connector | Time / connector | Runs |
|---|---|---|---|---|---|---|---|
| Claude Opus 5.5 (`claude-opus-5-5`) | 100% | 93% | 100% | 100% | $0.469 | 176s | 14 APIs x 1 |
| Claude Opus 5.6 (`claude-opus-5-6`) | 100% | 86% | 100% | 100% | $0.515 | 156s | 14 APIs x 1 |
| Claude Sonnet 5.6 (`claude-sonnet-5-6`) | 93% ± 0 | 71% | 99% | 100% | $0.236 | 120s | 14 APIs x 3 |
| Claude Haiku 5.5 (`claude-haiku-5-5`) | 90% ± 3 | 86% | 98% | 100% | $0.019 | 145s | 14 APIs x 3 |

± is the standard deviation between repeats. *Checks passed* is the average share of checks a connector
passed. *Held-out* APIs were kept aside while the prompts were tuned.

<details>
<summary>Average cost and time for every API</summary>

| API | Haiku 5.5 | Sonnet 5.6 | Opus 5.5 | Opus 5.6 |
| --- | --- | --- | --- | --- |
| JSONPlaceholder | $0.015, 1m 43s | $0.17, 1m 16s | $0.40, 2m 04s | $0.39, 1m 49s |
| PokeAPI | $0.023, 2m 16s | $0.26, 1m 36s | $0.58, 2m 30s | $0.65, 2m 43s |
| Frankfurter | $0.017, 1m 53s | $0.17, 1m 16s | $0.40, 2m 01s | $0.39, 1m 48s |
| Hacker News | $0.017, 1m 57s | $0.16, 1m 13s | $0.32, 1m 39s | $0.43, 2m 03s |
| Nager.Holidays | $0.020, 2m 14s | $0.15, 1m 07s | $0.35, 1m 52s | $0.35, 1m 33s |
| USGS Earthquakes | $0.021, 2m 33s | $0.29, 2m 15s | $0.53, 3m 02s | $0.66, 3m 32s |
| SWAPI | $0.018, 1m 55s | $0.42, 2m 57s | $0.49, 2m 29s | $0.55, 2m 40s |
| Open-Meteo Geocoding | $0.014, 1m 37s | $0.19, 1m 25s | $0.34, 1m 48s | $0.33, 1m 41s |
| Open Library Search | $0.020, 4m 43s | $0.23, 3m 55s | $0.76, 10m 47s | $0.36, 2m 24s |
| arXiv | $0.019, 3m 07s | $0.32, 4m 06s | $0.47, 3m 22s | $0.87, 5m 34s |
| Open Brewery DB | $0.016, 1m 59s | $0.17, 1m 20s | $0.34, 1m 53s | $0.37, 2m 02s |
| TVmaze | $0.022, 2m 34s | $0.24, 1m 58s | $0.52, 2m 42s | $0.55, 2m 39s |
| Datamuse | $0.014, 1m 34s | $0.16, 1m 15s | $0.30, 1m 27s | $0.36, 1m 44s |
| GBIF Species | $0.034, 3m 45s | $0.37, 2m 20s | $0.76, 3m 23s | $0.94, 4m 07s |

</details>

## How it was measured

Each model read the public documentation of an API and wrote a connector for it. It tested the connector against the real API in a sandbox and could fix it up to 3 times. Then a fixed set of checks ran against the real API. The checks were written from the documentation before the benchmark and are the same for every model. The model building the connector does not see them. One failed check means the connector failed.

<details>
<summary>What the checks ask of a connector</summary>

- fetch a list of records with the expected fields
- fetch one record and get the right values
- go through several pages without repeating records
- read a whole collection and stop at the end
- narrow a list with a filter
- report clearly that a record does not exist
- wait and try again when the API says "too many requests"
- report clearly that a key is wrong (only for APIs that need one)

Not every check fits every API.

</details>

<details>
<summary>The APIs</summary>

| API | What it offers | Checks | Held out |
| --- | --- | --- | --- |
| [JSONPlaceholder](https://raw.githubusercontent.com/typicode/jsonplaceholder/master/README.md) | Made-up posts, users and comments for practice | 8 |  |
| [PokeAPI](https://raw.githubusercontent.com/PokeAPI/pokeapi/master/openapi.yml) | Pokémon data | 8 |  |
| [Frankfurter](https://api.frankfurter.dev/v2/openapi.json) | Currency exchange rates | 7 |  |
| [Hacker News](https://raw.githubusercontent.com/HackerNews/API/HEAD/README.md) | Hacker News stories and comments | 7 |  |
| [Nager.Holidays](https://nagerholidays.com/openapi/community-v4.json) | Public holidays by country | 7 |  |
| [USGS Earthquakes](https://earthquake.usgs.gov/fdsnws/event/1/) | Earthquakes around the world | 8 |  |
| [SWAPI](https://swapi.dev/documentation) | Star Wars films, people and planets | 9 |  |
| [Open-Meteo Geocoding](https://open-meteo.com/en/docs/geocoding-api) | Coordinates for place names | 6 |  |
| [Open Library Search](https://openlibrary.org/dev/docs/api/search) | Book search | 7 |  |
| [arXiv](https://info.arxiv.org/help/api/user-manual.html) | Scientific papers, returned as XML | 7 |  |
| [Open Brewery DB](https://www.openbrewerydb.org/documentation) | Breweries | 9 | yes |
| [TVmaze](https://www.tvmaze.com/api) | TV shows and episodes | 8 | yes |
| [Datamuse](https://www.datamuse.com/api/) | Words by meaning, sound or spelling | 7 | yes |
| [GBIF Species](https://techdocs.gbif.org/openapi/checklistbank.json) | Plant and animal species | 9 | yes |

</details>

## What to keep in mind

- **The sample is 14 APIs.** Small differences in pass rate can be chance, more so for models that built each API only once.
- **The checks were written by Sonnet 5.6.** They were validated against the live APIs. Sonnet 5.6 also took part in this benchmark.
- **4 APIs held out while the prompts were tuned.** 32 of 32 connectors for them passed.
- **The APIs are public,** so the models may have seen them in training.

---

Made with docs2connector, prompts version af642b743b. Costs use list prices and leave out writing the checks. [How the checks are made](../../docs/evals.md)

[All results as data](results.json) · [Interactive version](report.html) (download it to open it)
