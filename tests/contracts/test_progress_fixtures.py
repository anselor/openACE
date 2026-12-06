"""`openace_progress` fixtures are what the producer emits: regenerate with OPENACE_WRITE_FIXTURES=1."""
import json
import os
from pathlib import Path

from openace.binding.progress_status import Progress

FIXTURES = Path(__file__).resolve().parents[2] / "docs" / "contracts" / "openace-status-v1"


def check(name, doc):
    path = FIXTURES / name
    if os.environ.get("OPENACE_WRITE_FIXTURES"):
        path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    assert json.loads(path.read_text()) == doc, "regenerate %s with OPENACE_WRITE_FIXTURES=1" % name
    return doc


def swap(progress, op_id="fil-1795-7"):
    progress.session = "268000"
    progress.begin("select", head="h1", source="ace0:1", tool=2, op_id=op_id)
    progress.plan(["position", "heat", "unload", "feed", "capture", "purge"])
    progress.phase("position")


def test_idle_running_retry_and_terminal_fixtures():
    p = Progress()
    p.session = "268000"
    assert check("openace_progress.idle.json", p.content())["operation"] is None

    swap(p)
    p.phase("heat"); p.phase("unload"); p.attempt(1, 5); p.phase("feed")
    running = check("openace_progress.running.json", p.content())
    states = {row["key"]: row["state"] for row in running["operation"]["phases"]}
    assert states == {"position": "done", "heat": "done", "unload": "done", "feed": "active",
                      "capture": "pending", "purge": "pending"}
    assert running["operation"]["result"] is None and running["operation"]["id"] == "fil-1795-7"

    p.phase("capture"); p.phase("purge")
    p.attempt(2, 5); p.phase("feed")                       # the purge was starved: pulled back, retrying
    retry = check("openace_progress.retry.json", p.content())
    assert retry["operation"]["attempt"] == 2 and retry["operation"]["of"] == 5
    assert [r["state"] for r in retry["operation"]["phases"]][-3:] == ["active", "pending", "pending"]

    p.finish("paused", "ace0:1 met resistance before reaching the h1 inlet on 5 attempts; filament "
                       "pulled back; inspect the spool and path, then RESUME")
    paused = check("openace_progress.paused.json", p.content())
    assert paused["operation"]["result"] == "paused" and paused["operation"]["message"]
    assert {r["key"]: r["state"] for r in paused["operation"]["phases"]}["feed"] == "failed"

    swap(p, op_id=None)
    for key in ("heat", "unload", "feed", "capture", "purge"):
        p.phase(key)
    p.finish("complete")
    done = check("openace_progress.complete.json", p.content())
    assert done["operation"]["id"] == "oa-268000-2" and done["operation"]["message"] == ""
    assert all(r["state"] == "done" for r in done["operation"]["phases"])


def test_a_finished_row_ignores_late_reports_until_the_next_begin():
    p = Progress()
    swap(p)
    p.finish("failed", "x")
    p.phase("purge"); p.finish("complete")
    assert p.content()["operation"]["result"] == "failed"


def test_push_step_fixture():
    """PURGE-02 §E: the purge phase opens on the push to the nozzle, then "Purging"."""
    p = Progress()
    swap(p)
    for key in ("heat", "unload", "feed", "capture", "purge"):
        p.phase(key)
    p.step("push", "Pushing A2 to the nozzle of Head 2")
    doc = check("openace_progress.push.json", p.content())
    assert doc["operation"]["step"] == "push" and doc["operation"]["message"] != "Purging"


def test_preload_fixture():
    """PRELOAD-01: a hand-fed head loaded from the screen's grip; no slot, no tool, origin preload."""
    p = Progress()
    p.session = "268000"
    p.begin("load_direct", head="h1", op_id="wmp-preload-3", origin="preload")
    p.plan(["position", "heat", "purge"])
    for key in ("position", "heat", "purge"):
        p.phase(key)
    p.step("push", "Pushing the filament to the nozzle of Head 2")
    doc = check("openace_progress.preload.json", p.content())
    op = doc["operation"]
    assert op["kind"] == "load_direct" and op["origin"] == "preload"
    assert op["source"] is None and op["tool"] is None and op["step"] == "push"
