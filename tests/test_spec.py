import pytest

from device_bus_analyzer import spec


@pytest.mark.parametrize("proto", ["bshdbus", "macs"])
def test_specs_are_consistent(proto):
    assert spec.validate_spec(proto) == []


def test_decode_remaining_time():
    d = spec.decode("bshdbus", 0x25, 0x2008, bytes.fromhex("a050580228000228"))
    assert d["name"] == "remaining_time" and d["values"]["remaining_min"] == 0xA0 and d["status"] == "confirmed"


def test_decode_program_enum_and_unknown_value():
    assert spec.decode("bshdbus", 0x17, 0x1010, b"\x1c")["values"]["program"] == "Chef 70 C"
    assert spec.decode("bshdbus", 0x17, 0x1010, b"\x99")["values"]["program"] == "0x99"


def test_decode_door_bit_and_options():
    assert spec.decode("bshdbus", 0x24, 0x2006, b"\x08")["values"]["door_closed"] is True
    assert spec.decode("bshdbus", 0x24, 0x2006, b"\x00")["values"]["door_closed"] is False
    o = spec.decode("bshdbus", 0x17, 0x1000, b"\x00\xc2")["values"]
    assert o == {"vario_speed_plus": True, "intensive_zone": True, "extra_drying": True}


def test_unknown_command_is_marked_unknown():
    d = spec.decode("bshdbus", 0x99, 0x9999, b"\x01")
    assert d["status"] == "unknown" and d["name"] is None


def test_short_data_is_reported_not_raised():
    d = spec.decode("bshdbus", 0x17, 0x1000, b"\x00")
    assert d["values"] == {} and d["notes"]


def test_spec_contains_no_private_data():
    import re
    from importlib import resources
    text = resources.files("device_bus_analyzer").joinpath("spec", "bshdbus.yaml").read_text()
    assert not re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b|([0-9a-f]{2}:){5}[0-9a-f]{2}", text, re.I)


def test_sender_is_derived_with_status():
    d = spec.decode("bshdbus", 0x17, 0x1010, b"\x1c")
    assert d["sender"] == {"value": "control panel", "status": "assumed", "evidence": d["sender"]["evidence"]}
    assert d["receiver"]["value"] == "power module"
    d = spec.decode("bshdbus", 0x25, 0x2008, bytes(8))
    assert d["sender"]["value"] == "power module" and d["sender"]["status"] == "assumed"


def test_unknown_destination_class_gives_unknown_sender():
    d = spec.decode("bshdbus", 0x9F, 0x0001, b"")
    assert d["sender"]["value"] is None and d["sender"]["status"] == "unknown"
    assert spec.decode("macs", 0x01, 0x9901, b"")["sender"]["status"] == "unknown"      # source 0x99 is not in the MACS spec


def test_exact_node_entry_beats_class_entry(monkeypatch):
    s = spec.load_spec("bshdbus")
    monkeypatch.setitem(s["nodes"], "17", {"sender": "x", "receiver": "y", "status": "confirmed", "evidence": "e"})
    assert spec.decode("bshdbus", 0x17, 0x1010, b"\x1c")["sender"] == {"value": "x", "status": "confirmed", "evidence": "e"}


def test_ack_node_is_derived_and_marked_assumed():
    assert spec.decode("bshdbus", 0x17, 0x1010, b"\x1c", ack=0x1A)["acked_by"]["value"] == "power module"
    d = spec.decode("bshdbus", 0x25, 0x2008, bytes(8), ack=0x2A)["acked_by"]
    assert d["value"] == "control panel" and d["status"] == "assumed"
    assert spec.decode("bshdbus", 0x25, 0x2008, bytes(8), ack=0x7A)["acked_by"]["status"] == "unknown"
    assert spec.decode("bshdbus", 0x25, 0x2008, bytes(8))["acked_by"] is None


def test_every_field_carries_its_own_status():
    d = spec.decode("bshdbus", 0x24, 0x2006, b"\x0a")
    st = {f["name"]: f["status"] for f in d["fields"]}
    assert st == {"door_closed": "confirmed", "rinse_aid_flag": "assumed", "salt_flag": "assumed"}


def test_destination_split_and_no_source_field():
    from device_bus_analyzer.spec import decode
    d = decode("bshdbus", 0x25, 0x2008, bytes([0x5A]))
    assert d["dest_node"]["value"] == 2 and d["subsystem"]["value"] == 5
    assert d["dest_node"]["status"] == "assumed"
    u = decode("bshdbus", 0x6F, 0x0001, b"")
    assert u["dest_node"]["status"] == "unknown" or u["dest_node"]["name"]
    assert u["sender"]["status"] in ("assumed", "unknown")


