"""The frame-aligned recorder of the dryer firmware is plain C++; compile it on the host and feed it the same synthetic
telegrams the Python decoder is tested with. Skipped when no C++ compiler is installed."""
import random
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from device_bus_analyzer.logformat import parse_line
from device_bus_analyzer.protocols import macs as m

ROOT = Path(__file__).parent
CXX = shutil.which("g++") or shutil.which("c++") or shutil.which("clang++")
pytestmark = pytest.mark.skipif(CXX is None, reason="no C++ compiler")


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    exe = tmp_path_factory.mktemp("fw") / "macs_recorder_host"
    subprocess.run([CXX, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-o", str(exe), str(ROOT / "firmware" / "macs_recorder_host.cpp")],
                   check=True)
    return exe


def run(harness, lines):
    out = subprocess.run([str(harness)], input="\n".join(lines) + "\n", capture_output=True, text=True, check=True).stdout.splitlines()
    bursts = []
    for line in out:
        e = parse_line(line)
        if e and e.get("typ") == "RAW1":
            bursts.append(e["data"])
    state = [x for x in out if x.startswith("STATE")][0].split()
    return bursts, out, state


def msg(dest, src, payload_hex):
    return m.build_frame(dest, src, bytes.fromhex(payload_hex))


def with_ack(f):
    return f + m.build_ack(f)


def test_frame_split_across_uart_callbacks_stays_one_burst(harness):
    f = with_ack(msg(0x22, 0x2A, "50 03 02 00 00 00 02 01 00 4b 00 00 00 00 05 00 00 01 00"))
    bursts, _, _ = run(harness, [f[:7].hex(), f[7:15].hex(), f[15:].hex(), "IDLE"])
    assert bursts == [f]


def test_message_waits_for_its_ack_and_ack_in_next_callback_is_attached(harness):
    f = msg(0x2A, 0x22, "5f 03")
    bursts, _, _ = run(harness, [f.hex(), m.build_ack(f).hex(), "IDLE"])
    assert bursts == [f + m.build_ack(f)]


def test_message_without_ack_is_released_after_idle(harness):
    f = msg(0x2A, 0x22, "5f 03")
    bursts, _, st = run(harness, [f.hex(), "IDLE"])
    assert bursts == [f] and "pending=0" in st


def test_two_frames_in_one_callback_become_two_bursts(harness):
    a, b = with_ack(msg(0x2A, 0x22, "5f 03")), with_ack(msg(0x22, 0x2A, "51 00 60 00 00 1b 03"))
    bursts, _, _ = run(harness, [(a + b).hex(), "IDLE"])
    assert bursts == [a, b]


def test_garbage_checksum_errors_and_truncation_are_kept_raw(harness):
    good = with_ack(msg(0x2A, 0x22, "5f 03"))
    bad = bytearray(msg(0x22, 0x2A, "51 00 62"))
    bad[-1] ^= 0x55
    stream = b"\x00\x01" + bytes(bad) + good + msg(0x22, 0x2A, "51 00 60 00 00 1b 03")[:-3]
    bursts, out, _ = run(harness, [stream.hex(), "IDLE"])
    assert b"".join(bursts) == stream                           # nothing lost, nothing invented
    assert good in bursts
    frames = [f for b in bursts for f in m.parse_burst(b)[0] if f.crc_ok]
    assert [f.key for f in frames] == ["2a/225f"]


def test_decoded_state_for_home_assistant_and_heartbeat_line(harness):
    lines = [with_ack(msg(0x22, 0x2A, "50 03 02 00 00 00 02 01 00 4b 00 00 00 00 07 00 00 01 00")).hex(),
             with_ack(msg(0x22, 0x2A, "51 00 60 00 00 1b 03")).hex(),
             with_ack(msg(0x2A, 0x22, "52 03 02 01 00 00 00 41 00 00")).hex(),
             msg(0x30, 0x22, "10 00 24").hex(), "IDLE", "HB"]
    bursts, out, st = run(harness, lines)
    assert st[1:5] == ["2", "7", "96", "1"]                       # state running, programme 7, command start, compressor board seen
    hb = [parse_line(x) for x in out if " HB1 " in f" {x} "][0]
    assert hb["typ"] == "HB1" and hb["ok"] == 4 and hb["crc"] == 0 and hb["rest"] == 0 and hb["bursts"] == len(bursts) == hb["seq"]


@pytest.mark.parametrize("seed", range(8))
def test_random_stream_random_chunking_loses_nothing(harness, seed):
    rnd = random.Random(seed)
    parts, expected = [], []
    for _ in range(60):
        kind = rnd.random()
        if kind < 0.7:
            f = msg(rnd.choice([0x22, 0x2A, 0x30]), rnd.choice([0x22, 0x2A, 0x30]), bytes([rnd.randrange(0x10, 0x60)] + [rnd.randrange(256) for _ in range(rnd.randrange(0, 30))]).hex())
            unit = with_ack(f) if rnd.random() < 0.8 else f
            expected.append(f)
        else:
            unit = bytes(rnd.choice([x for x in range(256) if x not in (m.MARKER, m.ACK_MARKER)]) for _ in range(rnd.randrange(1, 6)))   # noise without frame/ACK starts is unambiguous
        parts.append(unit)
    stream = b"".join(parts)
    lines = []
    for unit in parts:                                          # random UART chunking; silence only between units
        i = 0
        while i < len(unit):
            n = rnd.randrange(1, 12)
            lines.append(unit[i:i + n].hex())
            i += n
        if rnd.random() < 0.3:
            lines.append("IDLE")
    lines.append("IDLE")
    bursts, _, st = run(harness, lines)
    assert b"".join(bursts) == stream and "pending=0" in st
    found = [f.raw for b in bursts for f in m.parse_burst(b)[0] if f.crc_ok]
    assert all(e in found for e in expected)                      # every real frame is recovered by the Python parser


def _seqs(out):
    return [parse_line(x)["seq"] for x in out if parse_line(x) and parse_line(x).get("typ") in ("RAW1", "HB1")]


def test_without_subscriber_everything_is_buffered_and_replayed_in_order(harness):
    # the board boots with the dryer; the collector subscribes some seconds later
    a, b = with_ack(msg(0x2A, 0x22, "5f 03")), with_ack(msg(0x2A, 0x22, "52 03 03 00 00 00 00 43 00 70"))
    lines = ["BUF 100", a.hex(), "IDLE", "HB", b.hex(), "IDLE", "FLUSH 10"]
    bursts, out, st = run(harness, lines)
    assert bursts == [] and "buffered=3" in st and "FLUSHED 0" in out        # not live: nothing is written
    lines += ["LIVE 1", "FLUSH 2", a.hex(), "IDLE", "FLUSH 10"]
    bursts, out, st = run(harness, lines)
    assert bursts == [a, b, a] and "buffered=0" in st
    assert _seqs(out) == [1, 1, 2, 3]                                       # HB1 after burst 1 keeps its place and its seq
    hb = [parse_line(x) for x in out if " HB1 " in f" {x} "][0]
    assert hb["bursts"] == 1 and hb["epoch"] == 1800000000


def test_live_frames_wait_behind_the_replay(harness):
    a, b = with_ack(msg(0x2A, 0x22, "5f 03")), with_ack(msg(0x22, 0x2A, "51 00 60 00 00 1b 03"))
    bursts, out, _ = run(harness, ["BUF 100", a.hex(), "IDLE", "LIVE 1", b.hex(), "IDLE", "FLUSH 1", "FLUSH 1"])
    assert bursts == [a, b] and _seqs(out) == [1, 2]


def test_buffer_overflow_drops_the_oldest_and_shows_as_a_seq_gap(harness):
    f = with_ack(msg(0x2A, 0x22, "5f 03"))
    bursts, out, st = run(harness, ["BUF 3"] + [f.hex(), "IDLE"] * 5 + ["LIVE 1", "FLUSH 10"])
    assert _seqs(out) == [3, 4, 5] and "dropped=2" in st


def test_connection_lost_mid_run_buffers_again(harness):
    f = with_ack(msg(0x2A, 0x22, "5f 03"))
    bursts, out, st = run(harness, ["BUF 10", "LIVE 1", f.hex(), "IDLE", "LIVE 0", f.hex(), "IDLE", f.hex(), "IDLE"])
    assert _seqs(out) == [1] and "buffered=2" in st


def test_without_buffer_lines_are_written_immediately(harness):
    f = with_ack(msg(0x2A, 0x22, "5f 03"))
    bursts, out, _ = run(harness, ["LIVE 0", f.hex(), "IDLE"])
    assert bursts == [f]


def test_zero_length_disturbance_does_not_swallow_the_next_frame(harness):
    real = with_ack(msg(0x22, 0x30, "12 03 8a ab 0a c8 00 00 2e 01"))
    bursts, out, st = run(harness, ["c9202000" + real.hex(), "IDLE"])
    frames = [f for b in bursts for f in m.parse_burst(b)[0] if f.crc_ok]
    assert [(f.ds, f.cmd) for f in frames] == [(0x22, 0x3012)]
    assert real in bursts                                   # the real frame is one burst, not split behind a fake one


def _values(st_line):
    return dict(kv.split("=") for kv in st_line.split()[1:])


def _run_values(harness, lines):
    _, out, _ = run(harness, lines)
    return _values([x for x in out if x.startswith("VALUES")][-1])


def test_values_for_home_assistant(harness):
    state = with_ack(msg(0x2A, 0x22, "52 03 02 04 00 00 05 41 00 50"))          # running, anti-crease, door closed
    rem = with_ack(msg(0x2A, 0x22, "56 03 00 00 ad 00 cb"))                       # remaining 173 min
    ac = with_ack(msg(0x2A, 0x22, "56 03 05 1d"))                                 # anti-crease 29 min
    cnt = with_ack(msg(0x2A, 0x22, "56 03 03 1e 25 00 f9"))                       # 771.7 h, 249 programmes
    drum = with_ack(msg(0x22, 0x30, "12 03 8a c9 0a c8 00 00 28 01 90 00 76 00 00 00 79 00 7a"))
    v = _run_values(harness, [state.hex(), "IDLE", rem.hex(), "IDLE", ac.hex(), "IDLE", cnt.hex(), "IDLE",
                              drum.hex(), "IDLE", "WAIT 4000"])
    assert v == {"phase": "4", "door": "0", "end": "80", "remaining": "173", "anticrease": "29", "hours10": "7717",
                 "programmes": "249", "temp": "40", "speed": "2761", "moist": "121,122"}


def test_door_is_not_reported_right_after_power_on_or_while_off(harness):
    booting = with_ack(msg(0x2A, 0x22, "52 03 01 00 00 00 00 43 00 00"))         # bit 1 set while starting up
    open_ = with_ack(msg(0x2A, 0x22, "52 03 01 00 00 00 00 43 00 00"))
    off = with_ack(msg(0x2A, 0x22, "52 03 0b 00 00 00 00 43 00 00"))
    assert _run_values(harness, [booting.hex(), "IDLE"])["door"] == "-1"
    assert _run_values(harness, [booting.hex(), "IDLE", "WAIT 4000", open_.hex(), "IDLE"])["door"] == "1"
    assert _run_values(harness, [booting.hex(), "IDLE", "WAIT 4000", off.hex(), "IDLE"])["door"] == "-1"


# A burst recorded on a real dryer: the fragment C9 22 01 F8 looks like the start of a 248-byte frame and used to swallow
# the eleven real frames behind it (the board dumped everything as one undecoded burst when the bus went idle).
DISTURBED = bytes.fromhex(
    "c92201f8c92a220956030400001e0000008798871fc9222a0e550300000000000200cb024c00001e981e86c9222a135003020000000201"
    "004b000000000700000100cd98cd55c92a220756030000b400f0d798d74fc92a22075603000050006ead98ad35c92a2209560304000028"
    "008001309830a8c9222a0e550316000000000278cb043b000001980199c9222a135003020000004201004b0000000006000001008c988c"
    "14c92a22075603000050006ead98ad35c92a2207560300008300a1b198b129c92a220956030400002d008001359835ad")


def more(out):
    return dict(kv.split("=") for kv in [x for x in out if x.startswith("MORE")][0].split()[1:])


def test_disturbance_that_looks_like_a_long_frame_does_not_swallow_the_frames_behind_it(harness):
    bursts, out, st = run(harness, [DISTURBED[:90].hex(), DISTURBED[90:].hex(), "IDLE"])
    frames = [b for b in bursts if len(b) > 4]
    assert len(frames) == 11 and all(m.checksum(b[:b[3] + 4]) == b[b[3] + 4] for b in frames)
    assert b"".join(bursts) == DISTURBED                      # nothing lost, nothing reordered
    assert st[2] == "6"                                         # the last programme selection inside the burst (Bedding XL)
    mo = more(out)
    assert mo["ok"] == "11" and mo["noack"] == "0" and mo["rest"] == "4"
    assert [x for x in out if x.startswith("VALUES")][0].split()[4] == "remaining=131"


def test_incomplete_frame_at_idle_is_released_byte_wise_and_later_frames_still_decode(harness):
    f = with_ack(msg(0x2A, 0x22, "52 03 02 01 00 00 00 41 00 00"))
    broken = msg(0x2A, 0x22, "5f 03")[:5]                       # cut off: the checksum never arrives
    bursts, _, st = run(harness, [broken.hex(), "IDLE", f.hex(), "IDLE"])
    assert b"".join(bursts) == broken + f and bursts[-1] == f and st[1] == "2"


def test_remaining_time_is_two_bytes_and_ffff_means_none(harness):
    t = lambda h: with_ack(msg(0x2A, 0x22, "56 " + h)).hex()
    _, out, _ = run(harness, [t("03 00 01 04 00 ca"), "IDLE"])
    assert "remaining=260 " in [x for x in out if x.startswith("VALUES")][0]
    _, out, _ = run(harness, [t("03 00 01 04 00 ca"), t("03 00 ff ff 00 01"), "IDLE"])
    assert "remaining=-1 " in [x for x in out if x.startswith("VALUES")][0]


def test_programme_from_short_form_and_controller_echo_and_dryness(harness):
    _, _, st = run(harness, [with_ack(msg(0x22, 0x2A, "50 02 06")).hex(), "IDLE"])
    assert st[2] == "6"
    echo = with_ack(msg(0x2A, 0x22, "50 03 02 00 00 00 02 01 00 4b 00 00 00 00 08 00 00 01 00"))
    _, out, st = run(harness, [echo.hex(), "IDLE"])
    assert st[2] == "8" and more(out)["dryness"] == "2"
    sel = with_ack(msg(0x22, 0x2A, "50 03 04 00 00 00 02 01 00 4b 00 00 00 00 03 00 00 01 00"))
    _, out, st = run(harness, [sel.hex(), "IDLE"])
    assert st[2] == "3" and more(out)["dryness"] == "4"


def test_motor_current_and_power(harness):
    f = with_ack(msg(0x22, 0x30, "12 03 8a c8 0a c8 00 00 37 02 35 00 ad 00 00 01 31 01 43"))
    _, out, _ = run(harness, [f.hex(), "IDLE"])
    mo = more(out)
    assert mo["current"] == "565" and mo["power"] == "173"


@pytest.mark.parametrize("burst", [
    "c920f8c922301312038ab30ac80000220184007a0000013101438d988d15c930220812000ac8064a01004e984ed6",
    "c92200f8c92200f8c922301312038b2af4dc0000350135005e0000000000000f980f97c92a22025f039f989f07",
    "c930f0c922301312038000000000000000000000000000000000599859c1c93022041400ffffcb98cb53c9223003140100cd98cd55",
    "c940004902c912f8c92a2207560300000e000e9398930bc922301312038adb0ac8000032020b00a30000008e0090cc98cc54",
])
def test_recorded_disturbed_bursts_split_like_the_python_decoder(harness, burst):
    raw = bytes.fromhex(burst)
    expected = sum(1 for f in m.parse_burst(raw)[0] if f.crc_ok)
    bursts, out, _ = run(harness, [burst, "IDLE"])
    assert expected >= 2 and more(out)["ok"] == str(expected) and b"".join(bursts) == raw
