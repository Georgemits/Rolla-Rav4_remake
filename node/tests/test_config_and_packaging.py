"""S0: config loading/validation, Mode 04 off by default, protocol shared with sim (one file)."""
import os
from pathlib import Path

import pytest
from mtf_node import config

NODE = Path(__file__).resolve().parents[1]


def write(tmp_path, text):
    p = tmp_path / "config.toml"
    p.write_text(text)
    return p


def test_example_config_is_complete_and_valid_once_token_is_set(tmp_path):
    text = (NODE / "config.example.toml").read_text().replace('token = ""', 'token = "abc"')
    c = config.load(write(tmp_path, text))
    assert c == config.validate(config.Config(server=config.ServerCfg(token="abc")))  # example == defaults


def test_mode04_is_off_by_default():
    assert config.Config().obd.allow_clear_dtc is False
    assert "allow_clear_dtc = false" in (NODE / "config.example.toml").read_text()


@pytest.mark.parametrize("text,msg", [
    ('[server]\ntoken="x"\n[obd]\nmode="wifi"', "obd.mode"),
    ('[server]\ntoken="x"\n[obd]\nmac="nope"', "MAC"),
    ('[server]\ntoken="x"\n[obd]\ntimeout_s="2"', "expected float"),
    ('[server]\ntoken="x"\n[obd]\nallow_clear_dtc=1', "expected bool"),
    ('[server]\ntoken="x"\n[obd]\nname_hints="OBDII"', "expected list"),
    ('[server]\ntoken="x"\n[obd]\nbogus=1', "unknown key obd.bogus"),
    ('[server]\ntoken="x"\n[uplink]\nlive_interval_s=10', "2–5 s"),
    ('[server]\ntoken="x"\n[uplink]\nbacklog_chunk=1000', "1–500"),
    ('[server]\ntoken=""', "token"),
    ('[server]\ntoken="applied"', "token"),
    ('[server]\ntoken="x"\n[sampler]\nfast_pids=["ZZ"]', "bad PID"),
])
def test_bad_configs_are_rejected(tmp_path, text, msg):
    with pytest.raises(config.ConfigError, match=msg):
        config.load(write(tmp_path, text))


def test_ints_accepted_for_floats(tmp_path):
    c = config.load(write(tmp_path, '[server]\ntoken="x"\n[obd]\ntimeout_s=3'))
    assert c.obd.timeout_s == 3.0 and isinstance(c.obd.timeout_s, float)


def test_mtf_elm_is_the_sim_protocol_file_not_a_copy():
    for name in ("protocol.py", "driving_model.py", "faults.py"):
        link = NODE / "mtf_elm" / name
        assert link.is_symlink(), name
        assert os.path.samefile(link, NODE.parent / "sim" / "elm327" / name)
    import mtf_elm.protocol

    import sim.elm327.protocol
    assert Path(mtf_elm.protocol.__file__).resolve() == Path(sim.elm327.protocol.__file__).resolve()


def test_emulator_and_fake_node_are_not_packaged():
    text = (NODE / "pyproject.toml").read_text()
    assert 'packages = ["mtf_node", "mtf_node.sources", "mtf_elm"]' in text
    assert not (NODE / "mtf_elm" / "emulator.py").exists()


def test_sampler_defaults_come_from_the_shared_protocol_table():
    """Adding a PID to protocol.FAST_PIDS/SLOW_PIDS is enough for the node to poll it (CUSTOMIZE §1)."""
    from mtf_elm import protocol as P
    from mtf_node.config import SamplerCfg
    c = SamplerCfg()
    assert c.fast_pids == ["0C", "0D", "11"] and [int(x, 16) for x in c.fast_pids] == list(P.FAST_PIDS)
    assert [int(x, 16) for x in c.slow_pids] == list(P.SLOW_PIDS)
    assert set(P.FAST_PIDS) | set(P.SLOW_PIDS) <= set(P.PIDS)
