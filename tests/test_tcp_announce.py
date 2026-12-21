# TCP backbone announce contract (tdeck_node.py), host-side, RED-first.
#
# Importing tdeck_node brings up the radio, so -- like test_node_ifac.py --
# the pieces under test are compiled out of the module with ast:
#   * _dial_backbone, initial_announce
#   * every top-level def / async def whose name starts with _tcp_announce
#   * every top-level assignment to a name starting with _tcp_announce or
#     _TCP_ANNOUNCE (state + constants)
# Everything else they touch (uasyncio, urns.transport, urns.interfaces.tcp,
# router, gui, lora helpers) is a fake injected here. No real I/O, no sockets.
#
# Contract (what the implementation has to satisfy):
#   1. _dial_backbone builds a *local subclass* of TCPClientInterface inside
#      itself that overrides _connect (vendor urns code stays untouched).
#      The vendor constructor calls self._connect(); _reconnect() calls
#      self._connect(), which replaces self._socket and sets self.online.
#   2. Once the link is ready -- setup_ifac done, Transport-registered,
#      poll_loop task created, and it is the current _tcp_iface -- the
#      synchronous _tcp_announce_start(iface) runs: on a successful dial and
#      on every successful same-interface reconnect (even when nobody saw it
#      go offline in between). Not before ready, not for a replaced iface.
#   3. _tcp_announce_start sends the first announce immediately (before it
#      returns), then on failure retries asynchronously after 1, 2, 4, 8, 16
#      seconds, then at 30 s intervals for up to 18 more tries (cold stamp).
#   4. An attempt succeeds only if router.announce() returned True AND
#      iface.txb grew. False, an exception, or True with no tx is a failure.
#   5. Before each attempt the announce stamp must be ready:
#      router.delivery_destination._announce_stamps().get_stamp(dest)
#      (dest = router.delivery_destination) returns bytes, or None = defer.
#      A deferred attempt does not call router.announce() and consumes a
#      retry slot like a failure.
#   6. Retries are tied to the iface *and* socket they were started for: a
#      reconnect (new socket), failed reconnect, redial or drop makes the old
#      chain stale -- it never announces again and finishes.
#   7. No boot duplicate: when the TCP announce already went out,
#      initial_announce() does not announce again (still sets
#      _announced_once). Without TCP it announces as before.
#
# Run:  python3 tests/test_tcp_announce.py

import ast
import gc
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

REQUIRED = {"_dial_backbone", "initial_announce"}
RETRY_TIMES = [0, 1, 3, 7, 15, 31] + list(range(61, 572, 30))


def _wanted_name(name):
    return name.startswith("_tcp_announce") or name.startswith("_TCP_ANNOUNCE")


def _load():
    with open(os.path.join(ROOT, "tdeck_node.py")) as f:
        tree = ast.parse(f.read())
    body, names = [], set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in ("_dial_backbone", "initial_announce") or \
                    node.name.startswith("_tcp_announce"):
                body.append(node)
                names.add(node.name)
        elif isinstance(node, ast.Assign):
            tn = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if any(_wanted_name(n) for n in tn):
                body.append(node)
                names.update(tn)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) \
                and _wanted_name(node.target.id):
            body.append(node)
            names.add(node.target.id)
    missing = REQUIRED - names
    assert not missing, \
        "tdeck_node.py lacks %s -- TCP announce contract not implemented" % sorted(missing)
    ns = {}
    exec(compile(ast.Module(body=body, type_ignores=[]), "tdeck_node.py", "exec"), ns)
    return ns


# ---------------------------------------------------------------- uasyncio

class CancelledError(BaseException):
    pass


class _Sleep:
    def __init__(self, delay):
        self.delay = delay

    def __await__(self):
        yield self


class Task:
    def __init__(self, loop, coro, wake, seq):
        self.loop, self.coro, self.wake, self.seq = loop, coro, wake, seq
        self._done = False
        self.cancelled = False
        self.error = None

    def done(self):
        return self._done

    def cancel(self):
        if self._done:
            return False
        self.cancelled = True
        if self.loop.running is self:
            return True                  # closed by the loop at its next yield
        self._done = True
        try:
            self.coro.close()
        except BaseException:
            pass
        return True


