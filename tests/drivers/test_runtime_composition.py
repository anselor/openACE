"""ACE generations select immutable profiles; runtime behaviour is shared by composition."""
import ast
import glob
import os

from openace.drivers.ace1 import Ace1Config, Ace1Driver
from openace.drivers.ace2 import Ace2Config, Ace2Driver
from openace.drivers.profiles import ACE1, ACE2, Ace1Identity, Ace2Identity
from openace.drivers.runtime import AceConfig, AceRuntime


def test_generation_classes_only_bind_profiles_and_do_not_inherit_each_other():
    assert not issubclass(Ace1Driver, Ace2Driver)
    assert not issubclass(Ace2Driver, Ace1Driver)
    assert Ace1Driver.__bases__ == (AceRuntime,)
    assert Ace2Driver.__bases__ == (AceRuntime,)
    runtime_methods = {name for name, value in vars(AceRuntime).items() if callable(value)}
    assert runtime_methods.isdisjoint(vars(Ace1Driver))
    assert runtime_methods.isdisjoint(vars(Ace2Driver))
    assert Ace1Driver.profile is ACE1 and Ace2Driver.profile is ACE2


def test_config_aliases_and_identity_strategies_are_explicit():
    assert Ace1Config is AceConfig and Ace2Config is AceConfig
    assert isinstance(ACE1.identity, Ace1Identity)
    assert isinstance(ACE2.identity, Ace2Identity)
    assert ACE1.experimental and not ACE2.experimental


def test_no_generation_switch_flags_remain_in_driver_classes():
    forbidden = {
        "supports_motion_telemetry", "requires_buffer_assist", "supports_rollback_assist",
        "delayed_stop_guard", "recovers_errors",
    }
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    found = []
    for path in glob.glob(os.path.join(root, "openace", "drivers", "*.py")):
        tree = ast.parse(open(path).read(), path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for statement in node.body:
                names = []
                if isinstance(statement, (ast.Assign, ast.AnnAssign)):
                    targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                    names = [target.id for target in targets if isinstance(target, ast.Name)]
                for name in names:
                    if node.name == "AceProfile" and name == "recovers_errors":
                        continue                    # declared profile fact, not a runtime switch
                    if name in forbidden:
                        found.append("%s:%d %s.%s" %
                                     (os.path.basename(path), statement.lineno, node.name, name))
    assert not found, "generation switches remain:\n" + "\n".join(found)
