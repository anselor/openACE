# Drying sensor capture for H1 (DRY-02)

Status: design proposal, revision 5 (2026-12-04: two last review fixes); revision 4: final review of
15972c9, items A-D; revision 3: re-review of 07e0b16; revision 2: review of a696b3b; see §6). Docs only. Base: `wip/int-2` at 982137e.
Serves DRY-01 (`2026-12-01-humidity-drying.md`) §0 "Which reading, and how fine", §1.4 "The H1 gate",
§1.7, and §6 hardware run **H1**; the same capture serves H2-H5 and H9. Lead default (2026-12-04; the owner may override):
`OPENACE_DRY_CAPTURE` stays in R1 as a permanent diagnostic.

## 0. Problem

H1 needs, at the drying plan's own sample spacing, GET_STATUS fields 3/4 **with their protobuf wire
types**, the GET_TEMP readings, and the dryer state. None of this can be captured today:

- openACE owns the ACE's USB port while Klipper runs; nothing else may talk to it.
- `V2Framing.response_to_common` (`openace/protocol/v2.py:309`) keeps only decoded values. `pb_decode`
  knows each field's wire type (0 varint, 5 fixed32, 1 fixed64) but `_fval` drops it, so an integer
  24 and a float 24.0 look the same afterwards. It also reads every fixed32 as a float
  (`v2.py:118-123`), which is wrong if the firmware packs an integer there.
- Nothing sends `get_temp` (it is in `OBSERVATION_METHODS`, `openace/drivers/runtime.py:65`, but unused).
- `openace_dryer.units[u]` publishes whole-% `humidity` and `temp` only, with no wire type.
- The GET_TEMP field names in `v2.py:333` are **unverified** (`ace-hardware-observed.md`, "Environmental":
  local firmware notes describe a different seven-field layout). So the capture records field numbers,
  not names, every field the reply carries, and the analysis does not assume which field is which.

## 1. Design

### 1.1 Protocol (core, `openace/protocol/`)

- `Response` (`openace/protocol/common.py:18`) gains `payload: Optional[bytes] = None`. `V2Framing.decode`
  sets it to the frame's payload bytes (the object already exists; no copy, no decode). V1 leaves it None.
- New pure function `v2.wire_fields(payload, skip=()) -> dict`: `pb_decode(payload, strict=False)` turned
  into `{"<field>": [[wire_type, value, raw_hex], ...]}`. `raw_hex` is the field's own bytes for
  fixed32/fixed64 (so the analysis can re-read them as an integer) and for length-delimited values;
  varints carry no raw. Every repeat is kept; fields in `skip` are left out. A NaN or infinite float is
  written as the string `"nan"`, `"inf"` or `"-inf"`, so every record is strict JSON
  (`json.dumps(..., allow_nan=False)`). Malformed input gives what decoded; the record also keeps the
  whole payload hex.

`response_to_common` is unchanged: the normal path decodes exactly as today.

### 1.2 Driver (core, `openace/drivers/sensor_log.py`, class `SensorLog`)

Named to stay clear of `UnitRuntime._captures` (`runtime.py:613`) and `capture_mm`. One `SensorLog` per
unit at most, owned by the unit's runtime like `DryerControl`. It builds JSON-safe records and hands them
to `sink(record)`; it reports its end once through `on_end(reason, samples)`. Both callables, and the
wall clock `wall()` (epoch seconds), are supplied by the binding. Core does no file I/O and knows no
printer.

- **Status: no new traffic.** In `_on_status`, after the `result.ok` check (a refused admission also
  reaches `_on_status`, `runtime.py:574-579`, and must not be recorded), the reply goes to
  `log.on_status(response, now)`, which keeps a reference to the last payload and its time; nothing is
  decoded until a sample is due. With no log active this is one `None` check per poll.
- **GET_TEMP: one request per interval.** `UnitRuntime.poll()` calls `log.tick(now)` **before** its early
  return (`runtime.py:568`), so a log ends on time even while a status read is in flight; `tick` does its
  own connected check. When a sample is due, the last status payload is fresh (`<= DRYER_FRESH_S`) and no
  log request is in flight, it sends one ordinary `get_temp` through `session.send` (never priority).
  The session's single-request rule (`WIRE_WAIT_S`, `_awaiting_reply`) serialises it behind the status
  poll and every other request; stops stay priority with their reserved admission slot.
