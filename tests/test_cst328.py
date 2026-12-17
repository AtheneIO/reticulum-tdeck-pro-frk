# Host-side tests for the T-Deck Pro touch driver (CST328 and CST3530). Run:
#   /opt/homebrew/bin/python3 tests/test_cst328.py
#
# CST328 register sequences come from tools/tdeck_pro_touch_probe.py on a
# V1.1 board (2026-10-10): status nibble 6 = contact, 0xB = lifted but still
# reported with the last position, INT = one falling edge per contact report.
#
# The CST3530 section is adapted from varna9000/reticulum-tdeck commit
# c413d68 (MIT). Its detection order is the one confirmed on a V1.1 unit
# (wake preamble, mode words, then the info request); its report format is
# from the vendor sources and not yet checked on hardware.

import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "lib"))

_mp = types.ModuleType("micropython")
_mp.const = lambda x: x
sys.modules.setdefault("micropython", _mp)

import time as _time  # noqa: E402

_clock = [1000]
_time.ticks_ms = lambda: _clock[0]
_time.ticks_diff = lambda a, b: a - b


def _sleep_ms(ms):
    _clock[0] += ms


_time.sleep_ms = _sleep_ms


class FakePin:
    IN = 1
    OUT = 3
    PULL_UP = 2
    IRQ_FALLING = 2
    created = []

    def __init__(self, gpio, mode=None, pull=None, value=None):
        self.gpio = gpio
        self.mode = mode
        self.pull = pull
        self.v = 1 if value is None else value
        self.handler = None
        self.trigger = None
        self.history = []          # every value written, in order
        self.stamps = []           # the fake clock at each write
        FakePin.created.append(self)

    def value(self, x=None):
        if x is None:
            return self.v
        self.v = x
        self.history.append(x)
        self.stamps.append(_clock[0])

    def irq(self, trigger=None, handler=None):
        self.trigger = trigger
        self.handler = handler

    def fire(self):
        """Simulate the INT falling edge."""
        self.handler(self)


_machine = types.ModuleType("machine")
_machine.Pin = FakePin
sys.modules["machine"] = _machine

import cst328  # noqa: E402

_failures = []


def check(name, cond, detail=""):
    if cond:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s %s" % (name, detail))
        _failures.append(name)


class FakeI2C:
    """The chip as a little state machine: a count, a 27-byte report, and a
    'dead' flag for the time it spends in reset. Every read and write is
    logged so a test can assert that nothing happened."""

    def __init__(self):
        self.count = 0
        self.report = bytearray(27)
        self.dead = False
        self.reads = []            # (reg, n)
        self.writes = []           # bytes
        self.attempts = 0          # every read tried, answered or not
        self.count_hi = 0          # junk for the count byte's high nibble
        self.on_read = None        # called once, in the middle of a read
        self.nack4 = False         # refuse 4-byte writes (the CST3530 command words)

    def readfrom_mem(self, addr, reg, n, addrsize=8):
        assert addr == 0x1A and addrsize == 16, (addr, addrsize)
        self.attempts += 1
        if self.dead:
            raise OSError(19)
        self.reads.append((reg, n))
        if self.on_read is not None:
            hook, self.on_read = self.on_read, None
            hook()
        if reg == 0xD005:
            return bytes([self.count_hi | self.count])
        if reg == 0xD000:
            data = bytearray(self.report[:n])
            if n > 5:
                data[5] = self.count_hi | self.count
            return bytes(data)
        return bytes(n)

    def readfrom_mem_into(self, addr, reg, buf, addrsize=8):
        buf[:] = self.readfrom_mem(addr, reg, len(buf), addrsize=addrsize)

    def writeto(self, addr, data):
        assert addr == 0x1A
        self.attempts += 1
        if self.dead:
            raise OSError(19)
        if self.nack4 and len(data) == 4:
            raise OSError(19)
        self.writes.append(bytes(data))

    def readfrom(self, addr, n):
        """A plain read (the CST3530 info request) on a CST328: never
        0xCA 0xCA at [2..3]. Modelled as zeros."""
        assert addr == 0x1A
        self.attempts += 1
        if self.dead:
            raise OSError(19)
        self.reads.append(("raw", n))
        return bytes(n)

    # helpers that script the chip the way the probe saw it
    def _point(self, offset, x, y, status, pressure, fid):
        self.report[offset] = (fid << 4) | status
        self.report[offset + 1] = (x >> 4) & 0xFF
        self.report[offset + 2] = (y >> 4) & 0xFF
        self.report[offset + 3] = ((x & 0x0F) << 4) | (y & 0x0F)
        self.report[offset + 4] = pressure

    def contact(self, x, y, pressure=60):
        self.count = 1
        self._point(0, x, y, 6, pressure, 0)

    def contact2(self, x, y, x2, y2):
        self.count = 2
        self._point(0, x, y, 6, 60, 0)
        self._point(7, x2, y2, 6, 60, 1)

    def lifted(self, x, y):
        self.count = 1
        self._point(0, x, y, 0xB, 20, 0)

    def nothing(self):
        self.count = 0


