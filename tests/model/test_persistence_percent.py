"""PERSIST-01: any text openACE saves comes back identical through the real save_variables.

Klipper's save_variables writes with a default `configparser.ConfigParser` (BasicInterpolation): a
lone '%' makes `set()` raise, '%%' is written but read back as '%' (after which every later
SAVE_VARIABLE of ANY variable raises), and '%(x)s' is written but makes the reload raise, so the next
Klipper start fails. openACE therefore never hands it a '%' (see docs/design/2026-12-05-persist-percent.md).
"""
import ast
import importlib.util
import os

import pytest

from openace.model.loaded import FilamentIdentity
from openace.model.persistence import RuntimeState, from_document, to_document
from tests.binding.test_state_store import make_store

FIXTURE = os.path.join(os.path.dirname(__file__), "..", "fixtures", "klipper", "save_variables.py")
TEXTS = ["50% off", "50%% off", "%(x)s", "%(box_modify_t0)s", "100%", "%", "~openace-text~plain",
         '~openace-text~"50\\u0025"', "back\\slash 'quote' \"dq\" é‰\n", "plain", ""]


class _CommandError(Exception):
    pass


class _Gcmd:
    def __init__(self, params):
        self.params = params

    def get(self, key):
        return self.params[key]

    def error(self, msg):
        return _CommandError(msg)


def _real_save_variables(path):
    spec = importlib.util.spec_from_file_location("klipper_save_variables", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Printer:
        command_error = _CommandError

        def lookup_object(self, name):
            return type("G", (), {"register_command": lambda *a, **k: None})()

    class Config:
        error = RuntimeError

        def get_printer(self):
            return Printer()

        def get(self, key):
            return str(path)
    return lambda: module.SaveVariables(Config())


def _state(text):
    return RuntimeState(identities={"ace0:0": FilamentIdentity("PLA", "#FF0000", 210, 60, name=text,
                                                               vendor=text, color_name=text)},
                        unit_names={"ace0": text})


@pytest.mark.parametrize("text", TEXTS)
def test_any_text_round_trips_through_the_real_save_variables(tmp_path, text):
    boot = _real_save_variables(tmp_path / "variables.cfg")
    sv = boot()
    sv.cmd_SAVE_VARIABLE(_Gcmd({"VARIABLE": "box_modify_t0", "VALUE": "'PLA'"}))
    sv.cmd_SAVE_VARIABLE(_Gcmd({"VARIABLE": "openace_state", "VALUE": repr(to_document(_state(text)))}))
    # A vendor macro saving its own variable afterwards still works...
    sv.cmd_SAVE_VARIABLE(_Gcmd({"VARIABLE": "box_modify_t1", "VALUE": "'PETG'"}))
    # ...and so does the next start, which hands openACE back exactly the text it saved.
    store = make_store()
    assert store.load_document(boot().allVariables["openace_state"]) == []
    assert store.document_status == "ok"
    assert store.unit_names == {"ace0": text}
    ident = store.identities["ace0:0"]
    assert (ident.name, ident.vendor, ident.color_name) == (text, text, text)


@pytest.mark.parametrize("text", TEXTS)
def test_a_saved_document_contains_no_percent_sign_and_decodes_exactly(text):
    doc = to_document(_state(text))
    assert "%" not in repr(doc)
    back = from_document(ast.literal_eval(repr(doc)))
    assert back.unit_names == {"ace0": text} and back.identities["ace0:0"].name == text


def test_a_document_written_before_the_encoding_loads_unchanged():
    old = to_document(_state("Left ACE"))
    old["units"] = [{"id": "ace0", "name": "Left ACE é ~x"}]
    old["identities"]["ace0:0"]["name"] = "~openace-text~not json"      # never written by a real build
    back = from_document(old)
    assert back.unit_names == {"ace0": "Left ACE é ~x"}
    assert back.identities["ace0:0"].name == "~openace-text~not json"
