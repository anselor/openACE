"""Native suspension must not depend on a subsequent G-code command or its mutex."""
from types import SimpleNamespace

from tests.klipper.fake_klippy import FakeReactor


def host_with_reader(acknowledge):
    from openace.binding.suspension import NativeSuspension
    reactor = FakeReactor()
    sd = SimpleNamespace(active=True, must_pause_work=False)
    sd.is_active = lambda: sd.active
    sd.is_cmd_from_sd = lambda: True
    calls, shutdowns = [], []
    def send():
        calls.append(True)
        if acknowledge(len(calls)):
            sd.must_pause_work = True
    pr = SimpleNamespace(send_pause_command=send, pause_command_sent=False)
    objects = {"virtual_sdcard": sd, "pause_resume": pr}
    printer = SimpleNamespace(lookup_object=lambda name, default=None: objects.get(name, default),
                              is_shutdown=lambda: bool(shutdowns),
                              invoke_shutdown=lambda reason: shutdowns.append(reason))
    host = SimpleNamespace(printer=printer, reactor=reactor, _job_generation=1,
                           job_active=True, last_error=None)
    return NativeSuspension(host), host, sd, calls, shutdowns


def test_suspension_failure_retries_next_turn_then_shuts_down_once():
    service, host, sd, calls, shutdowns = host_with_reader(lambda count: False)
    service.request("filament fault")
    assert len(calls) == 1 and shutdowns == []
    host.reactor.advance(0.01)
    assert len(calls) == 2 and len(shutdowns) == 1
    host.reactor.advance(1)
    assert len(shutdowns) == 1


def test_native_pending_pause_handshake_is_enough_without_is_paused():
    service, host, sd, calls, shutdowns = host_with_reader(lambda count: True)
    service.request("filament fault")
    host.reactor.advance(1)
    assert len(calls) == 1 and shutdowns == []


def test_second_request_can_establish_suspension_without_shutdown():
    service, host, sd, calls, shutdowns = host_with_reader(lambda count: count == 2)
    service.request("filament fault")
    host.reactor.advance(0.01)
    assert len(calls) == 2 and shutdowns == []


def test_stale_retry_cannot_suspend_or_shutdown_a_new_job():
    service, host, sd, calls, shutdowns = host_with_reader(lambda count: False)
    service.request("old fault")
    host._job_generation += 1
    host.reactor.advance(0.01)
    assert len(calls) == 1 and shutdowns == []


def test_standalone_fault_never_suspends_the_reader():
    service, host, sd, calls, shutdowns = host_with_reader(lambda count: False)
    host.job_active = False
    service.request("standalone failure")
    host.reactor.advance(0.01)
    assert calls == [] and shutdowns == []


def test_request_between_sd_lines_cannot_enter_the_blocking_native_handler():
    service, host, sd, calls, shutdowns = host_with_reader(lambda count: False)
    sd.is_cmd_from_sd = lambda: False
    service.request("fault between file lines")
    assert calls == [], "do_pause waits for the reader when cmd_from_sd is false"
    assert sd.must_pause_work
    pr = host.printer.lookup_object("pause_resume")
    assert pr.sd_paused and pr.pause_command_sent
    host.reactor.advance(0.01)
    assert shutdowns == []


def test_a_later_fault_after_resuming_requests_native_suspension_again():
    service, host, sd, calls, shutdowns = host_with_reader(lambda count: True)
    service.request("first fault")
    sd.must_pause_work = False
    service.request("fault after resume")
    assert len(calls) == 2 and sd.must_pause_work


def test_stale_is_paused_is_cleared_before_the_native_request_hides_the_running_reader():
    service, host, sd, calls, shutdowns = host_with_reader(lambda count: True)
    pr = host.printer.lookup_object("pause_resume")
    pr.is_paused = pr.pause_command_sent = True
    service.request("new fault while the file is still running")
    assert not pr.is_paused
    assert sd.must_pause_work and calls == [True]
