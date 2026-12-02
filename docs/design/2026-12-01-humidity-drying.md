# Humidity-controlled drying (DRY-01)

Status: design proposal, revision 4.2 (2026-12-01: owner decisions 7 and 8, §8, folded into §1.3,
§1.6, §1.9, §1.10); revision 4.1 (2026-12-01): revision 3.1 (reviewed, ready to implement) updated
with the owner's decisions on the §8 questions (see §7, round 4). Docs only. Base: `rebuild` at eed2bb4; code read from `wip/session-1` (bfb688a).
R1 (owner). Defaults marked **(H*)** are placeholders until that hardware run has been done; no default
is fixed before its run.

Owner wish: "run the dryer from the unit's humidity reading rather than only for a set time". Screen
(owner's layout): **Humidity: current / target %   Temperature: current / target °C**, then **Profile**
and **Duration** buttons.

## 0. What exists and what is known

- openACE drives each ACE's dryer by **timer + target temperature**: `OPENACE_DRY UNIT= TEMP=|MATERIAL=
  MINUTES=` / `OPENACE_DRY_STOP`, per-material temperatures and the "lowest material wins" ceiling in
  `openace/model/drying.py` (`TABLE`: drying °C, ceiling while a print feeds), `_dryer_policy`
  (`klipper/extras/openace.py:2410`), the print-feeding cap `derate_dryers_for_print` (`openace.py:2437`),
  the stop-then-start helper `_retarget_dryer` (`openace.py:2484`) and `restore_dryers_after_print`
  (`openace.py:2537`), which puts a lowered dryer back from the saved `dryer_derated[u] = {nominal, cap}`
  (FEATURE_LEVEL 8, `openace/model/persistence.py:33`).
- **When those run today**: restore runs on every print-state poll (`openace_lifecycle.py:207`); derate
  runs only when an openACE operation completes (`openace.py:1812`). A print that starts with filament
  already loaded from a unit is therefore **never capped** (fixed in §2).
- Status `openace_dryer.units[u]`: `state, target, temp, humidity, remaining_min, remaining_s, min, max,
  max_min, policy` (contract `docs/contracts/openace-status-v1/README.md`). `humidity` is whole % RH,
  null when not reported; samples older than 15 s are dropped (`openace/drivers/dryer.py:12`,
  `DRYER_FRESH_S`).
- **Protocol facts that matter** (`openace/protocol/v2.py:476-515`, `ace-hardware-observed.md`
  "Environmental" table):
  - a missing or undecodable dryer block defaults to state `stop`, and an unknown state enum also reads
    `stop`-like: **"stop" is not proof the heater is off, nor proof it was never told to start**;
  - temperature and humidity are top-level fields 3/4 that default to 0; `humidity_reported` is false
    when field 4 is absent. Protobuf omits a zero, so **a real 0 % RH arrives as "not reported"**; a
    constant 0 and a missing reading are indistinguishable and are treated the same (missing).
- **ACE 2 dryer firmware** (ace2-pro-firmware-research `docs/07-subsystems-and-safety.md` §1, PROVEN):
  - accepted target 15-65 °C only (outside -> heater disabled); drives at most setpoint + 8 °C;
    two NTCs, hotter governs; runaway and NTC/PTC faults latch `ptc_error`/`ntc_error` until power
    cycle, after which a new `DRYING` is **acknowledged and silently ignored**;
  - the chamber sensor is an **AHT20** (temperature + RH; datasheet accuracy about ±2 % RH typical,
    ±3 % worst, and it drifts after long exposure to heat and humidity); the firmware's outer loop trims
    the heater from it, and the cycle **vents once** (flaps) when chamber humidity stops falling, or
    after 2 h;
  - **no humidity-hold mode** exists in the unit: the host must run it;
  - **no comms-loss timeout**: the unit runs to its own timer if the host disappears;
  - re-sending `DRYING` mid-cycle changes temperature and duration but not the start time, so a change
    mid-cycle must be stop-then-start;
  - openACE's profile caps duration at 1440 min (`openace/drivers/profiles.py:138`, policy, not firmware).
- **ACE 1** reports no humidity: only timer drying is offered for it.
- Unit identity: each unit has a firmware UID fingerprint (`openace/drivers/profiles.py:15-28`,
  `UnitIdentity`; ACE 1 falls back to the USB serial), verified on every connect
  (`openace/drivers/runtime.py:14`).

### Physics (why the stop rule is not "RH below a target")

RH is relative to the air's temperature. Room air at 25 °C / 50 % RH carries about 11.5 g/m³ of water.
Heated to 45 °C, the same air reads about 18 % RH; at 65 °C about 7 %. So **heating alone meets any RH
target of 20 % or less within minutes, before the spool has released anything**, and in a humid room
(say 25 °C / 80 %: 18.4 g/m³, about 28 % at 45 °C) the box may never reach 20 % however dry the spool
gets. RH at the drying temperature therefore cannot be the stop criterion.

**Absolute humidity** (AH, g/m³) does not change when air is merely heated. It is computed from the
AHT20's own temperature and RH: `AH = 216.7 * e / (T + 273.15)`, with `e` the vapour pressure in hPa,
`e = RH/100 * 6.112 * exp(17.62 T / (243.12 + T))` (Magnus). Inside a heated ACE, AH rises while the
spool gives up water faster than the box's leakage and vent remove it, then falls back and **levels
off** near the room's AH once the spool has little left to give. The owner's selected level is
therefore converted to an AH ceiling at room temperature (§1): the box is "below the level" when its air
would read below the level if cooled to room temperature. Levelling off is the fallback when that ceiling
cannot be reached. A box that exchanges air with the room tends toward the room's own AH, so **a level
below the room's own humidity may be unreachable**; H2/H3 measure how far below the room an ACE gets, and
the screen warns at the start when the selected level is below the room reading ("The room is at 45 %;
without a desiccant ACE B may not get below 20 %. It will stop when the humidity stops falling."). With
a desiccant in the box, the usual case (owner decision 8), the box gets below the room and the level is
normally reachable.

**Which reading, and how fine (N1).** Two sources exist, and which one is usable is not yet known:
- GET_STATUS top-level fields 3/4 (`temp`, `humidity`, `v2.py:512-513`) are read with `_fval`, which
  returns whatever the wire carried; they may be **integer varints** (whole °C, whole % RH). Field 3's
  temperature may not even be the AHT20's (`ace-hardware.md:229`: "location and units only partly
  established").
- GET_TEMP returns `env_temp` / `env_humidity` (`v2.py:339-340`), decoded with float defaults; if these
  are the AHT20's fractional values, they are the controller's source.
With whole-% data one RH step is about 0.65 g/m³ at 45 °C and 1.6 g/m³ at 65 °C: the AH series is a
staircase. A window without a step would read "level" and a single step would look like a vent. So
**H1 is a hard gate for the stop rule** (§1.4): until H1 establishes the wire types and which
temperature is paired with which RH, `until_dry` runs only its explicit fallback (stop at `min_min`, the
material's usual time). The ceiling comparison is a threshold, not a slope, so it tolerates coarser data
than the levelling test; but at whole-% resolution one step is about 3 points of room-temperature
humidity at 45 °C and about 8 points at 65 °C, too coarse against a 5-point maintenance band at 65 °C
(§1.4 gate).
The controller always uses the pair (temperature, RH) from the **same** sensor and the same message.

## 1. Control law (per unit, host-side)

A **plan** = `{mode, temp_c, level_rh, room_temp_c, min_min, max_min}` with mode `until_dry` or
`keep_dry`. `level_rh` is the **selected level**: a relative humidity (%) as it would read **at room
temperature** (owner decision 2, §8). Timer drying (today's `MINUTES=`) is **not** a plan: it stays
exactly as today.

**Room temperature is taken only from a settled box (R1).** A box that has just finished a timer dry or
a capped run can be at 35 °C, and a ceiling computed at 35 °C is about twice the one at 22 °C. So
`room_temp_c` is captured only at a **settled point**: openACE has seen the heater off (state `stop`) for
at least `off_min` (placeholder 60 min **(H3)**) and the box temperature falling by less than 1 °C in
10 min. If several settled points are seen before a drying episode, the lowest is kept. Klipper having
started less than `off_min` ago counts as not settled (no history).
- **Not settled at the start:** the plan heats anyway with `room_temp_c` **unknown**: the ceiling rule
  and `humidity_room` are off, the screen shows the raw reading ("Humidity: 31 %, box warm; target
  applies once it has cooled"), the run is classified as a full dry, and the levelling-off and time
  fallbacks (§1.4) decide the end. An `until_dry` plan started warm keeps `room_temp_c` unknown to its
  end, because a heating box never settles to room temperature.
- **Keep dry** refreshes `room_temp_c` at every settled point while `keeping`, and each re-dry episode
  uses the value captured before it started.

**The ceiling.** When `room_temp_c` is known, the selected level becomes an absolute-humidity ceiling at
that room temperature:
`ceiling = AH(room_temp_c, level_rh)` (§0 formula). The box air is "below the level" when its AH is at or
below the ceiling, i.e. if that air were cooled to room temperature it would read at or below the
selected level. Every reading is also shown as this **room-temperature equivalent**,
`rh_room = RH(room_temp_c, AH_box)` (whole %), so the screen's "Humidity: 23 / 20 %" compares like with
like whether the heater is on or off. Heating alone never moves `rh_room` (AH does not change when air is
only heated), so the owner's level is physically honest.

1. **Kind of run: maintenance or full (owner decision 5).** At the start, and again at each Keep-dry
   re-trigger, when the box is settled (above), its raw RH is the room-temperature reading (an unsettled
   start is a full dry, above):
   - within **5 points** of the level (at or below `level_rh + 5`, including already below it):
     **maintenance dry**, one 1-hour heat (`maint_min` = 60);
   - higher: **full dry**, continuous heat (below).
   A maintenance hour that ends with the box still above the level (step 4 not met) turns into a full
   dry without a pause.
2. **Full dry: back-to-back unit timers chained by run-out.** The dryer is started for a **run** of
   `run_min` (default **120 min**, H5/H9) at the commanded temperature. openACE does **not** stop a run to
   start the next: it lets the unit's own timer end, and when the unit reports `stop` with no time left
   it starts the next run (a gap of one status poll). To the person this is continuous heat. No routine
   explicit stop means no lost-ACK or long-`stopping` races (B4), and does not fight the firmware.
   - **Why 120 min:** the firmware vents once per cycle, when chamber humidity stops falling **or after
     2 h**. A 2-hour run lets each run reach its own vent, so moisture is expelled every run; a shorter
     run (the earlier 30 min) could end every cycle before the 2-hour vent and keep restarting the
     firmware's humidity tracking. Longer runs only lengthen the comms-loss bound. H9 checks that the
     2-hour vent completes inside a 120-minute run; if it falls at the very end, `run_min` grows by the
     few minutes needed (a constant, not a question).
   - **Comms-loss bound: one run.** If openACE stops or the link drops, the unit heats for at most what is
     left of the current run (up to `run_min`, 2 h) plus its own `stopping`/vent time, then stops by
     itself. The screen says so (§4).
3. **Start is verified (B3).** After every start (each run, each maintenance hour, each restart):
   - within 60 s the unit must report `starting` or `keeping` with the commanded target;
   - within 15 min the box temperature must be at least 5 °C above the reading taken just before the
     start, unless that reading was already within 5 °C of the target;
   - every tick thereafter compares what the plan expects (running, this target, time left about what
     was sent) with what the unit reports;
   - **sag**: while `keeping`, a box temperature more than 8 °C below the commanded target for 10 min is
     a mismatch (a heater that quietly stopped working).
   - **weak heater**: once a start is verified, the box must come within 8 °C of the target within
     45 min (`REACH_S`, placeholder **(H*)**); a heater that warms but never gets there cannot dry.
   **Owner rule (decision 7, sharpened 2026-12-01: "no drying with any fault/error/warning; the plan
   stops and stays stopped until a person starts it, even across restarts").** Every failed check above
   **stops the plan at once, with no automatic restart**: phase `stopped`, one alert in words naming the
   unit by its label, saved so a restart leaves it stopped, and one stop sent when the unit reads
   running. The reasons: `dryer did not start` (no `starting`/`keeping` at the commanded target within
   60 s, or a start refused, see below), `dryer did not heat` (no 5 °C rise within 15 min: "ACE B's dryer
   did not heat (24 °C after 15 minutes); it may need a power cycle."), `dryer not reaching its
   temperature` (weak heater), `dryer not holding its temperature` (sag), and `dryer stopped early`: the
   unit reads `stop` before its run's end on **two consecutive** ticks (one `stop` read alone is a dropped
   dryer block and is ignored; that confirms the signal, it is not a restart).
   **An unanswered start.** A start whose answer never came (the driver's `unknown`, e.g. "dryer
   command was not acknowledged", or a send that raised) is not a refusal: the plan reads the unit, and
   the 60 s verification decides. Seen running at the commanded target, it is verified; otherwise the
   plan stops `dryer did not start` **and sends a stop**. Every failure that ends a plan after a start
   was sent sends a stop (`Plan._finish_failure`): the start may have landed though nothing said so, and
   a stop to a stopped dryer is harmless (not to a latched heater fault, not while disconnected).
   **A refused start.** The driver refuses with "dryer is active ..." both when the unit is running and
   when its status is incomplete (`openace/drivers/dryer.py`, the two refusals in `DryerControl.set`). So
   on a refusal the plan adopts the unit only if it reads `starting` or `keeping` (as in §4: adopt at the
   plan's temperature, otherwise cut it back); anything else is `dryer did not start`. At most
   `MAX_REFUSALS` (3) starts may be refused before a start is verified; the third ends the plan. The
   heating episode (§1.6 cap, §4) opens only when a start is **verified**, never when it is sent, so a
   start that never happened counts no heating, and the plan cannot end "done" without having heated.
   A reported `ptc_error`/`ntc_error` ends the plan at once ("ACE B's dryer reports a heater fault; it
   needs a power cycle"). The full list of fault signals is §1.10.
4. **Dry: below the level (the stop rule, owner decision 1).**
   - **Initial rise first.** A wet spool releases water as it warms, so AH (and `rh_room`) first
     **rises**, peaks, then falls. The plan tracks the AH peak since the start and does not evaluate the
     stop rule until the trend is resolved as **falling** (trend test: the slope is negative with
     `slope + 2·SE < 0` over at least `min_samples` readings). A box that never rises (an already dry
     spool) counts as falling once the trend is resolved flat-or-falling after the box temperature is
     steady.
   - **Then the ceiling.** Once falling, while the box **temperature is steady** (calibrated in H2), the
     **settle window** (`settle_min`, default 30 min **(H2)**) starts when AH first reads at or below the
     ceiling. If every fresh reading in the window stays at or below the ceiling, the box is dry:
     - `until_dry`: one **end-of-plan stop** is sent; phase `done` ("Done: 18 %", a phase line on the
       screen, never a dialog). Waiting for a 2-hour run to run out after the box is dry would waste up
       to 2 h of heat, so this single stop is worth its small race;
     - `keep_dry`: the same stop, then phase `keeping`.
   - **An end-of-plan stop never leads to a start (R3).** It is confirmed only by **two consecutive
     fresh reads** showing `stop` or `stopping` (or the dryer block absent), **and** the box temperature
     down by at least 1 °C within 5-10 min, unless the box was already within about 3 °C of the room
     (a box that is not cooling was not stopped: a heater at steady state is not rising either, and a
     dropped dryer block reads as stop). If it is not confirmed, the stop is retried once. If it is still not confirmed, the
     plan is marked done (or `keeping`) anyway, **no start is ever sent**, and one alert says "ACE B's
     dryer did not confirm it stopped; it switches itself off within N minutes", with N from the run's
     remaining time. The same two-read confirmation guards the stop of a cut-short (§2) before its next
     start; a start refused "dryer is active" there is handled as in §1.3.
     A reading above the ceiling restarts the window.
   - **Fallback: levelled off above the level.** If the selected level is not reachable (the room itself
     is humid, or the box leaks room air in), AH levels off above the ceiling. After `min_min`, when the
     trend is **level** (`abs(slope) + 2·SE(slope) < ah_slope_max`, placeholder 0.2 g/m³ per hour
     **(H2/H4)**, over at least `min_samples` fresh readings, temperature steady), the plan stops with
     reason "levelled off above the selected level" (screen: "Done: levelled off at 27 %, above the
     selected 20 %"). In `keep_dry` it goes to `keeping` with a raised re-trigger reference (step 6).
   - **Fallback: readings too coarse.** If the trend is still "unknown" when `min_min` is reached (data
     too coarse, H1 not passed, too few samples), the plan stops at `min_min` (the material's usual
     drying time) with reason "humidity too coarse to judge; dried for the set time". It never runs to
     `max_min` on unresolvable data.
   - **The H1 gate.** Until H1 has established the reading source and its resolution (§0), `until_dry`
     runs only the coarse fallback. If H1 finds whole-% readings only, the ceiling rule is used only for
     profiles where one reading step is at most 3 points of `rh_room` (in practice the 45 °C profiles);
     the 60-65 °C profiles use the coarse fallback, and the owner is told.
   - **A vent** is an AH drop of at least `vent_steps` reading steps (placeholder 3 **(H9)**) within
     5 min. It restarts the settle window and the trend fit; a single one-step change is not a vent.
5. **Maximum** `max_min` (default **2 × min_min**, capped by the unit's `maximum_minutes`): stop whatever
   the reading says; phase `done`, reason "maximum time reached". A maintenance hour that escalates to a
   full dry counts toward it.
6. **Keep dry (owner decisions 3 and 6).** While `keeping`, the heater is off and the box cools to room
   temperature. The trigger is read only at a settled point (above: heater off for `off_min`, falling
   by less than 1 °C in 10 min), so a cool-down never triggers; there raw RH and `rh_room` agree.
   - **Re-trigger reference (R2).** After a dry that reached the ceiling, the reference is `level_rh`.
     After any other finish (levelled off, readings too coarse, maximum time, no reading, or a warm start
     with room temperature unknown) the reference is the box's **own first settled reading after that
     dry, plus 5 points**. Without a desiccant the box air cannot get much drier than the room's, so a
     level below the room's humidity would otherwise re-trigger as soon as the box cooled and heat 8 h
     every day.
   - When the settled reading is at or above the reference for 10 min, a re-dry starts, classified as in
     step 1 (maintenance hour or full dry).
   - Heating in `keep_dry` is capped at **8 h per rolling 24 h** (owner), counted from heating episodes
     saved as integer pairs `[start_s, end_s]` on the plan clock (§4), pruned when older than 24 h; when
     the cap is reached the plan stays in `keeping` with reason "daily heating limit reached" until the
     window allows more.
   - If the cap is reached on **3 days running**, one alert in words (once, not repeated daily): "ACE B
     can't get below 20 % in this room; a desiccant in the box helps. Keep dry is heating 8 hours a
     day." The plan keeps running and
     nothing is asked.
   - **No lifetime:** Keep dry runs until a person turns it off.
   - **Desiccant (owner decision 8).** The typical box has a desiccant, which lets the box air get
     below the room's humidity, so a level below the room is normally reachable and the ceiling rule
     ends the plan. The hardware docs do not describe a desiccant compartment; the owner's ACE B has
     none today. The R2 reference and the 3-day alert are the fallback for a box without one.
7. **Missing or stuck reading (owner rule: no heating by time only).**
   - Missing: humidity not reported (which includes a real 0 %), or older than `DRYER_FRESH_S`, for more
     than 5 min (`MISSING_S`). The plan **stops** in any phase, Keep dry's `keeping` included: phase
     `stopped`, reason `no humidity reading`, one stop if the unit reads running, alert "ACE B's humidity
     reading is missing, so drying has stopped. Check the unit, then start drying again."
   - Stuck: checked only at a **forced temperature step**: the first start, and every start after the
     heater has been off for more than 10 min (a re-dry, a resume). The box warms by 5 °C or more there;
     if RH has not moved by at least 2 % across that rise, the plan **stops**: reason `humidity reading
     not changing`, alert "ACE B's humidity reading is not changing, so drying has stopped. ...". A
     steady reading during a long steady run is not evidence of a stuck sensor.
   - The H1 gate (§1.4) is not a missing reading: a reading that is present but whose resolution H1 has
     not qualified still ends a plan by the coarse time fallback, as designed.
8. **Exceptions.** The plan tick runs inside `try`; an exception is logged, the plan ends with reason
   "internal error", the unit is sent a stop (once, not waited on), and an alert says "openACE stopped
   ACE B's drying after an internal error; the dryer may run until its current run ends."
9. **Klipper shutdown: the one safety exception to "restore on restart".** On `klippy:shutdown` every
   plan stops starting runs at once (no command is sent: the host may not be able to talk to the unit,
   and a running run ends by itself). Each plan's phase becomes `stopped`, reason "printer shutdown",
   saved if the save still works; the screen shows "Stopped: the printer shut down (a fault such as a
   heater problem). Press Start to dry again." A Klipper restart, reboot or power cycle afterwards does
   **not** resume it; only `OPENACE_DRY` or the screen does. Why: a shutdown is Klipper's response to a
   fault such as thermal runaway, and a person restarting to investigate must not have a heater come back
   on by itself (owner decision 7, §8). Every other way the plan was interrupted (Klipper restart,
   reboot, power loss) resumes (§4).
10. **No drying with a fault, error or warning (owner decision 7, owner rule 2026-12-01).** "No drying
   with any fault/error/warning; the plan stops and stays stopped until a person starts it, even across
   restarts." A plan does not start, continue or resume while any signal below is present. On one, the
   plan ends at once: phase `stopped`, a reason naming the fault, **one** alert in words with the unit's
   label ("ACE B"), **no automatic restart**, and it is saved so it stays stopped until a person starts
   drying again (a Klipper restart, reboot or power cycle does not clear it: a `stopped` plan is never
   resumed, `Plan.tick` returns at once for it). A new `OPENACE_DRY` humidity request is refused in words
   while one of the unit-side signals is present (`_drying_fault`, `klipper/extras/openace.py`). The
   signals, exactly (plan-side locations are in `openace/model/drying_plan.py`):
   | Signal | Where it is read | Plan reason | Stop sent? |
   |---|---|---|---|
   | Klipper shutdown (`klippy:shutdown`) | `_on_shutdown` -> `_drying_on_shutdown` (`openace.py`); the drying timer also stops on `printer.is_shutdown()` (`_drying_tick`) | `printer shutdown` | no (the host may not reach the unit; the run ends by itself) |
   | Klipper error state (config or startup error) | openACE is not loaded; no plan runs or resumes. A plan already saved stays as saved and is resumed only by a later healthy start | — | — |
   | Dryer reports `ptc_error` / `ntc_error` | `DryerControl.observe` (`openace/drivers/dryer.py`) from `DRY_STATES` (`openace/protocol/v2.py:55`); `Plan.tick` | `dryer fault` | no (latched; the unit ignores commands until power-cycled) |
   | Dryer status present but not a known state (undecodable block or an enum outside `DRY_STATES`, `v2.py:489-495`), read on `FAULT_READS` (2) of the last `FAULT_WINDOW` (3) ticks | `DryerControl.observe` -> `abnormal` in `dryer_status()`; `Plan.tick` | `dryer status not recognised` | yes |
   | The unit's own fault while connected, read on 2 of the last 3 ticks (`UnitSnapshot.fault`, set in `openace/drivers/runtime.py`: "cannot open ..." / identify failure in `open` and `_finish_open`; "status request refused: ..." when a status poll is not admitted; "status read failed: ... (N consecutive)" after the runtime's own failure tolerance). **Excluded:** `MOTION_AFTER_STOP_FAULT` ("the unit moved after it was told to stop", `_apply_status`), a filament-motion matter such as a print feed on another slot | `_unit_fault` (`openace.py`) -> `Observation.unit_fault`; `Plan.tick` | `unit error` | yes |
   | A resumed plan that cannot read the unit's identity or every slot's presence for `RESYNC_WAIT_S` (10 min) | `Plan.tick` (resync wait) | `unit could not be read` | yes, when it reads running |
   | The unit disconnects after the plan has seen it connected (USB loss) | `Observation.connected` from `dryer_status()["connected"]`; `Plan.tick`, switched by `DISCONNECT_STOPS_PLAN` | `unit disconnected` | no (nothing can reach it; the unit stops at its run's end) |
   | Start not verified within 60 s, or refused (other than an adopted "dryer is active" race, at most `MAX_REFUSALS`) | `Plan._watch_run` | `dryer did not start` | yes, when it reads running |
   | No 5 °C rise within 15 min (§1.3) | `Plan._watch_run` | `dryer did not heat` | yes, when it reads running |
   | Weak heater: not within 8 °C of the target 45 min after a verified start (`REACH_S`) | `Plan._watch_run` | `dryer not reaching its temperature` | yes, when it reads running |
   | Sag (§1.3) | `Plan._watch_run` | `dryer not holding its temperature` | yes |
   | Stopped early: `stop` read on two consecutive ticks before the run's end | `Plan._watch_run` | `dryer stopped early` | no (it reads stopped) |
   | A cut-short stop not confirmed after two rounds of two tries (§2) | `Plan._cut_step` | `dryer did not stop` | no (already sent four times) |
   | Humidity reading missing for 5 min (§1.7) | `Plan._read` | `no humidity reading` | yes, when it reads running |
   | Humidity reading stuck across a forced temperature step (§1.7) | `Plan._read` | `humidity reading not changing` | yes, when it reads running |
   **Disconnect switch.** The owner decided a disconnect stops the plan (decision 9, §8). One constant, `DISCONNECT_STOPS_PLAN` in
   `openace/model/drying_plan.py`, selects it: `True` (now) stops the plan as above; `False` keeps it
   (reason `unit disconnected`, phase unchanged) and resyncs on reconnect as after a Klipper restart
   (§5). Either way, a plan loaded at start-up waits for its unit to connect first: a unit that is not
   yet connected after a restart is not a disconnect.
   **Unit warnings.** The ACE 2's status carries no unit-level warning field in what openACE decodes
   (`v2.py:504-519`; the unit's work state `upgrade` is not decoded), so the unit's warnings are its
   fault (`UnitSnapshot.fault`) and its dryer status, both listed above. If a warning field is decoded
   later it joins this table. **Not** drying faults, so they do not stop drying: a slot's motion errors
   (`feed_error` ... `motor_error`, `v2.py:50-52`), a slot empty, runout, a print pause, assist alerts
   (`assist_runaway`, `stop_unconfirmed`), motion after a confirmed stop (`MOTION_AFTER_STOP_FAULT`),
   and a single stale dryer read (decided on the next fresh one).
   **Debounce.** A dryer `ptc_error`/`ntc_error` is latched in the unit and stops the plan on the first
   read. The two non-latched signals (unrecognised dryer status, the unit's own fault) stop it only on
   `FAULT_READS` = 2 of the last `FAULT_WINDOW` = 3 ticks, so a signal that alternates with clean reads
   still trips; on any tick that reads one, the tick decides nothing and starts nothing, so a plan never
   starts or resumes under a fault signal. A refused or
   unanswered command is handled by §1.3, not here.

## 2. One owner per unit; the print cap (B5)

- **A unit with a plan belongs to the plan.** `derate_dryers_for_print` and `restore_dryers_after_print`
  skip units with a plan. Starting a plan drops `dryer_derated[u]`; loading saved state that has both a
  plan and `dryer_derated[u]` drops the record (logged).
- **Every plan tick recomputes `_dryer_policy(u)`**: commanded temperature = `min(temp_c, policy.limit,
  policy.feeding_limit if feeding)`. If the running target is **above** that (a print began feeding, a
  cooler spool was inserted), the plan cuts the run short at once: one stop, and the next run
  starts on the `stop` report at the lower temperature (the same path as §1.2, with the §1.3
  verification). If the stop ACK is lost or `stopping` outlasts 60 s, the **stop** is retried once (never
  a start); a stop that still does not complete is a mismatch. If the running target is **below** what is
  now allowed (the print finished), nothing is cut: the next run simply starts at the higher
  temperature. This replaces the restore for planned units.
- While capped, the stop rule is evaluated against the capped temperature ("at the drying temperature"
  means the commanded one); `max_min` still bounds the plan. The screen says
  "Temperature: 40 / 45 °C (lowered while printing)".
- **Prints that start already loaded (no plan).** The derate check moves into the same job poll that
  already calls the restore (`openace_lifecycle.py:207`, every `job_poll_interval`, about 2 s). Because
  `_retarget_dryer` is asynchronous (it stops, then polls up to 30 s before starting), a poll-driven
  derate is **not** idempotent on its own: a second poll would see the still-hot target and stop/start
  again, the second start would be refused, and the existing fallback would put the **hot nominal** back
  mid-print (N2). So:
  - **one retarget in flight per unit**: a per-unit flag, set when `_retarget_dryer` (or the plan's
    cut-short) sends its stop and cleared in a `try`/`finally` on **every** exit of the retarget timer
    and of the cut-short, including the exception path, so a crash can never leave a unit locked out. Derate, restore and the
    plan's cut-short all skip a unit whose flag is set;
  - **one derate attempt per cap per feeding episode** (an episode starts when the unit starts feeding a
    print and ends when it stops): the attempted cap is recorded **before** anything is sent (a send that
    raises is not repeated every poll), and a new attempt is made only when the cap falls **below** the
    last one attempted (a PLA spool put into another slot mid-print takes a 55 °C cap to 40 °C). The
    episode's attempts and cap cache are dropped when it ends, so the next print starts afresh. A second
    lowering keeps the person's original temperature as the one to restore;
  - **cheap first**: each poll reads the cached dryer row first (`state`, `target_c`); the last cap is
    reused only while the unit's cap inputs are unchanged (`_dryer_cap_inputs`: the unit identity and,
    per slot, presence and the saved material; no identity walk). Only a unit running above that cap,
    or whose inputs changed, goes on to `_dryer_policy`, which walks identities and loads and is too
    costly to run for every unit every 2 s (reactor saturation finding, 2026-11-27);
  - the existing call at operation completion stays, under the same guard.
- **A failed lowering never falls back to a hotter target.** `_retarget_dryer`'s `previous` fallback is
  kept only for restores (going back down to the cap is safe). For a lowering: a refused or failed start
  at the cap is retried once at the cap; if that fails too, the dryer stays **off** and one alert says
  "ACE B's dryer could not be set to 40 °C for this print, so it is off." The 30 s "did not report
  stopped" give-up (`openace.py:2531-2532`, today a log line only) becomes an alert that says what the
  person can do: "ACE B's dryer could not be lowered for the print; it is still at 65 °C. Stop drying on
  the screen if this spool is printing." for that episode, and is not retried at that cap by the
  next poll (one attempt per cap per episode); while the cap inputs are unchanged, a cap already tried
  is not even recomputed, so `_dryer_policy` is not walked every 2 s for the rest of the print. A timer started by `OPENACE_DRY` over a running plan uses
  the same stop/start but is not a lowering: a refusal says the dryer is off, never "for this print",
  and records no derate attempt. The plan does not use `_retarget_dryer`; it has its own verified
  start (§1.3) under the same in-flight flag.
- **Labels.** The derate and restore console lines pass through `_say` -> `user_text`, which turns
  `ace1` into "ACE B" when the unit has a letter (`openace/binding/ui_status.py:56-77`); a unit without a
  letter would still read "ace1", so T21 checks it. Every new alert in this design is written with the
  unit id and passed through `_say`; none prints an id.
- Several units: one independent plan per unit. No shared limit is known (each ACE has its own heater
  and supply); none is invented.

## 3. Profiles (the Profile button)

A **drying profile** per material family (as `drying.family`): `temp_c`, `min_min`, `max_min`,
`level_rh`. Temperatures are the existing owner-approved `TABLE`; times from Prusa's published drying
table (help.prusa3d.com "Drying filament", article 332086: PLA 45 °C 6 h, PETG 55 °C 6 h, TPU 60 °C
4-6 h, ASA 80 °C 4 h, PC Blend 85 °C 5 h; ABS/PA/PVA not listed there).

| Family | temp_c (`TABLE`; ACE cap 65) | while feeding | min_min | max_min (2×) |
|---|---|---|---|---|
| PLA | 45 | 40 | 360 | 720 |
| PETG | 65 (Prusa: 55) | 55 | 360 | 720 |
| TPU | 60 | 45 | 300 | 600 |
| ABS / ASA | 65 | 65 | 240 | 480 |
| PA, PC | 65 | 65 | 480 | 960 |
| PVA | 45 | 40 | 480 | 960 |

- The stop rule is the same for every material: below the selected level (room-temperature
  equivalent), with levelling off and the material's usual time (`min_min`) as fallbacks. `min_min` is
  no longer a minimum before the level may stop a plan; it is the fallback time and sets `max_min`.
- PETG stays at 65 °C (the owner-approved table); while a print feeds from the unit it is held to 55 °C.
- The selected level defaults to one value for all materials, placeholder **20 %** (the owner's screen
  example) until H3 shows what a dried spool's box settles to; a person picks another on the screen, and
  a user profile may store its own.
- User profiles: saved state only (zero-config), edited from the screen or `OPENACE_DRY_PROFILE`.

## 4. Commands, saved state, status, screen

Commands:
- `OPENACE_DRY UNIT= [MATERIAL=|TEMP=] [MINUTES=] [HUMIDITY=<level %>] [MODE=timer|until_dry|keep_dry]`.
  `HUMIDITY=` without `MODE=` means `until_dry`; `MINUTES=` alone keeps today's timer behaviour; with a
  humidity mode `MINUTES=` overrides `max_min`. `HUMIDITY=` is the room-temperature level (5-60).
- **The person always wins.** `OPENACE_DRY` on a unit with a plan **replaces** the plan (it is not
  refused): the old plan ends with reason "replaced", then the new request runs. `OPENACE_DRY_STOP UNIT=`
  ends any plan and stops the dryer. The screen's buttons are these same commands.
- A humidity mode on a unit without a humidity reading is refused in words: "ACE A does not report
  humidity, so it can only dry for a set time. Choose a time on the Duration button, or use MINUTES=."
- `OPENACE_DRY_PROFILE SET MATERIAL= [TEMP=] [HUMIDITY=] [MIN_HOURS=] [MAX_HOURS=]`, `RESET MATERIAL=`.
  Validation: temp within the unit's 15-65 °C and the material ceiling; humidity 5-60; 0 < min <= max <=
  unit maximum.

Saved state (`openace_state`, **FEATURE_LEVEL 9**, new optional, additive key `drying`): user profiles,
and per unit an active plan `{mode, kind, temp_c, level_rh, room_temp_c, min_min, max_min, phase, reason,
peak_seen, unit_identity, slot_families, boot_id, elapsed_s, saved_boottime, heat_episodes, orphan_run}`,
where `heat_episodes` is a list of integer pairs `[start_s, end_s]` in **plan-clock** seconds (below), pruned
past 24 h, and `orphan_run` is null or `[temp_c, end_s]`: the run a disconnect left the unit running
(§5), kept so a restart before the unit is back still stops it. A level-8 document loads with no
`drying` key (no plans, built-in profiles). **Downgrade:** a level-8 build reading a level-9 document
loads what it knows, warns that its first write drops `drying` (`state_store.py:241-251`), and then
loses plans and user profiles; a running run simply runs out (bounded by `run_min`).

Plan identity and time (B6):
- At plan start openACE records the unit's identity fingerprint (firmware UID) and the families of the
  present slots. On restart, reconnect or state load, if the unit at that id has a different
  fingerprint the plan ends, reason "a different unit is connected". If a slot now holds a family that
  was not there at plan start **and** whose drying temperature is lower than the plan's, it ends,
  reason "a cooler spool was added" (a spool removed, or one of the same or a hotter family, changes
  nothing; a cooler spool inserted while connected is handled live by the ceiling in §2). (A unit id can be re-bound to another box, `state_store.py:324`.)
- **The plan clock (restore on restart, owner decision 4).** `elapsed_s` is the plan's own running time,
  counted only while the host is up. Within one boot it advances by boot-clock differences
  (`CLOCK_BOOTTIME`, or `/proc/uptime`), which survive a Klipper restart and do not jump when the wall
  clock is synchronised after boot. Across a reboot or power loss (`boot_id` from
  `/proc/sys/kernel/random/boot_id` changed) it continues from the saved `elapsed_s`, and
  `saved_boottime` is re-based to the new boot: **downtime is never counted as drying.** `elapsed_s` and
  `saved_boottime` are always saved together in one write, at every start and at least every 10 min
  while heating; a power loss therefore loses at most 10 min of counted time, which only makes the plan
  run slightly longer. A save is **skipped when nothing in the plan has changed**; the cost of the
  write that remains is measured during a print (H8) before release.
- **24 h heating bookkeeping.** An episode in progress is saved at each 10-min save as
  `[start_s, last_save_s]`, so a power loss still counts that heating. On an adopt after a host-only
  reboot (the unit kept heating while the host was down), an episode of `duration - remaining` minutes,
  taken from the dryer row and ending now, is added. No plan arithmetic mixes in `CLOCK_MONOTONIC` or the reactor's clock (which
  restart with Klipper); wall-clock time is only shown. The rolling 24 h heating cap uses the same plan
  clock, so downtime does not free up heating allowance (conservative).
- **Resume after a Klipper restart, a reboot or a power loss.** On start-up openACE loads the plan, then
  (once the unit connects) checks identity and slot families as above; a different box or a new cooler
  family ends the plan with its reason. A plan saved in phase `stopped` (Klipper shutdown, §1.9) stays
  stopped. Otherwise the dryer is read first: running at the plan's temperature with no more than
  `run_min + 5` min left -> adopted; running with more left (for example an old 1440-minute timer) ->
  cut back (one stop; the next run starts on `stop`); stopped -> the plan continues where it was (the
  next run, or the re-trigger check in `keeping`) if it is not past `max_min`. A start after a power loss
  is a forced temperature step, so the stuck-sensor check runs. The phase line says "Drying (resumed
  after the printer restarted)"; the saved `room_temp_c` and level are kept.
- **Residual risk, stated:** the shutdown exception depends on the phase `stopped` being saved in the
  shutdown handler (a synchronous write, attempted first). If that one write fails, the plan would
  resume on the next start; this is logged and covered by T29.

Comms-loss worst case (stated): openACE stops or the USB link drops just after starting a run. The unit
heats at the commanded temperature (at most 65 °C, already within the material ceiling) for one full
`run_min` (2 h), plus its own `stopping`/vent time (H5/H9 measure it), and then stops. A maintenance
hour is bounded by its hour. On an adopt the cut-back keeps that bound even for a dryer someone left on a
long timer. The screen states it (below).

Status additions, `openace_dryer.units[u]` (JSON: strings, whole numbers, null; no floats):
```
"plan": {"mode": "until_dry" | "keep_dry", "kind": "full" | "maintenance" | null,
         "phase": "drying" | "settling" | "keeping" | "done" | "stopped",
         "level": 20, "humidity_room": 23 | null, "room_temp": 22 | null,
         "target_temp": 45, "commanded_temp": 40,
         "humidity_trend": "falling" | "rising" | "level" | "unknown",
         "elapsed_min": 125, "min_min": 360, "max_min": 720, "run_min": 120,
         "reason": "" | "no humidity reading" | "humidity reading not changing" | "maximum time reached"
                   | "dryer did not start" | "dryer did not heat" | "dryer not reaching its temperature"
                   | "dryer not holding its temperature" | "dryer did not stop"
                   | "dryer stopped early" | "dryer fault" | "dryer status not recognised" | "unit error"
                   | "unit disconnected" | "unit could not be read" | "capped while printing"
                   | "daily heating limit reached" | "replaced" | "stopped" | "a different unit is connected"
                   | "a cooler spool was added" | "resumed after the printer restarted" | "printer shutdown"
                   | "humidity too coarse to judge; dried for the set time"
                   | "levelled off above the selected level" | "internal error"}
         | null
```
`plan` changes at most once a minute per unit (whole minutes, coarse trend), so it adds no status churn.
Absolute humidity is computed for the controller and not published; `humidity_room` is its
room-temperature equivalent (whole %), the raw `humidity` stays as today. `policy.choices[]` gain `min_min`,
`max_min`. Contract README updated in the same change.

Screen (WM+), owner's layout:
- **"Humidity: 23 / 20 %"** is the box's room-temperature equivalent against the selected level, in both
  modes and whether the heater is on or off (owner decision 2). Because the first number is converted to
  room temperature, heating alone does not make it look met. A small second line may show the raw
  reading ("box reads 8 % at 45 °C").
- "Temperature: 44 / 45 °C"; "(lowered while printing)" when capped.
- When the room temperature is not yet known (warm box), the line shows the raw reading:
  "Humidity: 31 %, box warm; target applies once it has cooled".
- **Profile** opens the material choices with their temperature and times. **Duration** offers "Until
  dry" (default), "Keep dry" (with its level) and fixed times (timer), with the lines "A level above the
  room's humidity (now 45 %) stops almost at once; the box cannot get much drier than the room." and "If
  the printer loses touch with the dryer, it switches itself off within 2 hours."
- Phase line, never a dialog: "Drying (full)", "Drying (1-hour top-up)", "Humidity rising as the spool
  warms", "Checking it stays below 20 %", "Keeping dry (heater off)", "Keeping dry: daily heating limit
  reached", "Done: 18 %", "Done: levelled off at 27 %, above the selected 20 %", "Done: maximum time
  reached", "Done: humidity too coarse to judge; dried for the set time", "Drying (resumed after the
  printer restarted)", "Stopped: the printer shut down (a fault such as a heater problem). Press Start to
  dry again." Alerts in words, as §1.

## 5. Safety

- **Never overheat**: openACE only sends `DRYING` with 15-65 °C (driver validation, `dryer.py:73-80`),
  further limited by the material ceiling and the print cap, both recomputed every tick. Never
  `SET_DRY_POWER` (65) or `SET_PTC_TEMP` (75); `auto_roll` stays false (`ace-hardware.md` A2, A12).
- **Bounded heating**: one run (2 h) after openACE goes away (§4 worst case); `max_min` bounds every
  `until_dry` plan and every Keep-dry re-dry; `keep_dry` heats at most 8 h per rolling 24 h and runs
  until a person turns it off (owner); a Klipper shutdown stops every plan until a person restarts it;
  a lowering for a print never falls back to a hotter target (§2).
- **Disconnect**: with `DISCONNECT_STOPS_PLAN` True (now), a unit that disconnects after its plan has
  seen it connected ends the plan `stopped`, reason "unit disconnected", one alert ("ACE B lost its
  connection, so drying has stopped; its dryer switches itself off within 2 hours. Start drying again
  once it is back."); nothing is sent; the unit stops at its run end (H6). With it False, the plan pauses
  (phase unchanged, reason "unit disconnected") and on reconnect is checked and resumed as after a
  Klipper restart. §1.10, owner decision 9 (§8).
- **The run a disconnect leaves behind.** The unit keeps running the run it was given (up to `run_min`)
  after the link drops. The stopped plan remembers it (`orphan_run`, saved; while a cut-short or
  end-of-plan stop is in flight and not yet confirmed, the run that stop was ending, `Plan._running`)
  and keeps being watched
  (`Plan.watching`, `_left_behind`): when the unit is back and reads `starting`/`keeping` at that run's
  target with no more time left than that run had, openACE sends **one stop**, confirmed by two
  consecutive `stop`/`stopping` reads (retried once after `END_STOP_S`, then the "did not confirm it
  stopped" alert), **never a start**, and says on the console "ACE B dryer stopped after it reconnected
  (drying was stopped when it disconnected)". A dryer a person started is left alone: another target,
  more time left than that run had, a unit that came back stopped (the watch ends then), a different
  unit at that id, or any `OPENACE_DRY`/`OPENACE_DRY_STOP` for the unit (`_dryer_command` drops the
  watch). While the watch holds a run, the print cap leaves the unit to the plan (`Plan.watching`, as
  for an active plan) and brings its tick forward: the run is stopped, never lowered, so the watch never
  mistakes a lowered run for a person's dryer and no derate record is left for a restore to reheat.
- **Resume waits for the facts.** A plan resumed after a restart or reconnect does nothing until the
  unit's identity (`UnitSnapshot.device.key`, `_unit_identity_key`) and every slot's presence
  (`_present_families`, None while any slot is unread) are known; then a different unit or a cooler
  spool ends it (§4). A new plan is refused in words ("ACE B has not been read yet; try again in a
  moment.") while either is unknown, so every plan records which unit and which spools it dries.
- **A dryer that does not heat is reported, never retried** (§1.3): no automatic restart after any
  failed check; faults are never retried.
- **Nothing here touches a print.** Drying alerts never pause or cancel a print; a plan error ends the
  plan only.
- **Stop is always available** and ends the plan; the Stop button is never disabled while a plan exists.

## 6. Tests and hardware

Rig tests (fake dryer driver with scripted state, temperature and RH; boot clock and boot id faked):
- T1 ceiling rule: AH at or below `AH(room_temp_c, level_rh)` for `settle_min` after the trend is
  falling, temperature steady -> one verified stop, phase done, "Done: 18 %". Heating alone (raw RH falls
  from 50 % to 17 %, AH flat at room AH above the ceiling) never stops it and `humidity_room` does not
  move. A reading above the ceiling inside the window restarts the window.
- T2 initial rise: AH rises for 40 min as the spool warms, then falls -> no settle window and no stop
  before the peak has passed and the falling trend is resolved; a dry spool with no rise resolves
  flat-or-falling and may stop. A vent step inside the settle window restarts it.
- T3 maximum at `2 × min_min` with the reason; a maintenance hour that escalated counts toward it.
- T4 levelled-off fallback: humid room, AH levels above the ceiling -> after `min_min` stops with
  "levelled off above the selected level"; before `min_min` it keeps drying. The start-up warning is
  shown when the selected level is below the room reading.
- T5 missing reading for 5 min -> the plan stops (`no humidity reading`, one stop if running, one
  alert), in drying and in Keep dry's `keeping`; never heating by time only. Humidity field missing
  versus a real low reading (2 %): only the missing one counts. Constant 0 (field absent) is missing.
- T6 stuck reading: RH unchanged across a forced 5 °C step (first start, re-dry, resume) -> the plan
  stops (`humidity reading not changing`); unchanged during a steady run -> not stuck.
- T7 full dry chains timers: runs of `run_min` (120) back to back, the next started on `stop` with no
  explicit stop, a one-poll gap; plan saved before each start; the only explicit stop is the end-of-plan
  stop (lost ACK -> the stop is retried, never a start).
- T8 start ignored -> stopped `dryer did not start`; temperature never rises 5 °C in 15 min -> stopped
  `dryer did not heat` (near-target box exempt); never within 8 °C of target 45 min after a verified
  start -> stopped `dryer not reaching its temperature`; two early `stop` reads -> stopped `dryer stopped
  early`; "dryer is active" refused while the unit reads stop -> stopped `dryer did not start`, no heat
  counted; refused while it reads running at the target -> adopted; refusals bounded by `MAX_REFUSALS`;
  the heating episode opens only on a verified start. No restart in any case.
- T9 cut-short path: stop ACK lost; `stopping` longer than 60 s -> stop retried once, then mismatch
  handling, not a silent give-up.
- T10 fault ends the plan with no restart.
- T11 exception in the plan timer is caught, plan ends, stop sent, alert raised.
- T12 save fails: plan continues in memory, one warning; restart afterwards finds no plan.
- T13 old `dryer_derated` record plus a plan on load -> record dropped; derate and restore skip planned
  units; plan start drops the record.
- T14 FEATURE_LEVEL 8 -> 9 -> 8 round trip: 8 loads into 9 with no plans; 9 read by 8 warns and drops
  `drying`.
- T15 UID mismatch and slot-family change end the plan with their reasons, on reconnect and on resume
  after a reboot.
- T16 plan clock: wall-clock jump of +1 year and -1 h mid-plan -> elapsed unchanged. Same-boot Klipper
  restart after 3 min down -> elapsed includes the 3 min (the unit kept heating). New boot id after
  8 h powered off -> elapsed continues from the saved value, the 8 h downtime not counted; the last
  < 10 min before the power loss not counted either. `elapsed_s` and `saved_boottime` written in one
  save.
- T17 the person wins: OPENACE_DRY mid-plan replaces it; OPENACE_DRY_STOP ends it; the screen actions do
  the same.
- T18 a cooler spool inserted mid-run -> run cut short, next at the lower ceiling.
- T19 print cap: feeding starts -> cut short to `feeding_limit`; print ends -> next run at plan temp,
  no early restart. A print that starts already loaded (no operation) is capped within one job poll,
  with and without a plan.
- T20 adopt after restart: running with <= `run_min + 5` left -> adopted; 1440 min left -> cut back.
- T21 every alert and console line for derate, restore, give-up and plan names "ACE B"/"B1", never an id
  (including a unit with no letter assigned yet).
- T22 status JSON safety for every phase, kind and reason (`json.dumps` round trip, whole numbers);
  `plan` unchanged between ticks when nothing changed (status churn cost).
- T23 ACE 1 (no humidity): humidity modes refused with the worded refusal; timer drying unaffected.
- T24 two units run independent plans.
- T25 coarse data (N1): whole-% staircase at 65 °C with the spool still drying -> trend "unknown",
  never "level"; at `min_min` the plan stops with "humidity too coarse to judge; dried for the set time".
  A flat window with fewer than `min_samples` readings is "unknown". A one-step drop is not a vent; a
  three-step drop within 5 min is. A window with a temperature still climbing is not judged.
- T26 H1 gate: with the gate not passed, `until_dry` stops at `min_min` with the coarse-data reason; with
  whole-% data only, 65 °C profiles use the coarse fallback and 45 °C profiles the ceiling rule. Sensor
  pairing: temperature and RH always come from the same source (GET_TEMP env pair or status fields 3/4),
  never mixed. H1's outcome (source, wire type, `min_samples`) is a code constant or a driver-profile
  entry (`openace/drivers/profiles.py`), **never** a printer.cfg option (zero-config ACE management).
- T27 derate overlap (N2): a feeding print with a 2 s job poll and a dryer that takes 20 s to report
  stop -> exactly one stop and one start; a refused start at the cap -> one retry at the cap, then off
  with one alert, **never** a start at the hot nominal; a 30 s give-up -> one alert, no further attempt
  that feeding episode; a new feeding episode may try again. Restore and plan cut-short skip a unit in
  flight.
- T28 derate cost: with the cached row below the cap, `_dryer_policy` is not called on the poll.
- T29 shutdown exception: `klippy:shutdown` mid-run and mid-gap -> no further start, phase `stopped`,
  the shutdown phase line; a Klipper restart, and a new boot id, afterwards both leave it `stopped`
  (no start sent); `OPENACE_DRY` or the screen starts it again as a new plan. The `stopped` save is
  attempted first in the shutdown handler; a failing save is logged.
- T30 sag: keeping 10 °C below target for 10 min -> stopped, one stop, one alert, no restart.
- T31 spurious stop: one `stop` read (dryer block dropped) is ignored; the plan goes on.
- T32 Keep dry: cooling after a stop (RH rising while temperature falls) does not trigger; the settled
  reading (heater off `off_min`, falling < 1 °C in 10 min) at or above the reference for 10 min does. Heating
  episodes stored as integer pairs on the plan clock, pruned at 24 h; the **8 h** per rolling 24 h cap
  holds and reports its reason; across a reboot the episodes still count. **No lifetime**: a plan
  `keeping` for 30 simulated days is still active and still re-triggers.
- T33 slot families: a removed spool or a hotter family -> plan continues; a new cooler family at
  reconnect or resume -> plan ends "a cooler spool was added".
- T34 in-flight flag: an exception inside the retarget timer and inside the cut-short clears the flag;
  the next feeding episode can lower the dryer again.
- T35 classification at 5 points: level 20 %, start reading 25 % -> maintenance; 26 % -> full; 12 %
  -> maintenance. The same at each Keep-dry re-trigger.
- T36 maintenance hour: one 60-minute timer; ends below the level -> done / keeping; ends above it ->
  becomes a full dry with no pause between.
- T38 warm start (R1): a plan started 5 min after a timer dry (box 35 °C, heater off < `off_min`) ->
  `room_temp_c` unknown, `humidity_room` null, ceiling off, raw reading on screen, full dry, ends by
  levelling or time. The lowest of several settled points is kept; Keep dry refreshes it at each
  settled point; a fresh Klipper start counts as not settled.
- T39 unreachable level (R2): room 45 %, level 20 %, Keep dry -> finish "levelled off", reference =
  first settled reading + 5, so cooling to the room's own humidity does not re-trigger; a reading above
  the reference does. Cap reached 3 days running -> exactly one alert, the plan keeps running.
- T40 end-of-plan stop (R3): stop ACK lost, then a dropped dryer block read as stop on one read -> not
  confirmed (one read; box not cooling after 5 min) -> stop retried -> still not confirmed -> plan done,
  one alert with N from the remaining time, **no start sent**. Two consecutive stop reads and a falling
  temperature -> confirmed.
- T41 24 h bookkeeping: an open episode saved as `[start, last_save]` counts after a power loss; an
  adopt after a host-only reboot adds `duration - remaining`; a save with nothing changed is skipped.
- T37 resume after a reboot or power loss: plan in `drying` with a new boot id -> identity and families
  checked, next run started and verified, phase line "Drying (resumed after the printer restarted)",
  saved room temperature and level kept; a plan past `max_min` ends instead.

Hardware (owner's ACE B, which the owner dries often; printer idle unless stated). H1-H5 come **before**
any default above is fixed.
- **H1 baseline and sensor gate** (hard gate for §1.4): a spool at room conditions, no heat, 1 h, then
  30 min heated: every minute log GET_STATUS fields 3/4 **with their protobuf wire types** and GET_TEMP
  `box1/box2/env_temp/env_humidity`. Answers: are the values integers or fractions; which temperature
  moves with the AHT20's RH (the env pair, or field 3); noise; room AH; and `min_samples`. Until H1
  passes, `until_dry` runs only its fallback.
- H2 drying response: PLA profile (45 °C) for 12 h with a spool the owner considers wet, every minute;
  mark vents. Gives the initial rise and its peak, the falling part, how far below the room's AH the box
  gets, vent steps, the "temperature steady" limit, `settle_min` and `ah_slope_max`.
- H3 after stop: RH and temperature over 4 h at room temperature with the dried spool: sets `off_min`
  (how long until a box is settled), confirms the Keep-dry settle rule, how far below the room's
  humidity the box stays, and the default level (placeholder 20 %).
- H4 a dry spool vs H2's wet one at the same temperature, and one 65 °C run: does the ceiling rule tell
  them apart, and is the reading fine enough at 65 °C for the 5-point band? (If not, those profiles use
  the coarse fallback and the owner is told.)
- H5 run-length gate: 4 h as two 120-minute runs chained by run-out vs 4 h uninterrupted: vent count,
  time spent in `stopping`, the temperature dip at the gap, total water removed (AH). Confirms `run_min`.
- H6 unplug USB mid-run: the unit stops at the run's end; the plan stops (`DISCONNECT_STOPS_PLAN`), or,
  with that switch off, picks up on replug.
- H7 restart Klipper mid-run and inside the gap between runs: adopt, no double start, no lost run. Then
  power-cycle the printer mid-plan: the plan resumes with the downtime not counted.
- H8 a plan running through a dry-run print with swaps from that unit: cap applied at print start and
  removed after, no effect on the print; measure the cost of the plan's state writes during the print.
- H9 vent trace: firmware vent timing and AH response within a 120-minute run; confirms the 2-hour vent
  completes inside the run.

## 7. Revision log

| Finding (review, 2026-12-01) | Resolution |
|---|---|
| B1 RH stop rule met by heating alone; never met in a humid room | Stop on absolute humidity levelling off (slope below threshold over the settle window) after `min_min` at the drying temperature (§0 Physics, §1.4). RH still displayed. `max_min` = 2 × `min_min`. H2/H4 calibrate the slope and come before defaults. Per-material RH targets removed; the screen's "/ N %" is the Keep-dry level at room temperature, shown only when comparable (§4). |
| B2 Keep dry compares RH at different temperatures | Trigger on settled room-temperature RH against `keep_rh` from H3; never during a cool-down; heating capped at 6 h per 24 h (§1.6). |
| B3 latched fault or ignored start reads "stop" | Every start verified (state within 60 s; +5 °C within 15 min unless near target); per-tick expected vs reported; one restart, then alert in words; `_retarget_dryer`'s silent give-up not reused and turned into an alert (§1.2, §2). |
| B4 early restart races, fights the vent; adopt breaks the bound | Segments run out; next starts on `stop` (no routine explicit stop). Adopt cuts back anything longer than `segment_min + 5`. H5 is the gate for `segment_min`; comms-loss worst case stated (§1.1, §4). |
| B5 plan, cap and restore compete; loaded-start prints never capped | One owner per unit; planned units skipped by derate/restore; record dropped on plan start and load; every tick recomputes `_dryer_policy` and cuts short when above cap or ceiling; derate moves into the job poll for all prints. FEATURE_LEVEL 9, `drying` optional and additive; downgrade behaviour stated (§2, §4). |
| B6 plan follows a unit id onto another box; clock | Identity fingerprint and slot families stored and checked; boot clock plus boot id; Klipper restart resumes, power loss ends the plan (owner question, default NO) (§4). |
| Tests requested (rig and H6-H9) | T5-T23, H6-H9 (§6). |
| Missing reading ran to `max_min` | Runs to `min_min` (§1.7). |
| Real 0 % arrives as null | Constant 0 treated as missing (§0, §1.7). |
| Stuck-sensor test | Checked at forced temperature steps only (§1.7). |
| AHT20 accuracy | ±2-3 % RH and drift noted; the slope rule is insensitive to a fixed offset (§0). |
| Labels in derate/restore and new alerts | Verified path through `_say`; T21 (§2). |
| Refusal with no humidity reading | Worded (§4). |
| PETG 65 °C | Kept, with its 55 °C feeding cap (§3). |
| "Done" | A phase line, never a dialog (§1.4, §4). |
| Owner questions too long | Cut to five plain questions (§8). |
| **Round 2 (2026-12-01)** | |
| N1 slope unresolvable from whole-number data; field 3 may not be the AHT20 | H1 is a hard gate: wire types and the temperature/RH pairing, GET_TEMP env pair preferred if fractional (§0). "Level" = `abs(slope) + 2·SE < threshold` over at least `min_samples`; otherwise "unknown", and the explicit fallback stops at `min_min` with "humidity too coarse to judge; dried for the set time". A vent = a drop of several steps within 5 min. "Within 3 °C of target" replaced by "temperature steady", calibrated in H2 (§1.4). T25, T26. |
| N2 poll-driven derate not idempotent with the async retarget | Per-unit in-flight flag shared by derate, restore and the plan's cut-short; one derate attempt per unit per feeding episode; a failed lowering retries at the cap then stays off with one alert, never the hot nominal; cached-row check before `_dryer_policy` (§2). T27, T28. |
| N3 `klippy:shutdown` | Plans stop starting segments, phase `stopped`, "Stopped: printer shutdown"; resume only by a person's command or a same-boot restart (§1.9). T29. |
| Notes | Sag check (§1.2, T30); "dryer is active" refusal after a spurious stop -> re-read and adopt, not counted (§1.2, T31); lost stop ACK on cut-short retries the stop (§2); Keep-dry settle against the pre-plan room temperature, heating episodes as integer pairs (§1.6, T32); plan ends on slot families only for a new cooler family (§4, T33); new boot id reads "the printer restarted" (§4); `elapsed_s` and `saved_boottime` in one write, never mixed with `CLOCK_MONOTONIC` (§4); Keep-dry lifetime `keep_days` and owner question 6 (§1.6, §8). |
| **Round 3 (2026-12-01): ready to implement; notes** | In-flight flag cleared in `try`/`finally` on every exit, including exceptions (§2, T34). A restart after a shutdown leaves `stopped` plans stopped; only `OPENACE_DRY` or the screen resumes (§1.9, T29). H1's outcome is a code constant or driver-profile entry, never printer.cfg (T26). Give-up alert says what to do (§2). |
| **Round 4 (2026-12-01): owner decisions** | Stop rule = below the selected level, made physical: the room-temperature level becomes an AH ceiling at the pre-plan room temperature; stop after the initial rise has peaked and the reading stays below the ceiling for the settle window; levelling off and the material's usual time are fallbacks; H1 gate kept (§1.4). Screen shows the room-temperature equivalent against the level in both modes (§4). Maintenance (within 5 points: one 1-hour heat) vs full dry (2-hour unit timers chained by run-out), classified at start and at each Keep-dry re-trigger; comms-loss bound one run, stated on screen (§1.1-1.2). One verified end-of-plan stop instead of waiting out a 2-hour run (§1.4). Restore on restart, reboot and power loss with identity and family checks, downtime not counted (§4); one safety exception: a Klipper shutdown stays stopped until a person starts it (§1.9). Keep dry: 8 h per rolling 24 h, no lifetime (`keep_days` removed) (§1.6). Tests T1-T7, T16, T29, T32 rewritten; T35-T37 added; H2-H5, H7, H9 updated (§6). |
| **Round 4 review (2026-12-01): three blockers** | R1 room temperature only from a settled box (heater off `off_min`, falling < 1 °C/10 min; lowest kept); a warm start runs with room temperature unknown, ceiling and `humidity_room` off, raw reading shown, fallbacks decide (§1, T38). R2 Keep dry with an unreachable level: re-trigger reference = first settled reading after a non-ceiling finish + 5 points; one alert after the cap is hit 3 days running; desiccant not documented in the hardware docs, one tracker note suggests one may be present (§1.6, T39). R3 end-of-plan stop confirmed by two fresh reads and no temperature rise after 5 min; unconfirmed -> plan done, one alert with N minutes, never a start (§1.4, T40). Also: Duration screen notes that a level above the room stops early; open episodes saved as `[start, last_save]`, adopt after a host-only reboot adds `duration - remaining`; unchanged saves skipped, write cost measured in H8 (§4, T41). |

## 8. Owner decisions 2026-12-01

1. **Until dry stops** "until we get below the selected level". Made physical as above: the box counts
   as below the level when its air would read below it at room temperature, after the first rise of
   humidity has passed.
2. **The "/ N %" on the screen** is the room-temperature level: yes. The first number is shown converted
   to room temperature too.
3. **Keep dry heating cap:** "maybe 8": 8 hours of heating per 24 hours.
4. **Power cut or restart:** "Restore on restart." Plans resume after a Klipper restart, a reboot and a
   power loss.
5. **Run length:** high start humidity -> continuous drying (a full dry); within about 5 % of the target
   -> a maintenance dry of about 1 hour. "Initial drying can see humidity increase as moisture is
   released from the filament into the air and then it'll start dropping."
6. **Keep dry lifetime:** "No, stays on until disabled."

7. **Faults (answered 2026-12-01):** "No drying with a fault/error/warning." Broader than a Klipper
   shutdown: a plan does not start, continue or resume while Klipper is shut down or in error, the
   dryer reports a fault or a non-normal status, the unit reports an error of its own, or a start
   verification or sag check has failed. It stops with phase `stopped` and a reason naming the fault,
   and stays stopped until a person starts it again. Ordinary attention items unrelated to the dryer
   do not stop drying. The exact signal list is §1.10.
8. **Desiccant (answered 2026-12-01):** "Not currently but having desiccant would be the more typical
   situation." The design assumes a box that usually has a desiccant, so a level below the room's
   humidity is normally reachable; the R2 fallback (re-trigger reference from the first settled
   reading, the 3-day alert) stays for a box without one, and that alert suggests one: "ACE B can't get
   below 20 % in this room; a desiccant in the box helps. Keep dry is heating 8 hours a day."
9. **USB disconnect (answered 2026-12-01):** "Once USB disconnects you can't communicate with the [ACE]
   any more." A disconnect stops the plan (`DISCONNECT_STOPS_PLAN` stays True, §1.10); it is not paused
   for a resume on reconnect. The run the unit was given may still be going when it comes back, so that
   run is stopped then (§5).

## 9. Implementation plan (branch `wip/dry01-impl`, from `wip/session-1` e2ee3b2)

Owner decisions 7 and 8 (§8) are folded in: no drying with a fault (§1.10, steps 9-10 below); a
desiccant is the typical box (§1.6, step 10). Each step is one commit with its tests,
written first and seen failing.

1. **Spec in the branch** (this document, with this section).
2. **Pure physics and trend** (`openace/model/humidity.py`): Magnus vapour pressure, `AH(T, RH)`,
   `rh_at(T, AH)`, the least-squares slope with its standard error, the trend label (`falling`,
   `rising`, `level`, `unknown`) and vent detection in reading steps. Tests: T1 physics, T25.
3. **Drying profiles** (`openace/model/drying.py`): per-family `min_min` (Prusa times, §3), `max_min =
   2 × min_min` capped by the unit maximum, default level 20 % (H3), user profiles from saved state;
   `policy.choices[]` gain `min_min`, `max_min`; the H1 outcome is a driver-profile entry
   (`AceProfile.humidity_reading`, None for ACE 2 until H1 passes; `AceProfile.dryer_humidity` says
   whether a unit reports humidity at all). Tests: profile table, validation, T26 (constants, not
   printer.cfg).
4. **Saved state, FEATURE_LEVEL 9** (`persistence.py`, `state_store.py`): optional, additive `drying`
   = `{profiles, plans}`; malformed entries dropped, never a corrupt document; a level-8 document loads
   with no `drying`; a plan for a unit not in the topology is dropped; loading a plan beside a
   `dryer_derated` record drops the record. Tests: T14, T13 (load half).
5. **The plan controller** (`openace/model/drying_plan.py`, pure): the plan record, the plan clock
   (boot clock + boot id, §4), the settle tracker (room temperature from a settled box, R1), and
   `tick(observation) -> actions` implementing §1 and the plan half of §2: classification, chained
   runs, verified starts (no restart, §9.3), sag, faults, the ceiling and settle window after the
   initial rise, levelled-off / coarse / no-reading / maximum fallbacks, vents, stuck reading, the
   two-read end-of-plan stop (R3), cut-short to a lower allowed temperature, Keep dry with its
   reference (R2), the 8 h / 24 h cap and the 3-day alert, resume/adopt/cut-back, identity and slot
   families. Actions are data (`start`, `stop`, `alert`, `save`); the controller sends nothing.
   Tests: T1-T11, T16, T18, T20, T25, T26, T30-T33, T35-T41 against a scripted fake dryer.
6. **The Klipper host** (`klipper/extras/openace.py`): one reactor timer (20 s) feeds every dryer unit's
   reading to its settle tracker and ticks its plan; actions go to the driver under the per-unit
   in-flight flag (cleared in `try`/`finally`); an exception ends that plan with "internal error",
   one stop and one alert (T11); saves skip unchanged plans (T12, T41); `klippy:shutdown` marks every
   plan `stopped` and saves first (T29); `OPENACE_DRY` gains `HUMIDITY=` / `MODE=` and replaces a plan
   (T17), `OPENACE_DRY_STOP` ends it, `OPENACE_DRY_PROFILE SET|RESET`; ACE 1 is refused in words (T23);
   `openace_dryer.units[u].plan` published from a cached block (T22). Tests: T12, T15, T17, T22-T24, T29.
7. **One owner per unit and the print cap in the job poll** (§2): derate and restore skip planned
   units, a plan start drops `dryer_derated`; the derate check runs in the job poll with the cheap
   cached-row test first, one attempt per unit per feeding episode, and the 30 s give-up becomes an
   alert in words; every drying line names the unit by its label, also for a unit with no letter yet.
   Tests: T13, T19, T21, T27, T28, T34.
8. **Contract and docs**: `docs/contracts/openace-status-v1/README.md` (`plan`, `choices[].min_min` /
   `max_min`), a generated fixture `openace_dryer.plan.json`, `docs/commands.md`.

Placeholders marked (H*) live as named constants in `openace/model/drying_plan.py`; none is a
printer.cfg option.

### 9.1 Implementation notes (where the code had to choose)

- **`OPENACE_DRY_PROFILE_SET` / `OPENACE_DRY_PROFILE_RESET`** instead of `OPENACE_DRY_PROFILE SET|RESET`:
  Klipper's extended G-code parser rejects a bare word such as `SET` ("Malformed command"); the names
  follow `OPENACE_TIP_PROFILE_SET`.
- **The 8 h / 24 h Keep-dry cap counts all heating of a Keep-dry plan**, its first dry included (the
  owner's "8 hours of heating per 24 hours"). An Until-dry plan has no daily cap; `max_min` bounds it.
- **Ending phases.** Completions (dry, levelled off, coarse, maximum) end `done`; ends that are not
  completions (every §1.10 signal, different unit, cooler spool, replaced, stopped, printer shutdown,
  internal error) end `stopped`.
- **Sag** is judged only once the box has reached within 8 °C of the target in that run, so the
  heat-up after a start is never read as a sag.
- **A time limit that falls within the last 2 minutes of a run** waits for that run to run out rather
  than sending a stop; each run is sized so the plan's time-only end falls on a run-out where it can.
- **The whole-% H1 gate** compares one reading step with 3 points of room humidity at the plan's own
  room temperature (25 °C when it is not known); at 22 °C a 45 °C profile is just over 3 points.
- **Room-humidity start warning** is a console line, shown when the settled box reads above the level
  at the start (openACE has no separate room sensor; the settled box is its room reading).
- **Unit disconnected** is a `reason` value (§5) and is listed in the contract.
- **Seen-once test flake (not drying):** `tests/klipper/test_adaptive_probe_wire.py::
  test_assist_probe_inlet_event_stops_before_deadline_and_records_arrival` failed once in a full
  parallel run (`-n 8`) on 2026-12-01, while the tree held only a `drying_plan.py` change; it passed
  alone (11 passed) and in every other full run. A timing deadline under parallel load, recorded here so
  a recurrence is recognised.
- **Stop confirmation windows**: a cut-short stop is re-sent after `CUT_STOP_S` = 60 s; an end-of-plan
  stop must be confirmed within `END_STOP_S` = 600 s, each of its two tries (R3).
- **The in-flight flag**: the plan's cut-short holds the same per-unit flag as `_retarget_dryer`; the
  host sets or releases it in the plan tick's `finally`.

### 9.2 Owner decisions 7 and 8 (added after steps 1-8)

9. **Spec** (this revision): §1.3, §1.6, §1.9, §1.10, §8.
10. **No drying with a fault** (`drying_plan.py`, `dryer.py`, `openace.py`): a failed start
   verification or a sag stops the plan with no restart; an early stop keeps its one verified restart;
   `dryer_status()` gains `abnormal` (a dryer status present but not a known state); the observation
   carries it and the unit's own fault; each ends the plan `stopped` with its reason and one alert, and
   `OPENACE_DRY` refuses a humidity request in words while one is present. The 3-day alert and the
   start warning mention a desiccant. Tests: T8 and T30 rewritten (no restart), T42 (abnormal status,
   unit fault, resume with a fault present), T43 (refusal), T44 (slot errors and other attention items
   do not stop drying), T39 alert text.

### 9.3 Implementation review of 73f44ea (2026-12-01)

11. **Fixes** (`drying_plan.py`, `openace.py`; tests in `tests/model/test_drying_plan.py` and
   `tests/klipper/test_drying_review_fixes.py`, each seen failing first):
   - the plan's unit identity is `UnitSnapshot.device.key` (it read a field that does not exist, so
     every plan saved `unit_identity` null and the different-unit check never ran); a resume waits
     while the identity or any slot's presence is unknown, and a new plan is refused then (§5);
   - the print cap: per-cap attempts recorded first, a lower cap always applied, cache keyed on the
     unit's cap inputs and dropped with the feeding episode (§2);
   - a "dryer is active" refusal is adopted only while the unit reads running, bounded by
     `MAX_REFUSALS`; the heating episode opens on a verified start (§1.3);
   - owner rule: failed heat check, sag, stopped early, weak heater, missing or stuck reading, unit
     fault and USB disconnect (`DISCONNECT_STOPS_PLAN`) each stop the plan for good (§1.3, §1.7, §1.10);
   - `OPENACE_DRY`: labels in "not connected"; a timer replacing a plan is not a print lowering (§2).
   - re-review of 34e58c4: an unanswered start is verified by reading the unit, and any failure after a
     start was sent sends a stop (§1.3); non-latched fault signals debounced to 2 reads, motion after a
     stop is not a dryer fault (§1.10); a resume waiting for the unit stops after 10 min (§1.10); a cap
     already tried is not recomputed after a give-up (§2); the fault refusal is relabelled. `REACH_S`
     stays an (H*) placeholder.
   - final check of 74114a9: a disconnect inside an unconfirmed stop keeps the run to match (f82b1ba);
     the print cap leaves a run left behind to the plan's verified stop (§5); the fault debounce counts
     2 of the last 3 ticks (§1.10).
12. **Owner decision 9 (USB disconnect stops the plan)** and the run it leaves behind (§5, §8): the
   stopped plan stops that run once the unit is back, verified by two reads, never a start; a
   disconnect while a cut-short or end-of-plan stop is unconfirmed keeps that run to match. Tests:
   `tests/model/test_drying_plan.py` (left behind: stopped once, one read not enough, came back
   stopped, started by hand x3, unconfirmed stop, across a restart, different unit),
   `tests/model/test_drying_state.py` (saved field checked), `tests/klipper/test_drying_review_fixes.py`
   (host console line, a timer started after the disconnect is not stopped).
