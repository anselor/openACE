"""A stateful ACE (V1) device for pty tests -- an openACE-built stand-in, NOT the upstream emulator.

`docs/research/phase3-source-selection.md` section 6 records that no ACEResearch checkout exists on this
machine, so the upstream V1 PTY emulator could not be integrated. This file fills the gap with the same
slot model the ACE 2 simulation uses, speaking V1's JSON framing through the production codec's own
helpers. It is SIMULATION, with the same standing as `ace2_device.py`: nothing here is evidence about an
ACE V1's real behaviour, and no V1 acceptance row may cite it.

If the upstream emulator is fetched and license-reviewed (plan task 3), `tests/drivers/test_ace1_driver.py`
runs its read-only subset against it too, selected by the `OPENACE_ACERESEARCH_EMULATOR` environment
variable, so the upstream baseline and openACE's additions stay distinguishable.
"""
from .ace2_device import Ace2Device
from .ace_frames import decode_v1_requests, encode_v1_response


class Ace1Device(Ace2Device):
    MODEL = "ACE"
    FIRMWARE = "1.2.3-sim"
    BOOT = "1.0.0-sim"

    def on_bytes(self, data):
        self.buffer.extend(data)
        out = []
        for request in decode_v1_requests(self.buffer):
            request_id = int(request.get("id", 0))
            method = str(request.get("method", ""))
            params = request.get("params") or {}
            self.requests.append((request_id, method))
            if self.offline:
                continue
            code, result = self._dispatch(method, params)
            out.append(encode_v1_response(request_id, result, code,
                                          "success" if code == 0 else "error"))
        return out

    def _dispatch(self, method, params):
        with self.lock:
            if method == "get_info":
                return 0, {"model": self.MODEL, "firmware": self.FIRMWARE, "boot_version": self.BOOT}
            if method == "get_status":
                return 0, self._status_dict()
            if method in ("feed_filament", "unwind_filament"):
                index = int(params.get("index", 0))
                slot = self.slots[index]
                if not slot.present:
                    return 4, {}
                mode = 0 if method == "feed_filament" else 1
                self._start_move({1: [(0, index)], 2: [(0, int(params.get("speed", 50)))],
                                  3: [(0, int(params.get("length", 0)))], 4: [(0, mode)]})
                return 0, {}
            if method in ("stop_feed_filament", "stop_feed_assist"):
                self._stop(int(params.get("index", 0)))
                return 0, {}
            if method == "start_feed_assist":
                index = int(params.get("index", 0))
                self._start_move({1: [(0, index)], 2: [(0, 10)], 3: [(0, 0)], 4: [(0, 2)]})
                return 0, {}
            return 0, {}

    def _status_dict(self):
        slots = []
        for index, slot in enumerate(self.slots):
            state = self._state(slot)
            slots.append({"index": index,
                          "status": "ready" if slot.present else "empty",
                          "slot_status": state,
                          "sku": slot.sku, "type": slot.material, "brand": "",
                          "rfid": 2 if slot.present else 0,
                          "color": list(slot.rgb)})
        return {"status": "busy" if any(s["slot_status"] in ("feeding", "rollback") for s in slots)
                          else "ready",
                "temp": 28, "humidity": 41, "enable_rfid": 1, "fan_speed": 0,
                "feed_assist_count": self.assist_count, "cont_assist_time": 0.0,
                "dryer_status": {"status": "stop", "target_temp": 0, "duration": 0, "remain_time": 0},
                "slots": slots}
