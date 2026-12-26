import json
import math
import re
import shutil
from typing import get_args
from xml.etree import ElementTree

import pytest
from click.testing import CliRunner

from d2c import bench, charts, visual
from d2c.checks import KINDS, Kind
from d2c.cli import main
from d2c.config import Settings
from d2c.pipeline import RunResult
from d2c.score import Score
from d2c.suite import load_suite

ROOT = Settings().root
HAIKU, OPUS = "claude-haiku-5-5", "claude-opus-5-6"


def build(api="a", model=HAIKU, run=0, ok=True, cost=0.02, reason="x: CheckFailed: no", **kw):
    if ok:
        score = Score(status="PASS_FIRST_TRY", checks_passed=5, checks_total=5)
    else:
        score = Score(
            status="PARTIAL", category="schema", checks_passed=4, checks_total=5, reason=reason
        )
    kw = {"seconds": 61.0, "checks_written_by": "claude-sonnet-5-6", **kw}
    kw = {"checks_provenance": "auto", **kw}
    return RunResult(api=api, model=model, run=run, score=score, cost_usd=cost, **kw)


def page(rows, names=None):
    return visual.content(rows, names or {}, "2026-01-01")


def test_published_reports_are_current():
    # If this fails, run: uv run d2c report && uv run python -m d2c.readme
    found = [p for p in (ROOT / "benchmarks").glob("*.json") if not p.name.startswith("custom-")]
    assert found
    for path in found:
        folder = visual.report_folder(ROOT, path)
        files = visual.render(Settings(), path, folder, load_suite(Settings()))
        on_disk = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}
        assert on_disk == set(files)
        for name, body in files.items():
            assert (folder / name).read_text() == body, f"{path.stem}/{name}"


def test_every_check_kind_is_explained():
    assert set(KINDS) == set(get_args(Kind))


def test_sentences_follow_the_data():
    rows = [
        build(),
        build("b", ok=False),
        build(model=OPUS, cost=0.5, seconds=119.6),
        build("b", OPUS, cost=0.7, held_out=True),
    ]
    c = page(rows, {"a": "Alpha"})
    assert c["headline"] == "3 of 4 connectors passed every check"
    assert c["title"] == "Report, 1 January 2026"
    assert c["subject"].startswith("How well 2 Claude models turned the documentation of 2 public")
    assert c["failed_title"] == "1 failed connector across 1 of 2 APIs"
    assert c["spread_title"] == "Cost per connector: $0.020 to $0.70"
    assert "$0.020 (Haiku 5.5) to $0.60 (Opus 5.6)" in c["spread"]
    assert "1m 01s to 2m 00s" in c["spread"]
    assert c["repeats"].startswith("Every model built each API 1 time.")
    assert [m["name"] for m in c["models"]] == ["Haiku 5.5", "Opus 5.6"]
    assert c["failures"] == [{"api": "b", "who": "Haiku 5.5, 1 of 1 connector", "why": "x: no"}]
    assert c["apis"][0]["name"] == "Alpha"


def test_each_model_is_described():
    rows = [build(run=i, ok=i > 0, seconds=60) for i in range(3)]
    rows += [build(model=OPUS, cost=0.5, seconds=90), build("b", OPUS, cost=0.5, seconds=90)]
    haiku, opus = (m["text"] for m in page(rows, {"a": "Alpha"})["models"])
    assert haiku == (
        "2 of 3 connectors passed, 2 on the first try. One takes 1m 00s and costs $0.020 on "
        "average, the lowest cost and the shortest time of the 2 models. Failed on Alpha (1 of 3)."
    )
    assert opus.endswith("the highest cost and the longest time of the 2 models. None failed.")
    many = [build(f"api{i}", ok=False) for i in range(6)]
    assert "and 3 more APIs." in page(many)["models"][0]["text"]


def test_report_keeps_its_own_scrubbed_data(tmp_path):
    (tmp_path / "results.jsonl").write_text(
        build(ok=False, reason="mail someone@example.org").model_dump_json()
    )
    files = visual.render(Settings(root=tmp_path), tmp_path, tmp_path / "report", [])
    data = json.loads(files["results.json"])
    assert len(data) == 1 and "checks" not in data[0]["score"]
    assert "someone@" not in files["results.json"]


def test_one_model_and_no_failures():
    c = page([build(), build(run=1)])
    assert c["failed_title"] == "No connector failed" and c["failures"] == []
    assert "Blue marks" not in c["repeats"]
    assert c["models"][0]["short"] == "Haiku"
    assert "$0.020 (Haiku 5.5)." in c["spread"]