- **Cost to motion, bounded.** If `has_active_operation()` is true when a sample is due, the sample holds
  the status fields only, with `"temp": {"skipped": "unit busy"}`. During a print this is **every**
  sample (buffer assist keeps the unit active for the whole print, `runtime.py:608`). A GET_TEMP written
  just before an operation starts delays that operation's first request by its reply (20-170 ms), at
  most `WIRE_WAIT_S` = 0.25 s; stops are never delayed. A GET_TEMP that fails or times out is recorded as
  `"temp": {"error": "..."}`; it never counts toward the status-failure tolerance and never faults the
  unit.
- **Record** (one per interval):
  ```json
  {"kind": "sample", "n": 12, "wall": "2026-12-04T10:04:00", "elapsed_s": 240.3,
   "status": {"age_s": 1.1, "fields": {"3": [[0, 24]], "4": [[0, 41]], "2": [[2, "0802...", "0802..."]]},
              "dryer_fields": {"1": [[0, 1]], "2": [[0, 45]]},
              "dryer": {"state": "starting", "target_c": 45, "remaining_minutes": 28.0},
              "hex": "..."},
   "temp": {"fields": {"1": [[5, 27.5, "0000dc41"]], "6": [[5, 40.25, "00002142"]]}, "hex": "..."}}
  ```
  `status.fields` holds every top-level field except 9 (slots); `dryer_fields` is field 2 decoded the
  same way; `dryer` is the normal decoded state from `dryer_status()`, so the analysis splits the run into
  unheated, heated and cool-down phases without a person marking it.
- **Start and end records.** `{"kind": "start", "unit": "ACE B", "firmware": ..., "interval_s",
  "minutes", "wall"}` and exactly one `{"kind": "end", "reason": ..., "samples": n}`.
- **Ending is idempotent; the first reason wins.** `end(reason)` sets the log ended, writes the end
  record (unless the sink is what failed), calls `on_end` once, and every later `end` is a no-op. Reasons
  and where each comes from:

  | Reason | Source |
  |---|---|
  | `time up` | `tick` past the deadline |
  | `stopped` | `OPENACE_DRY_CAPTURE_STOP` |
  | `unit disconnected` | `on_connection` with `connected` false for the log's session |
  | `session changed` | `on_connection` with `connected` true and a session other than the log's (a reconnect, or a renewal, `session.py:345`); `tick` also checks the session id |
  | `unit closed: <reason>` | `UnitRuntime.close(reason)`, e.g. identification failed (`runtime.py:272`) |
  | `Klipper stopped` | the binding, on `klippy:shutdown` / `klippy:disconnect`, before `_stop_units` |
  | `write failed` | the sink raised |

  On shutdown the binding ends the log first, so the later `_stop_units` → `driver.close`
  (`openace.py:762-764`, `876-890`) finds it ended and adds nothing.
- **Sink errors stay in the log.** Core wraps every `sink()` call in `try/except Exception`; on an
  exception it ends the log with `write failed` (no end record is attempted) and `on_end` reports it
  once. Polling, the dryer and the unit carry on.
- **Not saved.** A Klipper restart ends a log; a file without an end record is read as truncated.
- **ACE 1** (no humidity, `profile.dryer_humidity` false) is refused: "ACE A reports no humidity".

### 1.3 Binding (`klipper/extras/openace.py`, generic Klipper, nothing printer-specific)

- `OPENACE_DRY_CAPTURE UNIT=<label> [MINUTES=110 (1..1440)] [INTERVAL=20 (10..600 s)]`. The default
  interval is the plan's `TICK_S` (20 s). One log per unit; a second start is refused while one runs.
  Labels via `apply_label_params`. Reply: "openACE: recording ACE B's dryer sensors every 20 s for 110
  minutes to openace-dry-capture-B-20261204-1001.jsonl". While ACE B is busy (a print), the reply adds:
  "ACE B is busy, so samples hold the status reading only until it is idle."
- `OPENACE_DRY_CAPTURE_STOP UNIT=<label>`: "openACE: stopped recording ACE B; 47 samples".
  Every end reports once through `on_end`: "openACE: stopped recording ACE B (unit disconnected);
  47 samples".
