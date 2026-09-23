from openace.model.loaded import FilamentIdentity
from openace.model.expectations import ExpectationSet, ToolExpectation, validate


def exps(declared=True):
    e = ExpectationSet()
    e.reset(declared=declared)
    e.set(ToolExpectation(0, material="PLA", temp=215, nozzle=0.4))
    return e


def test_match_within_tolerance_passes():
    r = validate(0, exps(), FilamentIdentity("PLA", nozzle_temp=210), head_nozzle=0.4, temp_tolerance=10)
    assert r.ok and r.severity == "ok"


def test_temperature_beyond_tolerance_is_error():
    r = validate(0, exps(), FilamentIdentity("PLA", nozzle_temp=240), head_nozzle=0.4, temp_tolerance=10)
    assert not r.ok and r.severity == "error"
    assert "temperature" in r.reason and "240" in r.reason and "215" in r.reason


def test_material_mismatch_is_error_even_if_temp_close():
    r = validate(0, exps(), FilamentIdentity("PETG", nozzle_temp=215), head_nozzle=0.4)
    assert not r.ok and "material" in r.reason


def test_material_comparison_is_case_insensitive():
    r = validate(0, exps(), FilamentIdentity("pla", nozzle_temp=215), head_nozzle=0.4)
    assert r.ok


def test_nozzle_mismatch_is_error():
    r = validate(0, exps(), FilamentIdentity("PLA", nozzle_temp=215), head_nozzle=0.6)
    assert not r.ok and "nozzle" in r.reason


def test_missing_expectation_warns_when_not_declared_and_errors_when_declared():
    undeclared = ExpectationSet()
    r = validate(3, undeclared, FilamentIdentity("PLA", nozzle_temp=215), head_nozzle=0.4)
    assert r.ok and r.severity == "warning" and "tool 3" in r.reason
    declared = exps(declared=True)
    r = validate(3, declared, FilamentIdentity("PLA", nozzle_temp=215), head_nozzle=0.4)
    assert not r.ok and r.severity == "error"


def test_missing_identity_is_error():
    r = validate(0, exps(), None, head_nozzle=0.4)
    assert not r.ok and "no filament identity" in r.reason


def test_purge_matrix_expansion():
    e = ExpectationSet()
    e.reset(declared=True)
    e.set(ToolExpectation(0)); e.set(ToolExpectation(1))
    e.set_purge_volumes([[0, 120], [90, 0]])
    assert e.purge_volume(0, 1) == 120
    assert e.purge_volume(1, 0) == 90
    assert e.purge_volume(0, 0) == 0
    assert e.purge_volume(5, 0) is None


def test_unknown_destination_temperature_warns():
    r = validate(0, exps(), FilamentIdentity("PLA", nozzle_temp=0), head_nozzle=0.4)
    assert r.ok and r.severity == "warning" and "temperature unknown" in r.reason