class Loop:
    """Deterministic virtual-time scheduler: tasks queue on create_task and
    only run inside advance(); ties run FIFO."""

    def __init__(self):
        self.now = 0.0
        self.tasks = []
        self.seq = 0
        self.running = None
        self.errors = []

    def create_task(self, coro):
        self.seq += 1
        t = Task(self, coro, self.now, self.seq)
        self.tasks.append(t)
        return t

    def _step(self, t):
        self.running = t
        try:
            y = t.coro.send(None)
        except StopIteration:
            t._done = True
        except BaseException as e:      # noqa: B036 -- record, don't hide
            t._done = True
            t.error = e
            self.errors.append(e)
        else:
            if t.cancelled:
                t._done = True
                try:
                    t.coro.close()
                except BaseException:
                    pass
            else:
                t.wake = self.now + (y.delay if isinstance(y, _Sleep) else 0)
                self.seq += 1
                t.seq = self.seq
        finally:
            self.running = None

    def advance(self, dt):
        target = self.now + dt
        steps = 0
        while True:
            due = [t for t in self.tasks if not t._done and t.wake <= target + 1e-9]
            if not due:
                break
            t = min(due, key=lambda t: (t.wake, t.seq))
            if t.wake > self.now:
                self.now = t.wake
            self._step(t)
            steps += 1
            assert steps < 10000, "a task never sleeps"
        self.now = target

    def pending(self):
        return [t for t in self.tasks if not t._done]


def _fake_uasyncio(loop):
    m = types.ModuleType("uasyncio")
    m.create_task = loop.create_task
    m.sleep = lambda s: _Sleep(float(s))
    m.sleep_ms = lambda ms: _Sleep(ms / 1000.0)
    m.CancelledError = CancelledError
    m.current_task = lambda: loop.running
    return m


async def _noop():
    return None


# ------------------------------------------------------------ urns + router

class FakeSocket:
    def __init__(self, n):
        self.n = n

    def __repr__(self):
        return "<sock %d>" % self.n


class Stub:
    def __getattr__(self, name):
        return lambda *a, **k: None


class FakeStamps:
    def __init__(self, router):
        self.router = router

    def request(self, dest):
        self.router.requested = dest

    def get_stamp(self, dest):
        r = self.router
        r.stamp_calls.append((round(r.env.loop.now, 6), dest))
        return r.stamp_script.pop(0) if r.stamp_script else r.stamp_default


class FakeDest:
    def __init__(self, router):
        self._router = router

    def _announce_stamps(self):
        return FakeStamps(self._router)


class FakeRouter:
    """announce() modes: ok (True + tx), false, notx (True, no tx), raise."""

    def __init__(self, env):
        self.env = env
        self.script = []
        self.default = "ok"
        self.calls = []
        self.stamp_script = []
        self.stamp_default = b"\x01" * 32
        self.stamp_calls = []
        self.requested = None
        self.delivery_destination = FakeDest(self)

    def announce(self):
        env = self.env
        iface = env.ns.get("_tcp_iface")
        self.calls.append({
            "t": round(env.loop.now, 6),
            "iface": iface,
            "socket": getattr(iface, "_socket", None),
            "ifac": getattr(iface, "ifac_ready", False),
            "registered": iface is not None and iface in env.Transport.interfaces,
            "polling": getattr(iface, "poll_started", False)
                       and env.ns.get("_tcp_task") is not None,
        })
        mode = self.script.pop(0) if self.script else self.default
        if mode == "raise":
            raise OSError("send failed")
        if mode == "false":
            return False
        if mode == "notx":
            return True
        if iface is not None and iface.online and iface._socket is not None:
            iface.txb += 64
        return True

    def times(self):
        return [c["t"] for c in self.calls]