- File: `<logs>/openace-dry-capture-<letter>-<YYYYmmdd-HHMM>.jsonl`, `<logs>` being the directory of
  `printer.get_start_args()["log_file"]` (Moonraker's logs folder, so it downloads from the web UI). If
  Klipper has no log file the start is refused in words. The file is opened with exclusive create
  (`"x"`); on a clash `-2`, `-3` ... is added. One line and a flush per record, no fsync; closed in
  `on_end`.
- Every console line uses the label ("ACE B"); internal ids (`ace1`) are never shown, and the file
  records the label only (no UID).
- No status or contract change from the log itself.

### 1.4 Cost on the controller

At INTERVAL=20: one GET_TEMP per 20 s next to 10 status polls in that time (about 10 % more wire
requests while a log runs, each a 20-170 ms reply); two small `pb_decode` calls and one ~1 KB line write
per sample; one reference kept per poll. Zero cost when no log runs. H1 (110 min) is about 330 KB; a
12 h H2 run at 20 s about 2 MB (H2 may use 60 s).

### 1.5 Analysis (`scripts/h1_report.py`, stdlib only, runs on the PC)

`python3 scripts/h1_report.py <file> [--room T RH]`. Phases come from the `dryer` state:
- **unheated:** before the first `starting`;
- **heated:** from the first `starting` sample, while the state is `starting` or `keeping`;
- **cool-down:** from the first sample of the **final** run of non-heating states (anything but
  `starting` or `keeping`; `stopping` counts) that lasts at least 2 samples or reaches the end of the
  file. A missing or undecodable dryer block decodes as `stop` (`v2.py:481-500`), so a lone non-heating
  sample inside the heated phase is a glitch: it is listed in the report and does not change the
  phase.

The heat window is the first 5 heated minutes, the cool-down window the first 5 cool-down minutes. With
fewer than 5 cool-down minutes in the file, scoring uses the heat window alone and the report says so.

1. **Types, scale and plausibility, per field.**
   - Wire types seen, per field.
   - A fixed32 or fixed64 whose float values are implausible (NaN, infinite, non-zero below 1e-6 in
     magnitude, or above 1e6) is re-read from its `raw_hex` as a little-endian uint32 / uint64 and
     treated as an integer field; the report says "fixed32 (or fixed64) carrying an integer".
   - Scale inference tries each role in turn. For the temperature role, an integer field gets the
     smallest scale of 1, 10 or 100 that puts all its unheated values in -20..90 °C; for the RH role, the
     smallest that puts them in 0..100 %. A field plausible in both roles is a candidate for both. So 415
     reads as 41.5 %, step 0.1, never "integer, step 1".
   - **Cross-check:** each scaled field is compared with the other message's field for the same quantity
     (status 4 against each GET_TEMP RH candidate, status 3 against each GET_TEMP temperature
     candidate). When another scale of the field would agree with the counterpart within its step, and
     the chosen one does not, the report flags "scale mismatch" and names both readings. This catches a
     tenths field in a desiccant box below 10 % (80 read as 80 % beside a status reading of 8 %). A field
     with no agreeing counterpart is reported "scale unconfirmed"; `--room` is the check then.
   - Resolution = the smallest non-zero step between distinct scaled values (for a float, the smallest
     step seen, reported as "at least this fine").
   - Any value outside -20..90 °C (temperature) or above 100 / below 0 % RH (humidity) is listed by
     field, phase and count.
   - **Change rate:** for each field, how often the raw reading changes between consecutive samples,
     per phase. Refresh for `min_samples` is measured on the chosen groups' finest field only
     (item 6).
2. **Which temperature goes with the AHT20's RH: sensor groups, then pairs.**
   - Candidates: temperature fields are status field 3 and every GET_TEMP field plausible as a
     temperature; RH fields are status field 4 and every GET_TEMP field plausible as RH.
   - **Group by sensor.** Two temperature fields are one sensor when, at every sample of the heat and
     cool-down windows, they differ by at most `max(1 °C, q_a + q_b) + abs(slope) · skew`: `q` each field's
     step (rounding), the 1 °C floor so two fine sensors in the same air are not split by small offsets,
     `slope` the fitted rate of change in that window (°C/s), and `skew` the difference of the two
     readings' ages in the record (status `age_s` against GET_TEMP's 0; 0 for two fields of the same
     message). So status 3 in whole °C 2 s old and a GET_TEMP field in tenths reporting the same AHT20
     group together during a 2 °C/min heat-up, and box1 and box2 group when they track within about
     1 °C (neighbouring air sensors); sensors 3 °C apart stay separate. RH fields are grouped the same
     way, with `max(1 point, q_a + q_b) + abs(slope) · skew`.
   - **Score each (temperature group, RH group)** by its finest member pair. Over each window the AH and
     RH changes are taken from a least-squares line through that window's samples, as the fitted value
     at the window's end minus the fitted value at its start (not endpoint deltas):
     `score = (|ΔAH_heat| + |ΔAH_cool|) / (|ΔRH_heat| + |ΔRH_cool|)`, in g/m³ per RH point. The true pair
     moves RH a lot while its AH barely moves (heating alone does not change AH); a wrong pair moves AH
     with every RH or temperature change. The ratio tolerates the spool's own release (AH can rise about
     1.7 g/m³ over a heated run, 0.05 g in a 30 L box) and quantisation (about 0.6 g/m³ per whole step).
     The report ranks every group pair and lists their members.
   - **Null competitor.** Every scoring also includes the winning RH group paired with a constant
     temperature, the unheated mean of the winning temperature group. Its score is the AH per RH point at
     that temperature (about 0.2 g/m³ per point at 22 °C), what a temperature field that does not follow
     the box would give. With a single temperature group and a single RH group it is the only competitor.
   - **Pass:** the best group pair's score is at most a third of the best group pair that differs from it
     in its temperature group or its RH group, **and** at most a third of the null competitor's, and its
     RH falls by at least 10 points over the heated phase. Pairs inside the winning groups are never
     compared against each other for the 3x margin.
   - **Choose within the winning groups:** a same-message pair (status 3/4, or a GET_TEMP pair), finest
     first (smaller `resolution_rh`, then smaller `resolution_c`). Only when the winning groups hold no
     same-message pair is the result "cross-message", which **does not pass**: the plan never mixes
     sources (DRY-01 T26), so it cannot become `source=`.
   - Otherwise H1 is not passed and the gate stays closed.
