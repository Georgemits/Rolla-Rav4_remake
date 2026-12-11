"""mtf_elm: the parts of sim/elm327 the Pi needs, installed with the node (DECISIONS D-006, D-016).

protocol.py      shared ELM327/OBD-II encode/decode (one source of truth)
driving_model.py the driving model, for the synthetic source (obd.mode = "synthetic")
faults.py        its fault switches
These are symlinks to sim/elm327/; the ELM327 emulator and the fake node are not shipped.
"""
