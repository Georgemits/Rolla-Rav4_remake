"""S0: shared ELM327 protocol. Expected bytes are from SAE J1979 formulas, not from the code."""
import pytest

from sim.elm327 import protocol as P

# (pid, data bytes, expected physical value) computed by hand from the J1979 formulas.
KNOWN = [
    (0x04, bytes([0xFF]), 100.0),                 # load = A*100/255
    (0x04, bytes([0x57]), 34.1),
    (0x05, bytes([0x5A]), 50),                    # coolant = A-40
    (0x05, bytes([0x00]), -40),
    (0x06, bytes([0x80]), 0.0),                   # trim = (A-128)*100/128
    (0x06, bytes([0x96]), 17.2),
    (0x07, bytes([0x7D]), -2.3),
    (0x0B, bytes([0x3E]), 62),                    # MAP kPa = A
    (0x0C, bytes([0x1A, 0xF8]), 1726),            # rpm = (256A+B)/4
    (0x0C, bytes([0x21, 0x98]), 2150),
    (0x0D, bytes([0x36]), 54),                    # speed = A
    (0x0F, bytes([0x3D]), 21),                    # IAT = A-40
    (0x10, bytes([0x01, 0x90]), 4.0),             # MAF = (256A+B)/100
    (0x11, bytes([0x33]), 20.0),                  # throttle = A*100/255
    (0x1F, bytes([0x01, 0x38]), 312),             # run time = 256A+B
]


@pytest.mark.parametrize("pid,data,value", KNOWN, ids=lambda x: f"{x:02X}" if isinstance(x, int) else None)
def test_decode_known_bytes(pid, data, value):
    assert P.decode_pid(pid, data) == pytest.approx(value, abs=0.05)


@pytest.mark.parametrize("pid,data,value", KNOWN, ids=lambda x: f"{x:02X}" if isinstance(x, int) else None)
def test_encode_known_values(pid, data, value):
    assert P.encode_pid(pid, value) == data