PREAMBLE = b"\xD0\x00\x04\x00"
NORMAL = [b"\xD0\x00\x00\x00", b"\xD0\x00\x0C\x00", b"\xD0\x00\x01\x00"]
INFO = b"\xD0\x03\x00\x00"
READ = b"\xD0\x07\x00\x00"
END = b"\xD0\x00\x02\xAB"


class FakeCST3530:
    """The command-word chip. A 4-byte write selects what the next plain
    read returns. As on the V1.1 unit, the info block carries 0xCACA only
    when the wake preamble and the mode words came first; asked straight
    after reset it reads as zeros. 'doze' models the auto-sleep: the next
    write fails and wakes it. A CST328 register read is a test failure."""

    def __init__(self):
        self.records = b""
        self.dead = False
        self.doze = False
        self.bad_sum = False
        self.bad_count = False
        self.reads = []            # n per plain read
        self.writes = []
        self.stamps = []           # the fake clock at each write
        self.attempts = 0
        self._pending = b""

    def info(self):
        b = bytearray(50)
        b[0:4] = b"\x0E\x22\xCA\xCA"           # 0xCACA220E, as read on the unit
        b[28:32] = b"\xF0\x00\x40\x01"         # 240 x 320
        b[32:36] = b"\x01\x00\x02\x00"
        return bytes(b)

    def frame(self):
        n = len(self.records) // 5
        cs = (0x55 + sum(self.records)) & 0xFFFF
        if self.bad_sum:
            cs ^= 0x0100
        return bytes([cs & 0xFF, cs >> 8, 0xFF, 0xFF if self.bad_count else n]) + self.records

    def writeto(self, addr, data):
        assert addr == 0x1A
        self.attempts += 1
        if self.dead:
            raise OSError(19)
        if self.doze:
            self.doze = False
            raise OSError(19)
        data = bytes(data)
        if data == INFO:
            ok = self.writes[-5:] == [PREAMBLE, PREAMBLE] + NORMAL
            self._pending = self.info() if ok else bytes(50)
        elif data == READ:
            self._pending = self.frame()
        else:
            self._pending = b""
        self.writes.append(data)
        self.stamps.append(_clock[0])

    def readfrom(self, addr, n):
        assert addr == 0x1A
        self.attempts += 1
        if self.dead:
            raise OSError(19)
        self.reads.append(n)
        out, self._pending = self._pending[:n], self._pending[n:]
        return out + bytes(n - len(out))

    def readfrom_into(self, addr, buf):
        buf[:] = self.readfrom(addr, len(buf))

    def readfrom_mem(self, addr, reg, n, addrsize=8):
        raise AssertionError("CST328 register read 0x%04x sent to a CST3530" % reg)

    def _rec(self, x, y, event, fid=0):
        return bytes([x & 0xFF, y & 0xFF, 60, ((y >> 8) << 4) | ((x >> 8) & 0x0F), (event << 4) | fid])

    def contact(self, x, y, event=1):
        self.records = self._rec(x, y, event)

    def contact2(self, x, y, x2, y2):
        self.records = self._rec(x, y, 2) + self._rec(x2, y2, 1, fid=1)

    def lifted(self, x, y):
        self.records = self._rec(x, y, 0)


def new(chip="cst328"):
    _clock[0] = 1000
    FakePin.created = []
    i2c = FakeI2C() if chip == "cst328" else FakeCST3530()
    t = cst328.CST328(i2c, 12, 38)
    pins = {p.gpio: p for p in FakePin.created}
    return i2c, t, pins[12], pins[38]


def kinds(evs):
    return [e[0] for e in evs]


# --- construction and idle -------------------------------------------------

def test_pins_configured():
    print("construction")
    i2c, t, int_pin, rst = new()
    check("INT is an input with pull-up", int_pin.mode == FakePin.IN and int_pin.pull == FakePin.PULL_UP)
    check("INT irq is falling edge", int_pin.trigger == FakePin.IRQ_FALLING and int_pin.handler is not None)
    check("reset is an output left high", rst.mode == FakePin.OUT and rst.value() == 1)
    check("no I2C traffic at construction", i2c.reads == [] and i2c.writes == [])


