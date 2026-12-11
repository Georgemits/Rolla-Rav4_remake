"""S0: Clock and rebasing (unit-test thoroughly)."""
from mtf_node.clock import MIN_VALID_WALL_MS, Clock, SyncProbe

REAL = 1_765_380_000.0       # the real time (s)
WRONG = 1_700_000_000.0      # fake-hwclock restored an older time; still "plausible"


class Fake:
    """Hand-driven wall and monotonic clocks plus a sync flag."""

    def __init__(self):
        self.mono_s, self.wall_s, self.synced = 100.0, WRONG + 100.0, False

    def advance(self, s):
        self.mono_s += s
        self.wall_s += s

    def clock(self, **kw):
        return Clock(lambda: self.synced, wall=lambda: self.wall_s, mono=lambda: self.mono_s, boot="b1",
                     recheck_s=0, **kw)


def test_unsynced_stamps_are_flagged_and_keep_mono():
    f = Fake()
    c = f.clock()
    s = c.stamp()
    assert not s.synced and s.mono_ms == 100_000 and s.boot_id == "b1" and s.ts == int(f.wall_s * 1000)


def test_sync_captures_offset_and_later_stamps_are_real_time():
    f = Fake()
    c = f.clock()
    early = c.stamp()
    f.advance(30)
    f.synced, f.wall_s = True, REAL  # chrony steps the clock
    seen = []
    c.on_sync.append(lambda b, off: seen.append((b, off)))
    late = c.stamp()
    assert late.synced and late.ts == int(REAL * 1000)
    assert seen == [("b1", int(REAL * 1000) - 130_000)]
    # rebasing the early sample: mono + offset = the real time it was taken (30 s before sync)
    assert early.mono_ms + c.offset_ms == int(REAL * 1000) - 30_000


def test_after_sync_a_wall_clock_step_does_not_move_timestamps():
    f = Fake()
    f.synced, f.wall_s = True, REAL
    c = f.clock()
    a = c.stamp()
    f.advance(10)
    f.wall_s += 3600  # someone steps the wall clock by an hour
    b = c.stamp()
    assert b.ts - a.ts == 10_000


def test_an_implausible_wall_clock_is_never_trusted():
    f = Fake()
    f.synced, f.wall_s = True, 86_400.0  # 1970: probe says yes but the clock is clearly wrong
    c = f.clock()
    assert not c.check(force=True) and not c.stamp().synced
    f.wall_s = MIN_VALID_WALL_MS / 1000 + 5
    assert c.check(force=True)


def test_recheck_interval_limits_probe_calls():
    calls = []
    t = [0.0]
    c = Clock(lambda: calls.append(1) or False, wall=lambda: REAL, mono=lambda: t[0], boot="b", recheck_s=5)
    for _ in range(10):
        c.stamp()
    assert len(calls) == 1
    t[0] = 6
    c.stamp()
    assert len(calls) == 2


def test_sync_callback_fires_once():
    f = Fake()
    c = f.clock()
    n = []
    c.on_sync.append(lambda *a: n.append(a))
    f.synced, f.wall_s = True, REAL
    for _ in range(5):
        c.stamp()
    assert len(n) == 1


def test_probe_file_mode(tmp_path):
    p = tmp_path / "synced"
    probe = SyncProbe(f"file:{p}")
    assert probe() is False            # missing file
    p.write_text("no\n")
    assert probe() is False
    p.write_text("yes\n")
    assert probe() is True
    assert SyncProbe("always")() is True


def test_probe_auto_timedatectl_then_chrony_then_rtc(tmp_path):
    outputs = {}
    probe = SyncProbe("auto", run=lambda a: outputs.get(a[0], ""), rtc_dir=str(tmp_path / "rtc0"))
    assert probe() is False
    outputs["timedatectl"] = "yes\n"
    assert probe() is True
    outputs["timedatectl"] = "no\n"
    outputs["chronyc"] = "Reference ID    : C0A80001\nLeap status     : Normal\n"
    assert probe() is True
    outputs["chronyc"] = "Leap status     : Not synchronised\n"
    assert probe() is False
    rtc = tmp_path / "rtc0"
    rtc.mkdir()
    (rtc / "since_epoch").write_text("1765380000\n")
    (rtc / "hctosys").write_text("1\n")
    assert probe() is True                                   # valid RTC (Pi 5 battery / DS3231)
    assert SyncProbe("auto", trust_rtc=False, run=lambda a: "", rtc_dir=str(rtc))() is False
    (rtc / "since_epoch").write_text("946684800\n")          # RTC without battery: year 2000
    assert probe() is False
