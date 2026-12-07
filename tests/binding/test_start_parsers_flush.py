"""PURGE-03: Orca's flush header -> a flush table (one block per extruder, filament space, values as
written), from real Orca headers (tests/binding/fixtures, each a file's CONFIG_BLOCK verbatim)."""
import os
import re

import pytest

from openace.binding.start_parsers import parse_orca_flush_header

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def header(name):
    with open(os.path.join(FIXTURES, name)) as fh:
        return fh.read()


def with_line(text, key, value):
    """The real header with one line replaced (or removed when value is None)."""
    pattern = re.compile(r"^; %s = .*\n" % re.escape(key), re.M)
    assert pattern.search(text), key
    return pattern.sub("" if value is None else "; %s = %s\n" % (key, value), text)


FAST = "orca_zru_fastpurge_4x3x3.txt"
SINGLE = "orca_single_extruder_4x4.txt"
MAPPED = "orca_mapped_T3_F2_F1.txt"
ZR_H3 = "orca_zr_h3_shared_t0.txt"
PREVIEW = "orca_preview_50_shared_tools.txt"


def test_fastpurge_is_four_3x3_blocks_as_written():
    """FastPurge (ZR-Ultra): 36 values = 4 extruders x 3x3, flush_multiplier 0,1,1,1 already applied."""
    table, why = parse_orca_flush_header(header(FAST))
    assert why is None
    assert len(table.blocks) == 4 and all(len(b) == 3 and all(len(r) == 3 for r in b) for b in table.blocks)
    assert table.blocks[0] == ((0.0,) * 3,) * 3
    assert table.blocks[1][0][1] == 280.0 and table.blocks[1][1][1] == 0.0
    assert table.extruder_of == (0, 1, 2)
    assert table.destination(0) == ((0, 0), None)
    assert table.destination(1) == ((1, 1), None)
    assert table.destination(2) == ((2, 2), None)


def test_single_extruder_is_one_block_as_written():
    """PSYCHOMASK: one extruder, flush_multiplier 0.3 already in the values; F from filament_colour."""
    table, why = parse_orca_flush_header(header(SINGLE))
    assert why is None
    assert len(table.blocks) == 1 and len(table.blocks[0]) == 4
    assert table.blocks[0][0][1] == 187.0                  # as written, not x0.3
    assert table.destination(3) == ((3, 0), None)


def test_mapped_one_block_file_resolves_to_block_0():
    """T3_F2_F1: mapping on, 9 values, one multiplier, two nozzles: one block shared by every extruder."""
    table, why = parse_orca_flush_header(header(MAPPED))
    assert why is None and len(table.blocks) == 1
    assert table.tool_of == (0, 3, 3)                      # physical_extruder_map = 0,3
    assert table.destination(0) == ((0, 0), None)
    assert table.block_for(table.extruder_of[1]) == 0      # filament 1 is on extruder 1; one block
    found, why = table.destination(3)
    assert found is None and "shares" in why


@pytest.mark.parametrize("name,blocks,shared", [(ZR_H3, 4, [0]), (PREVIEW, 5, [0, 1])])
def test_a_tool_shared_by_several_filaments_has_no_entry(name, blocks, shared):
    table, why = parse_orca_flush_header(header(name))
    assert why is None and len(table.blocks) == blocks and len(table.blocks[0]) == 5
    for tool in shared:
        found, why = table.destination(tool)
        assert found is None and "T%d" % tool in why


def test_block_count_falls_back_to_the_nozzle_count():
    """Fast purge mode splits by flush_multiplier_fast, which the header leaves out."""
    table, why = parse_orca_flush_header(with_line(header(FAST), "flush_multiplier", "1"))
    assert why is None and len(table.blocks) == 4


@pytest.mark.parametrize("change", [
    ("flush_volumes_matrix", ",".join(["280"] * 35)),           # 35 values
    ("filament_map", "1,2"),                                    # F=2: 36/4 = 9 blocks, no such count
    ("flush_volumes_matrix", ",".join(["0"] * 35 + ["-1"])),     # negative
    ("flush_volumes_matrix", ",".join(["0"] * 35 + ["x"])),      # not a number
])
def test_a_malformed_header_gives_no_table_and_a_reason(change):
    table, why = parse_orca_flush_header(with_line(header(FAST), *change))
    assert table is None and why


@pytest.mark.parametrize("value", [None, ""])
def test_several_blocks_without_a_usable_filament_map_are_malformed(value):
    """Review 1: with no filament_map every filament would read block 0 (all zero in FastPurge)."""
    table, why = parse_orca_flush_header(with_line(header(FAST), "filament_map", value))
    assert table is None and why


def test_an_extruder_below_1_in_the_filament_map_is_malformed():
    """Review 3: mapping on (T3_F2_F1); filament_map 0 would wrap to the last physical tool."""
    table, why = parse_orca_flush_header(with_line(header(MAPPED), "filament_map", "0,2,2"))
    assert table is None and why


def test_the_malformed_reason_claims_no_extruder_count():
    """Review 4: the header does not say how many extruders a bad matrix was meant for."""
    _table, why = parse_orca_flush_header(with_line(header(FAST), "flush_volumes_matrix", ",".join(["280"] * 35)))
    assert why == "35 values do not split into whole 3x3 tables for 3 filaments"
    _table, why = parse_orca_flush_header(with_line(header(FAST), "filament_map", "1,2"))
    assert why == "36 values make 9 tables of 2x2, matching neither flush_multiplier (4) nor nozzle_diameter (4)"


def test_filament_colour_of_the_wrong_length_without_filament_map_is_malformed():
    text = with_line(header(SINGLE), "filament_colour", "#FFFFFF;#000000;#FF0000")
    table, why = parse_orca_flush_header(text)
    assert table is None and why


def test_no_matrix_line_is_no_table_and_no_reason():
    assert parse_orca_flush_header("; nothing here\n") == (None, None)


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