def test_idle_poll_makes_no_traffic():
    print("idle")
    i2c, t, int_pin, rst = new()
    for _ in range(50):
        evs = t.poll()
        if evs != []:
            check("idle poll returns []", False, repr(evs))
            break
    else:
        check("idle poll returns [] (50 passes)", True)
    check("idle polls never read the bus", i2c.reads == [] and i2c.writes == [], repr(i2c.reads))
    check("not touching", t.touching() is False)


# --- contact ---------------------------------------------------------------

def test_first_contact_is_down():
    print("contact")
    i2c, t, int_pin, rst = new()
    t.ready = True                      # the board woke it; see the reset tests
    i2c.contact(126, 169)
    int_pin.fire()
    evs = t.poll()
    check("one DOWN at the reported point", evs == [(cst328.DOWN, 126, 169, 1000)], repr(evs))
    check("point 0 + count read in one 6-byte transaction", i2c.reads == [(0xD000, 6)], repr(i2c.reads))
    check("report acknowledged with 0xAB", i2c.writes == [b"\xD0\x00\xAB"], repr(i2c.writes))
    check("touching", t.touching() is True)


def test_jitter_is_dropped_and_moves_pass():
    i2c, t, int_pin, rst = new()
    t.ready = True
    i2c.contact(126, 169)
    int_pin.fire()
    t.poll()
    i2c.contact(127, 170)              # 1 px: jitter
    _clock[0] += 20
    evs = t.poll()
    check("1 px wobble is not a MOVE", evs == [], repr(evs))
    check("a known finger is still polled without a new edge", len(i2c.reads) == 2, repr(i2c.reads))
    i2c.contact(130, 169)              # 4 px
    _clock[0] += 20
    evs = t.poll()
    check("4 px is a MOVE with the new point and time", evs == [(cst328.MOVE, 130, 169, 1040)], repr(evs))
    i2c.contact(129, 171)              # 1 px from (130,169) in x, 2 px in y
    _clock[0] += 20
    evs = t.poll()
    check("2 px in one axis is a MOVE", evs == [(cst328.MOVE, 129, 171, 1060)], repr(evs))


def test_coordinates_clamped_to_panel():
    i2c, t, int_pin, rst = new()
    t.ready = True
    i2c.contact(250, 330)
    int_pin.fire()
    evs = t.poll()
    check("x and y clamp to 239 x 319", evs == [(cst328.DOWN, 239, 319, 1000)], repr(evs))


def test_second_finger_ignored_but_report_cleared():
    i2c, t, int_pin, rst = new()
    t.ready = True
    i2c.contact2(116, 32, 111, 288)
    int_pin.fire()
    evs = t.poll()
    check("only the first finger is reported", evs == [(cst328.DOWN, 116, 32, 1000)], repr(evs))
    check("6-byte read and the clear still happen",
          (0xD000, 6) in i2c.reads and i2c.writes[-1] == b"\xD0\x00\xAB")


# --- lift-off --------------------------------------------------------------

def test_lifted_report_is_up_at_last_position():
    print("lift-off")
    i2c, t, int_pin, rst = new()
    t.ready = True
    i2c.contact(21, 190)
    int_pin.fire()
    t.poll()
    i2c.contact(21, 260)
    _clock[0] += 20
    t.poll()
    i2c.lifted(21, 262)                 # the chip's lifted report: last position, status 0xB
    _clock[0] += 20
    evs = t.poll()
    check("UP at the last CONTACT position, not the lifted one",
          evs == [(cst328.UP, 21, 260, 1040)], repr(evs))
    check("finger forgotten", t.touching() is False)
    _clock[0] += 20
    evs = t.poll()
    check("lingering lifted report is not read again", evs == [] and i2c.reads[-1] == (0xD000, 6)
          and len(i2c.reads) == 3, repr(i2c.reads))


def test_short_tap_seen_only_as_lifted_is_down_then_up():
    i2c, t, int_pin, rst = new()
    t.ready = True
    int_pin.fire()                      # the contact report came and went between polls
    i2c.lifted(100, 50)
    evs = t.poll()
    check("DOWN then UP at the lifted report's coordinates",
          evs == [(cst328.DOWN, 100, 50, 1000), (cst328.UP, 100, 50, 1000)], repr(evs))
    check("not touching afterwards", t.touching() is False)