class Env:
    def __init__(self):
        self.ns = _load()
        self.loop = Loop()
        self.connect_ok = True
        self.connect_raise = False
        self.connects = 0
        self.lora_starts = 0
        self.lora_stops = 0
        env = self

        class Transport:
            interfaces = []

            @staticmethod
            def register_interface(iface):
                Transport.interfaces.append(iface)

            @staticmethod
            def deregister_interface(iface):
                if iface in Transport.interfaces:
                    Transport.interfaces.remove(iface)

        class TCPClientInterface:
            def __init__(self, config):
                self.config = dict(config)
                self.online = False
                self._socket = None
                self.txb = 0
                self.rxb = 0
                self.ifac_ready = False
                self.ifac_signing_key = None
                self.poll_started = False
                if env.connect_raise:
                    raise OSError("connection refused")
                self._connect()

            def _connect(self):
                env.connects += 1
                if env.connect_ok:
                    self._socket = FakeSocket(env.connects)
                    self.online = True
                else:
                    self._socket = None
                    self.online = False
                return self.online

            def _reconnect(self):
                self._connect()
                return self.online

            def setup_ifac(self, config):
                self.ifac_ready = True

            def poll_loop(self):
                self.poll_started = True
                return _noop()

        self.Transport = Transport
        self.TCP = TCPClientInterface

        urns = types.ModuleType("urns")
        transport = types.ModuleType("urns.transport")
        transport.Transport = Transport
        interfaces = types.ModuleType("urns.interfaces")
        tcp = types.ModuleType("urns.interfaces.tcp")
        tcp.TCPClientInterface = TCPClientInterface
        urns.transport, urns.interfaces, interfaces.tcp = transport, interfaces, tcp
        sys.modules.update({
            "uasyncio": _fake_uasyncio(self.loop),
            "urns": urns, "urns.transport": transport,
            "urns.interfaces": interfaces, "urns.interfaces.tcp": tcp,
        })

        def _drop_link(lora=True):
            old = env.ns.get("_tcp_iface")
            Transport.deregister_interface(old)
            env.ns["_tcp_iface"] = None     # old stays online: staleness by identity

        def _start_lora():
            env.lora_starts += 1

        def _stop_lora():
            env.lora_stops += 1

        async def _ntp_sync():
            return None

        self.router = FakeRouter(self)
        self.ns.update({
            "DEBUG": 0, "NODE_NAME": "test", "gc": gc,
            "TCP_CONFIG": {"type": "TCPClientInterface"},
            "_tcp_iface": None, "_tcp_task": None,
            "_announced_once": False, "_announce_count": 0,
            "_ifac_overlay": lambda cfg, ifac: None,
            "_drop_link": _drop_link, "_start_lora": _start_lora,
            "_stop_lora": _stop_lora, "_ntp_sync": _ntp_sync,
            "gui": Stub(), "nomad_browser": Stub(), "rnsh_client": Stub(),
            "rrc_client": Stub(), "_lxmf_to_peer": {},
            "router": self.router,
        })

    def dial(self, host="backbone.example", port=4242):
        return self.ns["_dial_backbone"](host, port, None)

    def iface(self):
        return self.ns["_tcp_iface"]

    def check(self):
        self.loop.advance(0)
        assert not self.loop.errors, "task raised: %r" % self.loop.errors


# ------------------------------------------------------------------- tests

def test_cold_stamp_ready_after_several_minutes():
    e = Env()
    e.router.stamp_default = None
    assert e.dial()
    e.loop.create_task(e.ns["initial_announce"]())
    e.loop.advance(180)
    assert not e.router.calls
    e.router.stamp_default = b"s" * 14
    e.loop.advance(1000)
    assert e.router.times() == [181]
    assert e.ns["_announce_count"] == 1
    assert not e.loop.pending()
    e.check()


def test_dial_announces_once_immediately_when_ready():
    e = Env()
    assert e.dial() is True
    iface = e.iface()
    # synchronous: no loop step has run yet
    assert len(e.router.calls) == 1, e.router.calls
    c = e.router.calls[0]
    assert c["iface"] is iface and c["socket"] is iface._socket
    assert c["ifac"] and c["registered"] and c["polling"], c
    assert iface.txb > 0
    assert e.router.stamp_calls and e.router.stamp_calls[0][1] is e.router.delivery_destination
    e.loop.advance(100)
    assert len(e.router.calls) == 1        # success: no retries, no constructor dup
    assert not e.loop.pending()
    e.check()


def test_dial_uses_local_subclass_overriding_connect():
    e = Env()
    assert e.dial() is True
    iface = e.iface()
    assert isinstance(iface, e.TCP) and type(iface) is not e.TCP
    assert "_connect" in type(iface).__dict__
    e.check()


def test_failed_dial_offline_does_not_announce():
    e = Env()
    e.connect_ok = False
    assert e.dial() is False
    e.loop.advance(100)
    assert e.router.calls == [] and e.router.stamp_calls == []
    assert e.iface() is None and e.lora_starts == 1
    assert not e.loop.pending()
    e.check()


def test_failed_dial_exception_does_not_announce():
    e = Env()
    e.connect_raise = True
    assert e.dial() is False
    e.loop.advance(100)
    assert e.router.calls == [] and e.router.stamp_calls == []
    e.check()


def test_reconnect_announces_even_if_offline_was_missed():
    e = Env()
    e.dial()
    iface = e.iface()
    old_sock = iface._socket
    e.loop.advance(5)
    assert iface.online                     # never observed offline
    iface._reconnect()
    assert iface._socket is not old_sock
    assert len(e.router.calls) == 2, e.router.times()
    assert e.router.calls[1]["socket"] is iface._socket
    assert e.router.calls[1]["t"] == 5
    e.loop.advance(100)
    assert len(e.router.calls) == 2
    e.check()


def test_reconnect_after_seen_offline_announces():
    e = Env()
    e.dial()
    iface = e.iface()
    iface.online = False
    iface._reconnect()
    assert len(e.router.calls) == 2
    e.check()


def test_failed_reconnect_no_announce_then_success_announces():
    e = Env()
    e.dial()
    iface = e.iface()
    e.connect_ok = False
    iface._reconnect()
    e.loop.advance(100)
    assert len(e.router.calls) == 1
    e.connect_ok = True
    iface._reconnect()
    assert len(e.router.calls) == 2
    e.check()