def test_every_decoded_pid_round_trips_over_its_range():
    for pid, spec in P.PIDS.items():
        n = 2 ** (8 * spec.nbytes)
        step = max(1, n // 257)
        for raw in range(0, n, step):
            data = raw.to_bytes(spec.nbytes, "big")
            assert P.encode_pid(pid, P.decode_pid(pid, data)) == data, f"PID {pid:02X} raw {raw}"


def test_encode_clamps_out_of_range():
    assert P.encode_pid(0x0D, 400) == b"\xff"
    assert P.encode_pid(0x05, -100) == b"\x00"


def test_decode_short_payload_raises():
    with pytest.raises(ValueError):
        P.decode_pid(0x0C, b"\x1a")


def test_every_pid_maps_to_a_contract_field():
    import json
    from pathlib import Path
    schema = json.loads((Path(__file__).resolve().parents[2] / "docs/contract/sample.schema.json").read_text())
    for spec in P.PIDS.values():
        assert spec.field in schema["properties"], spec.field


def test_supported_bitmap():
    # 0100 reply of a typical K-line Toyota: 01 04 05 06 07 0B 0C 0D 0F 10 11 1F 20
    pids = {0x01, 0x04, 0x05, 0x06, 0x07, 0x0B, 0x0C, 0x0D, 0x0F, 0x10, 0x11, 0x1F, 0x20}
    data = P.encode_supported(0x00, pids)
    assert data == bytes([0x9E, 0x3B, 0x80, 0x03])  # computed by hand, bit 31 = PID 01
    assert P.decode_supported(0x00, data) == pids
    assert P.decode_supported(0x20, b"\x00\x00\x00\x00") == set()
    assert P.decode_supported(0x20, b"\x80\x00\x00\x01") == {0x21, 0x40}


def test_dtc_codec():
    assert P.encode_dtc("P0171") == b"\x01\x71"
    assert P.encode_dtc("C1234") == b"\x52\x34"
    assert P.encode_dtc("U0100") == b"\xc1\x00"
    assert P.decode_dtc(b"\x01\x71") == "P0171"
    assert P.decode_dtc(b"\x00\x00") is None
    with pytest.raises(ValueError):
        P.encode_dtc("X0171")


def test_mode03_frames_pad_and_split():
    assert P.encode_mode03([]) == [bytes([0x43, 0, 0, 0, 0, 0, 0])]
    frames = P.encode_mode03(["P0171", "P0300", "P0420", "P0505"])
    assert len(frames) == 2 and all(len(f) == 7 for f in frames)
    assert P.decode_mode03(frames) == ["P0171", "P0300", "P0420", "P0505"]


def test_format_frame_spaces_and_headers():
    payload = bytes([0x41, 0x0C, 0x1A, 0xF8])
    assert P.format_frame(payload) == "41 0C 1A F8"
    assert P.format_frame(payload, spaces=False) == "410C1AF8"
    # ISO 9141-2 header 48 6B 10, checksum = sum mod 256 = 0x48+0x6B+0x10+0x41+0x0C+0x1A+0xF8 = 0x222 → 22
    assert P.format_frame(payload, headers=True) == "48 6B 10 41 0C 1A F8 22"


@pytest.mark.parametrize("raw", [
    "41 0C 1A F8 \r\r>",
    "410C1AF8\r\r>",
    "010C\r41 0C 1A F8\r\r>",            # echo on
    "SEARCHING...\r41 0C 1A F8\r\r>",
    "41 0C 1A F8\r\n\r\n>",              # linefeeds on
])
def test_parse_response_variants(raw):
    assert P.parse_response(raw, 0x01, 0x0C, echo="010C") == b"\x1a\xf8"


def test_parse_response_with_headers_checks_checksum():
    assert P.parse_response("48 6B 10 41 0C 1A F8 22\r\r>", 1, 0x0C, headers=True) == b"\x1a\xf8"
    with pytest.raises(ValueError):
        P.parse_response("48 6B 10 41 0C 1A F8 23\r\r>", 1, 0x0C, headers=True)


@pytest.mark.parametrize("raw,exc", [
    ("NO DATA\r\r>", P.NoData),
    ("?\r\r>", P.Unknown),
    ("STOPPED\r\r>", P.Stopped),
    ("SEARCHING...\rUNABLE TO CONNECT\r\r>", P.BusError),
    ("BUS INIT: ...ERROR\r\r>", P.BusError),
    ("CAN ERROR\r\r>", P.BusError),
    ("\r\r>", P.NoData),
])
def test_parse_errors(raw, exc):
    with pytest.raises(exc):
        P.parse_response(raw, 0x01, 0x0C)


@pytest.mark.parametrize("raw", ["41 0C 1Z F8\r\r>", "41 0\r\r>", "41 0C 1A#F8\r\r>"])
def test_parse_garbage_is_value_error(raw):
    with pytest.raises(ValueError):
        P.parse_response(raw, 0x01, 0x0C)


def test_parse_wrong_pid_is_value_error():
    with pytest.raises(ValueError):
        P.parse_response("41 0D 36\r\r>", 0x01, 0x0C)


def test_parse_voltage():
    assert P.parse_voltage("14.1V\r\r>") == 14.1
    assert P.parse_voltage("ATRV\r12.9V\r\r>") == 12.9
    with pytest.raises(ValueError):
        P.parse_voltage("OK\r\r>")


# ------------------------------------------------------------------ CAN (ISO 15765-4), e.g. a 2006 RAV4
# Byte layouts from SAE J1979 / ISO 15765-4 as an ELM327 prints them with headers off.


def test_can_mode03_count_byte_is_not_a_dtc():
    # 43, count 02, P0133, P0171
    assert P.decode_mode03(P.parse_frames("43 02 01 33 01 71 \r\r>")) == ["P0133", "P0171"]
    assert P.decode_mode03(P.parse_frames("430201330171\r\r>")) == ["P0133", "P0171"]
    assert P.decode_mode03(P.parse_frames("43 00\r\r>")) == []
    # the ELM drops CAN padding (it trusts the PCI length), so one DTC is 4 bytes
    assert P.decode_mode03(P.parse_frames("43 01 04 20\r\r>")) == ["P0420"]


def test_can_mode03_multi_frame_reassembled():
    # 0x0E = 14 bytes: 43, count 06, 6 DTCs × 2; the last line's trailing 00s are padding
    raw = "00E\r0: 43 06 01 33 01 71\r1: 03 00 04 20 01 01 05\r2: 05 00 00 00 00 00 00\r\r>"
    frames = P.parse_frames(raw)
    assert frames == [bytes.fromhex("4306013301710300042001010505")]
    assert P.decode_mode03(frames) == ["P0133", "P0171", "P0300", "P0420", "P0101", "P0505"]


def test_can_multi_frame_spaces_off():
    raw = "00E\r0:430601330171\r1:03000420010105\r2:05000000000000\r\r>"
    assert P.decode_mode03(P.parse_frames(raw))[-1] == "P0505"


def test_can_truncated_multi_frame_is_value_error():
    with pytest.raises(ValueError):
        P.parse_frames("00E\r0: 43 06 01 33 01 71\r\r>")


def test_kline_mode03_unchanged_by_can_rule():
    # K-line body is always 6 bytes, even: no count byte is stripped
    assert P.decode_mode03([bytes.fromhex("43013301710000")]) == ["P0133", "P0171"]


def test_parse_responses_returns_every_ecu():
    raw = "41 00 80 00 00 01\r41 00 BE 3F B8 13\r\r>"  # gearbox answers before the engine
    datas = P.parse_responses(raw, 1, 0)
    assert len(datas) == 2
    union = set().union(*(P.decode_supported(0, d) for d in datas))
    assert {0x04, 0x05, 0x0C, 0x0D} <= union
    assert P.parse_response(raw, 1, 0) == datas[0]
