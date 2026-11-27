"""Real routing dependency graph; these tests do not simulate a hub collision."""
from types import SimpleNamespace
from openace.binding.resume import ResumeTransaction
from openace.model.maps import DefaultToolMap, JobMap
from openace.model.topology import Topology, Head, Unit, Destination
from tests.klipper.loader import load_extra


def test_job_alias_does_not_remove_physical_merger_dependency():
    topology = Topology({'h0': Head('h0', 'extruder'), 'h1': Head('h1', 'extruder1')},
                        {name: Unit(name, 'ace2', 'usb_serial:' + name)
                         for name in ('ace0', 'ace1', 'unrouted')})
    default = DefaultToolMap()
    default.assign(0, Destination('h0', 'ace0', 0), topology)
    default.assign(1, Destination('h0', 'ace1', 0), topology)
    default.assign(2, Destination('h1'), topology)
    job = JobMap.from_pairs([[1, 0]], default)
    cls = load_extra().OpenACE
    host = cls.__new__(cls)
    host.store = SimpleNamespace(default_map=default, topology=topology)
    host._job_map = job
    host.resume_transaction = ResumeTransaction(host)
    host._operation_sources = lambda: set()
    host.coordinator = SimpleNamespace(stop_pending={})
    host.units = {name: SimpleNamespace(driver=SimpleNamespace(stop_obligations=lambda: ()))
                  for name in ('ace0', 'ace1', 'unrouted')}
    assert {d.unit for d in job.assigned().values() if d.unit} == {'ace0'}
    assert topology.head_for_slot('ace1', 0) == 'h0'
    assert host._resume_units() == {'ace0', 'ace1'}
