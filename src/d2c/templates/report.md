<!-- Written by `d2c report` from the results. Do not edit by hand. -->
# {{title}}

{{subject}}

**{{headline}}.** {{repeats}}

{{chart_scoreboard}}

## Model by model

Each square is one connector.

{{chart_models}}

{{models}}

## API by API

{{failed_title}}.

{{chart_builds}}

{{failures}}

## Cost and time

{{spread}}

**Cost per connector**, on a log scale

{{chart_cost}}

**Time per connector**

{{chart_time}}

## All numbers

{{leaderboard}}

± is the standard deviation between repeats. *Checks passed* is the average share of checks a connector
passed. *Held-out* APIs were kept aside while the prompts were tuned.

<details>
<summary>Average cost and time for every API</summary>

{{averages}}

</details>

## How it was measured

{{method}}

<details>
<summary>What the checks ask of a connector</summary>

{{kinds}}

Not every check fits every API.

</details>

<details>
<summary>The APIs</summary>

{{apis}}

</details>

## What to keep in mind

{{notes}}

---

{{footer}} {{evals}}

[All results as data](results.json) · [Interactive version](report.html) (download it to open it)
