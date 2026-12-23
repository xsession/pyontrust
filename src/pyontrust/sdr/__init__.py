"""Software defined radio: a small, fast flowgraph runtime in the manner of GNU Radio, and the HackRF One.

GNU Radio itself is not needed (nor SoapySDR, nor gr-osmosdr): the signal processing is NumPy and SciPy, and the
HackRF is driven through its own command line tools.

``dsp``        stream kernels: filter design, polyphase FIR and resampler, channel selection, demodulators, spectrum
``blocks``     the same as flowgraph blocks, with sources, sinks and probes
``flowgraph``  connects blocks and runs them
``hackrf``     HackRF One: receive, sweep, transmit; and a simulated band for work without a radio
``receiver``   one shared radio for the gateway: live spectrum, recording, demodulation to audio

A broadcast FM receiver::

    from pyontrust.sdr import Flowgraph, blocks, dsp
    from pyontrust.sdr.hackrf import HackRFConfig

    rate = 2_000_000
    source = blocks.HackRFSource(HackRFConfig(freq_hz=98.0e6, sample_rate_hz=rate))
    channel = blocks.FreqXlatingFirFilter(dsp.low_pass(1, rate, 100e3, 50e3), 8, 300e3, rate)   # 98.3 MHz, 250 kS/s
    audio = blocks.WbfmReceive(rate / 8, 50_000)
    fg = Flowgraph().connect(source, blocks.Head(4 * rate), channel, audio, blocks.WavFileSink("fm.wav", 50_000))
    fg.run()
"""
from pyontrust.sdr import blocks, dsp
from pyontrust.sdr.flowgraph import Block, Flowgraph, Sink, Source
from pyontrust.sdr.hackrf import HackRFConfig, HackRFError, HackRFOne, SimulatedSdr, list_devices, open_device

__all__ = ["Block", "Flowgraph", "HackRFConfig", "HackRFError", "HackRFOne", "SimulatedSdr", "Sink", "Source", "blocks", "dsp",
           "list_devices", "open_device"]
