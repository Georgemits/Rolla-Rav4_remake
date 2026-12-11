"""Sample sources. Both expose the same small interface the Sampler uses:
connect(), close(), connected, supported, disabled, pollable(pids), query(pid), voltage(), dtcs().
  * Elm327Client (mtf_node.elm): the real adapter over a transport
  * SyntheticSource: the driving model, no ELM at all (obd.mode = "synthetic")
"""