def test_count_zero_while_down_is_up():
    i2c, t, int_pin, rst = new()
    t.ready = True
    i2c.contact(60, 60)
    int_pin.fire()
    t.poll()
    i2c.nothing()
    _clock[0] += 20
    evs = t.poll()
    check("count 0 with a finger known is UP at the last position",
          evs == [(cst328.UP, 60, 60, 1020)], repr(evs))
    check("single 6-byte read when count is 0", i2c.reads[-1] == (0xD000, 6))


def test_fresh_edge_after_up_is_read():
    i2c, t, int_pin, rst = new()
    t.ready = True
    i2c.contact(10, 10)
    int_pin.fire()
    t.poll()
    i2c.lifted(10, 10)
    _clock[0] += 20
    t.poll()                            # UP; finger forgotten, latch clear
    # A new tap's edge arrives while nothing is known.
    int_pin.fire()
    i2c.contact(200, 300)
    _clock[0] += 20
    evs = t.poll()
    check("a fresh edge after UP is read; DOWN carries the edge's time",
          evs == [(cst328.DOWN, 200, 300, 1020)], repr(evs))


def test_i2c_error_mid_finger_is_swallowed():
    i2c, t, int_pin, rst = new()
    t.ready = True
    i2c.contact(5, 5)
    int_pin.fire()
    t.poll()
    i2c.dead = True
    _clock[0] += 20
    try:
        evs = t.poll()
        check("ENODEV mid-finger raises nothing and closes the stroke with UP",
              evs == [(cst328.UP, 5, 5, 1020)], repr(evs))
    except Exception as e:
        check("ENODEV mid-finger raises nothing and closes the stroke with UP", False, repr(e))
    check("finger forgotten after the error", t.touching() is False)
    evs = t.poll()
    check("no second UP, and an idle error stays silent", evs == [], repr(evs))


# --- reset line --------------------------------------------------------------

def test_sleep_holds_reset_low_and_poll_goes_quiet():
    print("sleep / wake")
    i2c, t, int_pin, rst = new()
    t.ready = True
    i2c.contact(50, 50)
    int_pin.fire()
    t.poll()
    t.sleep()
    check("reset driven low", rst.value() == 0)
    check("asleep and not ready", t.asleep is True and t.ready is False)
    reads = len(i2c.reads)
    int_pin.fire()
    evs = t.poll()
    check("poll while asleep: no events, no bus traffic", evs == [] and len(i2c.reads) == reads, repr(evs))


def test_sleep_forgets_finger():
    i2c, t, int_pin, rst = new()
    t.ready = True
    i2c.contact(50, 50)
    int_pin.fire()
    t.poll()
    t.sleep()
    check("finger forgotten by sleep", t.touching() is False)
    i2c.lifted(50, 50)
    t.ready = True                      # as if woken
    t.asleep = False
    _clock[0] += 20
    evs = t.poll()
    check("no stale UP after a sleep that interrupted a touch", evs == [], repr(evs))


def test_wake_pulses_once_then_retries():
    i2c, t, int_pin, rst = new()
    t.sleep()
    i2c.dead = True                     # settling
    rst.history = []
    ok = t.wake()
    check("wake pulses reset: low then high, 20 ms", rst.history == [0, 1], repr(rst.history))
    check("not ready while the chip does not answer", ok is False and t.ready is False)
    ok = t.wake()
    ok = t.wake()
    check("later calls do not pulse again", rst.history == [0, 1], repr(rst.history))
    i2c.dead = False
    _clock[0] += 200                    # past the settle time and the CST3530 detect window
    ok = t.wake()
    check("ready once the chip answers", ok is True and t.ready is True and t.asleep is False)
    check("wake read the count register", i2c.reads[-1] == (0xD005, 1), repr(i2c.reads))
    check("and took it for a CST328", t.chip == "cst328" and t.info is None, repr(t.chip))
    reads = len(i2c.reads)
    evs = t.poll()
    check("no stale latch after wake", evs == [] and len(i2c.reads) == reads)


def test_wake_when_not_asleep_only_checks():
    # Constructing the driver drives reset high, which may be the chip
    # leaving reset; the settle time and the detect window count from there.
    i2c, t, int_pin, rst = new()
    rst.history = []
    ok = t.wake()
    check("fresh driver: no pulse, nothing on the bus while settling",
          ok is False and rst.history == [] and i2c.attempts == 0, repr(rst.history))
    _clock[0] += 200
    ok = t.wake()
    check("fresh driver: still no pulse, ready after the detect window",
          ok is True and rst.history == [] and t.ready and t.chip == "cst328", repr(t.chip))



# --- review fixes: the event contract ----------------------------------------