3. **Noise**, of the chosen pair's AH and RH: the SD of the residual about a linear fit, at the capture
   spacing, over (a) the unheated hour and (b) the last 12 heated minutes (temperature steady). Both are
   reported; `sigma` is the larger.
4. **Room AH:** mean temperature, RH and AH of the unheated hour. With `--room T RH` (another
   hygrometer), the room AH from that reading and the difference are printed too.
5. **Stuck check (DRY-01 §1.7):** across the heat-up, where the chosen temperature rises by
   `HEAT_RISE_C` (5 °C), the RH must move by at least `STUCK_RH` (2 points), `drying_plan.py:444-450`.
   The report says pass or fail, so the plan's stuck rule is known not to misfire on this unit.
6. **`min_samples`: a floor, at the plan's spacing.** The plan appends one AH sample per tick,
   `TICK_S` = 20 s (`drying_plan.py:94`, `:455`, `n` at `:462`); `hum.trend` already judges every
   window with the fit's own standard error (`openace/model/humidity.py:48-66`), and `min_samples` is
   only the count below which a fit is not trusted. Sizing it from the level threshold would delay the
   falling test (`drying_plan.py:464-470`) for no gain. So:
   - Refresh uses the **finest field** of the chosen groups, so whole-% rounding is not mistaken for a
     slow sensor.
   - **Refresh** `hold`: the mean number of samples per change of that field in the heat window, where
     the reading moves several steps a minute, so a fast sensor changes nearly every sample and a sensor
     that holds its value for 60 s shows `hold` near 3. Quantisation cannot lengthen it there.
   - `min_samples = max(10, ceil(10 · hold))`, so the window holds about 10 fresh readings. It has no
     temperature term, so one value is proposed; H4's 65 °C run rechecks it.
   - **Independence, information only.** Not part of the floor: the residual autocorrelation of a fine
     field over the unheated hour measures smooth room or box drift, not the sensor (0.9 or more is
     typical and would close the gate for the best sensor while a coarse one passed). The report prints
     two numbers: `rho`, the lag-1 autocorrelation of the AH residual; and `r1d`, the lag-1
     autocorrelation of the **first differences** of the fine field's raw readings, about -0.5 for
     white noise and higher for held values, as a cross-check on `hold`.
   - **Reachability.** The plan keeps at most `TREND_WINDOW_S / TICK_S` = 180 samples
     (`drying_plan.py:455-456`) and the falling test needs at least `min_samples`
     (`drying_plan.py:464`). If the floor exceeds 150, the report says "the falling test cannot resolve
     within the 1-hour trend window; the ceiling rule cannot run", marks the proposed line as time-only
     drying, and recommends leaving `humidity_reading` None (the gate closed), which is the same
     behaviour said honestly.
   - **Information, per profile (45, 55, 65 °C):** the count the levelling rule needs to call "level" at
     the measured noise, `n` with `2·SE(n) <= AH_SLOPE_MAX / 2`, where
     `SE(n) = sigma_eff / (dt · sqrt(n(n²-1)/12))`, `dt = TICK_S / 3600` h,
     `sigma_eff = max(sigma, sigma_q(T))` and
     `sigma_q(T) = sqrt((a_rh·q_rh)² + (a_t·q_c)²) / sqrt(12)` (`a_rh = ∂AH/∂RH`, `a_t = ∂AH/∂T` at
     constant RH). Printed as "level needs about N samples at T; above 180 (the 1-hour trend window)
     the levelling rule cannot decide, so the time fallback ends the plan". This does not gate H1: with
     whole-% data `sigma_q` alone gives about 215 at 45 °C and 330 at 65 °C. It does not open the ceiling
     rule either: with the combined step of §2, whole-% RH with whole °C is gated at every profile and
     level (at 45 °C in a 25 °C room, level 5 is 3.09, level 10 is 3.34 and level 20 is 3.83 room points
     against the limit of 3), and even whole-% RH with a fine temperature is gated in a 20 °C room
     (about 3.8). Whole-% status 3/4 alone means time-only drying.
   - This departs from DRY-01 §6's "every minute": H1 runs at INTERVAL=20 so noise, `hold`, `rho` and
     `r1d` are measured at the plan's spacing.
