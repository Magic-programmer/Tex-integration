import importlib.util
from pathlib import Path

import pytest
from export_aspro import ExportError

spec = importlib.util.spec_from_file_location('full_check', Path(__file__).resolve().parents[1]/'tools/full_check.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Client:
    def __init__(self, pages):
        self.pages, self.calls = pages, []
    def get(self, path, params):
        self.calls.append(params['page'])
        return self.pages[params['page']]


def page(number, total, ids):
    return {'page': number, 'total_result': total, 'count': len(ids),
            'items': [{'id': value} for value in ids]}


def test_download_reuses_completed_pages(tmp_path):
    client = Client({1: page(1, 2, [1]), 2: page(2, 2, [2])})
    assert len(module.download(client, tmp_path, 'sample', 'crm/account/list', {})) == 2
    cached = Client({})
    assert len(module.download(cached, tmp_path, 'sample', 'crm/account/list', {})) == 2
    assert not cached.calls


def test_count_drift_does_not_mark_complete(tmp_path):
    client = Client({1: page(1, 2, [1]), 2: page(2, 3, [2])})
    with pytest.raises(ExportError):
        module.download(client, tmp_path, 'sample', 'crm/account/list', {})
    assert not (tmp_path/'sample/complete.json').exists()
    assert not (tmp_path/'sample.json').exists()


def test_duplicate_pages_do_not_mark_complete(tmp_path):
    client = Client({1: page(1, 2, [1]), 2: page(2, 2, [1])})
    with pytest.raises(ExportError):
        module.download(client, tmp_path, 'sample', 'crm/account/list', {})
    assert not (tmp_path/'sample/complete.json').exists()


def test_gpu_alignment_requires_count_and_anchor_matches():
    records = [{'id': 2, 'cf_16': '20', 'cf_21': 'Synthetic address B', 'cf_22': '200'},
               {'id': 1, 'cf_16': '10', 'cf_21': 'Synthetic address A', 'cf_22': '100'}]
    reference = [{'№ пп': '10', 'Адрес установки ': 'Synthetic address A', 'Мощность ГПУ (кВт)': '100'},
                 {'№ пп': '20', 'Адрес установки ': 'Synthetic address B', 'Мощность ГПУ (кВт)': '200'}]
    assert set(module.align_gpu_rows(records, reference)) == {'1', '2'}
    with pytest.raises(ExportError):
        module.align_gpu_rows(records, reference[:1])
    reference[1]['Адрес установки '] = 'Changed address'
    with pytest.raises(ExportError):
        module.align_gpu_rows(records, reference)


def test_resume_keyset_uses_saved_cursor_without_numbered_pages(tmp_path):
    class Source:
        keyset_paths = {"task/tasks/list"}
        stable_ids = False
        base_url = "https://example.invalid"
        calls = []

        def get(self, path, params):
            assert params["pagination"] == "keyset" and "page" not in params
            self.calls.append(params.get("cursor"))
            if len(self.calls) == 2:
                raise ExportError("interruption")
            if "cursor" in params:
                return {"items": [{"id": 2}], "has_more": False}
            return {"items": [{"id": 1}], "has_more": True, "next_cursor": "next"}

    source = Source()
    args = (source, tmp_path, "tasks", "task/tasks/list", {})
    with pytest.raises(ExportError, match="interruption"):
        module.download(*args)
    assert not (tmp_path / "tasks.json").exists()
    assert module.download(*args) == [{"id": 1}, {"id": 2}]
    assert source.calls == [None, "next", "next"]
