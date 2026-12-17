# Capacitive touch for the LilyGO T-Deck Pro: the CST328, and the CST3530
# that later V1.1 batches carry at the same address and pins (issue #19).
#
# Hands the board layer a stream of single-finger events -- DOWN, MOVE, UP
# with framebuffer coordinates -- and nothing else. Gestures and hit testing
# live above this, in the board module; the UI never sees this class.
#
# CST3530 support is adapted from varna9000/reticulum-tdeck commit
# c413d68547690bedb0de6883d2778e0c22e6052b (MIT, like the rest of this
# repository). What differs from that commit: the detection order (below,
# the reason for this change), the CST328 path keeps this branch's single
# 6-byte read, CST3530 reports go into preallocated buffers, CST3530 reads
# are INT-driven with a watchdog read while a finger is down, a record
# count past _MAX_RECS is rejected, corrupt frames are re-read and then
# reset, and a lone lift report is not turned into a tap. Only protocol
# facts are taken from the vendor sources; no vendor code is copied.
#
# The two chips share nothing but the address. The CST328 is a register
# chip (16-bit register addresses); the CST3530 speaks Hynitron's "CST66xx"
# protocol, where every transaction is a 4-byte command word followed by a
# plain read. Only the read and its decoding differ once the chip is known:
# the INT latch, the reset-as-sleep model and the event contract are shared.
#
# CST328, checked on a V1.1 board with tools/tdeck_pro_touch_probe.py
# (2026-10-10):
#
#   - coordinates arrive in the panel's own portrait orientation, 0..239 by
#     0..319, matching the framebuffer with no swap or flip; jitter is 1 px;
#   - status nibble 6 means in contact. After lift-off the chip keeps
#     reporting count 1, status 0xB, with the LAST position for about a
#     second -- so the count byte alone never means "touching", and a tap
#     shorter than one poll still leaves its position readable;
#   - INT gives one falling edge per contact report (~65/s), nothing for the
#     lifted reports, nothing at rest. DOWN carries the tick of the first
#     edge and a touch read only after it ended carries the last one as its
#     UP, so event times are when things happened, not when they were read;
#   - the chip's own sleep command takes it off the bus and silences INT, so
#     "off" is simply the reset line held low;
#   - the register map is the Waveshare / SensorLib one, except that the chip
#     type 0xCACA sits at 0xD1FE on this board rather than 0xD204.
#
# CST3530 detection, CONFIRMED on a V1.1 unit (SDA 13, SCL 14, RST 38,
# INT 12): reset low 20 ms, 50 ms settle, then D0 00 04 00 twice 1 ms
# apart, D0 00 00 00, D0 00 0C 00, D0 00 01 00, and only then D0 03 00 00
# followed by a separate 50-byte read. That returned chip type 0xCACA220E
# (0xCA 0xCA at [2..3]) and a 240x320 panel. The upstream commit sent
# D0 03 00 00 first, got no 0xCACA from this same unit, fell through to the
# CST328 register read -- which a CST3530 ACKs -- and drove it as a CST328
# (the CST328 debug signature on that unit reads 0x0000, dimensions 0).
# So detection sends the wake and mode words first, every time.
#
# CST3530 reports, from LilyGO's touch_hyn_core example, Hynitron's
# hyn_driver and SensorLib's TouchDrvCST3530 (NOT yet checked on hardware;
# see tools/tdeck_pro_touch_probe.py, phases 1, 2, 3, 5 and 8):
#
#   - D0 07 00 00 then 9 bytes: checksum (LE, 0x55 + the record bytes),
#     type 0xFF, key count | finger count nibbles, then one 5-byte record
#     per key then finger; records past the first come with a bare read.
#     Every read ends with D0 00 02 AB. A record's event nibble is 1 press,
#     2 hold, 0 lifted;
#   - x = rec[0] | (rec[3] & 0x0F) << 8, y = rec[1] | (rec[3] & 0xF0) << 4,
#     assumed to be framebuffer portrait like the CST328 (the info block's
#     240x320 agrees; the orientation itself is unchecked) and clamped;
#   - the vendor driver reads only on INT, and the lift is a report of its
#     own, so here too a CST3530 is read on INT. A finger known to be down
#     is also re-read every _STALE_MS without an edge, so a lost lift edge
#     cannot leave a DOWN stuck;
#   - the chip drops off I2C after a while idle ("automatic sleep"). The
#     first write only wakes it and may fail, so a refused read is followed
#     by the wake preamble and the mode words, then read again. A chip that
#     still does not answer is put back in reset and found again on the
#     next pass;
#   - its sleep command is only left via the reset pin, so "off" is the
#     reset line held low here too.
#
# Both chips boot for the first tens of ms after reset (the CST328's
# bootloader even listens on 0x1A then), and every vendor sequence waits
# 50 ms before the first command. Nothing goes on the bus before that.

