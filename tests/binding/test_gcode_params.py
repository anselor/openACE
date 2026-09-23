import pytest
from openace.binding.gcode_params import (ParamError, quote_param_value, serialize_extended_params,
                                          strip_openace_tokens)
from tests.klipper.extended_params import parse_extended_params_v012, parse_extended_params_v013

ROUND_TRIP = [
    "plain.gcode",
    "my model.gcode",
    'a"b.gcode',
    "it's here.gcode",
    "back\\slash.gcode",
    "key=value.gcode",
    "  leading and trailing  ",
    "",
]


@pytest.mark.parametrize("value", ROUND_TRIP)
def test_filenames_round_trip_through_both_klipper_parsers(value):
    line = serialize_extended_params("SDCARD_PRINT_FILE", {"FILENAME": value})
    assert parse_extended_params_v012(line) == {"FILENAME": value}
    assert parse_extended_params_v013(line[len("SDCARD_PRINT_FILE "):]) == {"FILENAME": value}


@pytest.mark.parametrize("bad", ["a#b", "a;b", "a*b", "a\nb"])
def test_values_the_parser_cannot_carry_are_rejected(bad):
    with pytest.raises(ParamError, match="cannot carry"):
        quote_param_value(bad)
    with pytest.raises(ParamError):
        serialize_extended_params("SDCARD_PRINT_FILE", {"FILENAME": bad})


def test_multiple_params_keep_order_and_case():
    line = serialize_extended_params("SDCARD_PRINT_FILE_WITH_PARAMETERS",
                                     {"FILENAME": "a b.gcode", "MAP_TABLE": "0,1,2", "BED_LEVELING": "1"},
                                     order=["FILENAME", "MAP_TABLE", "BED_LEVELING"])
    assert line.startswith("SDCARD_PRINT_FILE_WITH_PARAMETERS FILENAME='a b.gcode' ")
    assert parse_extended_params_v012(line) == {"FILENAME": "a b.gcode", "MAP_TABLE": "0,1,2", "BED_LEVELING": "1"}


def test_bad_parameter_name_is_rejected():
    with pytest.raises(ParamError, match="valid Klipper extended parameter name"):
        serialize_extended_params("X", {"1BAD": "v"})


def test_strip_openace_tokens_leaves_raw_m23_text_alone():
    assert strip_openace_tokens("my model.gcode") == ("my model.gcode", {})
    rest, found = strip_openace_tokens('my model.gcode OPENACE_MAP="[[0,1],[1,1]]"')
    assert rest == "my model.gcode" and found == {"OPENACE_MAP": "[[0,1],[1,1]]"}
    rest, found = strip_openace_tokens("OPENACE_MAP=[[0,1]] dir/a\"b.gcode")
    assert rest == 'dir/a"b.gcode' and found == {"OPENACE_MAP": "[[0,1]]"}