def test_edge_during_read_is_not_lost():
    print("review fixes")
    i2c, t, int_pin, rst = new()
    t.ready = True
    int_pin.fire()
    i2c.lifted(10, 10)                  # a short tap, already lifted
    i2c.on_read = int_pin.fire          # ...and a NEW edge lands mid-read
    evs = t.poll()
    check("the tap is delivered", kinds(evs) == [cst328.DOWN, cst328.UP], repr(evs))
    reads = len(i2c.reads)
    i2c.contact(200, 300)
    _clock[0] += 20
    evs = t.poll()
    check("the edge that fired during the read makes the next poll read",
          len(i2c.reads) > reads and kinds(evs) == [cst328.DOWN], repr(evs))


def test_event_times_come_from_the_edges():
    # The key loop does not run while the e-ink panel refreshes (~700 ms).
    # A touch made in that window must still carry when it really happened,
    # so the layer above can tell a tap from a hold and drop a stale one.
    i2c, t, int_pin, rst = new()
    t.ready = True
    int_pin.fire()                      # finger down at 1000
    _clock[0] = 1300
    int_pin.fire()                      # last contact report at 1300
    _clock[0] = 1700                    # the loop comes back at 1700
    i2c.lifted(100, 50)
    evs = t.poll()
    check("DOWN at the first edge, UP at the last, not at poll time",
          evs == [(cst328.DOWN, 100, 50, 1000), (cst328.UP, 100, 50, 1300)], repr(evs))
    i2c2, t2, int2, rst2 = new()
    t2.ready = True
    int2.fire()                         # down at 1000
    _clock[0] = 1015
    i2c2.contact(40, 40)
    evs = t2.poll()
    check("an ordinary DOWN carries the edge's time too",
          evs == [(cst328.DOWN, 40, 40, 1000)], repr(evs))


def test_count_and_status_nibbles_are_masked():
    i2c, t, int_pin, rst = new()
    t.ready = True
    i2c.count_hi = 0x80
    i2c.count = 1
    i2c._point(0, 77, 88, 6, 60, 3)     # finger id 3 in the high nibble of byte 0
    int_pin.fire()
    evs = t.poll()
    check("junk in the count's high nibble and a non-zero finger id still decode",
          evs == [(cst328.DOWN, 77, 88, 1000)], repr(evs))
    i2c.nothing()                       # count 0, high nibble still junk
    _clock[0] += 20
    evs = t.poll()
    check("count 0 under a junk high nibble is still 'no finger': UP",
          evs == [(cst328.UP, 77, 88, 1020)] and i2c.reads[-1] == (0xD000, 6), repr(evs))


def test_reset_pulse_is_20ms_low():
    i2c, t, int_pin, rst = new()
    t.sleep()
    rst.history = []
    rst.stamps = []
    t.wake()
    check("reset low, then high 20 ms later",
          rst.history == [0, 1] and rst.stamps[1] - rst.stamps[0] == 20, repr(rst.stamps))


# --- review fixes: service(), the one call the board makes --------------------

def test_service_wakes_with_the_screen_and_sleeps_without_it():
    i2c, t, int_pin, rst = new()
    t.sleep()
    evs = t.service(False)
    check("screen off, already asleep: nothing, no traffic", evs == [] and i2c.attempts == 0)
    evs = t.service(True)
    check("screen on: reset released, settling", evs == [] and not t.ready and rst.value() == 1)
    _clock[0] += 200
    evs = t.service(True)
    check("ready on a later pass", evs == [] and t.ready, repr(evs))
    i2c.contact(30, 30)
    int_pin.fire()
    evs = t.service(True)
    check("then it polls", kinds(evs) == [cst328.DOWN], repr(evs))
    evs = t.service(False)
    check("screen goes dark with the finger held: the stroke is closed with UP",
          evs == [(cst328.UP, 30, 30, _clock[0])], repr(evs))
    check("and the chip is back in reset", t.asleep and rst.value() == 0)
    check("dark again: nothing more", t.service(False) == [])


def test_service_presence_needs_no_scan_and_survives_a_low_reset_line():
    # After a soft reset the pad is still driven low from the last sleep(),
    # so the chip is off the bus when the board module is imported. Presence
    # is therefore decided by wake() retries, never by a boot-time scan.
    i2c, t, int_pin, rst = new()
    t.sleep()
    i2c.dead = True                     # settling after the pulse
    check("settling: no events", t.service(True) == [])
    n = i2c.attempts
    for _ in range(10):
        t.service(True)                 # the key loop calls again at once
    check("retries are spaced, not one per call", i2c.attempts == n, "%d -> %d" % (n, i2c.attempts))
    check("one pulse only", rst.history.count(0) == 2, repr(rst.history))   # sleep() + the pulse
    _clock[0] += 200
    i2c.dead = False
    evs = t.service(True)
    check("answers on a later pass: ready", evs == [] and t.ready is True)


