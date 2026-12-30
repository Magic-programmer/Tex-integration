import json
import tempfile
from pathlib import Path
from unittest.mock import Mock

import pytest

import export_aspro as app


def test_retry_schedule_only_for_temporary_failures(tmp_path, monkeypatch):
    waits = []
    monkeypatch.setattr(app.time, "sleep", waits.append)
    monkeypatch.setattr(app, "api_key", lambda: "synthetic")
    run = Mock(side_effect=[app.TemporaryExportError(), app.TemporaryExportError(), None])
    monkeypatch.setattr(app, "run", run)
    with (tmp_path / "lock").open("a") as lock:
        args = ({"base_url": "https://example.invalid"}, [], tmp_path, lock, True)
        app.download_reports(*args)
        assert waits == [300, 900]
        run.side_effect = app.ApiApplicationError()
        with pytest.raises(app.ApiApplicationError):
            app.download_reports(*args)
        assert run.call_count == 4
        assert waits == [300, 900]


def test_cleanup_targets_only_owned_staging(tmp_path):
    current = tmp_path / "generations/current"
    current.mkdir(parents=True)
    stage = Path(tempfile.mkdtemp(prefix=".pending-", dir=current.parent))
    check = Path(tempfile.mkdtemp(prefix=".smb-check-", dir=tmp_path))
    other = tmp_path / ".pending-keep"
    other.mkdir()
    app.clean_interrupted_work(tmp_path)
    assert current.exists() and other.exists()
    assert not stage.exists() and not check.exists()


def test_shared_lookup_matches_independent_download_and_keeps_history(tmp_path):
    columns = [{"field": "id", "header": "ID"}]
    ref = {"field": "company_id", "header": "Company", "transform": "lookup", "lookup": "companies"}
    reports = [{"name": "A", "filename": "A.csv", "path": "crm/account/list", "columns": columns},
               {"name": "B", "filename": "B.csv", "path": "crm/lead/list", "columns": [ref]}]
    spec = {"path": "crm/account/list", "label": "name"}
    config = {"lookups": {"companies": spec}}

    class Source:
        calls = 0
        company = {"id": 1, "name": "Original"}

        def records(self, path, params):
            if path == spec["path"]:
                self.calls += 1
                return iter([self.company])
            return iter([{"id": 2, "company_id": 1}, {"id": 3, "company_id": 99}])

    source = Source()
    legacy, new = tmp_path / "legacy", tmp_path / "new"
    app.run(config, reports, legacy, source)
    assert source.calls == 2
    spec["from_report"] = "A"
    source.calls = 0
    app.run(config, reports, new, source)
    assert source.calls == 1
    assert (legacy / "current/manifest.json").read_bytes() == (new / "current/manifest.json").read_bytes()
    source.company = {"id": 1, "name": "Updated"}
    app.run(config, reports, new, source)
    source.company = {"id": 4, "name": "Other"}
    app.run(config, reports, new, source)
    assert "Updated" in (new / "current/B.csv").read_text()
    history = json.loads((new / "current/.labels.json").read_text())["tables"]["companies"]
    assert history == {"1": "Updated", "4": "Other"}
    assert app.shared_lookups(config, reports[::-1]) == {}
    spec["params"] = {"filter[type]": "1"}
    assert app.shared_lookups(config, reports) == {}


def test_four_csvs_identical_with_and_without_report_reuse(tmp_path, monkeypatch):
    config = json.loads((Path(app.__file__).parent / "reports.json").read_text())
    reports = config["reports"]
    monkeypatch.setenv("HOME", str(tmp_path))
    rows = {}
    for report in reports:
        row = {c["field"]: "" for c in report["columns"] if "field" in c}
        row.update(id=7, name="Example", type=1, active=1, module="st", model="project",
                   company_id=7, cf_204=7, email="a@example.invalid", account_id=7,
                   customfields=[{"id": k, "value": ""} for k in (1, 4, 6)])
        row.update(report.get("row_filters", {}))
        rows[report["path"]] = row

    class Source:
        def records(self, path, params):
            if path == "crm/emails/list":
                return iter([rows["crm/account/list"]])
            return iter([rows[path]]) if path in rows else iter([])

    assert set(app.shared_lookups(config, reports)) == {"leads", "companies"}
    app.run(config, reports, tmp_path / "new", Source())
    for spec in config["lookups"].values():
        spec.pop("from_report", None)
    app.run(config, reports, tmp_path / "baseline", Source())
    for report in reports:
        name = report["filename"]
        assert (tmp_path / "new/current" / name).read_bytes() == (
            tmp_path / "baseline/current" / name).read_bytes()


def test_company_outside_filter_uses_current_account_before_get(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    config = {"lookups": {
        "accounts": {"path": "crm/account/list", "label": "name"},
        "companies": {"path": "crm/account/list", "params": {"filter[type]": 1},
                      "get_path": "crm/account/get/{id}", "label": "name"},
    }}
    reports = [{"name": "B", "filename": "B.csv", "path": "crm/lead/list",
                "columns": [{"field": "company_id", "header": name, "transform": "lookup",
                             "lookup": name} for name in config["lookups"]]}]

    class Source:
        name = "Current"
        calls = 0

        def records(self, path, params):
            if path == "crm/lead/list":
                return [{"company_id": 42}]
            return [] if params or not self.name else [{"id": 42, "name": self.name}]

        def get(self, path):
            self.calls += 1
            return {"id": 42, "name": self.name or "Direct"}

    source = Source()
    app.run(config, reports, tmp_path, source)
    first = (tmp_path / "current/B.csv").read_bytes()
    app.run(config, reports, tmp_path, source)
    assert source.calls == 0
    assert (tmp_path / "current/B.csv").read_bytes() == first
    source.name = "Renamed"
    app.run(config, reports, tmp_path, source)
    assert source.calls == 0
    assert "Renamed,Renamed" in (tmp_path / "current/B.csv").read_text()
    source.name = ""
    app.run(config, reports, tmp_path, source)
    assert source.calls == 1
    assert "Direct" in (tmp_path / "current/B.csv").read_text()
