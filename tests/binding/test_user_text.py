"""Messages a person reads use the numbers they use (owner, 2026-11-27)."""
from openace.binding.ui_status import user_text

U, H = ["ace0"], ["h0", "h1", "h2", "h3"]


def t(text):
    return user_text(text, U, H)


def test_internal_ids_are_reworded_one_based():
    assert t("slot ace0:1 is empty (the unit reports no filament)") == "ace0 slot 2 is empty (the unit reports no filament)"
    assert t("unit ace0 has an unresolved stop on slots [1]; run OPENACE_RECOVER") == \
        "unit ace0 has an unresolved stop on slot 2; run OPENACE_RECOVER"
    assert t("stop on slots [0, 3]") == "stop on slots 1, 4"
    assert t("load of h1<-ace0:1 failed") == "load of Head 2 from ace0 slot 2 failed"
    assert t("head h1 did not reach 220") == "Head 2 did not reach 220"
    assert t("h3: sensor clear") == "Head 4: sensor clear"


def test_command_arguments_and_plain_words_are_left_alone():
    assert t("run OPENACE_RECOVER HEAD=h1 UNIT=ace0 SLOT=1 CONFIRM=1") == "run OPENACE_RECOVER HEAD=h1 UNIT=ace0 SLOT=1 CONFIRM=1"
    assert t("Slot 2 (ELEGOO PLA Teal) ran out.") == "Slot 2 (ELEGOO PLA Teal) ran out."
    assert t("") == "" and t(None) == ""


def test_the_screen_status_uses_the_callers_interval_and_rebuilds_at_once_when_invalidated():
    """Compute audit 2026-11-28: idle rebuilds at 1 s, active at 0.25 s; an explicit change is immediate."""
    from openace.binding.ui_status import UiPublication
    now, built = [0.0], []
    pub = UiPublication(lambda: (built.append(1), {"n": len(built)})[1], lambda: now[0])
    wait = [1.0]
    pub.interval = lambda: wait[0]
    assert pub.get_status()["n"] == 1
    now[0] = 0.5
    assert pub.get_status()["n"] == 1 and len(built) == 1      # idle: not rebuilt inside a second
    wait[0] = 0.25
    assert pub.get_status()["n"] == 2                          # active: rebuilt
    wait[0] = 1.0
    now[0] = 0.6
    pub.invalidate()
    assert pub.get_status()["n"] == 3                          # a change is never held back


def test_a_dropped_link_is_a_resumable_notice_that_says_what_to_do():
    """Owner, 2026-11-28, unplug test: openACE said "cannot stop the feed assist ... unplug it now"
    about a unit that had just been unplugged, marked the pause as not resumable, and kept saying it
    after the unit was back."""
    from tests.emulator.unit_sim import UnitSim  # noqa: F401  (import check only)
    from openace.coordinator.assist import BufferAssistMixin
    from openace.coordinator.assist_state import ASSIST_UNCERTAIN

    class Unit:
        connected = False
        def snapshot(self):
            return type("S", (), {"connected": self.connected})()
        def stop_obligations(self):
            return []

    class Owner:
        unit, slot, head, state, reason = "ace0", 1, "h1", ASSIST_UNCERTAIN, "assist connection lost; stop unconfirmed"

    class Host(BufferAssistMixin):
        pass
    host = Host.__new__(Host)
    unit = Unit()
    host.units, host.buffer_owners, host.topology = {"ace0": unit}, {"h1": Owner()}, None
    alert = host.assist_alerts()[0]
    assert alert["kind"] == "link_lost" and alert["resume"] is True and alert["severity"] == "warning"
    assert "disconnected" in alert["message"] and "USB" in alert["message"] and "Resume" in alert["message"]
    assert "unplug" not in alert["message"] and "OPENACE_RECOVER" not in alert["message"]
    unit.connected = True
    assert host.assist_alerts()[0]["message"] == "The ACE reconnected. Press Resume to continue."


# ----- labels code review L1 (2026-12-09): a config section and a path keep the head id -------------------------
def test_a_config_section_keeps_its_head_id():
    text = user_text("check [openace_head h1] in openace.cfg", ["ace0"], ["h0", "h1"], {"ace0": "A"})
    assert "[openace_head h1]" in text, text


def test_a_path_keeps_its_head_id():
    text = user_text("saved to /home/pi/h1/x.cfg", ["ace0"], ["h0", "h1"], {"ace0": "A"})
    assert "/home/pi/h1/x.cfg" in text, text


def test_a_plain_head_mention_is_still_relabelled():
    text = user_text("head h1 reads no filament at its sensor", ["ace0"], ["h0", "h1"], {"ace0": "A"})
    assert text == "Head 2 reads no filament at its sensor", text
