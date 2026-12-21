# MACS bus findings (Electrolux / AEG tumble dryer)

The authoritative, machine-readable findings live in `src/device_bus_analyzer/spec/macs.yaml` (also shown in the
frontend under "Findings"). Every command, field, device and the run rules carry a status, exactly as for the BSH D-Bus:

* **confirmed** – verified (frame structure by arithmetic; values against what was done on the appliance)
* **assumed** – plausible and consistent with the recording, not yet verified by a targeted test
* **unknown** – seen on the bus, meaning not understood

Everything below comes from **one** AEG heat-pump dryer: a first recording (idle heartbeat, every programme and option
stepped through, start, stop, switch-off), a pause/resume recording, one complete wet run from start to self power-off,
and one short run with laundry that was already dry. Anything that rests on a single recording is "assumed" at best.
The expansion of the abbreviation "MACS" could not be verified and is not used here.

## Physical layer (confirmed)
RAST 2.5 connector, 4 pins: 1 = +12 V, 2 = +5 V, 3 = DATA, 4 = GND. 9600 baud, 8 data bits, even parity, 1 stop bit,
**inverted** logic (idle = 0 V). The ESP32 board is powered from the bus and is therefore only online while the dryer is
on; the dryer switches itself off a few minutes after the last use. The collector copes with that (reconnect with back-off).
The bus supply is NOT permanent: measured on a neighbouring connector of the same bus, +12 V appears when the mains plug is
inserted and again drops after 10 to 15 s, and the same happens after switching the dryer off (+12 V for 10 to 15 s, then dead;
measured once, with a multimeter). A board powered only from the bus boots when the dryer is switched on; until the
collector has connected and subscribed to the log, ESPHome drops log lines. Without a buffer the first telegrams were lost
(in one session the first 18 bursts, about 18 s). The recorder therefore buffers RAW1/HB1 lines in RAM (`use_buffer(400)`,
about 5 min of traffic) until a client subscribes to the log at INFO level, then replays them in order with their original
`seq` and `t_us`; it buffers again if the connection drops. The store gives such frames their board time once the first
heartbeat with a clock time arrives. Fast WLAN reconnect (`fast_connect`, optionally a static address) still helps.

## Pause and resume (second recording)
Start, pause 4 s later, 3 h of silence, resume, off. During the pause the bus stays powered and carries only the heartbeat
(about 3760 frames in 3.1 h, no CRC errors, device state stays `04` paused). Pause is `22/2a51` byte 1 = `62`, resume is
`22/2a51` = `60`, byte-identical to the start message, so a remote start would send the same frame. Not yet tried on the
bus; nothing in this project transmits. The run detection treats a start while the controller reports paused as a
continuation of the same run (`resume_after_state` in the spec, assumed).

The programme selection (`22/2a50`) is sent when the dryer is switched on and when the programme button is pressed. A board
that is still booting at power-up misses it, so the run then has no programme name.

## Frame (confirmed: 246 of 249 frames in the recording have a valid checksum)

```
C9 DD SS LL <payload, LL bytes> XX          DD destination, SS source, XX = XOR of all preceding bytes
98 XX XX2                                   ACK: checksum byte of the message, then the XOR of both ACK bytes
```

* The **source is on the wire** (unlike the BSH D-Bus), so sender and receiver are not derived. What a device *is* is derived
  from its traffic and carries a status (`devices:` in the spec).
* The first payload byte is the message type. In the analyzer a command key reads `DD/SSTT`, for example `2a/225f` =
  heartbeat (type `5f`) from `22` to `2a`. The stored `cmd` is `source << 8 | type`, the stored data excludes the type byte;
  field byte numbers in the spec count from there.
* 3 of 249 frames failed the checksum. They sit in dense compressor traffic where frames are glued together; the parser
  resynchronises byte by byte and reports them instead of hiding them.

