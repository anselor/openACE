"""AUD-05 D4 (batch-1 review): a resume that fails shows why it failed now, not the notice from the
first failure. The notice keeps the original pause's stage and code; only its message is this
resume's stopping reason. Real selection and driver; only the failure is injected."""
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_pause_record_is_not_a_gate import paused_on_a_failed_file_change, settle_head


def test_d4_a_failed_resume_shows_why_it_failed_now(rig, tmp_path, monkeypatch):
    r, pr, events, record = paused_on_a_failed_file_change(rig, tmp_path, monkeypatch)
    original = r.obj._ui_content()['attention']
    first = original['message']
    assert 'could not be loaded' in first, first
    settle_head(r)
    real = r.obj.coordinator.resume_destination_problems
    monkeypatch.setattr(r.obj.coordinator, 'resume_destination_problems',
                        lambda d, check_thermal=True: real(d, check_thermal) + ['the nozzle wiper is missing'])
    r.run('RESUME')
    assert pr.is_paused
    shown = r.obj._ui_content()['attention']
    assert 'the nozzle wiper is missing' in shown['message'], shown
    assert shown['message'] != first and 'could not be loaded' not in shown['message'], shown
    assert shown['resume'] is True
    assert shown['code'] == original['code'] == 'feed_failed', shown
    assert r.obj.coordinator.paused['stage'] == record.pause['stage']
    assert 'ace0' not in shown['message'] and 'h0' not in shown['message'], shown


def test_d4_the_notice_is_the_reason_that_stopped_this_resume(rig, tmp_path, monkeypatch):
    """Not just the last text that passed through the resume wording helper: a stop later in the
    attempt, said plainly on the console, is what the notice shows."""
    r, pr, events, record = paused_on_a_failed_file_change(rig, tmp_path, monkeypatch)
    original = r.obj._ui_content()['attention']
    settle_head(r)

    def refuse(gcmd):
        gcmd.respond_raw("!! openace: ace0:0 handoff refused for the test; the print stays paused")
        return False
    monkeypatch.setattr(r.obj, '_resume_prepare_handoff', refuse)
    r.obj._resume_last_words = "!! openace: an older message"
    r.run('RESUME')
    assert pr.is_paused
    shown = r.obj._ui_content()['attention']
    assert shown['message'] == 'A1 handoff refused for the test; the print stays paused', shown
    assert shown['code'] == original['code']


def test_d4_a_notice_still_standing_gets_this_resumes_reason_too(rig, tmp_path, monkeypatch):
    """A resume stopped before it took the pause (recovery incomplete) updates the standing notice's
    message; its stage and code stay."""
    from openace.coordinator.recovery import RecoveryReport
    r, pr, events, record = paused_on_a_failed_file_change(rig, tmp_path, monkeypatch)
    original = r.obj._ui_content()['attention']
    monkeypatch.setattr(r.obj.coordinator, 'recover',
                        lambda head=None: RecoveryReport(False, ['unit ace0: the test holds it'], []))
    r.run('RESUME')
    assert pr.is_paused
    shown = r.obj._ui_content()['attention']
    assert 'the test holds it' in shown['message'] and 'ace0' not in shown['message'], shown
    assert shown['code'] == original['code']