7. The proposed profile line, e.g. `humidity_reading=HumidityReading("status", 1.0, 24, resolution_c=1.0)`,
   and the firmware version from the start record.

## 2. How the result feeds the H1 gate

- **`resolution_c`.** `HumidityReading` (`openace/drivers/profiles.py:33`) gains `resolution_c`, the
  temperature step, appended **last** with default 1.0 (`HumidityReading(source, resolution_rh,
  min_samples, resolution_c=1.0)`), so every positional constructor keeps working; an outcome that omits
  it is treated as whole °C, the conservative reading. Leaving it out is not safe: whole °C is about 5 %
  of AH (0.6-0.9 g/m³), as large as a whole-% RH step.
  - `DryingPlan._step_ah(temp, rh)` (`drying_plan.py:422`) returns the combined step
    `step_AH(T, RH) = [ah(T, RH + q_rh) - ah(T, RH)] + [ah(T + q_c, RH) - ah(T, RH)]`, used by the vent
    rule and the trend guard.
  - `DryingPlan._gated` (`drying_plan.py:480-489`) applies when **either** resolution is coarse
    (`resolution_rh >= 1` or `resolution_c >= 1`), and is evaluated **once per plan, at the ceiling
    point**, needing no reading: at the plan's set temperature `T = temp_c`, the RH the ceiling air would
    read there, `rh_T = rh_at(T, ah(room, level_rh))`; the combined step `step_AH(T, rh_T)` converted to
    room points, `rh_at(room, step_AH)`, gates when it exceeds `WHOLE_STEP_ROOM_MAX` (3). `room` is
    `room_temp_c`, or 25 °C when unknown, as today. It is computed when the plan is created or restored
    and when `room_temp_c` is set, and cached; a print cap only lowers the temperature, which makes the
    step finer, so the cached answer stays conservative. Evaluating it per tick from the box's own AH
    would move the gate with every reading (through `_ceiling` `:494`, `_time_only` `:507` and the
    `min_min` end `:538`), reset the settle window and contradict the start-of-plan message. A high level
    at 65 °C with whole °C is gated (one °C there is several room points).
  - `DryerControl._reading` adds the key; `_humidity_reading` (`openace.py:3121`) reads it with
    `.get("resolution_c", 1.0)`.
  - **No status contract change:** `humidity_reading` is in the driver's `dryer_status()` dict, not in
    the published `openace_dryer` status (`_dryer_content`, `openace.py:2640-2674`).
  - These DRY-01 code changes are part of DRY-02's implementation; the test updates are listed in §3.
- The outcome is written as `AceProfile.humidity_reading` for ACE 2 (now None), with a dated comment
  naming the capture file and firmware version. A code constant, never printer.cfg (DRY-01 T26). The
  report goes into `docs/reference/ace-hardware-observed.md` "Environmental" (the status 3/4 and
  `get_temp` rows become **H**, hardware-observed, with the field numbers, wire types, scale and sensor
  groups seen).
- With `humidity_reading` set the gate is open; coarse data keeps the hotter profiles on the coarse
  fallback through `_gated` above.
- **Source `env`:** the plan reads only status fields 3/4 today (`DryerControl.observe`). If the passing
  pair is the GET_TEMP pair, using it needs the plan's observation to take GET_TEMP each tick: a
  follow-up (the `SensorLog` sampler is the piece it reuses), decided once the H1 data is in (owner).
  Until then `source="env"` is not set and the gate stays closed.

## 3. Tests (offline)