## Devices (assumed)
| Address | Role | Evidence |
|---|---|---|
| `0x22` | dryer control board (main controller) | sends heartbeat, state and time; wakes and polls `0x30` |
| `0x2A` | user panel | sends programme, start/stop, on/off; acknowledges the heartbeat |
| `0x30` | motor inverter board (drum motor) | answers status queries from power-on, also while idle; identifies as ASCII `M1IB1606`; takes a signed drum speed set point and reports the actual speed (the compressor is not on this board; the motor probably also drives the process-air fan) |
| `0x00` | broadcast | target of the wake-up messages at power-on and start |

## Messages seen
| Key | Meaning | Status |
|---|---|---|
| `2a/225f` | heartbeat `5f 03`, every 3 s, always acknowledged | confirmed |
| `22/2a50` | programme selection; byte 0 = layout (`03` full, `02` short request `02 <programme>` once at power-on); byte 13 = programme number 1…10, byte 7 drying time, bytes 8-10 delayed start | confirmed |
| `2a/2250` | answer to the short request at power-on: the stored settings of that programme, byte-identical to the full selection that follows (three power-ons) | assumed |
| `22/2a51` | panel command: `60` start (also resume), `61` programme selector turned (leaves the end state or the anti-crease phase, controller answers with state `01`), `62` pause (cancel while ready) | confirmed (`60` start, `62` pause; `61` assumed) |
| `2a/2252` | device state (byte 1): `0b` off, `03` idle after power-on or after the programme ended, `01` ready, `02` running, `04` paused, `09` cancelled; byte 2 = phase (`01` drying, `02` cooling, `04` anti-crease); byte 6 bit 1 = door open (**confirmed**); byte 8 = set when drying ends (`70`, `50`: meaning open; `40` early, laundry already dry); byte 8 is probably a bit mask (`0x40` ended, `0x10` went through cooling and anti-crease, `0x20` seen once) | confirmed (`02` running, `04` paused, `0b` off, door bit, phases; the rest assumed) |
| `22/2a53` | on/off from the panel: `20` off button, `10` the dryer switches itself off (5 min without input, also after a programme), `00` once at power-on | confirmed (`10`, `20` off; `00` assumed) |
| `22/3011` | motor inverter board identification `M1IB1606` | confirmed |
| `30/2210`, `00/3010`, `30/2214`, `22/3014` | wake-up and query handshake with the motor inverter board | assumed / unknown |
| `2a/2256` | time, byte 1 = layout. Layout `00`: **bytes 2-3 = remaining time in minutes as on the display** (`ffff` = none), bytes 4-5 = its upper bound, counting down; layout `05`: anti-crease countdown; `02` while ready; `03` counters; `04`: byte 4 = maximum load of the selected programme in 0.1 kg | confirmed (remaining time) / assumed |
| `2a/2257` | alarm? only `03 00 00 00 00` once per power-on (no alarm) | unknown |
| `22/2a11` | panel identification (ASCII `U1CB820GZ`), sent once at power-on | assumed |
| `22/2a55` | options of the selected programme, sent before every `22/2a50`: one fixed value per programme; byte 1 = selectable dryness levels, byte 7 = longest drying time (120), bytes 9-11 = programme identifier | assumed |
| `2a/2255` | running programme: sent by the controller after every start and at power-on, bytes 8-11 as in `22/2a55` | assumed |
| `30/2211` | parameter blocks for the motor inverter board, sent at every start, identical in every programme: a configuration download after the board identified itself (request `30/2210 = 01`, answer `22/3011`, blocks `00`-`03`, closing `01 2e 00`) | assumed |
| `30/2212` | drum command: bytes 1-2 signed speed set point (`+1840` for the first 75 s, then per programme, `+-1932` anti-crease, `0` stop); see *Drum pattern* | assumed |
| `22/3012` | drum status: actual speed (bytes 1-2, bit 15 = set point reached), a temperature in deg C (byte 7, sensor position unknown), motor current (bytes 8-9, raw), **motor power in W** (bytes 10-11), **laundry moisture** (bytes 14-15 and 16-17); power = 0.300 x current in all recordings, i.e. a fixed factor | assumed (motor power confirmed) |
| `2a/2210`, `2a/2211`, `2a/2253`, `00/2210`, `00/2a10` | power-on sequence (wake-ups, controller identification, on/off echo): every node announces itself with a broadcast `<own address>10 00 24` (`00 23` from the motor inverter board), the controller asks with `x10 = 01` for the identification and answers it with `x11` | assumed |

