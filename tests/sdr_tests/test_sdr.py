"""pyontrust.sdr: the signal processing against SciPy, the flowgraph, the HackRF driver without a HackRF, the
receiver on the simulated band, the FlowLab blocks and the /sdr page. One test at the end needs a HackRF One
(``pytest -m hackrf``, or PYONTRUST_TEST_HACKRF=1)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from scipy import signal

SRC_DIR = Path(__file__).resolve().parents[2] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from pyontrust.sdr import Flowgraph, blocks, dsp  # noqa: E402
from pyontrust.sdr import hackrf as hackrf_mod  # noqa: E402
from pyontrust.sdr.hackrf import HackRFConfig, HackRFError, SimulatedSdr  # noqa: E402
from pyontrust.sdr.receiver import IQ, Receiver, demodulate, read_recording_meta, write_recording  # noqa: E402

try:
    import pytest
    hackrf_mark = pytest.mark.hackrf
except ImportError:                                            # plain unittest runs them too
    def hackrf_mark(item):
        return item

RATE = 2_000_000.0


def _noise(count: int, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return (rng.standard_normal(count) + 1j * rng.standard_normal(count)).astype(np.complex64)


def _in_chunks(kernel, x, sizes=(1, 7, 1000, 333, 20000, 13)):
    out, position, turn = [], 0, 0
    while position < len(x):
        size = sizes[turn % len(sizes)]
        out.append(kernel.process(x[position:position + size]))
        position, turn = position + size, turn + 1
    return np.concatenate(out)


def _fm(offset_hz: float, tone_hz: float, deviation: float, count: int) -> np.ndarray:
    t = np.arange(count) / RATE
    phase = 2 * np.pi * offset_hz * t + deviation / tone_hz * np.sin(2 * np.pi * tone_hz * t)
    return np.exp(1j * phase).astype(np.complex64)


def _tone_of(audio: np.ndarray, rate: float) -> float:
    audio = audio[len(audio) // 4:]
    spectrum = np.abs(np.fft.rfft(audio * np.hanning(len(audio))))
    return float(np.fft.rfftfreq(len(audio), 1 / rate)[spectrum.argmax()])


class TestFilters(unittest.TestCase):
    def test_polyphase_fir_is_the_same_whatever_the_chunks(self):
        x = _noise(60000)
        rng = np.random.default_rng(1)
        for ntaps in (1, 31, 257):
            for up, down in ((1, 1), (1, 8), (3, 7), (24, 125), (5, 1), (4, 6)):
                taps = rng.standard_normal(ntaps).astype(np.float32)
                reference = np.append(signal.upfirdn(taps, x, up, down), np.zeros(up))    # up to the end of the stream
                whole = dsp.PolyphaseFir(taps, up, down).process(x)
                pieces = _in_chunks(dsp.PolyphaseFir(taps, up, down), x)
                with self.subTest(ntaps=ntaps, up=up, down=down):
                    self.assertEqual(len(whole), -(-len(x) * up // down))
                    self.assertEqual(whole.dtype, np.complex64)
                    scale = np.abs(reference).max()
                    np.testing.assert_allclose(whole, reference[:len(whole)], atol=2e-5 * scale)
                    np.testing.assert_allclose(pieces, reference[:len(whole)], atol=2e-5 * scale)

    def test_direct_and_fft_paths_agree(self):
        x, taps = _noise(50000), dsp.low_pass(1, RATE, 100e3, 20e3)
        direct, fast = dsp.PolyphaseFir(taps, 1, 4), dsp.PolyphaseFir(taps, 1, 4)
        direct._use_fft, fast._use_fft = False, True
        np.testing.assert_allclose(_in_chunks(fast, x), direct.process(x), atol=1e-4)

    def test_real_input_stays_real(self):
        x = np.random.default_rng(0).standard_normal(5000).astype(np.float32)
        out = dsp.FirFilter(dsp.low_pass(1, 48000, 4000, 1000), 2).process(x)
        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(len(out), 2500)

    def test_designs_pass_and_stop_the_right_bands(self):
        def gain(taps, freq):
            k = np.arange(len(taps))
            return 20 * np.log10(abs(np.sum(taps * np.exp(-2j * np.pi * freq / RATE * k))) + 1e-12)

        low = dsp.low_pass(1, RATE, 100e3, 50e3)
        self.assertEqual(len(low) % 2, 1)
        self.assertAlmostEqual(gain(low, 10e3), 0, delta=0.1)
        self.assertLess(gain(low, 200e3), -45)
        high = dsp.high_pass(1, RATE, 100e3, 50e3)
        self.assertLess(gain(high, 10e3), -45)
        self.assertAlmostEqual(gain(high, 300e3), 0, delta=0.1)
        band = dsp.complex_band_pass(1, RATE, -300e3, -100e3, 50e3)
        self.assertAlmostEqual(gain(band, -200e3), 0, delta=0.1)
        self.assertLess(gain(band, 200e3), -45)                # the mirror band is not let through
        stop = dsp.band_reject(1, RATE, 100e3, 300e3, 50e3)
        self.assertLess(gain(stop, 200e3), -45)
        self.assertAlmostEqual(float(dsp.root_raised_cosine(1, 8, 1, 0.35, 89).sum()), 1.0, places=5)
        self.assertAlmostEqual(float(dsp.gaussian(1, 8, 0.5, 33).sum()), 1.0, places=5)
        with self.assertRaises(ValueError):
            dsp.low_pass(1, RATE, 2e6, 50e3)

    def test_freq_xlating_fir_is_mix_then_filter(self):
        x, taps, centre = _noise(80000), dsp.low_pass(1, RATE, 100e3, 50e3), 300e3
        mixed = x * np.exp(-2j * np.pi * centre / RATE * np.arange(len(x)))
        reference = signal.upfirdn(taps, mixed, 1, 8)
        out = _in_chunks(dsp.FreqXlatingFir(taps, 8, centre, RATE), x)
        np.testing.assert_allclose(out, reference[:len(out)], atol=2e-4)

    def test_resampler_keeps_a_tone_and_its_level(self):
        t = np.arange(96000) / 96000.0
        tone = np.exp(2j * np.pi * 5000 * t).astype(np.complex64)
        resampler = dsp.RationalResampler.for_rates(96000, 44100)
        out = _in_chunks(resampler, tone)
        self.assertEqual((resampler.up, resampler.down), (147, 320))
        self.assertEqual(len(out), 44100)
        steady = out[2000:]
        self.assertAlmostEqual(float(np.abs(steady).mean()), 1.0, delta=0.01)
        self.assertAlmostEqual(float(np.angle(steady[1:] * np.conj(steady[:-1])).mean()) * 44100 / (2 * np.pi), 5000, delta=1)


class TestKernels(unittest.TestCase):
    def test_rotator_keeps_its_phase_over_chunks(self):
        x = np.ones(10000, dtype=np.complex64)
        expected = np.exp(2j * np.pi * 12345 / RATE * np.arange(10000))
        np.testing.assert_allclose(_in_chunks(dsp.Rotator(12345, RATE), x), expected, atol=1e-5)

    def test_quadrature_demod_gives_the_frequency(self):
        tone = np.exp(2j * np.pi * 25e3 / RATE * np.arange(4000)).astype(np.complex64)
        out = _in_chunks(dsp.QuadratureDemod(RATE / (2 * np.pi)), tone)
        np.testing.assert_allclose(out[1:], 25e3, rtol=1e-3)

    def test_agc_brings_the_level_to_the_reference(self):
        quiet = 0.003 * np.exp(2j * np.pi * 0.01 * np.arange(50000)).astype(np.complex64)
        out = _in_chunks(dsp.Agc(RATE, reference=0.5), quiet)
        self.assertAlmostEqual(float(np.abs(out[-1000:]).mean()), 0.5, delta=0.01)

    def test_dc_blocker_removes_the_offset_only(self):
        x = (0.3 + 0.2 * np.exp(2j * np.pi * 0.05 * np.arange(60000))).astype(np.complex64)
        out = _in_chunks(dsp.DcBlocker(RATE), x)[30000:]
        self.assertLess(abs(out.mean()), 1e-3)
        self.assertAlmostEqual(float(np.abs(out).mean()), 0.2, delta=0.005)

    def test_squelch_opens_on_a_signal(self):
        x = np.concatenate([1e-4 * _noise(20000), 0.3 * np.ones(20000, dtype=np.complex64)])
        squelch = dsp.PowerSquelch(RATE, -40.0)
        out = _in_chunks(squelch, x)
        self.assertTrue(squelch.open)
        self.assertEqual(float(np.abs(out[:19000]).max()), 0.0)
        self.assertAlmostEqual(float(np.abs(out[-1000:]).mean()), 0.3, places=4)

    def test_fm_and_am_demodulators_give_the_tone_back(self):
        fm = _fm(0.0, 1000.0, 75e3, 400000)
        channel = dsp.FirFilter(dsp.low_pass(1, RATE, 100e3, 50e3), 8).process(fm)
        demod = dsp.FmDemod(RATE / 8, 50000, 75e3, None)
        audio = _in_chunks(demod, channel)
        self.assertEqual(demod.audio_rate, 50000)
        self.assertAlmostEqual(_tone_of(audio, 50000), 1000, delta=5)
        self.assertAlmostEqual(float(np.abs(audio[2000:]).max()), 1.0, delta=0.03)
        t = np.arange(96000) / 96000.0
        am = ((1 + 0.5 * np.sin(2 * np.pi * 800 * t)) * 0.4).astype(np.complex64)
        am_demod = dsp.AmDemod(96000, 16000)
        self.assertAlmostEqual(_tone_of(am_demod.process(am), am_demod.audio_rate), 800, delta=5)


class TestSpectrum(unittest.TestCase):
    def test_a_tone_shows_at_its_frequency_and_level(self):
        tone = (0.5 * np.exp(2j * np.pi * 250e3 / RATE * np.arange(200000))).astype(np.complex64)
        level = dsp.to_db(dsp.power_spectrum(tone, 4096))
        freqs = dsp.spectrum_frequencies(4096, RATE, 100e6)
        self.assertAlmostEqual(float(freqs[level.argmax()]), 100.25e6, delta=RATE / 4096)
        self.assertAlmostEqual(float(level.max()), -6.02, delta=0.05)
        self.assertAlmostEqual(dsp.channel_power_db(tone), -6.02, delta=0.01)
        self.assertAlmostEqual(dsp.channel_power_db(tone, RATE, 200e3, 300e3), -6.02, delta=0.05)
        self.assertLess(dsp.channel_power_db(tone, RATE, -300e3, -200e3), -80)

    def test_a_real_tone_too(self):
        tone = (0.5 * np.sin(2 * np.pi * 1500 / 48000 * np.arange(48000))).astype(np.float32)     # on a bin
        power = dsp.power_spectrum(tone, 4096)
        self.assertEqual(len(power), 2049)
        self.assertAlmostEqual(float(dsp.to_db(power).max()), -6.02, delta=0.1)

    def test_peaks_and_spectrogram(self):
        x = 0.01 * _noise(200000)
        x += (0.3 * np.exp(2j * np.pi * 400e3 / RATE * np.arange(200000))).astype(np.complex64)
        x += (0.1 * np.exp(-2j * np.pi * 600e3 / RATE * np.arange(200000))).astype(np.complex64)
        level = dsp.to_db(dsp.power_spectrum(x, 2048))
        peaks = dsp.find_peaks(dsp.spectrum_frequencies(2048, RATE), level, 5)
        self.assertEqual(len(peaks), 2)
        self.assertAlmostEqual(peaks[0]["freq_hz"], 400e3, delta=2000)
        self.assertAlmostEqual(peaks[1]["freq_hz"], -600e3, delta=2000)
        grid = dsp.spectrogram(x, 256, 40)
        self.assertEqual(grid.shape, (40, 256))


class TestFlowgraph(unittest.TestCase):
    def test_fm_receiver_as_a_flowgraph(self):
        sink = blocks.VectorSink()
        taps = dsp.low_pass(1, RATE, 100e3, 50e3)
        audio = blocks.WbfmReceive(RATE / 8, 50000, tau=50e-6)
        fg = Flowgraph(chunk=30000).connect(blocks.VectorSource(_fm(300e3, 1000.0, 50e3, 400000)),
                                            blocks.FreqXlatingFirFilter(taps, 8, 300e3, RATE), audio, sink)
        fg.run()
        self.assertEqual(fg.samples, 400000)
        self.assertEqual(len(sink.data), 10000)
        self.assertAlmostEqual(_tone_of(sink.data, audio.audio_rate), 1000, delta=10)
        self.assertGreater(fg.throughput, 0)

    def test_head_ends_an_endless_source(self):
        sink = blocks.VectorSink()
        Flowgraph(chunk=1000).connect(blocks.SignalSource(RATE, "cosine", 1e5), blocks.Head(2500), sink).run()
        self.assertEqual(len(sink.data), 2500)
        np.testing.assert_allclose(sink.data, np.exp(2j * np.pi * 1e5 / RATE * np.arange(2500)), atol=1e-5)

    def test_two_inputs_and_fan_out(self):
        a, b = blocks.VectorSource(np.full(5000, 2 + 0j)), blocks.VectorSource(np.full(3000, 3 + 0j))
        product, total, raw = blocks.VectorSink(), blocks.VectorSink(), blocks.VectorSink()
        mixer, adder = blocks.Multiply(), blocks.Add()
        fg = Flowgraph(chunk=700)
        fg.connect(a, (mixer, 0)).connect(b, (mixer, 1)).connect(mixer, product)
        fg.connect(a, (adder, 0)).connect(b, (adder, 1)).connect(adder, blocks.MultiplyConst(2.0), total)
        fg.connect(a, raw)
        fg.run()
        self.assertTrue(len(product.data) >= 2800 and np.all(product.data == 6))
        self.assertTrue(np.all(total.data == 10))
        self.assertGreaterEqual(len(raw.data), 3000)

    def test_mistakes_in_the_graph_are_reported(self):
        f1, f2 = blocks.MultiplyConst(1.0), blocks.MultiplyConst(1.0)
        with self.assertRaisesRegex(ValueError, "loop"):
            Flowgraph().connect(f1, f2, f1)._order()
        with self.assertRaisesRegex(ValueError, "not connected"):
            Flowgraph().connect(blocks.VectorSource([1j]), (blocks.Multiply(), 0))._order()
        with self.assertRaisesRegex(ValueError, "already connected"):
            sink = blocks.NullSink()
            Flowgraph().connect(blocks.VectorSource([1j]), sink).connect(blocks.VectorSource([1j]), sink)

    def test_start_stop_and_probes(self):
        probe, level = blocks.SpectrumProbe(RATE, 1024, 100e6), blocks.PowerProbe()
        source = blocks.SignalSource(RATE, "cosine", 250e3, 0.5)
        fg = Flowgraph(chunk=20000).connect(source, blocks.Throttle(RATE), probe).connect(source, level)
        fg.start()
        for _ in range(200):
            if probe.updates >= 2:
                break
            fg.wait(0.02)
        fg.stop()
        self.assertTrue(fg.wait(5))
        latest = probe.latest()
        self.assertAlmostEqual(float(latest["freq_hz"][latest["level_db"].argmax()]), 100.25e6, delta=RATE / 1024)
        self.assertAlmostEqual(level.level_db, -6.02, delta=0.05)

    def test_an_error_in_a_block_stops_the_blocks_and_comes_out(self):
        stopped = []

        class Broken(blocks.NullSink):
            def work(self, x):
                raise RuntimeError("broken block")

        class Watched(blocks.VectorSource):
            def stop(self):
                stopped.append(True)

        with self.assertRaisesRegex(RuntimeError, "broken block"):
            Flowgraph().connect(Watched([1j, 2j]), Broken()).run()
        self.assertEqual(stopped, [True])


class TestFiles(unittest.TestCase):
    def test_iq_formats_round_trip(self):
        x = (0.5 * _noise(4000)).clip(-0.99, 0.99).astype(np.complex64)
        x.real, x.imag = np.clip(x.real, -0.99, 0.99), np.clip(x.imag, -0.99, 0.99)
        with tempfile.TemporaryDirectory() as folder:
            for fmt, step in (("cs8", 1 / 128), ("cu8", 1 / 128), ("cs16", 1 / 32767), ("cf32", 1e-7)):
                path = Path(folder) / f"x.{fmt}"
                self.assertEqual(blocks.write_iq_file(path, x), 4000)
                back = blocks.read_iq_file(path)
                with self.subTest(fmt=fmt):
                    self.assertEqual(back.dtype, np.complex64)
                    np.testing.assert_allclose(back, x, atol=step)
            path = Path(folder) / "graph.cf32"
            sink = blocks.VectorSink()
            Flowgraph(chunk=999).connect(blocks.VectorSource(x), blocks.FileSink(path)).run()
            Flowgraph(chunk=777).connect(blocks.FileSource(path), sink).run()
            np.testing.assert_array_equal(sink.data, x)

    def test_recording_has_its_description_beside_it(self):
        with tempfile.TemporaryDirectory() as folder:
            meta = write_recording(Path(folder), "take1", IQ(_noise(100) * 0.1, RATE, 433.92e6, False, "hackrf"))
            self.assertEqual(read_recording_meta(Path(meta["path"]))["center_freq_hz"], 433.92e6)
            self.assertEqual(Path(meta["path"]).stat().st_size, 200)

    def test_wav_sink(self):
        import wave
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.wav"
            tone = (0.5 * np.sin(2 * np.pi * 440 / 16000 * np.arange(16000))).astype(np.float32)
            Flowgraph().connect(blocks.VectorSource(tone), blocks.WavFileSink(path, 16000)).run()
            with wave.open(str(path)) as wav:
                self.assertEqual((wav.getframerate(), wav.getnframes(), wav.getnchannels()), (16000, 16000, 1))


HACKRF_INFO = """hackrf_info version: 2023.01.1
libhackrf version: 2023.01.1 (0.8)
Found HackRF
Index: 0
Serial number: 0000000000000000a06063c82255075f
Board ID Number: 2 (HackRF One)
Firmware Version: 2024.02.1 (API:1.08)
Part ID Number: 0xa000cb3c 0x00614f62
Found HackRF
Index: 1
Serial number: 000000000000000012345678deadbeef
Board ID Number: 2 (HackRF One)
Firmware Version: 2023.01.1 (API:1.07)
"""


class TestHackRFDriver(unittest.TestCase):
    def test_samples_from_bytes_and_back(self):
        raw = np.array([127, -128, 0, 64, 5], dtype=np.int8).tobytes()     # the odd last byte is half a sample
        iq = hackrf_mod.bytes_to_iq(raw)
        np.testing.assert_allclose(iq, [127 / 128 - 1j, 0.5j])
        self.assertEqual(hackrf_mod.iq_to_bytes([1 + 1j, -2 + 0.5j]), np.array([127, 127, -128, 64], dtype=np.int8).tobytes())

    def test_settings_are_checked_and_put_on_the_hardware_steps(self):
        cfg = HackRFConfig(freq_hz=433.92e6, sample_rate_hz=8e6, lna_gain_db=30, vga_gain_db=33, amp_enable=True).checked()
        self.assertEqual((cfg.lna_gain_db, cfg.vga_gain_db), (24, 32))
        self.assertEqual(cfg.rx_arguments(), ["-f", "433920000", "-s", "8000000", "-a", "1", "-l", "24", "-g", "32"])
        for bad in (dict(freq_hz=7e9), dict(sample_rate_hz=1e6), dict(lna_gain_db=48), dict(serial="x; rm -rf /")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                HackRFConfig(**bad).checked()

    def test_devices_are_read_from_hackrf_info(self):
        done = subprocess.CompletedProcess([], 0, HACKRF_INFO, "")
        with mock.patch.object(hackrf_mod, "find_tool", return_value="hackrf_info"), \
                mock.patch.object(hackrf_mod.subprocess, "run", return_value=done):
            devices = hackrf_mod.list_devices()
        self.assertEqual([d.serial[-8:] for d in devices], ["2255075f", "deadbeef"])
        self.assertIn("2024.02.1", devices[0].hardware)
        with mock.patch.object(hackrf_mod, "find_tool", return_value=None), self.assertRaisesRegex(HackRFError, "not installed"):
            hackrf_mod.list_devices()

    def test_sweep_rows_become_one_spectrum(self):
        text = ("2026-01-01, 10:00:00, 100000000, 105000000, 1000000.00, 20, -60.0, -50.0, -60.0, -60.0, -60.0\n"
                "2026-01-01, 10:00:00, 105000000, 110000000, 1000000.00, 20, -70.0, -70.0, -70.0, -70.0, -70.0\n"
                "2026-01-01, 10:00:01, 100000000, 105000000, 1000000.00, 20, -60.0, -40.0, -60.0, -60.0, -60.0\n"
                "not a row\n")
        out = hackrf_mod.parse_sweep(text)
        self.assertEqual(len(out["freq_hz"]), 10)
        self.assertEqual(out["freq_hz"][1], 101.5e6)
        self.assertAlmostEqual(out["level_db"][1], 10 * np.log10((1e-5 + 1e-4) / 2), places=6)
        self.assertTrue(np.all(np.diff(out["freq_hz"]) > 0))

    def test_stream_through_a_stand_in_for_hackrf_transfer(self):
        """The reader thread, the buffer and the end of the stream, with a script in place of the tool."""
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "fake_transfer.py"
            script.write_text("import sys\nn = int(sys.argv[sys.argv.index('-n') + 1])\n"
                              "out = sys.stdout.buffer\nout.write(bytes([i % 100 for i in range(2 * n)]))\nout.flush()\n")
            radio = hackrf_mod.HackRFOne(HackRFConfig())
            real_popen = subprocess.Popen

            def popen(command, **kw):
                kw.pop("creationflags", None)
                return real_popen([sys.executable, str(script)] + command[1:], **kw)

            with mock.patch.object(hackrf_mod, "find_tool", return_value="hackrf_transfer"), \
                    mock.patch.object(hackrf_mod.subprocess, "Popen", side_effect=popen):
                iq = radio.capture(5000)
                self.assertEqual(len(iq), 5000)
                np.testing.assert_allclose(iq[:2], [0 + 1j / 128, 2 / 128 + 3j / 128])
                self.assertFalse(radio.streaming)
                radio.start_stream(100)
                with self.assertRaisesRegex(HackRFError, "ended after 100 samples"):
                    radio.read_iq(500, 5.0)
                radio.stop_stream()

    def test_a_missing_radio_is_an_error_not_silence(self):
        radio = hackrf_mod.HackRFOne(HackRFConfig())
        real_popen = subprocess.Popen

        def popen(command, **kw):
            kw.pop("creationflags", None)
            code = "import sys; sys.stderr.write('hackrf_open() failed: HACKRF_ERROR_NOT_FOUND (-5)\\n'); sys.exit(1)"
            return real_popen([sys.executable, "-c", code], **kw)

        with mock.patch.object(hackrf_mod, "find_tool", return_value="hackrf_transfer"), \
                mock.patch.object(hackrf_mod.subprocess, "Popen", side_effect=popen), \
                self.assertRaisesRegex(HackRFError, "no HackRF answered"):
            radio.capture(1000)


class TestReceiver(unittest.TestCase):
    def test_live_view_and_capture_on_the_simulated_band(self):
        receiver = Receiver()
        receiver.start("simulated", HackRFConfig(freq_hz=100e6, sample_rate_hz=2e6), 1024)
        try:
            for _ in range(100):
                data = receiver.spectrum(256)
                if data["frame"] >= 2:
                    break
                receiver._stop.wait(0.05)
            self.assertTrue(data["running"] and data["simulated"])
            self.assertEqual(len(data["level_db"]), 256)
            self.assertAlmostEqual(data["freq_hz"][0], 99e6, delta=5e3)
            self.assertTrue(any(abs(p["freq_hz"] - 99.38e6) < 5e3 for p in data["peaks"]), data["peaks"])
            iq = receiver.capture(100000)                      # from the running stream
            self.assertEqual((len(iq), iq.sample_rate_hz, iq.simulated), (100000, 2e6, True))
            other = receiver.capture(50000, config=HackRFConfig(freq_hz=433e6, sample_rate_hz=4e6))
            self.assertEqual((other.center_freq_hz, other.sample_rate_hz), (433e6, 4e6))
            self.assertEqual(receiver._device.config.freq_hz, 100e6)       # tuned back for the live view
            with self.assertRaisesRegex(HackRFError, "live view is on the simulated source"):
                receiver.capture(1000, "hackrf")
        finally:
            receiver.stop()
        self.assertFalse(receiver.running)
        with self.assertRaises(ValueError):
            receiver.start("simulated", HackRFConfig(), fft_size=1000)

    def test_demodulate_finds_the_simulated_station(self):
        iq = Receiver().capture(600000, "simulated", HackRFConfig(freq_hz=100e6, sample_rate_hz=2e6))
        audio, rate = demodulate(iq, "wbfm", 200e3, 48000)
        self.assertAlmostEqual(_tone_of(audio, rate), 1000, delta=10)
        with self.assertRaisesRegex(ValueError, "outside"):
            demodulate(iq, "wbfm", 950e3)
        with self.assertRaisesRegex(ValueError, "unknown demodulator"):
            demodulate(iq, "ssb")


def _diagram(*blocks_and_wires):
    blocks_, wires = [], []
    for item in blocks_and_wires:
        if len(item) == 3:
            blocks_.append({"id": item[0], "type": item[1], "params": item[2]})
        else:
            (src, src_port), (dst, dst_port) = item[0].split("."), item[1].split(".")
            wires.append({"from": {"block": src, "port": src_port}, "to": {"block": dst, "port": dst_port}})
    return {"blocks": blocks_, "wires": wires}


class TestFlowLabBlocks(unittest.TestCase):
    def setUp(self):
        from pyontrust.gateway.flowlab_engine import FlowLabEngine
        self.engine = FlowLabEngine()

    def test_every_block_of_the_palette_has_a_handler_and_its_ports(self):
        import re
        from pyontrust.gateway.flowlab_sdr import SDR_BLOCKS, SDR_OUTPUTS
        js = (SRC_DIR / "pyontrust/gateway/web/flowlab/flowlab.js").read_text(encoding="utf-8")
        palette = {}
        for entry in re.finditer(r"cat: 'SDR', type: '(\w+)'.*?\n\s*inputs: \[.*?\], outputs: \[(.*?)\],\n", js):
            palette[entry.group(1)] = re.findall(r"name:'(\w+)'", entry.group(2))
        self.assertEqual(set(palette), set(SDR_BLOCKS))
        self.assertEqual(palette, {name: SDR_OUTPUTS[name] for name in palette})
        self.assertTrue(set(SDR_BLOCKS) <= set(self.engine.block_registry))

    def test_fm_receiver_diagram_gives_a_verdict_and_says_it_is_simulated(self):
        with tempfile.TemporaryDirectory() as folder:
            result = self.engine.execute(_diagram(
                ("src", "sdr_simulated_source", {"freq_mhz": 100, "sample_rate_msps": 2, "duration_s": 0.3}),
                ("spec", "sdr_spectrum", {"fft_size": "1024", "n_peaks": 3}),
                ("fall", "sdr_waterfall", {"rows": 16, "fft_size": "128"}),
                ("chan", "sdr_channel", {"offset_khz": 200, "bandwidth_khz": 200}),
                ("pwr", "sdr_power", {}),
                ("ok", "threshold", {"metric": "power_db", "min_val": -30, "max_val": 0}),
                ("demod", "sdr_demod", {"mode": "wbfm", "audio_rate_hz": "16000"}),
                ("fft", "fft_spectrum", {"n_peaks": 1}),
                ("wav", "sdr_wav_sink", {"path": f"{folder}/a.wav"}),
                ("save", "sdr_file_sink", {"path": f"{folder}/chan", "format": "cf32"}),
                ("src.iq", "spec.iq"), ("src.iq", "fall.iq"), ("src.iq", "chan.iq"), ("chan.iq", "pwr.iq"),
                ("pwr.power_db", "ok.value"),
                ("chan.iq", "demod.iq"), ("demod.audio", "fft.trace"), ("demod.audio", "wav.audio"), ("chan.iq", "save.iq")))
            errors = {k: v["error"] for k, v in result["block_results"].items() if "error" in v}
            self.assertEqual(errors, {})
            json.dumps(result)                                 # what goes to the browser
            out = {k: v["outputs"] for k, v in result["block_results"].items()}
            self.assertEqual(out["spec"]["_viz"]["type"], "spectrum")
            self.assertLessEqual(len(out["spec"]["_viz"]["level_db"]), 512)
            self.assertAlmostEqual(out["spec"]["peak_freq_hz"], 100.2e6, delta=60e3)
            self.assertEqual(len(out["fall"]["_viz"]["grid"]), 16)
            self.assertIn("IQ(", out["chan"]["iq"])
            self.assertGreater(out["pwr"]["power_db"], -30)
            self.assertAlmostEqual(out["fft"]["peaks"]["peaks"][0]["freq_hz"], 1000, delta=20)
            self.assertTrue(Path(folder, "a.wav").is_file() and Path(folder, "chan.cf32").is_file())
            self.assertEqual(read_recording_meta(Path(folder, "chan.cf32"))["center_freq_hz"], 100.2e6)
            self.assertEqual(result["verdict"], "PASS")
            self.assertIn("src", result["simulated"])
            self.assertIn("demod", result["simulated"])

            again = self.engine.execute(_diagram(
                ("file", "sdr_file_source", {"path": f"{folder}/chan.cf32"}),
                ("lp", "sdr_filter", {"kind": "low_pass", "high_khz": 50, "transition_khz": 10}),
                ("rs", "sdr_resample", {"rate_ksps": 100}), ("agc", "sdr_agc", {}), ("dc", "sdr_dc_block", {}),
                ("tr", "sdr_iq_to_trace", {"component": "magnitude", "max_points": 500}), ("plot", "plot_trace", {}),
                ("file.iq", "lp.iq"), ("lp.iq", "rs.iq"), ("rs.iq", "agc.iq"), ("agc.iq", "dc.iq"), ("dc.iq", "tr.iq"),
                ("tr.trace", "plot.trace")))
            self.assertEqual({k: v["error"] for k, v in again["block_results"].items() if "error" in v}, {})
            self.assertIn("100 kS/s", " ".join(again["console"]))
            self.assertLessEqual(len(again["block_results"]["tr"]["outputs"]["trace"]["current_a"]), 500)
            self.assertEqual(again["block_results"]["plot"]["outputs"]["_viz"]["type"], "trace")

    def test_signal_source_and_what_goes_wrong(self):
        result = self.engine.execute(_diagram(
            ("src", "sdr_signal_source", {"frequency_khz": 250, "amplitude": 0.5, "noise": 0, "duration_s": 0.05}),
            ("pwr", "sdr_power", {"low_khz": 200, "high_khz": 300}), ("lost", "sdr_spectrum", {}),
            ("far", "sdr_channel", {"offset_khz": 990, "bandwidth_khz": 200}),
            ("src.iq", "pwr.iq"), ("src.iq", "far.iq")))
        results = result["block_results"]
        self.assertAlmostEqual(results["pwr"]["outputs"]["power_db"], -6.02, delta=0.05)
        self.assertIn("nothing is connected", results["lost"]["error"])
        self.assertIn("does not fit", results["far"]["error"])
        self.assertEqual(result["verdict"], "ERROR")

    def test_hackrf_block_without_a_radio_fails_and_invents_nothing(self):
        with mock.patch.object(hackrf_mod, "find_tool", return_value=None):
            result = self.engine.execute(_diagram(("rx", "sdr_hackrf_source", {"freq_mhz": 100}),
                                                  ("sweep", "sdr_hackrf_sweep", {})))
        self.assertIn("not installed", result["block_results"]["rx"]["error"])
        self.assertIn("not installed", result["block_results"]["sweep"]["error"])
        self.assertEqual(result["simulated"], [])

    def test_exported_script_runs(self):
        from pyontrust.gateway.flowlab_codegen import diagram_to_python
        script = diagram_to_python(_diagram(
            ("src", "sdr_signal_source", {"frequency_khz": 250, "amplitude": 0.5, "noise": 0, "duration_s": 0.02}),
            ("pwr", "sdr_power", {}), ("show", "display", {"label": "power"}),
            ("src.iq", "pwr.iq"), ("pwr.power_db", "show.value")))
        self.assertNotIn("TODO: Implement sdr_", script)
        done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120,
                              env=dict(os.environ, PYTHONPATH=str(SRC_DIR), PYTHONIOENCODING="utf-8"))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("-6.02", done.stdout)


try:
    import flask  # noqa: F401
    HAVE_FLASK = True
except ImportError:
    HAVE_FLASK = False


@unittest.skipUnless(HAVE_FLASK, "needs Flask")
class TestSdrPage(unittest.TestCase):
    def setUp(self):
        from flask import Flask
        from pyontrust.gateway.blueprints import sdr as page
        from pyontrust.sdr import receiver as receiver_mod

        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.receiver = Receiver()
        self.addCleanup(self.receiver.stop)
        patch = mock.patch.object(receiver_mod, "_receiver", self.receiver)
        patch.start()
        self.addCleanup(patch.stop)

        class Artifacts:
            root = Path(self.folder.name)

        app = Flask(__name__)
        app.extensions["artifact_service"] = Artifacts()
        app.register_blueprint(page.bp, url_prefix="/sdr")
        self.client = app.test_client()

    def test_page_and_registration(self):
        from pyontrust.gateway.app import BLUEPRINTS
        self.assertIn(("sdr", "/sdr"), BLUEPRINTS)
        page = self.client.get("/sdr/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"HackRF One", page.data)
        page.close()
        shell = (SRC_DIR / "pyontrust/gateway/web/shell/index.html").read_text(encoding="utf-8")
        self.assertIn('href="/sdr/"', shell)

    def test_live_view_record_listen_and_sweep_on_the_simulated_band(self):
        settings = {"source": "simulated", "freq_mhz": 100, "sample_rate_msps": 2, "fft_size": 1024}
        started = self.client.post("/sdr/api/start", json=settings)
        self.assertEqual(started.status_code, 200, started.json)
        self.assertTrue(started.json["running"] and started.json["simulated"])
        for _ in range(100):
            data = self.client.get("/sdr/api/spectrum?bins=128").json
            if data["frame"] >= 2:
                break
            self.receiver._stop.wait(0.05)
        self.assertEqual(len(data["level_db"]), 128)
        self.assertEqual(len(data["hold_db"]), 128)
        self.assertTrue(data["peaks"])
        self.assertEqual(self.client.post("/sdr/api/hold/clear").status_code, 200)

        recorded = self.client.post("/sdr/api/record", json={"duration_s": 0.05, "format": "cf32", "name": "take"})
        self.assertEqual(recorded.status_code, 200, recorded.json)
        self.assertEqual((recorded.json["samples"], recorded.json["simulated"]), (100000, True))
        self.assertEqual(Path(self.folder.name, "sdr", "take.cf32").stat().st_size, 800000)

        heard = self.client.post("/sdr/api/listen", json={"mode": "wbfm", "offset_khz": 200, "duration_s": 0.3, "name": "fm"})
        self.assertEqual(heard.status_code, 200, heard.json)
        self.assertEqual((heard.json["station_mhz"], heard.json["audio_rate_hz"]), (100.2, 48000.0))
        wav = self.client.get("/sdr/" + heard.json["url"])
        self.assertEqual((wav.status_code, wav.data[:4]), (200, b"RIFF"))
        wav.close()
        names = [f["file"] for f in self.client.get("/sdr/api/recordings").json["files"]]
        self.assertEqual(set(names), {"take.cf32", "fm.wav"})

        swept = self.client.post("/sdr/api/sweep", json={"source": "simulated", "start_mhz": 80, "stop_mhz": 110, "bin_width_khz": 500})
        self.assertEqual(swept.status_code, 200, swept.json)
        self.assertEqual(swept.json["bins"], 60)
        self.assertAlmostEqual(swept.json["peaks"][0]["freq_hz"], 98e6, delta=1e6)
        self.assertTrue(self.client.get("/sdr/api/status").json["running"])        # the live view is back after the sweep
        self.assertFalse(self.client.post("/sdr/api/stop").json["running"])

    def test_what_the_user_gets_wrong_is_a_400_and_a_missing_radio_a_503(self):
        for body in ({"freq_mhz": 9000}, {"source": "rtlsdr"}, {"fft_size": 1000, "source": "simulated"}, {"freq_mhz": "abc"},
                     {"lna_gain_db": True}):
            with self.subTest(body=body):
                self.assertEqual(self.client.post("/sdr/api/start", json=body).status_code, 400)
        self.assertEqual(self.client.post("/sdr/api/record", json={"source": "simulated", "name": "../x"}).status_code, 400)
        self.assertEqual(self.client.post("/sdr/api/listen", json={"source": "simulated", "mode": "ssb"}).status_code, 400)
        self.assertEqual(self.client.get("/sdr/files/..%2Fsecret").status_code, 404)
        with mock.patch.object(hackrf_mod, "find_tool", return_value=None):
            self.assertEqual(self.client.post("/sdr/api/start", json={"source": "hackrf"}).status_code, 503)
            devices = self.client.get("/sdr/api/devices").json
        self.assertEqual(devices["devices"], [])
        self.assertIn("not installed", devices["error"])
        self.assertEqual(devices["tools"], {"hackrf_info": False, "hackrf_transfer": False, "hackrf_sweep": False})


@hackrf_mark
@unittest.skipUnless(os.environ.get("PYONTRUST_TEST_HACKRF"), "needs a HackRF One: set PYONTRUST_TEST_HACKRF=1")
class TestWithAHackRF(unittest.TestCase):
    def test_capture_stream_and_sweep(self):
        self.assertTrue(hackrf_mod.list_devices())
        radio = hackrf_mod.HackRFOne(HackRFConfig(freq_hz=100e6, sample_rate_hz=2e6))
        iq = radio.capture(400000)
        self.assertEqual(len(iq), 400000)
        self.assertGreater(dsp.channel_power_db(iq), -70)
        radio.start_stream()
        try:
            self.assertEqual(len(radio.read_iq(200000)), 200000)
            self.assertEqual(len(radio.read_latest(100000)), 100000)
        finally:
            radio.stop_stream()
        swept = radio.sweep(88, 108, 500_000)
        self.assertGreater(len(swept["freq_hz"]), 30)


if __name__ == "__main__":
    unittest.main()