- `tests/protocol/test_v2.py`: `Response.payload` set for V2, None for V1; `wire_fields` for varint,
  fixed32 and fixed64 (with `raw_hex`), repeats, absent fields, nested dryer block, malformed payload
  (partial + hex); a NaN/inf fixed32 written as a string and the record passing
  `json.dumps(allow_nan=False)`.
- `tests/emulator/ace2_device.py`: S5 becomes settable: GET_TEMP and status fields 3/4 can be encoded as
  varint or fixed32 with a value sequence. The constants stay the default.
- `tests/drivers/test_sensor_log.py` (simulated clock, the ACE 2 sim):
  - records at each interval with the wire types the sim sent; exactly one `get_temp` per interval in
    `sim.requests`, none when no log runs;
  - a due sample during a feed records `unit busy` and sends no `get_temp`;
  - a refused status admission (the `queued` result reaching `_on_status`) is not passed to `on_status`;
  - `tick` ends a log on time while a status read is in flight;
  - a GET_TEMP error is recorded and does not fault the unit;
  - end reasons: deadline, stop, disconnect, renewal (`session changed`), close after a failed
    identification (`unit closed: identification failed`); each gives exactly one end record and one
    `on_end`;
  - shutdown then close: one end record, reason `Klipper stopped`;
  - the sink raising: the log ends `write failed`, `on_end` once, polling and the unit continue;
  - a log never restarts after a reconnect; ACE 1 refused.
- `tests/klipper/`: command parsing and limits, label-only messages (never `ace0`/`ace1`), the busy note
  in the start reply, file name and location from `log_file`, `-2` on a name clash, refusal without a log
  file, write failure reported once, `klippy:shutdown` closes the file before `_stop_units`.
- `tests/scripts/test_h1_report.py` on synthetic files:
  - integer staircase vs fractional; a tenths varint (415 -> 41.5 %, step 0.1); a fixed32 and a fixed64
    carrying an integer; a field plausible in both roles; out-of-range values flagged;
  - scale cross-check: a tenths RH field at 8 % beside status 4 = 8 -> "scale mismatch", scale 10 chosen;
  - the three-pair search where the true pair's AH rises 2 g/m³ over the heated run and still wins by 3x;
  - **same sensor in both messages:** status 3/4 is the AHT20 in whole numbers and the GET_TEMP pair is
    the same sensor in tenths -> one group pair, passes, the finer same-message pair chosen;
  - box1/box2 reading the same air -> one temperature group, not a 3x competitor;
  - a cross-message winning group with no same-message pair -> not passed; no clear winner -> not passed;
  - scoring on fitted ends: one noisy endpoint sample does not change the ranking;
  - phases: `stopping` counts as cool-down; heat starting at minute 63 is found from the state; fewer
    than 5 cool-down minutes -> heat-window scoring, said in the report; **a lone `stop` sample (dryer
    block dropped) mid-heat is listed as a glitch and does not start cool-down**;
  - grouping with skew: whole-°C status 3 two seconds old and tenths GET_TEMP of the same sensor during a
    2 °C/min heat-up -> one group; two fine air sensors 0.3 °C apart -> one group, and the run passes;
    two sensors 3 °C apart -> two groups;
  - null competitor: one temperature group and one RH group whose temperature does not follow the box
    -> fails against the null; the true pair beats it by 3x -> passes;
  - `min_samples`: a whole-% staircase from a sensor refreshing every sample -> `hold` 1, 10; a fine
    reading held for 60 s -> `hold` near 3, 30; a fine reading with smooth drift (`rho` 0.9) and fresh
    samples -> still 10, `rho` printed as information; white-noise first differences -> `r1d` near
    -0.5; a floor above 150 -> the trend-window message and the line marked time-only;
  - the level-test `n` per profile printed as information, above 180 with the time-fallback wording,
    never failing H1 for whole-% data;
  - the stuck check; `--room`.
- DRY-01 tests updated for `resolution_c`:
  - `tests/model/drying_sim.py:8` (`FINE`) and `tests/klipper/test_drying_plans.py:14` (`FINE`) gain
    `resolution_c=0.1`, so they keep meaning "fine readings"; `WHOLE` (`drying_sim.py:9`) keeps the
    default 1.0; `tests/model/test_drying_profiles.py:52,:72` construct positionally and need no change;
  - `test_drying_profiles.py:73-74` (exact dict) gains `"resolution_c"`;
  - new: the gate is computed once per plan at the ceiling point, needs no reading, and does not change
    as the box AH moves (no settle-window reset); fine RH with whole °C and a high level at 65 °C is
    gated where the combined step exceeds 3 room points, and at 45 °C it is not;
    the vent rule and trend guard use the combined `_step_ah(temp, rh)`; `_humidity_reading` of a dict
    without `resolution_c` reads 1.0.
