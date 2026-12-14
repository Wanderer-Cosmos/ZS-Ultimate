"""Synthetic frames for viewmodel and recorder tests."""

from datetime import datetime

import numpy as np

from zeescan_scope.driver import ChannelSetup, Frame, Setup, Trace, TriggerSetup, clipped


def make_setup(on=(1, 2), vdiv=None, position=None, tdiv=100e-6, probe=None) -> Setup:
    vdiv = vdiv or {1: 0.1, 2: 1.0, 3: 0.5, 4: 0.5}
    position = position or {1: 0.0, 2: -4.0, 3: 0.0, 4: 0.0}
    probe = probe or {}
    chans = tuple(ChannelSetup(n, n in on, vdiv[n], position[n], 0.0, "DC", probe.get(n, 1), "FULL")
                  for n in (1, 2, 3, 4))
    return Setup(chans, tdiv, 10000, TriggerSetup("AUTO", "2", 0.5, "RISE", 50.0))


def counts_for(volts, vdiv, offs=0.0):
    return (np.round((np.asarray(volts) - offs) / vdiv * 24) * 128).astype(np.int16)


def make_frame(seq=1, on=(1, 2), n=10020, srat=1e7, signals=None, setup=None) -> Frame:
    setup = setup or make_setup(on)
    t = (np.arange(n) - 5000) / srat
    rng = np.random.default_rng(seq)
    signals = signals or {1: rng.normal(0, 0.01, n), 2: np.where(np.mod(t * 1e3, 1) < 0.5, 1.0, 0.0),
                          3: 0.5 * np.sin(2 * np.pi * 1e4 * t), 4: np.full(n, 0.2)}
    traces = []
    for c in on:
        cs = setup.channel(c)
        k = counts_for(signals[c], cs.vdiv, cs.offset)
        traces.append(Trace(c, k, cs.vdiv, cs.offset, cs.position, clipped(k, cs.position)))
    return Frame(seq, datetime.now(), srat, 5000, tuple(traces), setup, {"mode": "AUTO"})
