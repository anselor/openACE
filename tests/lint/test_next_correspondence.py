import importlib.util
from pathlib import Path


def test_correspondence_includes_untracked_sources_without_ignored_worktrees(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[2] / 'scripts/verify_plan_correspondence.py'
    spec = importlib.util.spec_from_file_location('plan_verifier', str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    source = tmp_path / 'openace/new.py'
    source.parent.mkdir()
    source.write_text('pass\n')
    def listing(args, **kw):
        assert '--others' in args and '--exclude-standard' in args
        return 'openace/new.py\0.worktrees/nested/openace/new.py\0'
    monkeypatch.setattr(mod.subprocess, 'check_output', listing)
    assert list(mod.walk(str(tmp_path))) == ['openace/new.py']