- Architecture: import graph and private-reach baselines (new core module, no Klipper import), status
  contract unchanged, no screen product names. `make gate` (sets
  `OPENACE_REQUIRE_UPSTREAM_EMULATOR=1`) must stay green: the V1 upstream-emulator baseline sees no new
  traffic and `payload` None.

## 4. H1 run procedure

Owner's ACE B, printer idle, no print. Deployed per the walk-every-deploy rule first.

1. The spool has sat in ACE B, lid closed, at room conditions for several hours; dryer stopped
   (`OPENACE_DRY_STOP UNIT=B`). Note the room's temperature and humidity from any other hygrometer, if
   there is one.
2. `OPENACE_DRY_CAPTURE UNIT=B MINUTES=110 INTERVAL=20`.
3. Leave it 60 minutes, lid closed, no heat.
4. At minute 60: `OPENACE_DRY UNIT=B TEMP=45 MINUTES=30` (timer mode: `TEMP=` and `MINUTES=`, no
   `HUMIDITY=`/`MODE=`, so no plan runs; 45 °C is the PLA profile H2 uses).
5. The timer runs out about minute 90; the log ends at 110 with `time up`, giving about 20 minutes of
   cool-down (the phases come from the dryer state, so the exact start minute does not matter).
6. Download `openace-dry-capture-B-*.jsonl` from the web UI's logs, run
   `python3 scripts/h1_report.py <file> [--room T RH]`, and record the outcome as in §2. H1 passes only
   when the report passes the pairing test (§1.5 item 2) with a same-message pair and the file ends with
   `time up`. The level-test counts are information, not a pass condition.

## 5. Owner questions

1. (Waits for the H1 data.) If only whole status 3/4 is available, drying stays time-only: with the
   combined step (§2) whole-% RH and whole °C are gated at every profile and level, so the GET_TEMP
   follow-up that feeds a finer pair to the plan (§2, source `env`) is the only path to the humidity
   ceiling rule. Build it once H1 shows a fine GET_TEMP pair? Recommendation: yes.

## 6. Revision log

