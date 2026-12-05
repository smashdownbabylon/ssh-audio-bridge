#!/usr/bin/env python3
"""ssh-audio-bridge: macOS menu-bar app.

Owns the Mac end of the bridge (input device, e.g. BlackHole 2ch -> bridge/sender.py
-> SSH -> bridge/remote.sh on the receiver) and, if a switch command is configured,
shows and controls the receiving side's on/off switch.

Menu-bar title (APP = app_title from the config):
  ● APP   sender running and the receiver reports it is playing
  ◐ APP   sender running (switch off, or playing state unknown)
  ○ APP   sender stopped
  ⚠ APP   receiver unreachable, or SSH needs attention (host key / login)
  ⇄ APP   switching

Usage
-----
    bridge_tray.py                  # menu-bar app (what the LaunchAgent runs)
    bridge_tray.py --check-config   # validate the config, print the commands, exit
    bridge_tray.py --no-gui         # headless: run and supervise the sender only
    bridge_tray.py --status         # print state as JSON, exit
    bridge_tray.py --start|--stop   # one-shot control of this install's sender

Options (any mode):
    --config PATH    config file (default: see bridge/config.py lookup order).
                     mac/install.sh bakes the validated path into the launcher.
    --instance ID    names this install (default "default"; the installer passes the
                     LaunchAgent label). The sender is tracked in
                     <log_dir>/sender-<ID>-<hash>.pid and identified by its exact
                     command line, so one install never stops another's sender.

Config: see bridge/config.py and mac/config.example.json.
"""
import argparse, atexit, hashlib, json, os, queue, shlex, signal, socket, subprocess, sys
import threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
sys.path.insert(0, PROJ)
from bridge import config as C          # noqa: E402
from bridge import __version__          # noqa: E402

VENV_PY = os.path.join(PROJ, ".venv", "bin", "python")
SENDER = os.path.join(PROJ, "bridge", "sender.py")
EXIT_HOSTKEY, EXIT_AUTH = 3, 4


class Paths:
    def __init__(self, cfg, instance):
        self.dir = os.path.expanduser(cfg["log_dir"])
        self.log = os.path.join(self.dir, "bridge_tray.log")
        self.sender_log = os.path.join(self.dir, "sender.log")
        self.state = os.path.join(self.dir, "state.json")
        # one pidfile per (install location, instance): two clones or two labels
        # sharing a log_dir never read each other's file
        tag = hashlib.sha1(SENDER.encode()).hexdigest()[:8]
        self.pidfile = os.path.join(self.dir, "sender-%s-%s.pid" % (instance, tag))


P = None
INSTANCE = "default"


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg
    if P:
        try:
            os.makedirs(P.dir, exist_ok=True)
            with open(P.log, "a") as f:
                f.write(line + "\n")
        except OSError:
            pass
    print(line, flush=True)


def sender_cmd(cfg):
    py = VENV_PY if os.path.exists(VENV_PY) else sys.executable
    src = (["--source", "device", "--device", str(cfg["device"])] if cfg["source"] == "device"
           else ["--source", "tone"])
    return [py, SENDER] + src + [
            "--sr", str(cfg["sr"]), "--ch", str(cfg["ch"]),
            "--chunk-ms", str(cfg["chunk_ms"]),
            "--transport", "ssh",
            "--ssh", " ".join(shlex.quote(x) for x in C.ssh_argv(cfg, keepalive=True)),
            "--remote", C.remote_command(cfg),
            "--instance", INSTANCE]


def reachable(cfg, timeout=2.0):
    try:
        with socket.create_connection((cfg["remote_host"], cfg["ssh_port"]), timeout=timeout):
            return True
    except OSError:
        return False


