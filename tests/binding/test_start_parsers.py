import pytest
from openace.binding.start_parsers import ParseError, expand_purge_volumes, parse_openace_map


def test_parse_openace_map_accepts_pairs_and_rejects_shapes():
    assert parse_openace_map("[[0,3],[1,3],[2,0]]") == [[0, 3], [1, 3], [2, 0]]
    assert parse_openace_map("[]") == []
    for bad in ["[[0,3,1]]", "[[0,\"3\"]]", "[[true,1]]", "[[-1,0]]", "{\"a\":1}", "[0,1]", "not json",
                "[" + ",".join("[%d,0]" % i for i in range(300)) + "]"]:
        with pytest.raises(ParseError):
            parse_openace_map(bad)
    with pytest.raises(ParseError, match="too long"):
        parse_openace_map("[" + "[0,1]," * 1000 + "[0,1]]")


def test_expand_purge_volumes_variants():
    assert expand_purge_volumes([50.0], 2) == [[0.0, 50.0], [50.0, 0.0]]
    assert expand_purge_volumes([10.0, 20.0], 2) == [[0.0, 20.0], [10.0, 0.0]]
    m3 = expand_purge_volumes([1.0, 2.0, 3.0, 10.0, 20.0, 30.0], 3)
    assert m3[0][1] == 21.0 and m3[1][0] == 12.0 and m3[2][2] == 0.0
    assert expand_purge_volumes([1.0, 2.0, 10.0, 20.0], 2) == [[0.0, 10.0], [2.0, 0.0]]
    hh = [0.0, 100.0, 200.0, 100.0, 0.0, 300.0, 200.0, 300.0, 0.0]
    m = expand_purge_volumes(hh, 3)
    assert m[0][1] == 100.0 and m[1][2] == 300.0 and m[2][2] == 0.0
    asym = [0.0, 5.0, 7.0, 0.0]
    m = expand_purge_volumes(asym, 2)
    assert m[1][0] == 5.0 and m[0][1] == 7.0
    with pytest.raises(ParseError):
        expand_purge_volumes([1.0, 2.0, 3.0], 2)


def test_matrix_dimension_is_bounded_before_allocation():
    with pytest.raises(ParseError, match="outside 1..256"):
        expand_purge_volumes([1.0], 257)