def test_service_gives_up_on_an_absent_chip_until_the_screen_next_wakes():
    i2c, t, int_pin, rst = new()
    t.sleep()
    i2c.dead = True
    for _ in range(200):
        t.service(True)
        _clock[0] += 60
    check("gave up", t.gave_up is True)
    n = i2c.attempts
    for _ in range(50):
        t.service(True)
        _clock[0] += 60
    check("no more bus traffic after giving up", i2c.attempts == n, "%d -> %d" % (n, i2c.attempts))
    # Two bus attempts per try (the wake preamble's first word may fail),
    # three once the detect window has passed (then the CST328 read too).
    check("it tried for about two seconds, not forever", 20 <= n <= 130, str(n))
    t.service(False)                    # screen dark
    i2c.dead = False
    t.service(True)                     # next wake: pulse, then try again
    _clock[0] += 200
    t.service(True)
    check("a chip that comes back is picked up on the next screen wake",
          t.ready is True and t.gave_up is False)


def test_edges_while_dark_leave_nothing_behind():
    i2c, t, int_pin, rst = new()
    t.sleep()
    int_pin.fire()                      # e.g. a pulse as reset is released
    i2c.lifted(9, 9)                    # a stale report still in the chip
    evs = t.service(True)
    evs += t.service(True)
    check("no phantom tap after wake", evs == [], repr(evs))


# --- CST3530 (issue #19) --------------------------------------------------------

def test_cst3530_detected_after_wake_and_mode_words():
    print("cst3530")
    i2c, t, int_pin, rst = new("cst3530")
    t.sleep()
    t.wake()                            # the pulse: 20 ms low
    _clock[0] += 49
    t.wake()
    check("nothing on the bus within 50 ms of the pulse", i2c.attempts == 0, str(i2c.attempts))
    _clock[0] += 1
    ok = t.wake()
    check("found at 50 ms", ok is True and t.ready and t.chip == "cst3530", repr(t.chip))
    check("preamble twice, the three mode words, THEN the info request (the confirmed order)",
          i2c.writes == [PREAMBLE, PREAMBLE] + NORMAL + [INFO], repr(i2c.writes))
    check("the preamble words are 1 ms apart", i2c.stamps[1] - i2c.stamps[0] == 1, repr(i2c.stamps))
    check("info block read separately, 50 bytes", i2c.reads == [50], repr(i2c.reads))
    check("panel 240x320 and firmware kept", t.info == (240, 320, 0x00020001), repr(t.info))


def test_cst328_is_only_inferred_after_the_detect_window():
    i2c, t, int_pin, rst = new()
    t.sleep()
    t.wake()
    _clock[0] += 50
    check("answers without 0xCACA inside the window: not yet decided",
          t.wake() is False and t.chip is None, repr(t.chip))
    _clock[0] += 150
    check("after it: the legacy CST328 path", t.wake() is True and t.chip == "cst328"
          and i2c.reads[-1] == (0xD005, 1), repr(i2c.reads))
    t.sleep()
    i2c.writes = []
    t.wake()
    _clock[0] += 50
    check("a known CST328 gets no CST3530 words at the next wake",
          t.wake() is True and i2c.writes == [], repr(i2c.writes))


def test_cst328_refusing_command_words_still_gets_the_legacy_path():
    i2c, t, int_pin, rst = new()
    i2c.nack4 = True                    # every 4-byte CST3530 word is NACKed
    t.sleep()
    t.wake()
    _clock[0] += 50
    check("refused command words inside the window: retried, not decided",
          t.wake() is False and t.chip is None and not t.ready, repr(t.chip))
    _clock[0] += 150
    check("after it: the legacy register read, taken for a CST328",
          t.wake() is True and t.chip == "cst328" and i2c.reads[-1] == (0xD005, 1), repr(i2c.reads))
    i2c.contact(40, 50)
    int_pin.fire()
    evs = t.poll()
    check("and its touches are read the CST328 way",
          evs == [(cst328.DOWN, 40, 50, _clock[0])] and i2c.reads[-1] == (0xD000, 6), repr(evs))


def _ready3530():
    i2c, t, int_pin, rst = new("cst3530")
    t.sleep()
    t.wake()
    _clock[0] += 50
    t.wake()
    i2c.writes = []
    i2c.reads = []
    _clock[0] = 1000
    return i2c, t, int_pin, rst


