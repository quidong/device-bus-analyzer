# Confirming findings and investigating unknown telegrams

How a finding moves from `unknown` to `assumed` to `confirmed`, and how to get at telegrams that are not understood
yet. The per-command next step is the `verify` text in the spec (`src/device_bus_analyzer/spec/*.yaml`), shown on the
Findings page as "Next check". Nothing here needs a write to the bus: every test is done on the appliance itself.

## When a status may be raised

| Status | Rule |
|---|---|
| `unknown` | Seen on the bus. No hypothesis, or one that has never been tested. |
| `assumed` | A hypothesis that fits **every** recording so far, but one of these is still true: the value was seen in one state only, the link is a correlation that was found afterwards, or the only reference is another project or another model. |
| `confirmed` | All of: (1) the hypothesis was written down **before** the test (in `verify` or the evidence), (2) the value was seen in at least two states and each change was caused on purpose or matched an independent observation (panel display, power meter, clock), (3) at least three independent observations, (4) no counterexample among all intact frames of the recordings. |

A single counterexample puts a `confirmed` entry back to `assumed`; the evidence then names it. Counts are written as
"n of m" so the next reader can see how broad the base is. Frames with a CRC error never count, in either direction.

## Writing a `verify` entry

One or two sentences that answer three questions: what is the hypothesis, which action or recording tests it, and what
result counts as confirmed (or keeps it open). When the test has been done, move the result into `evidence`, adjust
the status and rewrite or remove `verify`.

## Ways to investigate, by kind of telegram

**The value never changes** (always `00`, always the same bytes). Nothing can be learned from more normal runs.
Provoke a different state, one change at a time, and compare the frame before and after:

- change one setting in the appliance's settings menu, power-cycle, compare the power-on block byte by byte;
- cause a harmless fault or warning (water tap closed before the start, door open when Start is pressed);
- compare with another model: one recorded power-on from a contribution is enough for lists and identification frames.

**The value changes on its own during a run** (steps, pulses, counters). Align all runs on the start and compare:

- what repeats to the second in every run of a programme is the fixed sequence; what moves is decided by the appliance;
- compare programmes with each other: common blocks belong to the machine, different ones to the programme;
- add an independent measurement. A power meter on the appliance circuit shows the heater at one sample per minute;
  pumps and valves need a sample every 10 s or faster. Energy per run can be taken from a counter and compared with
  bytes that look like a programme property.

**The value follows an action on the panel.** Press one key at a time with a pause of a few seconds, note the order,
and repeat the same order once: the frames must repeat. Also note what produces **no** telegram; that is a finding too.

**A telegram that should be there is missing.** First rule out the recording, then the hypothesis:

- check the Quality page for CRC errors and gaps in the burst sequence at that time; a damaged frame is not a missing one;
- compare the number of frames of the run with other runs of the same programme: a run with fewer frames lost some,
  a run with about twice as many was recorded twice;
- only when the recording is intact does a missing telegram count as a counterexample.

**A telegram has never been seen at all** (settings, faults, programmes nobody uses). Keep a short list of what has not
been recorded yet and tick it off: every programme once, every option on every programme, delayed start, abort,
each setting of the settings menu, refill indicators in both states, one fault.

## Working rhythm

1. Pick the entry with the cheapest test (often a two-minute action at the appliance without a run).
2. Write the expected frames into `verify` before the test.
3. Do the test, note the time and what was pressed or shown.
4. Compare, write the result as "n of m" into `evidence`, set the status by the table above.
5. Add or extend a test in `tests/` that pins the new statement, so a later edit cannot silently drop it.
