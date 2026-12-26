"""power_log.py with fake sysfs and proc files."""
import contextlib
import importlib.util
import io
import re
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/power_log.py"
spec = importlib.util.spec_from_file_location("power_log", str(SCRIPT))
power_log = importlib.util.module_from_spec(spec)
spec.loader.exec_module(power_log)


class PowerLogTest(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="hbpow."))
        self.addCleanup(shutil.rmtree, str(self.t), ignore_errors=True)
        self.logs = self.t / "logs"
        self.logs.mkdir()
        self.ina, over = self.t / "sys/class/hwmon/hwmon7", self.t / "sys/class/hwmon/hwmon2"
        self.over = over
        self.files({self.ina / "name": "ina3221", self.ina / "in1_input": 5072, self.ina / "curr1_input": 1672,
                    self.ina / "curr2_input": 784, over / "name": "soctherm_oc", over / "oc1_event_cnt": 0,
                    over / "oc2_event_cnt": 0, over / "oc3_event_cnt": 4,
                    self.t / "sys/class/devfreq/17000000.ga10b/cur_freq": 714000000,
                    self.t / "sys/class/thermal/thermal_zone0/type": "CPU-therm",
                    self.t / "sys/class/thermal/thermal_zone8/type": "tj-therm",
                    self.t / "sys/class/thermal/thermal_zone8/temp": 56281,
                    self.t / "proc/meminfo": "MemTotal: 15757312 kB\nMemAvailable:    3145728 kB",
                    self.t / "status.env": "ready=1\nhigh_armed=1\nhigh_state=LOCOMOTION,chờ"})
        self.boot("aaaaaaaa")
        for name, value in (("SYS", self.t / "sys"), ("PROC", self.t / "proc"), ("STATUS", self.t / "status.env")):
            patch = mock.patch.object(power_log, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def files(self, content):
        for path, value in content.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("%s\n" % value, encoding="utf-8")

    def boot(self, name):
        self.files({self.t / "proc/sys/kernel/random/boot_id": name + "-1111-2222"})

    def record(self, seconds=.5, during=lambda: None, **options):
        stop = threading.Event()
        thread = threading.Thread(target=power_log.record, args=(self.logs,), kwargs=dict(options, stop=stop))
        thread.start()
        time.sleep(seconds)
        during()
        stop.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def rows(self, path):
        lines = path.read_text(encoding="utf-8").splitlines()
        return [dict(zip(power_log.COLUMNS, line.split(","))) for line in lines if line and not line.startswith("#")]

    def last(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = power_log.last(self.logs)
        return code, out.getvalue()

    def test_values_rate_and_one_file_per_boot(self):
        self.record(1)
        self.record(.2)         # the logger restarts in the same boot
        (path,) = self.logs.iterdir()
        self.assertEqual(path.name, "power_000001_aaaaaaaa_000.csv")
        rows = self.rows(path)
        self.assertGreater(len(rows), 20)
        self.assertLess(len(rows), 40)
        expected = {"in_mv": "5072", "in_ma": "1672", "cpu_gpu_ma": "784", "oc3": "4", "gpu_mhz": "714", "temp_c": "56",
                    "free_mb": "3072", "armed": "1", "state": "LOCOMOTION_chờ", "battery_mv": ""}
        self.assertEqual({key: rows[-1][key] for key in expected}, expected)
        self.boot("bbbbbbbb")
        self.record(.1)
        self.assertEqual(sorted(p.name for p in self.logs.iterdir())[1], "power_000002_bbbbbbbb_000.csv")

    def test_missing_sensors_and_status_leave_empty_fields(self):
        shutil.rmtree(str(self.t / "sys"))
        (self.t / "status.env").unlink()
        self.record(.2)
        row = self.rows(next(self.logs.iterdir()))[-1]
        self.assertEqual((row["in_mv"], row["oc3"], row["temp_c"], row["armed"], row["free_mb"]), ("", "", "", "", "3072"))

    def test_only_own_files_are_deleted(self):
        names = ["power_%06d_%08x_000.csv" % (n, n) for n in range(1, 6)]
        others = ["power_notes.csv", "power_000001_00000001_000.csv.bak", "session.jsonl"]
        for name in names + others:
            (self.logs / name).write_bytes(b"x" * 100)
        with mock.patch.object(power_log, "FILE_LIMIT", 100), mock.patch.object(power_log, "TOTAL_LIMIT", 400):
            power_log.open_log(self.logs, "aaaaaaaa").close()
        left = {path.name for path in self.logs.iterdir()}
        self.assertEqual(left, set(names[2:] + others + ["power_000006_aaaaaaaa_000.csv"]))

    def test_a_full_file_gets_a_next_part(self):
        with mock.patch.object(power_log, "FILE_LIMIT", 1000):
            self.record(.8)
        names = sorted(path.name for path in self.logs.iterdir())
        self.assertGreater(len(names), 1)
        self.assertEqual(names[1], "power_000001_aaaaaaaa_001.csv")

    def test_last_shows_the_cut_off_end_of_the_previous_boot(self):
        self.assertEqual(self.last()[0], 1)
        self.record(.6, lambda: self.files({self.ina / "in1_input": 4600, self.ina / "curr1_input": 6100,
                                            self.over / "oc3_event_cnt": 9}) or time.sleep(.3))
        self.assertEqual(self.last()[0], 1)         # still the same boot
        path = next(self.logs.iterdir())
        self.boot("bbbbbbbb")
        self.assertIn("stopped normally", self.last()[1])
        text = path.read_text(encoding="utf-8").replace("# stop\n", "")
        path.write_text(text + "77.12,00:0", encoding="utf-8")        # half a line, as after a power cut
        self.record(.1)
        code, out = self.last()
        self.assertEqual(code, 0)
        self.assertIn("boot aaaaaaaa", out)
        self.assertIn("CUT OFF", out)
        self.assertIn("last 5 s: input min 4600 mV, max 6100 mA; battery min ? mV; new over-current events OC1 +0, OC2 +0, OC3 +5", out)
        self.assertNotIn("\n77.12,", out)   # a line start: an uptime such as 1235177.12 is not it

    def test_battery_is_polled_without_a_callback(self):
        calls = []

        class Subscriber:
            def __init__(self, topic, kind):
                calls.append(topic)

            def Init(self, *handler):
                calls.append(handler)

            def Read(self, timeout):
                return types.SimpleNamespace(bmsvoltage=[33910, 33890, 0], current=-2648, soc=54)

        channel = types.SimpleNamespace(ChannelSubscriber=Subscriber, ChannelFactoryInitialize=lambda *a: calls.append(a))
        modules = {"unitree_sdk2py.idl.unitree_hg.msg.dds_": types.SimpleNamespace(BmsState_=object),
                   "unitree_sdk2py.core.channel": channel}
        for name in ("", ".core", ".idl", ".idl.unitree_hg", ".idl.unitree_hg.msg"):
            modules["unitree_sdk2py" + name] = types.ModuleType("unitree_sdk2py" + name)
        with mock.patch.dict(sys.modules, modules):
            self.record(.4, interface="eth9")
        self.assertEqual(calls, [(0, "eth9"), "rt/lf/bmsstate", ()])
        row = self.rows(next(self.logs.iterdir()))[-1]
        self.assertEqual((row["battery_mv"], row["battery_ma"], row["battery_pct"]), ("33910", "-2648", "54"))
        self.assertIsNone(re.search("Publisher|\\.Write\\(", SCRIPT.read_text(encoding="utf-8")))

    def test_without_the_sdk_the_computer_is_still_logged(self):
        with mock.patch.dict(sys.modules, {"unitree_sdk2py": None}), contextlib.redirect_stdout(io.StringIO()) as out:
            self.record(.3, interface="eth9")
        self.assertIn("no battery", out.getvalue())
        self.assertEqual(self.rows(next(self.logs.iterdir()))[-1]["in_mv"], "5072")

    def test_battery_retries_dds_init_after_boot_failure(self):
        attempts = [0]

        def init(*_):
            attempts[0] += 1
            if attempts[0] < 3:
                raise Exception("channel factory init error.")

        class Subscriber:
            def __init__(self, topic, kind):
                pass

            def Init(self, *handler):
                pass

            def Read(self, timeout):
                return types.SimpleNamespace(bmsvoltage=[34100, 0, 0], current=-1200, soc=61)

        channel = types.SimpleNamespace(ChannelSubscriber=Subscriber, ChannelFactoryInitialize=init)
        modules = {"unitree_sdk2py.idl.unitree_hg.msg.dds_": types.SimpleNamespace(BmsState_=object),
                   "unitree_sdk2py.core.channel": channel}
        for name in ("", ".core", ".idl", ".idl.unitree_hg", ".idl.unitree_hg.msg"):
            modules["unitree_sdk2py" + name] = types.ModuleType("unitree_sdk2py" + name)
        latest, stop = [""] * 3, threading.Event()
        with mock.patch.dict(sys.modules, modules), contextlib.redirect_stdout(io.StringIO()):
            t = threading.Thread(target=power_log.battery, args=("eth10", latest, stop, .02), daemon=True)
            t.start()
            deadline = time.monotonic() + 2.
            while latest[0] == "" and time.monotonic() < deadline:
                time.sleep(.02)
            stop.set()
            t.join(2)
        self.assertGreaterEqual(attempts[0], 3)
        self.assertEqual(latest, [34100, -1200, 61])


if __name__ == "__main__":
    unittest.main()
