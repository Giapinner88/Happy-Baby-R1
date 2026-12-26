#!/usr/bin/env python3
"""Power log of the robot computer, so that the next sudden reset leaves evidence. Reads only: no DDS writer, no lease.

  power_log.py [--interface eth10]    log until SIGTERM (unit hbnew_power_log); --interface adds the battery over DDS
  power_log.py --last                 the last 5 s of the newest earlier boot that has a log

One file per boot in integration/logs/power, a new part when it is full. The first column is seconds since boot, as in
journalctl -o short-monotonic. The INA3221 averages over many samples: a dip of milliseconds shows only in the
over-current counters. The walk command is not here: the controller prints it to the journal once a second."""
import argparse
import os
import re
import signal
import sys
import threading
import time
from pathlib import Path

FOLDER = Path(__file__).resolve().parents[1] / "logs/power"
SYS, PROC, STATUS = Path("/sys"), Path("/proc"), Path("/run/hb/status.env")
PERIOD_S, SYNC_EVERY = 0.04, 5                  # 25 Hz; every fifth row goes to the disk
FILE_LIMIT, TOTAL_LIMIT = 32 << 20, 256 << 20   # bytes: about 4 h a file, 1.5 days in total
COLUMNS = ("uptime_s", "clock", "in_mv", "in_ma", "cpu_gpu_ma", "oc1", "oc2", "oc3", "gpu_mhz", "temp_c", "free_mb",
           "armed", "state", "battery_mv", "battery_ma", "battery_pct")
NAME = re.compile(r"power_(\d{6})_([0-9a-f]{8})_(\d{3})\.csv")


def boot_id():
    return (PROC / "sys/kernel/random/boot_id").read_text().strip()[:8]


def own_files(folder):
    """[(boot number, boot id, part, path)], oldest first. The number, not the clock: the robot sometimes starts in 1970."""
    found = []
    for path in folder.iterdir():
        match = NAME.fullmatch(path.name)
        if match and path.is_file() and not path.is_symlink():
            found.append((int(match[1]), match[2], int(match[3]), path))
    return sorted(found)


def open_log(folder, boot):
    """The file of this boot, or its next part when it is full. Deletes the oldest files of this logger over the cap."""
    files = own_files(folder)
    mine = [item for item in files if item[1] == boot]
    if mine:
        number, _, part, path = mine[-1]
        part += path.stat().st_size >= FILE_LIMIT
    else:
        number, part = (files[-1][0] + 1 if files else 1), 0
    path = folder / ("power_%06d_%s_%03d.csv" % (number, boot, part))
    total = sum(item[3].stat().st_size for item in files)
    for item in files:
        if total <= TOTAL_LIMIT - FILE_LIMIT:
            break
        if item[3] != path:
            total -= item[3].stat().st_size
            item[3].unlink()
    return open(str(path), "a", encoding="utf-8")


class Sensor:
    """One sysfs number, kept open. Anything unreadable is an empty field."""

    def __init__(self, path, scale=1):
        self.scale = scale
        try:
            self.file = os.open(str(path), os.O_RDONLY) if path else None
        except OSError:
            self.file = None

    def read(self):
        try:
            os.lseek(self.file, 0, os.SEEK_SET)
            return int(os.read(self.file, 32)) // self.scale
        except (OSError, TypeError, ValueError):
            return ""


def named(pattern, key, name):
    """The hwmon numbers change between boots, so look the device up by its name."""
    for path in sorted(SYS.glob(pattern)):
        try:
            if (path / key).read_text().strip() == name:
                return path
        except OSError:
            pass
    return None


def sensors():
    """(read for every row, read once per write to the disk)"""
    ina = named("class/hwmon/hwmon*", "name", "ina3221")
    over = named("class/hwmon/hwmon*", "name", "soctherm_oc")
    heat = named("class/thermal/thermal_zone*", "type", "tj-therm") or named("class/thermal/thermal_zone*", "type", "GPU-therm")
    gpu = next(iter(SYS.glob("class/devfreq/*.ga10b")), None)
    fast = [Sensor(ina and ina / name) for name in ("in1_input", "curr1_input", "curr2_input")]
    fast += [Sensor(over and over / ("oc%d_event_cnt" % i)) for i in (1, 2, 3)]
    fast.append(Sensor(gpu and gpu / "cur_freq", 10 ** 6))
    return fast, Sensor(heat and heat / "temp", 1000)


def slow_values(heat):
    memory = armed = state = ""
    try:
        memory = int(re.search(r"MemAvailable:\s+(\d+)", (PROC / "meminfo").read_text())[1]) // 1024
        text = STATUS.read_text(encoding="utf-8", errors="replace")
        armed = re.search(r"(?m)^high_armed=(\d)", text)[1]
        state = re.search(r"(?m)^high_state=(.*)$", text)[1].replace(",", "_")[:40]
    except (OSError, TypeError):
        pass
    return [heat.read(), memory, armed, state]


