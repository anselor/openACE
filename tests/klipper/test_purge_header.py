"""PURGE-02 §B: the print's flush table and filaments come from the file header and
belong to that job's expectations only. PURGE-03: an unusable table posts one console line."""
from types import SimpleNamespace

from openace.binding.start_parsers import SlicerExpectations
from tests.klipper.loader import load_extra

import os

# The FastPurge file's CONFIG_BLOCK, verbatim (a real ZR-Ultra Orca header: 4 extruders x 3x3).
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "binding", "fixtures",
                       "orca_zru_fastpurge_4x3x3.txt")) as _fh:
    HEADER = _fh.read()


def lifecycle_for(tmp_path, text):
    path = tmp_path / "print.gcode"
    path.write_text(text)
    vsd = SimpleNamespace(get_status=lambda now: {"file_path": str(path)})
    printer = SimpleNamespace(lookup_object=lambda name, default=None: vsd if name == "virtual_sdcard" else default)
    said = []
    host = SimpleNamespace(expectations=SlicerExpectations(4), printer=printer, job={}, said=said,
                           gcode=SimpleNamespace(respond_info=said.append),
                           reactor=SimpleNamespace(monotonic=lambda: 0.0))
    return load_extra("openace_lifecycle").Lifecycle(host), host


def test_header_fills_the_jobs_table_and_filaments(tmp_path):
    lifecycle, host = lifecycle_for(tmp_path, HEADER)
    lifecycle._purge_matrix_from_file()
    exps = host.expectations.exps
    assert exps.purge_volume(0, 1) == 280.0           # block 1 (filament 1's extruder), as written
    assert not hasattr(exps, "flush_multipliers")
    assert exps.print_filaments == [{"material": "PLA", "color": "000000"},
                                    {"material": "PLA", "color": "FFFFFF"},
                                    {"material": "PLA", "color": "000000"}]
    assert host.said == []


def test_a_header_without_a_table_still_gives_the_filaments_and_says_nothing(tmp_path):
    lifecycle, host = lifecycle_for(tmp_path, "; flush_multiplier = 2\n; filament_type = PLA\n"
                                              "; filament_colour = #000000\n")
    lifecycle._purge_matrix_from_file()
    exps = host.expectations.exps
    assert exps.flush_table is None and len(exps.print_filaments) == 1
    assert host.said == []


def test_a_malformed_header_posts_one_console_line_and_the_job_goes_on(tmp_path):
    lifecycle, host = lifecycle_for(tmp_path, "; flush_multiplier = 0,1,1,1\n; nozzle_diameter = 0.4,0.4,0.4,0.4\n"
                                              "; filament_map = 1,2,3\n"
                                              "; flush_volumes_matrix = " + ",".join(["280"] * 35) + "\n"
                                              "; filament_type = PLA;PLA;PLA\n"
                                              "; filament_colour = #000000;#FFFFFF;#000000\n")
    lifecycle._purge_matrix_from_file()
    assert host.expectations.exps.flush_table is None
    assert len(host.said) == 1 and "purge table could not be read" in host.said[0]
    assert "colour rule" in host.said[0]


def test_the_table_belongs_to_its_job(tmp_path):
    lifecycle, host = lifecycle_for(tmp_path, HEADER)
    lifecycle._purge_matrix_from_file()
    assert host.expectations.exps.flush_table is not None
    host.expectations.clear()
    (tmp_path / "print.gcode").write_text("; no header\n")
    lifecycle._purge_matrix_from_file()
    assert host.expectations.exps.flush_table is None