def test_cst3530_tap_is_down_then_up_on_int():
    i2c, t, int_pin, rst = _ready3530()
    check("idle: no reads without INT", t.poll() == [] and i2c.reads == [])
    i2c.contact(200, 300)               # y needs its high nibble
    int_pin.fire()
    evs = t.poll()
    check("DOWN at the decoded 12-bit point", evs == [(cst328.DOWN, 200, 300, 1000)], repr(evs))
    check("report word, one 9-byte read, end word",
          i2c.writes == [READ, END] and i2c.reads == [9], repr((i2c.writes, i2c.reads)))
    _clock[0] += 20
    check("finger down, no edge, inside the watchdog: no read", t.poll() == [] and i2c.reads == [9])
    i2c.lifted(201, 302)
    int_pin.fire()
    evs = t.poll()
    check("the lift report is UP at the last contact point", evs == [(cst328.UP, 200, 300, 1020)], repr(evs))


def test_cst3530_lost_lift_edge_does_not_stick():
    i2c, t, int_pin, rst = _ready3530()
    i2c.contact(60, 60)
    int_pin.fire()
    t.poll()
    i2c.lifted(60, 60)                  # its INT edge never arrives
    _clock[0] += 100
    evs = t.poll()
    check("the watchdog read closes the stroke", evs == [(cst328.UP, 60, 60, 1100)], repr(evs))


def test_cst3530_lone_lift_report_is_not_a_tap():
    i2c, t, int_pin, rst = _ready3530()
    i2c.lifted(100, 50)
    int_pin.fire()                      # one edge: a repeat of a lift
    check("one edge and a lift report: nothing", t.poll() == [] and t.touching() is False)
    int_pin.fire()                      # press report...
    _clock[0] = 1015
    int_pin.fire()                      # ...and lift report, both between polls
    evs = t.poll()
    check("two edges: a short tap, DOWN then UP with the edge times",
          evs == [(cst328.DOWN, 100, 50, 1000), (cst328.UP, 100, 50, 1015)], repr(evs))


def test_cst3530_second_finger_is_checksummed_and_ignored():
    i2c, t, int_pin, rst = _ready3530()
    i2c.contact2(116, 32, 111, 288)
    int_pin.fire()
    evs = t.poll()
    check("only the first finger", evs == [(cst328.DOWN, 116, 32, 1000)], repr(evs))
    check("second record fetched with a bare 5-byte read before the end word",
          i2c.reads == [9, 5] and i2c.writes == [READ, END], repr((i2c.reads, i2c.writes)))


def test_cst3530_corrupt_frames_are_retried_then_reset():
    i2c, t, int_pin, rst = _ready3530()
    i2c.bad_count = True
    i2c.contact(50, 50)
    int_pin.fire()
    evs = t.poll()
    check("an impossible record count: no events, no extra read, still acknowledged",
          evs == [] and i2c.reads == [9] and i2c.writes == [READ, END], repr((i2c.reads, i2c.writes)))
    i2c.bad_count = False
    evs = t.poll()
    check("re-read on the next pass, edge time kept", evs == [(cst328.DOWN, 50, 50, 1000)], repr(evs))
    i2c.bad_sum = True
    for _ in range(3):
        _clock[0] += 100
        evs = t.poll()
    check("three bad checksums under a finger: UP, and the chip goes back into reset",
          [e[:3] for e in evs] == [(cst328.UP, 50, 50)] and t.asleep and rst.value() == 0, repr(evs))


def test_cst3530_doze_is_woken_by_the_preamble():
    i2c, t, int_pin, rst = _ready3530()
    rst.history = []
    i2c.doze = True
    i2c.contact(70, 80)
    int_pin.fire()
    evs = t.poll()
    check("the tap is delivered", evs == [(cst328.DOWN, 70, 80, 1000)], repr(evs))
    check("refused read, then the preamble and mode words, then the read again",
          i2c.writes == [PREAMBLE, PREAMBLE] + NORMAL + [READ, END], repr(i2c.writes))
    check("no reset pulse", rst.history == [] and t.ready, repr(rst.history))


def test_cst3530_dead_chip_closes_the_stroke_and_is_found_again():
    i2c, t, int_pin, rst = _ready3530()
    i2c.contact(5, 5)
    int_pin.fire()
    t.poll()
    i2c.dead = True
    _clock[0] += 100
    evs = t.poll()
    check("UP for the held finger", [e[:3] for e in evs] == [(cst328.UP, 5, 5)], repr(evs))
    check("chip put back in reset", t.asleep is True and rst.value() == 0)
    i2c.dead = False
    evs = t.service(True)
    _clock[0] += 60
    evs += t.service(True)
    check("the next passes pulse it and find the CST3530 again",
          evs == [] and t.ready and t.chip == "cst3530", repr((t.ready, t.chip)))