## What "confirmed" needs, and how to get there
A value is *confirmed* only when it was checked against what was done or seen on the appliance. Many recordings of the
same pattern make an assumption safer, they do not confirm it. In the spec a message can be confirmed while single
fields are not, and an enum field can list `confirmed_values` when only some of its values were checked. The cheapest
way to confirm something is a short test with a marker set in the analyzer at the moment of the action, so the proof is
in the recording itself and not only in somebody's notes.

| # | Test at the dryer (set a marker for every step) | Confirms / decides | Effort |
|---|---|---|---|
| 1 | Start a programme, press pause three times with 10 s in between, resume with start each time | `22/2a51 = 62`, state `04`, resume | done: `62` and state `04` confirmed |
| 2 | After a programme has ended and once during anti-crease: turn the selector | `22/2a51 = 61`, state `01` and `03` | 2 min |
| 3 | Switch off with the button in four situations: ready and untouched, ready after changing an option, paused, and let it switch itself off | `22/2a53` `10` against `20`, `00` at power-on | done: `20` = button, `10` = self power-off |
| 4 | Pause in the ready state (cancel) | state `09` | 1 min |
| 5 | Press every option button on its own and say its name; step the dryness level and read the name off the panel | `22/2a50` bytes 5, 6, 8, 16 and the dryness names, the masks in `22/2a55` | 10 min; byte 6 of `22/2a50` is expected to be the anti-crease or the signal button |
| 6 | Set a delayed start of 30 min, start, wait until it runs | state during the delay, `2a/2256` layout `02` (a countdown in 10-s steps was seen there) | 35 min, mostly waiting |
| 7 | Select programme A, switch off, switch on; repeat with programme B | short form of `22/2a50` at power-on, `2a/2250` | 3 min |
| 8 | During a normal run note the time when the display or the sound changes: cooling begins, remaining time 0, anti-crease ends | phases `02` and `04`, layout `05` | phases done (confirmed by the owner); layout `05` still open |
| 9 | At the end of every run note which indicators are lit (empty tank, clean filter, condenser) | bits of byte 8 in `2a/2252` (`70` against `50`) | one data point: filter and tank symbols lit with `50`; expected: `0x40` filter, `0x10` tank, `0x20` a third indicator (condenser?), so watch for a third symbol |
| 10 | Start once with an empty drum and once with dry laundry | end code `00` against `40`, lower end of the moisture scale | 2 x 6 min |
| 11 | Count the drum turns for 60 s at the start (set point 1840) and later (2760) | unit of the drum speed (gear ratio) | 3 min |
| 12 | Open the door in the middle of a run and measure laundry and drum air with a thermometer | where the temperature in `22/3012` byte 7 is not measured | 3 min |
| 13 | Compare the maximum loads with the programme table in the manual of this model | `2a/2256` layout `04` | no dryer needed |
| 14 | When an indicator such as "tank full" stops a run by itself, note the time | `2a/2257` (alarm) | when it happens |

Assumptions that came from the recordings alone (no test yet): the dryness mask in `22/2a55` byte 1 (bit n = level n),
byte 5 of `2a/2252` (= drying phase over), bit 6 of its byte 6 (set while the end depends on the moisture, clear while
a fixed time runs), bit 7 in byte 5 of the drum command (idle), the two moisture channels as one quantity. The programme
counter in `2a/2256` layout `03` is confirmed (+17 for 17 completed programmes).

Still open after these tests and only reachable by more data: the parameter blocks `30/2211`, `30/2214` / `22/3014`,
the two moisture channels as a physical unit, bytes 3-4 of the drum command.