| Finding (review of a696b3b) | Resolution |
|---|---|
| B1 pairing rule rejects the true pair; too few pairs | §1.5 item 2: every temperature-like field against every RH-like field; ratio score over heat-up and cool-down; pass at 3x and an RH fall of 10 points; cross-message best pair reported and not passed (T26). |
| B2 `min_samples` at the wrong spacing | §1.5 item 6: `dt = TICK_S` (20 s) in hours, noise at 20 s; H1 runs at INTERVAL=20 (default), departing from DRY-01 §6 "every minute"; §4 updated. |
| S3 temperature resolution | §2: `HumidityReading.resolution_c` added; `step_AH` and `sigma_q` include one temperature step; `_step_ah` updated as part of DRY-02. |
| S4 scale and type checks | §1.1 `raw_hex`; §1.5 item 1: fixed32 re-read as uint32 when implausible, scale 1/10/100 for integers (415 -> 41.5), out-of-range values flagged. |
| S5 noise only unheated | §1.5 items 3 and 6: also the last 12 heated minutes, the larger used; `min_samples` per profile, the proposed line uses 65 °C; H4 rechecks (the 65 °C sizing superseded by R2). |
| S6 exactly one end record | §1.2: idempotent `end`, first reason wins; binding ends the log before `_stop_units`; test "shutdown then close". |
| S7 sink errors | §1.2: `sink()` wrapped; `write failed` through `on_end` once; polling continues; test. |
| S8 missing end reasons | §1.2 table: `session changed` (reconnect, renewal), `unit closed: <reason>` (close, failed identification), with their sources. |
| N1 name clash | Class `SensorLog`, module `openace/drivers/sensor_log.py`; the command keeps its name `OPENACE_DRY_CAPTURE`. |
| N2 tick and refused polls | `tick` before `poll()`'s early return with its own connected check; `on_status` only after `result.ok`. |
| N3 file creation | Exclusive create with `-2`, `-3` on a clash; flush per record, no fsync. |
| N4 strict JSON, wall clock | NaN/inf as strings, `allow_nan=False`; `wall()` injected. |
| N5 room reference, stuck check | `--room T RH`; stuck check against `STUCK_RH` across a `HEAT_RISE_C` rise (§1.5 items 4-5). |
| N6 busy during a print | Start reply says samples are status-only while busy; bound stated as at most `WIRE_WAIT_S` = 0.25 s delay to an operation's first request, stops never delayed. |
| Question 2 (lead default, owner may override) | `OPENACE_DRY_CAPTURE` kept in R1 as a permanent diagnostic; question removed. |
| **Re-review of 07e0b16** | |
| R1 same sensor in both messages defeats 3x | §1.5 item 2: fields grouped by sensor (agree within `max(q, 1)` over both windows); 3x applies only between different groups; finest same-message pair chosen inside the winning groups; cross-message only when the winning groups have none; tests added. |
| R2 n > 180 closes the gate for whole-% data | §1.5 item 6: rule dropped; `min_samples` is a floor, `max(n_ind, n_step)` (10 independent samples, about 3 RH steps); the level-test `n` per profile is information with the time-fallback wording; no temperature term, so one value, rechecked in H4 (`n_step` superseded by A). |
| R3 `resolution_c` not additive | §2: appended last with default 1.0; `_humidity_reading` uses `.get(..., 1.0)`; no status contract change (`humidity_reading` is not in `_dryer_content`); §3 lists the `FINE` fixtures and the exact-dict test. |
| R4 whole-% gate ignores the temperature step | §2: `_step_ah(temp, rh)` returns the combined step; `_gated` converts it to room points against `WHOLE_STEP_ROOM_MAX` when either resolution is coarse; DRY-01 tests in §3. |
| R5 independence assumed | §1.5 items 1, 3, 6: change rate per field and lag-1 `rho` reported; `n_ind` and the level-test `sigma_eff` inflated by `(1 + rho) / (1 - rho)`; test with a reading held 60 s (the `rho` inflation superseded by revision 5, item 1). |
| R6 fragile cool-down window | §1.5 phases: cool-down from the first sample no longer `starting`/`keeping` (`stopping` included); MINUTES=110; heat-window-only scoring, stated, when cool-down is under 5 minutes. |
| R7 fixed64, roles, scale cross-check | §1.5 item 1: fixed64 re-read as uint64; scale tried per role; cross-check against the other message's field, "scale mismatch" / "scale unconfirmed". |
| R8 endpoint deltas | §1.5 item 2: changes from the fitted line's values at the window ends. |
| **Final review of 15972c9** | |
| A `min_samples` floor undefined or unreachable | §1.5 item 6: `n_step` dropped; refresh (`hold`, heat window) and `rho` (unheated hour, fine fields only) measured on the chosen groups' finest field; floor above 150 reported as "falling test cannot resolve within the 1-hour trend window", line marked time-only, gate left closed; tests for a fast whole-% staircase and a floor above 150. |
| B grouping split by rounding and skew | §1.5 item 2: tolerance `q_a + q_b + abs(slope) · skew` from the recorded ages (chosen over "95 % of samples"); test with a 2 s skew during a 2 °C/min heat-up. |
| C no competitor with one group each | §1.5 item 2: null competitor (winning RH group with a constant temperature, the unheated mean) always scored; the winner must beat it by 3x too; test. |
| D gate per tick; FINE fixtures; glitch cool-down | §2: gate once per plan at the ceiling point (`rh_T = rh_at(T, ah(room, level_rh))`), cached, no reading needed; `FINE` fixtures set `resolution_c=0.1` explicitly (§3, from revision 3); cool-down = final run of non-heating states of at least 2 samples or to the end, lone samples reported as glitches; tests. |
| **Final fixes (revision 5)** | |
| 1 `rho` closes the gate for the best sensor | §1.5 item 6: `min_samples = max(10, 10 · hold)`; `rho` and the first-difference autocorrelation `r1d` reported as information only; the level-test `sigma_eff` no longer inflated by `rho`; held-60 s test now gives 30, drift test added. Supersedes the `rho` term of A. |
| 2 grouping floor lost | §1.5 item 2: tolerance `max(1 °C, q_a + q_b) + abs(slope) · skew` (RH: `max(1 point, ...)`); box1/box2 wording fixed; test: two fine air sensors 0.3 °C apart are one group and pass; 3 °C apart stay two. |
| **Implementation review (code review of wip/dry02)** | |
| I1 whole-% claim wrong under the combined step | §1.5 item 6 corrected: whole-% RH with whole °C is gated at every profile and level (45 °C, 25 °C room: level 10 is 3.34, level 20 is 3.83 room points against 3), and whole RH with fine °C is gated in a 20 °C room (about 3.8); §5 question restated: whole status 3/4 alone means time-only drying, and the GET_TEMP follow-up is the only path to the ceiling rule. |