def test_phase_steps_are_named_but_only_assumed():
    d = spec.decode("bshdbus", 0x25, 0x2005, b"\x24")
    assert d["values"]["phase"] == "step 4: final rinse (heating)" and d["fields"][0]["status"] == "assumed" and d["status"] == "confirmed"
    assert spec.decode("bshdbus", 0x25, 0x2005, b"\x18")["values"]["phase"] == "pulse in step 8"
    assert spec.decode("bshdbus", 0x25, 0x2005, b"\x33")["values"]["phase"] == "0x33"      # unseen value stays raw
    ev = spec.load_spec("bshdbus")["_index"]["25/2005"]["evidence"]
    assert "11 of 11 runs" in ev and "under 5 W" in ev and "heating again" in ev


def test_every_open_bshdbus_entry_says_how_to_confirm_it():
    """Anything not confirmed (command or one of its fields) needs a `verify` text: the next test and what counts as confirmed."""
    for c in spec.load_spec("bshdbus")["commands"]:
        if c["status"] != "confirmed" or any(f["status"] != "confirmed" for f in c.get("fields", [])):
            assert len(c.get("verify", "")) > 40, c["key"]


def test_verify_must_be_text(monkeypatch):
    s = spec.load_spec("bshdbus")
    broken = {**s, "commands": [{**s["commands"][0], "verify": ""}]}
    monkeypatch.setattr(spec, "load_spec", lambda p: broken)
    assert any("verify" in p for p in spec.validate_spec("bshdbus"))


def test_verifying_guide_exists_and_spec_titles_are_unique():
    from pathlib import Path
    assert "n of m" in (Path(__file__).parent.parent / "docs" / "VERIFYING.md").read_text()
    titles = [c["title"] for c in spec.load_spec("bshdbus")["commands"]]
    assert len(titles) == len(set(titles))      # 17/1014 once carried the title of 25/2009


def test_hypotheses_from_the_content_review_are_decoded_as_assumed():
    """Module awake, start flags, start echo and the two forecast bytes: named, but none of them confirmed."""
    d = spec.decode("bshdbus", 0x25, 0x2012, b"\x01")
    assert d["status"] == "assumed" and d["values"] == {"awake": 1}
    f = spec.decode("bshdbus", 0x25, 0x2004, bytes.fromhex("800000"))["values"]
    assert f == {"start_taken": True, "programme_active": False}
    assert spec.decode("bshdbus", 0x25, 0x2004, bytes.fromhex("200000"))["values"] == {"start_taken": False, "programme_active": True}
    assert spec.decode("bshdbus", 0x25, 0x1013, b"\x01")["values"] == {"start_echo": 1}
    t = spec.decode("bshdbus", 0x25, 0x2008, bytes.fromhex("d23030031e00031e"))      # Eco: 210 min, 48 % / 48 %
    assert (t["values"]["energy_forecast"], t["values"]["water_forecast"], t["status"]) == (48, 48, "confirmed")
    st = {x["name"]: x["status"] for x in t["fields"]}
    assert st["energy_forecast"] == st["water_forecast"] == "assumed" and st["remaining_min"] == "confirmed"


def test_content_review_evidence_is_in_the_spec():
    idx = spec.load_spec("bshdbus")["_index"]
    assert "39 of 40" in idx["25/2012"]["evidence"] and "39 of 39" in idx["25/2004"]["evidence"]
    assert "sub-step" in idx["25/2009"]["evidence"] and "10xx" in idx["25/1013"]["evidence"]
    assert "percent" in idx["25/2008"]["evidence"] and "block of appliance settings" in idx["25/1017"]["evidence"]
    assert "left to right" in idx["25/2011"]["evidence"] and "nested" in idx["25/2015"]["evidence"]
    for k in ("25/2012", "25/2009", "25/2004", "25/1013", "25/2008", "25/1017", "25/2011", "25/2015"):
        assert len(idx[k]["verify"]) > 40, k
    assert {idx[k]["status"] for k in ("25/2012", "25/2004", "25/1013", "25/2009", "25/2011")} == {"assumed"}
    assert idx["25/1017"]["status"] == idx["25/2015"]["status"] == "unknown"       # two readings each, none tested
