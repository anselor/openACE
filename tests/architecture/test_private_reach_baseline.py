import ast
import collections
import pathlib

from .ast_helpers import ROOT, enclosing_functions, parse


def _chain(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr); node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return list(reversed(parts))
    return []


def _kind(node):
    if isinstance(node.ctx, ast.Store):
        return "write"
    parent = getattr(node, "_parent", None)
    if isinstance(parent, ast.Call) and parent.func is node:
        return "call"
    return "read"


def _parents(tree):
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            child._parent = parent


def _aliases(fn, root_names, root_attrs):
    aliases = set(root_names)
    changed = True
    while changed:
        changed = False
        for node in ast.walk(fn):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            value = node.value
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            chain = _chain(value)
            is_owner = ((len(chain) >= 2 and tuple(chain[-2:]) in root_attrs)
                        or (isinstance(value, ast.Name) and value.id in aliases))
            if is_owner:
                for target in targets:
                    if isinstance(target, ast.Name) and target.id not in aliases:
                        aliases.add(target.id); changed = True
    return aliases


def _scan(path, receiver, source=None):
    tree = parse(path, source); _parents(tree)
    rows = collections.Counter()
    if receiver == "coordinator":
        roots, attrs = {"coordinator", "coord", "c"}, {("self", "coordinator"), ("host", "coordinator")}
    else:
        roots, attrs = {"host"}, {("self", "host")}
    for cls, fn_name, fn in enclosing_functions(tree):
        aliases = _aliases(fn, roots, attrs)
        for node in ast.walk(fn):
            if not isinstance(node, ast.Attribute) or not node.attr.startswith("_"):
                continue
            chain = _chain(node.value)
            owned = isinstance(node.value, ast.Name) and node.value.id in aliases
            owned = owned or (len(chain) >= 2 and tuple(chain[-2:]) in attrs)
            if not owned:
                continue
            key = (pathlib.Path(path).name, cls, fn_name, receiver, node.attr, _kind(node))
            rows[key] += 1
    return rows


COORDINATOR_FILES = [ROOT / "klipper" / "extras" / n for n in
                     ("openace.py", "openace_runtime.py", "openace_lifecycle.py",
                      "openace_heater.py", "openace_publication.py")]
HOST_FILES = [ROOT / "klipper" / "extras" / n for n in
              ("openace_runtime.py", "openace_lifecycle.py", "openace_heater.py",
               "openace_publication.py", "openace_printer_base.py",
               "openace_printer_zr_ultra.py")]

