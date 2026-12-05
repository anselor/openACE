"""PURGE-02 §B: the print's flush table, multipliers and filaments come from the file header and
belong to that job's expectations only (the multiplier is never carried into the next job)."""
from types import SimpleNamespace

from openace.binding.start_parsers import SlicerExpectations
from tests.klipper.loader import load_extra

HEADER = """; flush_multiplier = 0.5
; flush_volumes_matrix = 0,49,94,0
; filament_type = PLA;PETG
; filament_colour = #000000;#ffffff
"""


def lifecycle_for(tmp_path, text):
    path = tmp_path / "print.gcode"
    path.write_text(text)
    vsd = SimpleNamespace(get_status=lambda now: {"file_path": str(path)})
    printer = SimpleNamespace(lookup_object=lambda name, default=None: vsd if name == "virtual_sdcard" else default)
    host = SimpleNamespace(expectations=SlicerExpectations(4), printer=printer, job={},
                           reactor=SimpleNamespace(monotonic=lambda: 0.0))
    return load_extra("openace_lifecycle").Lifecycle(host), host


def test_header_fills_the_jobs_table_multipliers_and_filaments(tmp_path):
    lifecycle, host = lifecycle_for(tmp_path, HEADER)
    lifecycle._purge_matrix_from_file()
    exps = host.expectations.exps
    assert exps.purge_volume(0, 1) == 49.0
    assert exps.flush_multipliers == [0.5]
    assert exps.print_filaments == [{"material": "PLA", "color": "000000"},
                                    {"material": "PETG", "color": "FFFFFF"}]
    assert not hasattr(host, "_flush_multipliers")


def test_a_header_without_a_table_still_gives_the_multiplier_and_filaments(tmp_path):
    lifecycle, host = lifecycle_for(tmp_path, "; flush_multiplier = 2\n; filament_type = PLA\n"
                                              "; filament_colour = #000000\n")
    lifecycle._purge_matrix_from_file()
    exps = host.expectations.exps
    assert exps.purge_volume(0, 0) is None
    assert exps.flush_multipliers == [2.0] and len(exps.print_filaments) == 1
