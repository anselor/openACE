"""PURGE-03: in a print, the slicer's purge comes from the destination filament's extruder block of
Orca's header, as written (no multiplier on top). Real headers from tests/binding/fixtures."""
import os

import pytest

from openace.binding.start_parsers import parse_orca_filaments, parse_orca_flush_header
from openace.domain.purge_rule import purge_rule
from openace.model.expectations import ExpectationSet
from openace.model.loaded import FilamentIdentity

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "binding", "fixtures")
BLACK = FilamentIdentity("PLA", "#000000", 210, 60)
WHITE = FilamentIdentity("PLA", "#FFFFFF", 210, 60)


def fixture_text(name):
    with open(os.path.join(FIXTURES, name)) as fh:
        return fh.read()


def job_from(rig, name, text=None):
    text = fixture_text(name) if text is None else text
    table, why = parse_orca_flush_header(text)
    assert why is None
    exps = ExpectationSet()
    exps.set_flush_table(table)
    exps.set_print_filaments(parse_orca_filaments(text))
    rig["coord"].set_job(None, exps)


def head_had(rig, head, material, colour):
    rig["loaded"].restore_last_through({head: {"material": material, "color": colour,
                                               "additional_colors": [], "nozzle_temp": 210}})


def plan(rig, identity, tool, head="h1"):
    return rig["coord"].resolve_purge(head, identity, True, tool, 210.0)


# FastPurge (ZR-Ultra): filaments black, white, black on extruders 0, 1, 2; block 0 all zero
# (flush_multiplier 0), blocks 1-3 280 off the diagonal. The purges run on h1 (extruder_index 1):
# the old code scaled by the purging head's multiplier, which is 0 on h0 and hid the 280.

def test_black_pla_to_black_pla_on_t0_is_the_minimum_not_280(rig):
    """The live 280 mm3 black->black regression."""
    job_from(rig, "orca_zru_fastpurge_4x3x3.txt")
    head_had(rig, "h1", "PLA", "000000")
    assert plan(rig, BLACK, 0).mm3 == 15


def test_black_pla_to_black_pla_on_t2_is_the_minimum(rig):
    """Block 2 [0][2] is 280: only the same-filament check (D1) keeps this at the minimum."""
    job_from(rig, "orca_zru_fastpurge_4x3x3.txt")
    head_had(rig, "h1", "PLA", "000000")
    found = plan(rig, BLACK, 2)
    assert found.mm3 == 15 and "same filament" in found.rule


def test_black_to_white_on_t1_is_280_from_block_1_without_a_multiplier(rig):
    job_from(rig, "orca_zru_fastpurge_4x3x3.txt")
    head_had(rig, "h1", "PLA", "000000")
    found = plan(rig, WHITE, 1)
    assert found.mm3 == 280.0 and found.rule == "print flush table"


def test_white_to_black_on_t0_honours_orcas_zero_block(rig):
    job_from(rig, "orca_zru_fastpurge_4x3x3.txt")
    head_had(rig, "h1", "PLA", "FFFFFF")
    found = plan(rig, BLACK, 0)
    assert found.mm3 == 15 and found.rule == "print flush table"


def test_the_headers_flush_multiplier_is_never_applied(rig):
    """PSYCHOMASK: flush_multiplier 0.3 is already in the values; [0][1] = 187 as written."""
    job_from(rig, "orca_single_extruder_4x4.txt")
    head_had(rig, "h1", "PLA", "FFFFFF")
    assert plan(rig, BLACK, 1).mm3 == 187.0


def test_mapped_shared_tool_uses_the_colour_rule_and_says_why(rig):
    job_from(rig, "orca_mapped_T3_F2_F1.txt")
    head_had(rig, "h1", "PLA", "000000")
    rig["coord"].config.purge_multiplier = lambda head: 1.5
    new = FilamentIdentity("PLA", "#112233", 210, 60)
    found = plan(rig, new, 3)
    expect = purge_rule({"material": "PLA", "color": "000000"}, {"material": "PLA", "color": "112233"})
    assert found.mm3 == 1.5 * expect["purge_mm3"]
    assert "T3 shares a tool" in found.rule


def test_mapped_unique_tool_reads_block_0_as_written(rig):
    job_from(rig, "orca_mapped_T3_F2_F1.txt")
    head_had(rig, "h1", "PLA", "112233")                  # filament 1's identity
    found = plan(rig, BLACK, 0)
    assert found.mm3 == 84.0 and found.rule == "print flush table"


@pytest.mark.parametrize("name", ["orca_zr_h3_shared_t0.txt", "orca_preview_50_shared_tools.txt"])
def test_a_change_to_a_shared_tool_still_selects_with_the_colour_rule(rig, name):
    coord = rig["coord"]
    assert coord.select_tool(1).ok                        # outside: h0 holds dark red PLA
    job_from(rig, name)
    coord.config.print_active = lambda: True
    assert coord.select_tool(0).ok
    expect = purge_rule({"material": "PLA", "color": "280000"}, {"material": "PLA", "color": "000000"})
    assert rig["printer"].last_purge_mm3 == expect["purge_mm3"]


def test_a_filament_list_that_does_not_match_the_table_uses_the_colour_rule(rig):
    """Review 2: two filament_type/colour entries against a 3-filament table; rows can't be matched."""
    import re
    text = fixture_text("orca_zru_fastpurge_4x3x3.txt")
    text = re.sub(r"^; filament_type = .*$", "; filament_type = PLA;PLA", text, flags=re.M)
    text = re.sub(r"^; filament_colour = .*$", "; filament_colour = #000000;#FFFFFF", text, flags=re.M)
    job_from(rig, None, text)
    head_had(rig, "h1", "PLA", "000000")
    found = plan(rig, WHITE, 1)
    expect = purge_rule({"material": "PLA", "color": "000000"}, {"material": "PLA", "color": "FFFFFF"})
    assert found.mm3 == expect["purge_mm3"] and found.mm3 != 280.0
    assert "does not match its purge table" in found.rule
