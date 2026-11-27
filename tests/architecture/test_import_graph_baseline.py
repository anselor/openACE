import ast
import pathlib

from .ast_helpers import ROOT


PACKAGES = {"binding", "coordinator", "domain", "drivers", "interfaces", "model", "protocol", "transport"}
ALLOWED = {
    "binding": {"binding", "domain", "interfaces", "model"},
    "coordinator": {"coordinator", "domain", "interfaces", "model"},
    "domain": {"domain"},
    "drivers": {"drivers", "interfaces", "transport"},
    "interfaces": {"domain", "interfaces"},
    "model": {"domain", "model"},
    "protocol": {"protocol"},
    "transport": {"transport", "protocol"},
}


def _resolve(module, node):
    if isinstance(node, ast.Import):
        return [a.name for a in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    if not node.level:
        return [node.module or ""]
    parent = module.split(".")[:-1]
    base = parent[:len(parent) - node.level + 1]
    return [".".join(base + ([node.module] if node.module else []))]


def package_graph(root=ROOT):
    graph = {p: set() for p in PACKAGES}
    for path in (root / "openace").rglob("*.py"):
        module = ".".join(path.relative_to(root).with_suffix("").parts)
        owner = module.split(".")[1] if len(module.split(".")) > 1 else None
        if owner not in PACKAGES:
            continue
        for node in ast.walk(ast.parse(path.read_text(), str(path))):
            for target in _resolve(module, node):
                if target.startswith("openace.") and target.split(".")[1] in PACKAGES:
                    graph[owner].add(target.split(".")[1])
    return graph


def test_package_imports_follow_the_directed_layer_rule():
    graph = package_graph()
    violations = {owner: sorted(targets - ALLOWED[owner]) for owner, targets in graph.items()
                  if targets - ALLOWED[owner]}
    assert violations == {}


def test_import_graph_guard_rejects_a_new_dependency(tmp_path):
    root = tmp_path
    for package in PACKAGES:
        (root / "openace" / package).mkdir(parents=True, exist_ok=True)
        (root / "openace" / package / "__init__.py").write_text("")
    (root / "openace" / "model" / "bad.py").write_text("from openace.transport import session\n")
    graph = package_graph(root)
    assert "transport" not in ALLOWED["model"]
    assert "transport" in graph["model"]


def test_transport_may_share_internal_services_but_not_import_hardware_policy(tmp_path):
    root = tmp_path
    package = root / "openace" / "transport"
    package.mkdir(parents=True)
    (package / "session.py").write_text("from .delivery import DeliveryJournal\n")
    assert package_graph(root)["transport"] <= ALLOWED["transport"]
    (package / "bad.py").write_text("from openace.drivers.stop_engine import StopEngine\n")
    assert "drivers" in package_graph(root)["transport"] - ALLOWED["transport"]


def test_printer_base_does_not_reach_into_binding_or_host_store():
    path = ROOT / "klipper" / "extras" / "openace_printer_base.py"
    tree = ast.parse(path.read_text(), str(path))
    imports = [target for node in ast.walk(tree) for target in _resolve("klipper.extras.openace_printer_base", node)]
    assert not any(target.startswith("openace.binding") for target in imports)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "store":
            assert not (isinstance(node.value, ast.Attribute) and node.value.attr == "host")


def test_drivers_do_not_know_the_application_identity_type():
    for path in (ROOT / "openace" / "drivers").glob("*.py"):
        assert "FilamentIdentity" not in path.read_text(), path