def remote_run(argv, timeout=40):
    """Run argv (an ssh command); returns (rc, stdout, stderr)."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    except Exception as e:
        return 1, "", str(e)


SSH_FAILURE_TEXT = {"hostkey": "host key verification failed", "auth": "SSH login failed"}


def remote_status(cfg):
    """Receiver state: None if unreachable; {} if no switch is configured;
    otherwise the switch's JSON status ({"enabled", "playing", "other_running"})."""
    if not reachable(cfg):
        return None
    argv = C.switch_argv(cfg, "status")
    if argv is None:
        return {}
    rc, out, err = remote_run(argv, timeout=8)
    kind = C.classify_ssh_failure(rc, err)
    if kind:
        return {"error": SSH_FAILURE_TEXT[kind]}
    try:
        st = json.loads(out.splitlines()[-1])
        if not isinstance(st, dict):
            raise ValueError("not a JSON object")
        return st
    except Exception:
        return {"error": (err or out)[-200:] or "rc=%d" % rc}


def status_complete(st):
    """True if a switch status carries the contract keys (see docs/INSTALL.md)."""
    return all(k in st for k in ("enabled", "playing", "other_running"))


def _proc_args(pid):
    try:
        r = subprocess.run(["ps", "-p", str(pid), "-o", "args="], capture_output=True,
                           text=True, timeout=3)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def is_own_sender(pid):
    """True only if pid runs THIS install's sender.py with THIS instance id
    (guards against PID reuse and against other installs)."""
    args = _proc_args(pid)
    if not args:
        return False
    padded = " %s " % args
    return (" %s " % SENDER) in padded and (" --instance %s " % INSTANCE) in padded


def read_pidfile():
    try:
        with open(P.pidfile) as f:
            return int(json.load(f)["pid"])
    except Exception:
        return None


def write_pidfile(pid):
    os.makedirs(P.dir, exist_ok=True)
    tmp = P.pidfile + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"pid": pid, "instance": INSTANCE, "sender": SENDER,
                   "started": time.time()}, f)
    os.replace(tmp, P.pidfile)


def clear_pidfile(pid=None):
    if pid is None or read_pidfile() == pid:
        try:
            os.remove(P.pidfile)
        except OSError:
            pass


def own_senders(exclude=None):
    """This install's sender PID from its pidfile, if that process is still ours."""
    pid = read_pidfile()
    if pid is None or pid == exclude or pid == os.getpid():
        return []
    return [pid] if is_own_sender(pid) else []


def stop_pid(pid):
    """SIGTERM the sender and its ssh child (the sender leads its own session)."""
    try:
        if os.getpgid(pid) == pid:
            os.killpg(pid, signal.SIGTERM)
        else:
            os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass


