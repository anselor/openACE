"""Orca flush header -> purge matrix (operator, 2026-09-20: prints without PURGE_VOLUMES still purge)."""
from openace.binding.start_parsers import parse_orca_flush_header


HEADER = """; some_setting = 1
; flush_multiplier = 0.3,1,1,1
; flush_volumes_matrix = 0,49,95,94,0,96,157,148,0
; flush_volumes_vector = 140,140,140
"""


def test_orca_matrix_is_read_as_from_to_with_zero_diagonal():
    matrix, multipliers = parse_orca_flush_header(HEADER)
    assert matrix == [[0.0, 49.0, 95.0], [94.0, 0.0, 96.0], [157.0, 148.0, 0.0]]
    assert multipliers == [0.3, 1.0, 1.0, 1.0]


def test_missing_or_malformed_matrix_is_no_matrix():
    assert parse_orca_flush_header("; nothing here\\n") == (None, None)
    assert parse_orca_flush_header("; flush_volumes_matrix = 0,1,2\\n") == (None, None)      # not square
    assert parse_orca_flush_header("; flush_volumes_matrix = 0,-1,2,0\\n") == (None, None)   # negative


def test_print_filaments_are_read_by_tool_with_colours_normalised():
    """PURGE-02 §B/§D: the print's filaments, for the flush-table lookup by filament."""
    from openace.binding.start_parsers import parse_orca_filaments
    text = "; filament_type = PLA;PETG;PLA\n; filament_colour = #ff8000;#000000;bogus\n"
    assert parse_orca_filaments(text) == [{"material": "PLA", "color": "FF8000"},
                                          {"material": "PETG", "color": "000000"},
                                          {"material": "PLA", "color": None}]


def test_print_filaments_absent_or_mismatched_are_none():
    from openace.binding.start_parsers import parse_orca_filaments
    assert parse_orca_filaments("; nothing\n") is None
    assert parse_orca_filaments("; filament_type = PLA;PLA\n; filament_colour = #FFFFFF\n") is None


def test_orcas_eight_digit_filament_colours_keep_rgb():
    from openace.binding.start_parsers import parse_orca_filaments
    assert parse_orca_filaments("; filament_type = PLA\n; filament_colour = #FF8000FF\n") == [
        {"material": "PLA", "color": "FF8000"}]