# Generated from the current production tree. The test permits deletion, never a new key or count.
BASELINE = {('openace_heater.py', 'HeaterRouting', 'failed_standby', 'host', '_reconcile_print_state', 'call'): 1,
 ('openace_heater.py', 'HeaterRouting', 'handler', 'host', '_active_head', 'call'): 1,
 ('openace_heater.py', 'HeaterRouting', 'handler', 'host', '_checkpoint', 'call'): 4,
 ('openace_heater.py', 'HeaterRouting', 'handler', 'host', '_current_tool', 'read'): 1,
 ('openace_heater.py', 'HeaterRouting', 'handler', 'host', '_job_map', 'read'): 1,
 ('openace_heater.py', 'HeaterRouting', 'handler', 'host', '_pending_temp', 'read'): 1,
 ('openace_heater.py', 'HeaterRouting', 'handler', 'host', '_require_established', 'call'): 1,
 ('openace_heater.py', 'HeaterRouting', 'idle_standby', 'host', '_reconcile_print_state', 'call'): 1,
 ('openace_heater.py', 'HeaterRouting', 'make_wrapper', 'host', '_active_head', 'call'): 1,
 ('openace_heater.py', 'HeaterRouting', 'make_wrapper', 'host', '_checkpoint', 'call'): 4,
 ('openace_heater.py', 'HeaterRouting', 'make_wrapper', 'host', '_current_tool', 'read'): 1,
 ('openace_heater.py', 'HeaterRouting', 'make_wrapper', 'host', '_job_map', 'read'): 1,
 ('openace_heater.py', 'HeaterRouting', 'make_wrapper', 'host', '_pending_temp', 'read'): 1,
 ('openace_heater.py', 'HeaterRouting', 'make_wrapper', 'host', '_require_established', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_activate', 'host', '_job_activated_at', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_activate', 'host', '_job_closing', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_activate', 'host', '_job_established', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_activate', 'host', '_job_generation', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_activate', 'host', '_job_map', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_activate', 'host', '_job_seen_busy', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_activate', 'host', '_staged', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_activate', 'host', '_sync_routing', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_arm_poll', 'host', '_poll_stopped', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_arm_poll', 'host', '_poll_timer', 'read'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_clear_job', 'host', '_job_closing', 'read'): 3,
 ('openace_lifecycle.py', 'Lifecycle', '_clear_job', 'host', '_job_closing', 'write'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_clear_job', 'host', '_job_generation', 'read'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_clear_job_state', 'host', '_interrupted_start', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_clear_job_state', 'host', '_job_established', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_clear_job_state', 'host', '_job_map', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_clear_job_state', 'host', '_pending_fault', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_clear_job_state', 'host', '_pending_temp', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_clear_job_state', 'host', '_staged', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_clear_job_state', 'host', '_sync_routing', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_install_lifecycle_hooks', 'host', '_job_depth', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_install_lifecycle_hooks', 'host', '_job_depth', 'write'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_install_lifecycle_hooks', 'host', '_poll_timer', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_install_lifecycle_hooks', 'host', '_poll_timer', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_install_lifecycle_hooks', 'host', '_prepare_resume', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_install_lifecycle_hooks', 'host', '_reconcile_print_state', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_install_lifecycle_hooks', 'host', '_start_in_progress', 'write'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_make_m23_wrapper', 'host', '_job_depth', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_make_m23_wrapper', 'host', '_reconcile_print_state', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_make_m23_wrapper', 'host', '_staged', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_make_m24_wrapper', 'host', '_job_depth', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_make_m24_wrapper', 'host', '_job_depth', 'write'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_make_m24_wrapper', 'host', '_reconcile_print_state', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_make_m24_wrapper', 'host', '_staged', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_make_m24_wrapper', 'host', '_staged', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_make_m24_wrapper', 'host', '_start_in_progress', 'write'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_make_start_wrapper', 'host', '_job_depth', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_make_start_wrapper', 'host', '_job_depth', 'write'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_make_start_wrapper', 'host', '_reconcile_print_state', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_make_start_wrapper', 'host', '_start_in_progress', 'write'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_mark_unestablished', 'host', '_job_established', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_mark_unestablished', 'host', '_job_map', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_mark_unestablished', 'host', '_staged', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_note_start_state', 'host', '_job_seen_busy', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_poll_print_state', 'host', '_poll_stopped', 'read'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_poll_print_state', 'host', '_reconcile_print_state', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_preflight_job', 'host', '_unit_blocked', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_purge_matrix_from_file', 'host', '_flush_multipliers', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_reconcile_print_state', 'host', '_assist_off_for_pause', 'write'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_reconcile_print_state', 'host', '_job_established', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_reconcile_print_state', 'host', '_job_seen_busy', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_reconcile_print_state', 'host', '_mark_unestablished', 'call'): 2,
 ('openace_lifecycle.py', 'Lifecycle', '_reconcile_print_state', 'host', '_start_in_progress', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_require_established', 'host', '_job_established', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_require_established', 'host', '_reconcile_print_state', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_require_established', 'host', '_refuse', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_staged_for', 'host', '_staged', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_staged_for', 'host', '_staged', 'write'): 3,
 ('openace_lifecycle.py', 'Lifecycle', '_stop_lifecycle_poll', 'host', '_poll_stopped', 'write'): 1,
 ('openace_lifecycle.py', 'Lifecycle', '_stop_lifecycle_poll', 'host', '_poll_timer', 'read'): 2,
 ('openace_lifecycle.py', 'Lifecycle', 'cancel', 'host', '_job_depth', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', 'cancel', 'host', '_job_depth', 'write'): 2,
 ('openace_lifecycle.py', 'Lifecycle', 'cancel', 'host', '_reconcile_print_state', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', 'cancel', 'host', '_start_in_progress', 'write'): 2,
 ('openace_lifecycle.py', 'Lifecycle', 'cmd_JOB_CLEAR', 'host', '_reconcile_print_state', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', 'cmd_JOB_MAP', 'host', '_job_established', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', 'cmd_JOB_MAP', 'host', '_reconcile_print_state', 'call'): 1,
 ('openace_lifecycle.py', 'Lifecycle', 'handler', 'host', '_job_depth', 'read'): 3,
 ('openace_lifecycle.py', 'Lifecycle', 'handler', 'host', '_job_depth', 'write'): 4,
 ('openace_lifecycle.py', 'Lifecycle', 'handler', 'host', '_reconcile_print_state', 'call'): 3,
 ('openace_lifecycle.py', 'Lifecycle', 'handler', 'host', '_staged', 'read'): 1,
 ('openace_lifecycle.py', 'Lifecycle', 'handler', 'host', '_staged', 'write'): 2,
 ('openace_lifecycle.py', 'Lifecycle', 'handler', 'host', '_start_in_progress', 'write'): 4,
 ('openace_lifecycle.py', 'Lifecycle', 'resume', 'host', '_prepare_resume', 'call'): 1,
 ('openace_publication.py', 'Publication', 'apply_result', 'host', '_arm_retry', 'call'): 1,
 ('openace_publication.py', 'Publication', 'apply_result', 'host', '_requested_revision', 'read'): 1,
 ('openace_publication.py', 'Publication', 'apply_result', 'host', '_stop_publication', 'call'): 1,
 ('openace_publication.py', 'Publication', 'arm_retry', 'host', '_retry_timer', 'read'): 2,
 ('openace_publication.py', 'Publication', 'arm_retry', 'host', '_retry_timer', 'write'): 1,
 ('openace_publication.py', 'Publication', 'on_result', 'host', '_apply_publish_result', 'call'): 1,
 ('openace_publication.py', 'Publication', 'publish', 'host', '_publish_seq', 'read'): 2,
 ('openace_publication.py', 'Publication', 'publish', 'host', '_publish_seq', 'write'): 1,
 ('openace_publication.py', 'Publication', 'publish', 'host', '_requested_revision', 'write'): 1,
 ('openace_publication.py', 'Publication', 'start', 'host', '_make_runner', 'call'): 1,
 ('openace_publication.py', 'Publication', 'start', 'host', '_make_transport', 'call'): 1,
 ('openace_publication.py', 'Publication', 'start', 'host', '_publisher_generation', 'read'): 1,
 ('openace_publication.py', 'Publication', 'start', 'host', '_publisher_generation', 'write'): 1,
 ('openace_publication.py', 'Publication', 'stop', 'host', '_retry_timer', 'read'): 2,
 ('openace_runtime.py', '', 'build_coordinator', 'host', '_assist_fault', 'read'): 1,
 ('openace_runtime.py', '', 'build_coordinator', 'host', '_persist_candidate', 'call'): 2,
 ('openace_runtime.py', '', 'save_distances', 'host', '_persist_candidate', 'call'): 1,
 ('openace_runtime.py', '', 'save_path', 'host', '_persist_candidate', 'call'): 1,
 ('openace_runtime.py', 'RoutingAdapter', 'selection_for', 'coordinator', '_head_tool', 'read'): 1}


def current_reaches():
    rows = collections.Counter()
    for path in COORDINATOR_FILES:
        rows.update(_scan(path, "coordinator"))
    for path in HOST_FILES:
        rows.update(_scan(path, "host"))
    return rows


def test_private_reaches_do_not_grow():
    actual = current_reaches()
    unknown = {k: v for k, v in actual.items() if k not in BASELINE or v > BASELINE[k]}
    assert not unknown, "new production private reaches:\n" + "\n".join(
        "%r -> %d (allowed %d)" % (k, v, BASELINE.get(k, 0)) for k, v in sorted(unknown.items()))


def test_host_has_zero_private_coordinator_reaches():
    reaches = {key: count for key, count in current_reaches().items()
               if key[3] == "coordinator"}
    assert reaches == {}


def test_private_reach_guard_catches_aliases_calls_writes_and_new_functions(tmp_path):
    path = tmp_path / "openace_runtime.py"
    source = '''
class X:
    def first(self):
        c = self.coordinator
        c._head_for_op
        c._pause()
        c._unresolved = {}
    def second(self, coordinator):
        coordinator._head_for_op
'''
    rows = _scan(path, "coordinator", source)
    assert (path.name, "X", "first", "coordinator", "_head_for_op", "read") in rows
    assert (path.name, "X", "first", "coordinator", "_pause", "call") in rows
    assert (path.name, "X", "first", "coordinator", "_unresolved", "write") in rows
    assert (path.name, "X", "second", "coordinator", "_head_for_op", "read") in rows


def test_host_guard_catches_an_extracted_collaborator(tmp_path):
    path = tmp_path / "openace_lifecycle.py"
    rows = _scan(path, "host", "class L:\n def f(self):\n  h=self.host\n  h._job_map = None\n")
    assert (path.name, "L", "f", "host", "_job_map", "write") in rows