## A complete run (one wet run, Eco)
| Phase | What the bus shows |
|---|---|
| start | `22/2a51 = 60`, state `02`, phase `01`; wake-up and parameter blocks for `0x30`; drum starts at +1840 and, with wet laundry, goes to +2760 after the first reversal (with dry laundry it stayed at 1840) |
| drying (about 3.9 h) | remaining time in `2a/2256` layout `00`, re-estimated several times; a short reversal (stop, -2760, stop, +2760) every 40 min; moisture fell from about 320 to 120 |
| cooling (1 to 41 min, see *Phases*) | phase `02`, byte 5 = `05`; the temperature falls; the remaining time counts this phase down to 0 |
| anti-crease (about 30 min) | phase `04` when the remaining time reaches 0; drum +-1932 for 5 s every 33 s, layout `05` counts down from 29 |
| end | state `03`, byte 8 = `70`; drum idle command; moisture and current go to 0 |
| self power-off (5 min later) | `22/2a53 = 10`, state `0b`, the bus goes dead |

With laundry that was already dry the moisture read 62-66 from the first minute and the programme ended after 5 min with
state `03`, byte 8 = `40` (no cooling, no anti-crease), followed by the same self power-off.

## Runs
A run starts at the start command (`22/2a51` with byte 1 = `60`) and ends at the first device state `03`, `09` or `0b`
after it, or at the last telegram before a 10-minute silence (the board is powered from the bus). The remaining time at
the start and end comes from `2a/2256` layout `00`. When the start command was missed because the board was still booting
(older firmware without buffer, connection lost), the first drum command with the drum enabled (`30/2212` byte 5 = `01`)
outside every detected run starts the run (the idle command before and after a run has byte 5 = `80`/`81` and a non-zero
set point, so the set point alone is no sign of a run)
(`fallback_start`, `start_by = fallback`). All of this is *assumed*.

## Phases (15 complete runs: Eco, Cotton, Bedding XL, Down)
* The drying phase ends when the laundry is dry (moisture readings of about 105-130) or at a time limit: 230 ± 2 min
  for Eco and Bedding XL (five runs), about 242 min for Down (one run).
* The cooling phase lasts 41 min after a drying phase that hit the limit (36 for Down). Otherwise it is short and the
  same for a programme: 1 min Eco, 10 min Bedding XL (three runs each), 6 min Cotton, 16 and 26 min Down.
* The anti-crease phase lasts 30 min; turning the programme selector (`61`) or opening the door ends it.
* Opening the door during a run pauses it (state `04`); closing the door does not resume, start (`60`) does.

## Drum pattern
| Programme | Set point | Reversal |
|---|---|---|
| Eco | +2760 | 10 s backward every 40.4 min |
| Cotton | +2760 | every 10.4 min |
| Down | +2668 | every 10.4 min |
| Bedding XL | +2852 | 93 s forward, 13 s backward (a cycle every 1.9 min) |

The moisture channels read 0 while the drum stops or turns backward and for about 45 s after every (re)start in the
forward direction. In Bedding XL that leaves a reading in about 40 % of the status messages, whatever the laundry.

## Motor power as an airflow hint
Bytes 10-11 of `22/3012` are the motor power in W (checked against a power meter at two levels: 173 W / 188 W in the
cooling phase, 16 W / 19 W in the anti-crease phase). The motor probably also drives the process-air fan: at the same
set point the current was 363-444 in six runs before the lint filter was rinsed and 515-659 in the eight runs after it,
in every programme. A clearly lower value with similar laundry therefore hints at a blocked air path (assumed).