class Manager:
    """Owns the sender subprocess."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.proc = None
        self.fatal = None            # "hostkey" / "auth" once the sender gave up
        self.lock = threading.RLock()

    def is_running(self):
        with self.lock:
            return self.proc is not None and self.proc.poll() is None

    def poll_exit(self):
        """Record why a finished sender stopped. Returns the fatal reason or None."""
        with self.lock:
            if self.proc is not None and self.proc.poll() is not None:
                rc = self.proc.returncode
                clear_pidfile(self.proc.pid)
                self.proc = None
                if rc == EXIT_HOSTKEY:
                    self.fatal = "hostkey"
                elif rc == EXIT_AUTH:
                    self.fatal = "auth"
                log("sender exited rc=%s%s" % (rc, " (%s)" % self.fatal if self.fatal else ""))
            return self.fatal

    def start(self):
        with self.lock:
            if self.is_running():
                return False, "already running (pid=%d)" % self.proc.pid
            self.fatal = None
            stray = own_senders()
            for pid in stray:                 # one sender per install: a second
                stop_pid(pid)                 # one would fight over the receiver
            if stray:
                log("stopped stray sender(s) of this install: %s" % stray)
                time.sleep(1.0)
            cmd = sender_cmd(self.cfg)
            log("starting sender: %s" % " ".join(shlex.quote(c) for c in cmd))
            try:
                os.makedirs(P.dir, exist_ok=True)
                lf = open(P.sender_log, "a")
                self.proc = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT,
                                             stdin=subprocess.DEVNULL, start_new_session=True)
            except Exception as e:
                log("sender start failed: %s" % e)
                return False, str(e)
            write_pidfile(self.proc.pid)
            time.sleep(1.0)
            if self.proc.poll() is not None:
                clear_pidfile(self.proc.pid)
                reason = self.poll_exit()
                return False, "sender exited (%s), see %s" % (reason or "error", P.sender_log)
            log("sender started pid=%d" % self.proc.pid)
            return True, "started pid=%d" % self.proc.pid

    def stop(self):
        with self.lock:
            if not self.is_running():
                self.proc = None
                return False, "not running"
            p = self.proc
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGTERM)   # sender + its ssh
            except Exception:
                p.terminate()
            try:
                p.wait(timeout=4)
            except Exception:
                try:
                    os.killpg(os.getpgid(p.pid), signal.SIGKILL)
                except Exception:
                    pass
            clear_pidfile(p.pid)
            self.proc = None
            log("sender stopped")
            return True, "stopped"


def remote_view(cfg, st, polled, running, fatal):
    """What the menu shows for the receiving side (pure; unit-tested).

    st: remote_status() result (None = unreachable, {} = no switch configured).
    Returns (output line, switch item title or None to leave it, icon)."""
    OUT, BR, OTHER = cfg["output_label"], cfg["bridge_label"], cfg["other_label"]
    if st is None:
        if not polled:
            return "%s: checking…" % OUT, None, "…"
        return ("%s: receiver %s unreachable" % (OUT, cfg["remote_host"]),
                "Switch %s (receiver unreachable)" % OUT, "⚠")
    if "error" in st:
        return "%s: ? (%s)" % (OUT, str(st["error"])[:60]), None, "⚠"
    base = "⚠" if fatal else "◐" if running else "○"
    if not cfg["switch_command"]:
        return "%s: receiver reachable" % OUT, None, base
    if not status_complete(st):
        # The switch does not report the contract keys: say so, never guess
        # ("not running" would be a claim we cannot make).
        return ("%s: state unknown (switch lacks status keys; see INSTALL)" % OUT,
                "Switch %s (state unknown)" % OUT, base)
    on = bool(st.get("enabled"))
    playing = on and bool(st.get("playing")) and running
    if on:
        out = ("%s: ● %s playing" % (OUT, BR) if playing
               else "%s: %s (no stream yet)" % (OUT, BR))
        sw = "Switch %s to %s" % (OUT, OTHER)
    else:
        out = ("%s: %s" % (OUT, OTHER) if st.get("other_running")
               else "%s: %s (not running)" % (OUT, OTHER))
        sw = "Switch %s to %s (stops %s)" % (OUT, BR, OTHER)
    return out, sw, ("⚠" if fatal else "●" if playing else base)


FATAL_TEXT = {"hostkey": "SSH host key verification failed; not retrying. Verify the "
                         "receiver's key (tools/trust-host.sh), then Start sender.",
              "auth": "SSH login failed; not retrying. Check ssh_key and the receiver's "
                      "authorized_keys, then Start sender."}


# ------------------------------- headless --------------------------------------

def run_headless(cfg):
    mgr = Manager(cfg)
    atexit.register(mgr.stop)
    signal.signal(signal.SIGTERM, lambda *_: (mgr.stop(), sys.exit(0)))
    if cfg["auto_start"]:
        log("headless auto_start: %s" % mgr.start()[1])
    try:
        while True:
            time.sleep(5)
            if mgr.poll_exit():
                log(FATAL_TEXT[mgr.fatal])
                sys.exit(EXIT_HOSTKEY if mgr.fatal == "hostkey" else EXIT_AUTH)
            if cfg["auto_start"] and not mgr.is_running():
                log("sender died; restarting: %s" % mgr.start()[1])
    except KeyboardInterrupt:
        pass


# ------------------------------- menu-bar app ----------------------------------

def run_gui(cfg):
    import rumps

    mgr = Manager(cfg)
    atexit.register(mgr.stop)
    T, OUT, BR, OTHER = cfg["app_title"], cfg["output_label"], cfg["bridge_label"], cfg["other_label"]
    has_switch = bool(cfg["switch_command"])

    class BridgeApp(rumps.App):
        def __init__(self):
            super().__init__(T, title="… " + T, quit_button=None)
            self.mgr = mgr
            self.remote = {"state": None, "ts": None}   # filled by the poll thread
            self.busy = None
            self.want_running = cfg["auto_start"]
            self.notes = queue.Queue()
            self.notified_fatal = False
            self._build_menu()
            threading.Thread(target=self._poll, daemon=True).start()
            if self.want_running:
                self._start()
            self.timer = rumps.Timer(self._refresh, 1.0)
            self.timer.start()
            log("tray app %s started (config %s, auto_start=%s)" % (__version__, cfg["_path"], cfg["auto_start"]))

        def _build_menu(self):
            self.status_item = rumps.MenuItem("Sender: …")
            self.out_item = rumps.MenuItem("%s: …" % OUT)
            self.toggle_item = rumps.MenuItem("Stop sender", callback=self._toggle_cb)
            self.switch_item = rumps.MenuItem("Switch %s to %s" % (OUT, BR), callback=self._switch_cb)
            items = [self.status_item, self.out_item, None]
            if has_switch:
                items.append(self.switch_item)
            items += [self.toggle_item, rumps.MenuItem("Restart sender", callback=self._restart_cb), None,
                      rumps.MenuItem("Open app log", callback=lambda _: self._open(P.log)),
                      rumps.MenuItem("Open sender log", callback=lambda _: self._open(P.sender_log)),
                      None, rumps.MenuItem("Quit (stops sender)", callback=self._quit_cb)]
            self.menu = items

        @staticmethod
        def _open(path):
            subprocess.run(["open", "-a", "Console", path])

        def _notify(self, sub, msg, sound=False):
            self.notes.put((sub, msg, sound))

        def _poll(self):
            while True:
                if not self.busy:
                    self.remote = {"state": remote_status(cfg), "ts": time.time()}
                time.sleep(float(cfg["check_interval"]))

        def _start(self):
            self.want_running = True
            self.notified_fatal = False
            ok, msg = self.mgr.start()
            if not ok and not self.mgr.is_running():
                self._notify("Sender start failed", msg, True)

        def _stop(self):
            self.want_running = False
            self.mgr.stop()

        def _toggle_cb(self, _):
            self._stop() if self.mgr.is_running() else self._start()

        def _restart_cb(self, _):
            self.mgr.stop()
            time.sleep(0.5)
            self._start()

        def _switch_cb(self, _):
            if self.busy:
                return
            st = self.remote.get("state") or {}
            to_bridge = not st.get("enabled")
            self.busy = "switching to %s…" % (BR if to_bridge else OTHER)

            def work():
                rc, out, err = remote_run(C.switch_argv(cfg, "on" if to_bridge else "off"))
                kind = C.classify_ssh_failure(rc, err)
                text = SSH_FAILURE_TEXT[kind] if kind else (out or err)
                last = text.splitlines()[-1] if text else ""
                log("switch %s -> rc=%d %s" % ("on" if to_bridge else "off", rc, last))
                self.remote = {"state": remote_status(cfg), "ts": time.time()}
                self.busy = None
                if rc == 0:
                    self._notify("%s → %s" % (OUT, BR if to_bridge else OTHER), "done")
                else:
                    self._notify("Switch problem (rc=%d)" % rc, last or "see log", True)
            if to_bridge and not self.mgr.is_running():
                self._start()
            threading.Thread(target=work, daemon=True).start()

        def _quit_cb(self, _):
            self.timer.stop()
            self.mgr.stop()
            log("tray quit by user")
            rumps.quit_application()

        def _refresh(self, _=None):
            while not self.notes.empty():
                sub, msg, sound = self.notes.get()
                try:
                    rumps.notification(T, sub, str(msg)[:256], sound=sound)
                except Exception:
                    pass
            fatal = self.mgr.poll_exit()
            if fatal:
                self.want_running = False      # needs a person: never auto-restart
                if not self.notified_fatal:
                    self.notified_fatal = True
                    self._notify("Sender stopped", FATAL_TEXT[fatal], True)
            if self.want_running and not self.mgr.is_running() and not self.busy:
                log("sender not running; restarting")
                self._start()

            running = self.mgr.is_running()
            st = self.remote.get("state")
            if fatal:
                self.status_item.title = "Sender: ⚠ stopped: " + ("host key verification failed"
                                                                   if fatal == "hostkey" else "SSH login failed")
            else:
                self.status_item.title = ("Sender: ● streaming %s → %s (pid %d)"
                                          % (cfg["device"], cfg["remote_host"], self.mgr.proc.pid)
                                          if running else "Sender: ○ stopped")
            self.toggle_item.title = "Stop sender" if running else "Start sender"

            if self.busy:
                self.out_item.title = "%s: %s" % (OUT, self.busy)
                self.switch_item.title = self.busy
                self.switch_item.set_callback(None)
                self.title = "⇄ " + T
                return
            self.switch_item.set_callback(self._switch_cb)
            out, sw, icon = remote_view(cfg, st, bool(self.remote["ts"]), running, fatal)
            self.out_item.title = out
            if sw is not None:
                self.switch_item.title = sw
            self.title = icon + " " + T
            try:
                with open(P.state, "w") as f:
                    json.dump({"version": __version__, "sender_running": running,
                               "sender_pid": self.mgr.proc.pid if running else None,
                               "sender_fatal": fatal, "remote": st, "ts": time.time()}, f, indent=1)
            except OSError:
                pass

    def _on_term(*_):
        mgr.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _on_term)
    try:                      # menu-bar only: no Dock icon for the python process
        from AppKit import NSApplication
        NSApplication.sharedApplication().setActivationPolicy_(1)  # Accessory
    except Exception:
        pass
    BridgeApp().run()


def parse_args(argv):
    ap = argparse.ArgumentParser(description="ssh-audio-bridge menu-bar app")
    ap.add_argument("--config", default=None, help="config file path")
    ap.add_argument("--instance", default="default", help="install identifier")
    mode = ap.add_mutually_exclusive_group()
    for m in ("check-config", "status", "no-gui", "start", "stop"):
        mode.add_argument("--" + m, action="store_true")
    a = ap.parse_args(argv)
    if not C.INSTANCE_RE.match(a.instance):
        ap.error("--instance may contain only letters, digits, '.', '_' and '-'")
    return a


def main():
    global P, INSTANCE
    a = parse_args(sys.argv[1:])
    INSTANCE = a.instance
    try:
        cfg = C.load(a.config)
    except C.ConfigError as e:
        print("ssh-audio-bridge: config error: %s" % e, file=sys.stderr)
        sys.exit(78)                                  # EX_CONFIG
    P = Paths(cfg, INSTANCE)
    if a.check_config:
        print(json.dumps({"version": __version__, "config_file": cfg["_path"],
                          "instance": INSTANCE, "pidfile": P.pidfile,
                          "destination": C.destination(cfg),
                          "ssh": C.ssh_argv(cfg, keepalive=True),
                          "remote_command": C.remote_command(cfg),
                          "switch_status": C.switch_argv(cfg, "status"),
                          "sender": sender_cmd(cfg)}, indent=2))
        sys.exit(0)
    if a.status:
        st = {"config_file": cfg["_path"], "instance": INSTANCE,
              "senders": own_senders(), "receiver_reachable": reachable(cfg),
              "remote": remote_status(cfg)}
        print(json.dumps(st, indent=2))
        sys.exit(0 if st["senders"] and st["receiver_reachable"] else 1)
    if a.no_gui:
        run_headless(cfg)
        return
    if a.start:
        ok, msg = Manager(cfg).start()
        print(msg)
        sys.exit(0 if ok else 1)
    if a.stop:
        pids = own_senders()
        for p in pids:
            stop_pid(p)
        for p in pids:
            clear_pidfile(p)
        print("stopped %s" % pids if pids else "not running")
        sys.exit(0)
    run_gui(cfg)


if __name__ == "__main__":
    main()