# --- review fixes: the image and the board glue --------------------------------

def _src(rel):
    return open(os.path.join(ROOT, rel)).read()


def test_driver_is_in_the_firmware_image_and_the_deploy_list():
    # board_tdeck_pro imports cst328 unconditionally: an image or a deploy
    # without it does not boot. (Device runs with a VFS copy hid this.)
    man = _src("tools/tdeck_manifest.py")
    check("frozen into the Pro image", 'freeze(_root + "/lib", "cst328.py")' in man)
    dep = _src("tools/deploy_pro.sh")
    loop = [l for l in dep.splitlines() if l.startswith("for f in eink_gdeq031t10.py")]
    check("copied by deploy_pro.sh", loop and "cst328.py" in loop[0], repr(loop))
    check("and in its stale-copy sweep", "'cst328.py'" in dep.split("stale = (")[1].split(")")[0])


def test_board_glue():
    src = _src("board_tdeck_pro.py")
    handler = src.split("def _touch_handler(ev):")[1].split("\ndef ")[0]
    check("a touch stamps activity the way a key does (wake_screen, not note_user_input)",
          '_gui.wake_screen(why="touch")' in handler and "note_user_input" not in handler)
    check("...on DOWN and MOVE only, never on the UP that closes a stroke as the screen darkens",
          "cst328.UP" in handler)
    service = src.split("def _service_touch():")[1].split("\ndef ")[0]
    check("the board makes one call per pass", "touch.service(_gui._screen_on)" in service)
    check("no boot-time scan decides whether touch exists",
          "TOUCH_ADDR in i2c.scan()" not in src)
    check("the detected chip is reported once, from the driver",
          "touch.chip" in service and "touch.info" in service)
    check("the no-answer message does not assume a CST328",
          "CST328 did not answer" not in src)


# --- board wiring ------------------------------------------------------------

def test_touch_reset_pin_per_revision():
    print("board wiring")
    import tdeck_pro_rev
    check("V1.0 touch reset is GPIO 45 (38 is its 1.8 V gate)", tdeck_pro_rev.touch_reset("1.0") == 45)
    check("V1.1 touch reset is GPIO 38", tdeck_pro_rev.touch_reset("1.1") == 38)
    check("MAX touch reset is GPIO 38", tdeck_pro_rev.touch_reset("max") == 38)


if __name__ == "__main__":
    test_pins_configured()
    test_idle_poll_makes_no_traffic()
    test_first_contact_is_down()
    test_jitter_is_dropped_and_moves_pass()
    test_coordinates_clamped_to_panel()
    test_second_finger_ignored_but_report_cleared()
    test_lifted_report_is_up_at_last_position()
    test_short_tap_seen_only_as_lifted_is_down_then_up()
    test_count_zero_while_down_is_up()
    test_fresh_edge_after_up_is_read()
    test_i2c_error_mid_finger_is_swallowed()
    test_sleep_holds_reset_low_and_poll_goes_quiet()
    test_sleep_forgets_finger()
    test_wake_pulses_once_then_retries()
    test_wake_when_not_asleep_only_checks()
    test_touch_reset_pin_per_revision()
    test_edge_during_read_is_not_lost()
    test_event_times_come_from_the_edges()
    test_count_and_status_nibbles_are_masked()
    test_reset_pulse_is_20ms_low()
    test_service_wakes_with_the_screen_and_sleeps_without_it()
    test_service_presence_needs_no_scan_and_survives_a_low_reset_line()
    test_service_gives_up_on_an_absent_chip_until_the_screen_next_wakes()
    test_edges_while_dark_leave_nothing_behind()
    test_cst3530_detected_after_wake_and_mode_words()
    test_cst328_is_only_inferred_after_the_detect_window()
    test_cst328_refusing_command_words_still_gets_the_legacy_path()
    test_cst3530_tap_is_down_then_up_on_int()
    test_cst3530_lost_lift_edge_does_not_stick()
    test_cst3530_lone_lift_report_is_not_a_tap()
    test_cst3530_second_finger_is_checksummed_and_ignored()
    test_cst3530_corrupt_frames_are_retried_then_reset()
    test_cst3530_doze_is_woken_by_the_preamble()
    test_cst3530_dead_chip_closes_the_stroke_and_is_found_again()
    test_driver_is_in_the_firmware_image_and_the_deploy_list()
    test_board_glue()
    print()
    if _failures:
        print("%d FAILED: %s" % (len(_failures), ", ".join(_failures)))
        sys.exit(1)
    print("all passed")