## Open points (need labelled recordings)
* the second option in `22/2a50` (byte 6 toggles `01` / `04` without changing the time), bytes 5-6 of `22/2a55`
* alarm messages (`2a/2257` only ever carried zeros)
* `2a/2256` layout `02`; why the upper bound of the remaining time is extended in some runs
* where the temperature of `22/3012` is measured (up to 85 deg C: probably motor or board, not the drum air)
* byte 8 of `2a/2252`: `50` and `70` are set at the start of the anti-crease phase, before the door is opened. `70` came
  once (the first complete run), `50` fourteen times, after drying phases that hit the time limit and after ones that
  did not, so `50` does not mark the limit
* `30/2214` / `22/3014`: once at every start and three times when the motor board goes to standby
* still to test on purpose: pause (`62`) pressed on request, the drum direction against the sign of the set point

## Home Assistant
The example firmware (`firmware/macs-analysis.example.yaml`) exposes what is understood so far: state, programme number,
programme phase (drying / cooling / anti-crease), remaining time as on the display, anti-crease remaining time, door,
temperature, both moisture channels, motor power and current, programme name, dryness level, operating hours, programme
counter and the end code of byte 8. "Done" is best taken
from the start of the anti-crease phase: drying and cooling are over and the laundry can be taken out. The appliance's
power draw is a poor signal for this: the compressor stops when cooling starts, up to 40 min before that point.

## Counters
`2a/2256` layout `03`, sent at power-on and at the start and end of the anti-crease phase, carries the operating hours in
0.1 h (bytes 2-3) and the number of programmes run (bytes 4-5). Both grew exactly with the recorded runs.

## Disturbances
The one-byte XOR accepts a damaged frame now and then. A disturbance once produced `C9 20 20 00 C9` right before a real
frame: a "message" with LL = 0 whose checksum happened to fit, which also swallowed the marker of the real frame. Every
message carries a type byte, so the recorder and the decoder treat LL = 0 as noise and resynchronise on the next byte.

Short fragments that look like the start of a frame also occur, e.g. `C9 22 01 F8` (a "frame" of 248 bytes) right before
real frames. The recorder used to wait for the rest and, when the bus went idle first, wrote everything collected so far
as one undecoded burst; the Home Assistant values then missed the frames inside (83 bursts in four weeks, among them 11
programme selections). Now only the first byte of an incomplete candidate is released as rest and decoding resumes
right behind it. The analyzer always decoded these bursts correctly.

## Recording
Use `src/device_bus_analyzer/firmware/macs-analysis.example.yaml` with `src/device_bus_analyzer/firmware/macs_recorder.h`. The recorder assembles frames by their length
byte and writes one `RAW1` burst per frame (with its ACK) instead of cutting at a time gap, because the pauses inside a
frame are not reliably shorter than the pauses between frames. Bytes that fit no frame are kept raw as their own burst.

## Programme numbers (assumed)

Byte 13 of `22/2a50` follows the programme knob. The names come from the order in which the user stepped through the
programmes on one dryer (display names, translated). Later runs that the user named (Eco) decoded to the same number,
and the maximum load the controller reports per programme (`2a/2256` layout `04`: 5 / 8 / 8 / 4 / 2 / 4.5 / 4 / 3 / 2 / 1 kg
for 1-10) matches the programme table of a sister model for these names.

| Value | Programme | Value | Programme |
|---|---|---|---|
| 1 | Mix Dry | 6 | Bedding XL |
| 2 | Eco | 7 | Sportswear |
| 3 | Cotton | 8 | Down |
| 4 | Easy care | 9 | Light ironing |
| 5 | Delicates | 10 | Refresh |

Option encoding in `22/2a50` (confirmed: values compared with what the user set and read off the display; one recording):

- byte 1: dryness level (`01` iron dry, `02` cupboard dry, `04` extra dry, `00` none; assumed from the effect on the time)
- byte 7: drying time in minutes, 10 to 120 in 10-minute steps (then back to 0)
- byte 8 bit 7: delayed start set (`4b` without, `cb` with)
- bytes 9-10: delayed start in minutes (big endian): 30-minute steps up to 2 h, then hourly up to 20 h (1200), then back to 0

Signal and anti-crease (Knitterschutz) options are not decoded yet.