import time
from micropython import const
from machine import Pin

CST328_ADDR = const(0x1A)

CHIP_CST328 = "cst328"
CHIP_CST3530 = "cst3530"

# CST328
_REG_POINTS = const(0xD000)      # 0xD000..0xD004: point 0; 0xD005: finger count
_REG_COUNT = const(0xD005)       # low nibble = fingers (used by wake() probe)
_CLEAR = b"\xD0\x00\xAB"         # 0xD000 <- 0xAB: acknowledge the report
_REPORT_LEN = const(6)           # point 0 (5 B) + count byte (1 B) in one I2C read
_ST_CONTACT = const(6)

# CST3530
_PREAMBLE = b"\xD0\x00\x04\x00"  # "disable LP scan": wakes a dozing chip; sent twice
_MODE_WORDS = (b"\xD0\x00\x00\x00",   # normal mode (not factory)
               b"\xD0\x00\x0C\x00",   # coordinate reports (not gestures)
               b"\xD0\x00\x01\x00")   # normal reports (not debug)
_INFO = b"\xD0\x03\x00\x00"      # info block follows on a plain read
_INFO_LEN = const(50)            # what the vendor reads, and what was confirmed
_REPORT = b"\xD0\x07\x00\x00"
_HEAD_LEN = const(9)             # 4-byte header + first record
_END = b"\xD0\x00\x02\xAB"       # end of report: acknowledge, release INT
_REC_LEN = const(5)
_MAX_RECS = const(10)            # keys + fingers; more is a corrupt header
_TYPE_POS = const(0xFF)
_STALE_MS = const(100)           # re-read a held finger this often without an edge
_BAD_MAX = const(3)              # corrupt frames in a row before a reset
_DETECT_MS = const(200)          # after the pulse, before "no 0xCACA" may mean CST328

_JITTER_PX = const(1)            # moves of this much or less are dropped
_RESET_LOW_MS = const(20)
_SETTLE_MS = const(50)           # after the pulse, before the first command
_WAKE_RETRY_MS = const(50)       # between "does it answer yet" reads after a pulse
_WAKE_TRIES = const(40)          # ~2 s, then give up until the screen next wakes

MAX_X = const(239)
MAX_Y = const(319)

DOWN = const(1)
MOVE = const(2)
UP = const(3)