def test_unequal_repeats_and_same_family_names():
    rows = [build(run=0), build(run=1), build(model=OPUS), build(model="claude-opus-5-5")]
    c = page(rows)
    assert "2 each for Haiku 5.5, 1 each for Opus 5.5 and Opus 5.6" in c["repeats"]
    assert [m["short"] for m in c["models"]] == ["Haiku", "Opus 5.5", "Opus 5.6"]


@pytest.mark.parametrize(
    "provenance,text",
    [
        (("auto", "auto"), None),
        (("human-reviewed", "auto"), "reviewed some"),
        (("human-reviewed", "human-reviewed"), "reviewed all"),
    ],
)
def test_review_state_is_reported_truthfully(provenance, text):
    rows = [build(run=i, checks_provenance=p) for i, p in enumerate(provenance)]
    notes = " ".join(rest for _, rest in page(rows)["notes"])
    assert text in notes if text else "reviewed" not in notes


def test_result_text_cannot_become_markup(tmp_path):
    evil = "</script><img src=x onerror=alert(1)>{{data}} | [a](http://b) @someone"
    rows = [build(evil, ok=False, reason=evil, model="x/<b>"), build("b")]
    (tmp_path / "results.jsonl").write_text("\n".join(r.model_dump_json() for r in rows))
    files = visual.render(Settings(root=tmp_path), tmp_path, tmp_path / "report", [])
    page_html, template = files["report.html"], visual.TEMPLATES / "report.html"
    assert "<img" not in page_html and "<b>." not in page_html
    assert page_html.count("</script>") == template.read_text().count("</script>")
    data = re.search(r"more_failures\}=(\{.*\});", page_html)[1]
    assert json.loads(data)["apis"][0]["name"] == evil
    text = files["README.md"]
    assert "<img src=x" not in text and "[a](" not in text and " @someone" not in text
    assert "\\|" in text  # a pipe in a reason cannot break the table
    for name, body in files.items():
        if name.endswith(".svg"):
            ElementTree.fromstring(body)  # well-formed, so nothing slipped through unescaped
            assert "<img" not in body


def test_report_outside_the_project_does_not_name_folders(tmp_path):
    root, out = tmp_path / "project", tmp_path / "elsewhere"
    root.mkdir()
    (root / "results.jsonl").write_text(build().model_dump_json())
    text = visual.render(Settings(root=root), root, out, [])["README.md"]
    assert tmp_path.name not in text and "../" not in text


def test_chart_scales():
    assert visual.cost_ticks([0.011, 0.94]) == [0.01, 0.03, 0.1, 0.3, 1]
    assert visual.cost_ticks([0, 0.0002, 6]) == [0.0001, 0.001, 0.01, 0.1, 1, 10]
    for costs in ([0], [0.02], [0.03], [1e-7, 1e9]):
        ticks = visual.cost_ticks(costs)
        assert len(ticks) > 1 and ticks == sorted(set(ticks))
    assert visual.time_ticks([647]) == [0, 120, 240, 360, 480, 600, 720]
    assert len(visual.time_ticks([0])) > 1


def test_dots_never_cover_each_other():
    xs = [100.0] * 20 + [103.0] * 10
    points = list(zip(xs, charts.swarm(xs), strict=True))
    assert all(math.dist(a, b) >= 9 for i, a in enumerate(points) for b in points[:i])


def test_many_failures_are_cut_short_and_counted():
    rows = [build(run=i, ok=False, reason=f"check_{i}: " + "y" * 400) for i in range(8)]
    c = page(rows)
    assert len(c["failures"]) == 6 and c["more_failures"] == 2
    assert all(len(f["why"]) <= 240 for f in c["failures"])


def test_command_reads_a_run_folder(tmp_path):
    first, again = build(ok=False), build()
    lines = [r.model_dump_json() for r in (first, build("b"), again)]
    (tmp_path / "results.jsonl").write_text("\n".join(lines) + "\n")
    done = CliRunner().invoke(main, ["report", str(tmp_path)])
    assert done.exit_code == 0, done.output
    assert "2 builds" in done.output  # the repeated build counts once
    assert "2 of 2 connectors passed" in (tmp_path / "report" / "README.md").read_text()
    assert (tmp_path / "report" / "charts" / "builds-dark.svg").is_file()
    missing = CliRunner().invoke(main, ["report", str(tmp_path / "none.json")])
    assert missing.exit_code == 1 and "run `d2c bench` first" in missing.output


def test_benchmark_writes_the_report(tmp_path):
    (tmp_path / "evals").mkdir()
    shutil.copy(ROOT / "evals" / "suite.yaml", tmp_path / "evals" / "suite.yaml")
    settings = Settings(root=tmp_path)
    bench.write_report(settings, [build("usgs")], profile="custom", tier=1, spent=0)
    made = next(tmp_path.glob("reports/*-custom-tier1/README.md")).read_text()
    assert "1 of 1 connector passed every check" in made and "USGS Earthquakes" in made