def battery(interface, latest, stop=None, retry_s=5.):
    """Asks at most ten times a second and decodes only the newest message. Retries DDS init when boot network is not up yet."""
    try:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
        from unitree_sdk2py.idl.unitree_hg.msg.dds_ import BmsState_
    except Exception as error:      # SDK absent: the log of the computer goes on without the battery
        latest[:] = [""] * 3
        print("no battery in the log: %r" % error, flush=True)
        return
    wait = stop.wait if stop is not None else time.sleep
    stopped = stop.is_set if stop is not None else (lambda: False)
    told = None
    while not stopped():
        try:
            ChannelFactoryInitialize(0, interface)
            subscriber = ChannelSubscriber("rt/lf/bmsstate", BmsState_)
            subscriber.Init()
            while not stopped():
                message = subscriber.Read(1.)
                latest[:] = [message.bmsvoltage[0], message.current, message.soc] if message else [""] * 3
                wait(.1 if message else 5)
        except Exception as error:      # e.g. CycloneDDS before eth10 is up at boot: keep logging computer and retry
            latest[:] = [""] * 3
            if repr(error) != told:
                told = repr(error)
                print("no battery in the log: %s" % told, flush=True)
            wait(retry_s)


def sync(log):
    log.flush()
    os.fsync(log.fileno())


def record(folder, interface=None, stop=None):
    stop = stop or threading.Event()
    boot, power = boot_id(), [""] * 3
    fast, heat = sensors()
    folder.mkdir(parents=True, exist_ok=True)
    log = open_log(folder, boot)
    log.write("\n# start %s\n# %s\n" % (time.strftime("%F %T"), ",".join(COLUMNS)))
    if interface:
        threading.Thread(target=battery, args=(interface, power, stop), daemon=True).start()
    count, due = 0, time.monotonic()
    while not stop.is_set():
        if count % SYNC_EVERY == 0:
            slow = slow_values(heat)
        now, clock = time.monotonic(), time.time()
        row = ["%.3f" % now, time.strftime("%T", time.localtime(clock)) + ".%03d" % (clock % 1 * 1000)]
        log.write(",".join(map(str, row + [sensor.read() for sensor in fast] + slow + power)) + "\n")
        count += 1
        if count % SYNC_EVERY == 0:
            sync(log)
            if log.tell() >= FILE_LIMIT:
                log.close()
                log = open_log(folder, boot)
        due = max(due + PERIOD_S, time.monotonic() - 1)     # after a long stall do not catch up on every row
        stop.wait(max(0, due - time.monotonic()))
    log.write("# stop\n")
    sync(log)
    log.close()


# ------------------------------------------------------------------- reader


def number(row, name):
    try:
        return float(row[COLUMNS.index(name)])
    except ValueError:
        return None


def summary(title, rows):
    volts, amps, pack = ([v for v in (number(row, name) for row in rows) if v is not None]
                         for name in ("in_mv", "in_ma", "battery_mv"))
    fresh = []
    for name in ("oc1", "oc2", "oc3"):
        values = [v for v in (number(row, name) for row in rows) if v is not None]
        fresh.append("%s +%d" % (name.upper(), values[-1] - values[0]) if values else name.upper() + " ?")
    return "%s: input min %s mV, max %s mA; battery min %s mV; new over-current events %s" % (
        title, int(min(volts)) if volts else "?", int(max(amps)) if amps else "?", int(min(pack)) if pack else "?",
        ", ".join(fresh))


def last(folder, seconds=5.):
    files = own_files(folder) if folder.is_dir() else []
    older = [item for item in files if item[1] != boot_id()]
    if not older:
        print("no log of an earlier boot in %s" % folder)
        return 1
    boot, rows, stopped = older[-1][1], [], False
    for item in older:
        if item[1] != boot:
            continue
        for line in item[3].read_text(encoding="utf-8", errors="replace").splitlines():
            row = line.split(",")
            if line.startswith("# "):
                stopped = line == "# stop"
            elif len(row) == len(COLUMNS) and re.fullmatch(r"\d+\.\d{3}", row[0]):    # a power cut can leave half a line
                rows.append(row)
                stopped = False
    if not rows:
        print("boot %s has a log without rows" % boot)
        return 1
    end = float(rows[-1][0])
    tail = [row for row in rows if float(row[0]) >= end - seconds]
    print(",".join(COLUMNS))
    for row in tail:
        print(",".join(row))
    gaps = [float(b[0]) - float(a[0]) for a, b in zip(tail, tail[1:])]
    print("boot %s, last row at %s, %.3f s after its start: %s" % (boot, rows[-1][1], end, "the log was stopped normally"
          if stopped else "the log was CUT OFF (reset, power loss or a killed logger)"))
    print(summary("last %g s" % seconds, tail))
    print(summary("whole log of that boot", rows))
    print("longest gap between rows in the last %g s: %.0f ms" % (seconds, 1000 * max(gaps or [0])))
    return 0


def main():
    parser = argparse.ArgumentParser(description="Power log of the robot computer")
    parser.add_argument("--last", action="store_true", help="print the end of the previous boot's log")
    parser.add_argument("--interface", help="network interface of the robot's DDS, to log the battery too")
    parser.add_argument("--dir", type=Path, default=FOLDER)
    args = parser.parse_args()
    if args.last:
        return last(args.dir)
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    record(args.dir, args.interface, stop)
    sys.stdout.flush()
    os._exit(0)         # do not wait for the DDS threads


if __name__ == "__main__":
    sys.exit(main())