class CST328:
    """Call poll() on every keyboard pass; it is free unless a finger is
    down or INT fired since the last call. Despite the name it drives the
    CST3530 too; which one answered is in .chip after the first wake."""

    def __init__(self, i2c, int_gpio, rst_gpio, addr=CST328_ADDR):
        self._i2c = i2c
        self._addr = addr
        self._rst = Pin(rst_gpio, Pin.OUT, value=1)
        self._int = Pin(int_gpio, Pin.IN, Pin.PULL_UP)
        self._latched = 0            # set by the IRQ, cleared by poll()
        self._edge0 = 0              # tick of the first INT edge since the last poll
        self._edge1 = 0              # tick of the latest one
        self._nedges = 0             # edges since the last poll
        self._down = False           # a finger is known to be in contact
        self._x = 0
        self._y = 0
        self.asleep = False          # reset held low
        self.ready = False           # answered on I2C since the last wake()
        self.gave_up = False         # never answered after a pulse; retried at the next wake
        self.chip = None             # CHIP_CST328 / CHIP_CST3530 once it has answered
        self.info = None             # CST3530: (res_x, res_y, firmware) from the info block
        self._tries = 0
        self._tried_at = 0
        # Tick the reset line last went high. Constructing the pin above drove
        # it high, and after a soft reset (the pad left low by sleep()) that is
        # the chip leaving reset, so a wake() without a pulse of its own still
        # gets the settle time and the detect window.
        self._pulsed_at = time.ticks_ms()
        self._read_at = 0            # tick of the last CST3530 report read
        self._bad = 0                # CST3530 corrupt frames in a row
        self._rec = 0                # CST3530: offset of the first finger record
        self._buf = bytearray(_REPORT_LEN)
        self._rbuf = bytearray(4 + _MAX_RECS * _REC_LEN)
        self._rhead = memoryview(self._rbuf)[:_HEAD_LEN]
        self._int.irq(trigger=Pin.IRQ_FALLING, handler=self._on_int)

    def _on_int(self, pin):
        # Small-int stores only, nothing allocates. The ticks matter: the key
        # loop does not run while the e-ink panel refreshes (~700 ms), and a
        # touch made in that window is read long after it happened. INT
        # fires once per contact report, so the first edge is the finger
        # going down and the latest one is, to ~15 ms, the finger leaving.
        t = time.ticks_ms()
        if not self._latched:
            self._edge0 = t
            self._nedges = 0
        self._edge1 = t
        self._nedges += 1
        self._latched = 1

    def touching(self):
        return self._down

    def sleep(self):
        """Hold the chip in reset: no draw, no reports, no INT. The board
        does this whenever the screen is dark, which also covers light
        sleep (touch does not wake the deck; the keyboard does)."""
        self._rst.value(0)
        self.asleep = True
        self.ready = False
        self.gave_up = False
        self._tries = 0
        self._down = False
        self._latched = 0
        self._nedges = 0
        self._bad = 0

    def service(self, screen_on):
        """The one call the board makes on each keyboard pass: keep the chip's
        reset in step with the screen, then return poll()'s events.

        Whether the chip exists is decided here, by wake() retries, and not
        by a scan at boot: the reset pad can still be low then (it stays
        driven across a soft reset, and V1.0 wires it to a strapping pin
        with a pull-down), which would hide a chip that is perfectly fine.
        A chip that never answers costs ~40 tries and is tried again the
        next time the screen comes on."""
        if not screen_on:
            if self.asleep:
                return []
            evs = []
            if self._down:
                # The screen went dark under a held finger: close the stroke
                # so nothing above is left holding a DOWN.
                evs.append((UP, self._x, self._y, time.ticks_ms()))
            self.sleep()
            return evs
        if not self.ready:
            if self.gave_up:
                return []
            now = time.ticks_ms()
            if self._tries and time.ticks_diff(now, self._tried_at) < _WAKE_RETRY_MS:
                return []
            self._tried_at = now
            if not self.wake():
                self._tries += 1
                if self._tries >= _WAKE_TRIES:
                    self.gave_up = True
                return []
            self._tries = 0
        return self.poll()

    def wake(self):
        """Release reset (once) and report whether the chip answers yet.

        The chip needs ~200 ms after the pulse and must not be spoken to in
        its first 50. This never waits for it: the first call pulses, every
        call after the settle time probes, and the caller keeps calling on
        its own cadence until True. The first answer also says which chip
        this is. Returns True once ready."""
        if self.asleep:
            self._rst.value(0)
            time.sleep_ms(_RESET_LOW_MS)
            self._rst.value(1)
            self._pulsed_at = time.ticks_ms()
            self.asleep = False
            self._latched = 0
        if self.ready:
            return True
        since = time.ticks_diff(time.ticks_ms(), self._pulsed_at)
        if since < _SETTLE_MS:
            return False
        try:
            if not self._identify(since):
                return False
        except OSError:
            return False
        self.ready = True
        self._latched = 0
        self._nedges = 0
        self._down = False
        self._bad = 0
        return True

    def _identify(self, since):
        """True once the chip answered and is known; False while it answers
        but cannot be told apart yet; OSError while nothing answers.

        A chip found once is the same chip at every later wake. A known
        CST328 gets the device-verified check and none of the CST3530 words;
        a known CST3530 must show its info block again. An unknown chip gets
        the CST3530 sequence in the confirmed order -- wake preamble, mode
        words, then the info request -- and only a chip that answers without
        the 0xCACA mark once _DETECT_MS have passed (the CST328 itself needs
        ~200 ms to boot) is taken for a CST328. That last step is inference,
        not identification: a CST3530 ACKs the CST328 register read too.

        A CST328 may also refuse the 4-byte CST3530 words outright. Inside
        the window that OSError stands (retried: the chip may still be
        booting); after it, an unknown chip goes on to the CST328 register
        read, which raises in turn if nothing is there. A known CST3530
        never falls back."""
        i2c = self._i2c
        if self.chip == CHIP_CST328:
            i2c.readfrom_mem(self._addr, _REG_COUNT, 1, addrsize=16)
            return True
        try:
            self._enter_normal()
            i2c.writeto(self._addr, _INFO)
            info = i2c.readfrom(self._addr, _INFO_LEN)
        except OSError:
            if self.chip == CHIP_CST3530 or since < _DETECT_MS:
                raise
            info = None
        if info is not None and info[2] == 0xCA and info[3] == 0xCA:
            self.info = (info[28] | (info[29] << 8),
                         info[30] | (info[31] << 8),
                         info[32] | (info[33] << 8) | (info[34] << 16) | (info[35] << 24))
            self.chip = CHIP_CST3530
            return True
        if self.chip == CHIP_CST3530:
            return False
        if since < _DETECT_MS:
            return False
        i2c.readfrom_mem(self._addr, _REG_COUNT, 1, addrsize=16)
        self.info = None
        self.chip = CHIP_CST328
        return True

    def _enter_normal(self):
        """The vendor's CST3530 wake-and-configure sequence. The first write
        to a dozing chip only wakes it and may be refused; the rest must
        get through, so their OSError propagates."""
        i2c = self._i2c
        try:
            i2c.writeto(self._addr, _PREAMBLE)
        except OSError:
            pass
        time.sleep_ms(1)
        i2c.writeto(self._addr, _PREAMBLE)
        for w in _MODE_WORDS:
            i2c.writeto(self._addr, w)

    def _read_328(self):
        """Finger count, report in self._buf; OSError when not answering.

        Reads point 0 + the count byte (0xD000..0xD005, 6 bytes) in one I2C
        transaction into a pre-allocated buffer instead of reading count
        (0xD005) and then all 5 fingers (27 bytes): cuts I2C time from ~5 ms
        to ~2 ms per poll with zero heap allocations."""
        buf = self._buf
        fn = getattr(self._i2c, "readfrom_mem_into", None)
        if fn is not None:
            fn(self._addr, _REG_POINTS, buf, addrsize=16)
        else:
            buf[:] = self._i2c.readfrom_mem(self._addr, _REG_POINTS, _REPORT_LEN, addrsize=16)
        self._i2c.writeto(self._addr, _CLEAR)
        return buf[5] & 0x0F

    def _rd_into(self, mv):
        fn = getattr(self._i2c, "readfrom_into", None)
        if fn is not None:
            fn(self._addr, mv)
        else:
            mv[:] = self._i2c.readfrom(self._addr, len(mv))

    def _read_3530(self):
        """Finger count with the first finger record at self._rbuf[self._rec],
        0 for no finger, or -1 for a frame that failed its checks (type,
        record count, checksum). The report is acknowledged whatever it
        said; an unacknowledged one holds INT. Common case: two writes, one
        9-byte read into a preallocated buffer, no allocation."""
        i2c = self._i2c
        buf = self._rbuf
        self._read_at = time.ticks_ms()
        i2c.writeto(self._addr, _REPORT)
        self._rd_into(self._rhead)
        keys = buf[3] >> 4
        fingers = buf[3] & 0x0F
        n = keys + fingers
        ok = buf[2] == _TYPE_POS and n <= _MAX_RECS
        if ok and n > 1:
            self._rd_into(memoryview(buf)[_HEAD_LEN:_HEAD_LEN + (n - 1) * _REC_LEN])
        i2c.writeto(self._addr, _END)
        if not ok:
            return -1
        cs = 0x55
        for i in range(4, 4 + n * _REC_LEN):
            cs += buf[i]
        if (cs & 0xFFFF) != (buf[0] | (buf[1] << 8)):
            return -1
        self._rec = 4 + keys * _REC_LEN      # key records come first
        return fingers

    def _read(self):
        """One report, with the CST3530's doze recovery: a refused read is
        followed by the wake preamble and tried once more."""
        if self.chip != CHIP_CST3530:
            return self._read_328()
        try:
            return self._read_3530()
        except OSError:
            self._enter_normal()
            return self._read_3530()

    def _lost(self):
        """The chip stopped answering or keeps sending garbage. A stroke in
        progress is closed rather than abandoned: every DOWN gets its UP.
        A CST3530 goes back into reset, and the next service() pass pulses
        it and finds it again; the CST328 path (device-verified, the bus is
        shared and has no lock) is left alone as before."""
        evs = []
        if self._down:
            self._down = False
            evs.append((UP, self._x, self._y, time.ticks_ms()))
        if self.chip == CHIP_CST3530:
            self.sleep()
        return evs

    def poll(self):
        """Events since the last call: [(kind, x, y, t_ms), ...].

        Reads the chip only when INT fired since the last call or a finger is
        known to be down, so an idle deck puts nothing on the bus; a held
        finger on a CST3530 without fresh edges is re-read every _STALE_MS
        rather than every pass. The latch is cleared BEFORE the read: an
        edge that lands during the read sets it again and the next pass
        reads once more.

        In contact is CST328 status 6 or a CST3530 event nibble other than
        0. Anything else (0xB after lift-off; event 0; 0 rarely) is not, but
        the report still carries the last contact position, which is how a
        tap shorter than one poll still gets a DOWN and an UP."""
        if not self.ready:
            return []
        if not self._latched:
            if not self._down:
                return []
            if self.chip == CHIP_CST3530 and \
                    time.ticks_diff(time.ticks_ms(), self._read_at) < _STALE_MS:
                return []
        t_down = self._edge0         # only used when a stroke starts here,
        t_last = self._edge1         # which always means the latch was set
        n_edges = self._nedges if self._latched else 0   # 0: a watchdog read
        self._latched = 0
        try:
            n = self._read()
        except OSError:
            return self._lost()
        if n < 0:
            self._bad += 1
            if self._bad >= _BAD_MAX:
                return self._lost()
            if n_edges:
                # Read it again next pass, keeping the edge times.
                self._nedges = n_edges + (self._nedges if self._latched else 0)
                self._edge0 = t_down
                self._latched = 1
            return []
        self._bad = 0
        t = time.ticks_ms()
        contact = False
        have_point = False
        x = y = 0
        if n:
            have_point = True
            if self.chip == CHIP_CST3530:
                b = self._rbuf
                o = self._rec
                contact = (b[o + 4] >> 4) != 0
                x = b[o] | ((b[o + 3] & 0x0F) << 8)
                y = b[o + 1] | ((b[o + 3] & 0xF0) << 4)
            else:
                b = self._buf
                contact = (b[0] & 0x0F) == _ST_CONTACT
                x = (b[1] << 4) | (b[3] >> 4)
                y = (b[2] << 4) | (b[3] & 0x0F)
            if x > MAX_X:
                x = MAX_X
            if y > MAX_Y:
                y = MAX_Y
        evs = []
        if contact:
            if not self._down:
                self._down = True
                self._x, self._y = x, y
                evs.append((DOWN, x, y, t_down))
            elif abs(x - self._x) > _JITTER_PX or abs(y - self._y) > _JITTER_PX:
                self._x, self._y = x, y
                evs.append((MOVE, x, y, t))
        elif self._down:
            # Lift-off (or the chip dropped the finger): UP where we last
            # saw it in contact. The lifted report's own coordinates are a
            # pixel or two off, so they are not used.
            self._down = False
            evs.append((UP, self._x, self._y, t))
        elif have_point and (self.chip != CHIP_CST3530 or n_edges >= 2):
            # INT fired but the contact report was already replaced by the
            # lifted one: a touch that began and ended between two polls.
            # Its last position survives in the report and its times in the
            # edge ticks; the path in between is gone, so a swipe made
            # during a panel refresh arrives as a press at its end point,
            # timestamped before the refresh finished. (More than ~1 s
            # late the report is gone too and the touch is dropped.)
            # A CST3530 lift report raises INT itself, so one edge and a
            # lift report is a repeat of a lift already handled, not a tap:
            # a real one there is at least a press edge and a lift edge.
            evs.append((DOWN, x, y, t_down))
            evs.append((UP, x, y, t_last))
        return evs