def test_failed_reconnect_cancels_pending_retry():
    e = Env()
    e.router.default = "false"
    e.dial()
    e.loop.advance(0.5)
    e.connect_ok = False
    e.iface()._reconnect()                  # socket gone: chain is stale
    e.loop.advance(100)
    assert e.router.times() == [0], e.router.times()
    assert not e.loop.pending()
    e.check()


def test_retry_backoff_on_false_then_exhausts():
    e = Env()
    e.router.default = "false"
    e.dial()
    assert e.router.times() == [0]
    e.loop.advance(1000)
    assert e.router.times() == RETRY_TIMES, e.router.times()
    assert e.iface().txb == 0
    assert not e.loop.pending()
    e.check()


def test_retry_on_exception_then_success():
    e = Env()
    e.router.script = ["raise"]
    assert e.dial() is True
    e.loop.advance(100)
    assert e.router.times() == [0, 1], e.router.times()
    assert e.iface().txb > 0
    e.check()


def test_true_without_tx_is_a_failure():
    e = Env()
    e.router.script = ["notx", "notx"]
    e.dial()
    e.loop.advance(100)
    assert e.router.times() == [0, 1, 3], e.router.times()
    e.check()


def test_success_stops_retries():
    e = Env()
    e.router.script = ["false", "false"]
    e.dial()
    e.loop.advance(1000)
    assert e.router.times() == [0, 1, 3], e.router.times()
    assert not e.loop.pending()
    e.check()


def test_fast_reconnect_restarts_backoff_and_cancels_stale_chain():
    e = Env()
    e.router.default = "false"
    e.dial()
    iface = e.iface()
    e.loop.advance(0.5)
    iface._reconnect()
    new_sock = iface._socket
    e.loop.advance(1000)
    assert e.router.times() == [0] + [0.5 + t for t in RETRY_TIMES], e.router.times()
    assert all(c["socket"] is new_sock for c in e.router.calls[1:])
    assert not e.loop.pending()
    e.check()


def test_redial_cancels_stale_retries_of_old_iface():
    e = Env()
    e.router.script = ["false"]
    e.dial()
    a = e.iface()
    e.loop.advance(0.5)
    e.dial("other.example")
    b = e.iface()
    assert b is not a and len(e.router.calls) == 2
    assert e.router.calls[1]["iface"] is b
    e.loop.advance(1000)
    assert len(e.router.calls) == 2, e.router.times()
    assert not e.loop.pending()
    e.check()


def test_drop_cancels_pending_retries():
    e = Env()
    e.router.default = "false"
    e.dial()
    e.ns["_drop_link"](lora=False)
    e.loop.advance(1000)
    assert e.router.times() == [0]
    assert not e.loop.pending()
    e.check()


def test_reconnect_of_replaced_iface_does_not_announce():
    e = Env()
    e.dial()
    a = e.iface()
    e.dial("other.example")
    assert len(e.router.calls) == 2
    a._reconnect()
    e.loop.advance(100)
    assert len(e.router.calls) == 2
    e.check()


def test_missing_stamp_defers_then_announces_when_ready():
    e = Env()
    e.router.stamp_script = [None, None]
    assert e.dial() is True
    assert e.router.requested is e.router.delivery_destination
    assert e.router.calls == []             # deferred, not sent without a stamp
    e.loop.advance(1000)
    assert [t for t, _ in e.router.stamp_calls] == [0, 1, 3]
    assert e.router.times() == [3], e.router.times()
    assert e.iface().txb > 0
    assert not e.loop.pending()
    e.check()


def test_missing_stamp_exhausts_without_announce():
    e = Env()
    e.router.stamp_default = None
    e.dial()
    e.loop.advance(1000)
    assert e.router.calls == []
    assert [t for t, _ in e.router.stamp_calls] == RETRY_TIMES, e.router.stamp_calls
    assert not e.loop.pending()
    e.check()


def test_no_boot_duplicate_after_tcp_announce():
    e = Env()
    e.dial()
    e.loop.create_task(e.ns["initial_announce"]())
    e.loop.advance(5)
    assert len(e.router.calls) == 1, e.router.times()
    assert e.ns["_announced_once"] is True
    e.check()


def test_initial_announce_without_tcp_still_announces():
    e = Env()
    e.loop.create_task(e.ns["initial_announce"]())
    e.loop.advance(5)
    assert len(e.router.calls) == 1
    assert e.ns["_announced_once"] is True and e.ns["_announce_count"] == 1
    e.check()


def _run():
    import traceback
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("PASS  " + name)
        except Exception as e:
            failed += 1
            print("FAIL  " + name + "  ->  " + repr(e))
            traceback.print_exc()
    print("\n%d/%d passed" % (len(tests) - failed, len(tests)))
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run() else 0)
