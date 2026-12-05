"""ssh-audio-bridge: configuration loading, validation and command building.

Stdlib only; shared by the macOS menu-bar app, the sender, the tools and the tests.

The config is a JSON object. Lookup order (first match wins):
    1. an explicit path (bridge_tray.py --config PATH; what the installed app uses)
    2. $SSH_AUDIO_BRIDGE_CONFIG
    3. ~/.config/ssh-audio-bridge/config.json
    4. <repo>/mac/config.json
An explicit path or $SSH_AUDIO_BRIDGE_CONFIG that does not exist is an error, never a
silent fall-through to another file. See mac/config.example.json for every key.
"""
import json
import os
import re
import shlex

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_VAR = "SSH_AUDIO_BRIDGE_CONFIG"
USER_CONFIG = "~/.config/ssh-audio-bridge/config.json"

DEFAULTS = {
    # where to send (remote_host is required, there is deliberately no default)
    "remote_host": None,
    "remote_user": None,            # None: ssh decides (User in ~/.ssh/config, or local name)
    "ssh_port": 22,
    "ssh_key": None,                # None: ssh decides (ssh-agent, ~/.ssh/config, default keys)
    "known_hosts_file": None,       # None: ~/.ssh/known_hosts; set to pin a dedicated file
    "ssh_options": [],              # extra "-o" options, e.g. ["Compression=no"]
    # what runs on the receiving side
    "remote_dir": "~/ssh-audio-bridge",
    "sink_target": None,            # PipeWire node name for pw-cat; None: default sink
    "sink_command": None,           # full override, reads s16le on stdin
    "flag_file": None,              # None: always play. Else play only while it contains 1
    "target_ms": 200,
    "stats_file": None,
    "switch_command": None,         # optional remote command: "<cmd> on|off|status"
    # local audio
    "source": "device",             # "device" (normal) or "tone" (440 Hz test tone)
    "device": "BlackHole 2ch",
    "sr": 48000,
    "ch": 2,
    "chunk_ms": 5,
    # app behaviour
    "auto_start": True,
    "check_interval": 5.0,
    "log_dir": "~/Library/Logs/ssh-audio-bridge",
    # menu labels
    "app_title": "SAB",
    "output_label": "Output",
    "bridge_label": "bridge",
    "other_label": "other app",
}

# Host names, IPv4/IPv6 literals; never starting with "-" (would be read as an ssh option).
_HOST_RE = re.compile(r"^[A-Za-z0-9._:%][A-Za-z0-9._:%-]*$")
_USER_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._-]*$")
_REMOTE_PATH_RE = re.compile(r"^(~/)?[A-Za-z0-9._/-]+$")
_ENV_SAFE_RE = re.compile(r"^[A-Za-z0-9._/:@%+=,-]*$")
INSTANCE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
# ssh options that would turn off or weaken host authentication, or run local commands
_FORBIDDEN_OPTS = {"stricthostkeychecking", "userknownhostsfile", "globalknownhostsfile",
                   "checkhostip", "updatehostkeys", "knownhostscommand", "proxycommand",
                   "localcommand", "permitlocalcommand"}


class ConfigError(ValueError):
    """The configuration is missing, unreadable or invalid."""


def find_config(explicit=None, use_env=True):
    """Return the config path to use, or None if no candidate exists.

    Raises ConfigError if an explicit path or $SSH_AUDIO_BRIDGE_CONFIG is given but
    does not exist (a typo must not silently select a different file)."""
    if explicit:
        p = os.path.abspath(os.path.expanduser(explicit))
        if not os.path.exists(p):
            raise ConfigError("config file %s does not exist" % p)
        return p
    env = os.environ.get(ENV_VAR) if use_env else None
    if env:
        p = os.path.abspath(os.path.expanduser(env))
        if not os.path.exists(p):
            raise ConfigError("$%s points to %s, which does not exist" % (ENV_VAR, p))
        return p
    for c in (os.path.expanduser(USER_CONFIG), os.path.join(REPO, "mac", "config.json")):
        if os.path.exists(c):
            return os.path.abspath(c)
    return None


def load(path=None, use_env=True):
    """Load and validate the config. Raises ConfigError with a readable message."""
    p = find_config(path, use_env=use_env)
    if p is None:
        raise ConfigError("no config file found; copy mac/config.example.json to "
                          "%s and edit it" % USER_CONFIG)
    try:
        with open(p) as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise ConfigError("%s: invalid JSON (%s)" % (p, e))
    except OSError as e:
        raise ConfigError("%s: cannot read (%s)" % (p, e))
    cfg = validate(data)
    cfg["_path"] = p
    return cfg


def validate(data):
    if not isinstance(data, dict):
        raise ConfigError("config must be a JSON object")
    unknown = sorted(k for k in data if k not in DEFAULTS and not k.startswith("_"))
    if unknown:
        raise ConfigError("unknown key(s): %s" % ", ".join(unknown))
    cfg = dict(DEFAULTS)
    cfg.update(data)

    def need(cond, msg):
        if not cond:
            raise ConfigError(msg)

    def is_int(v):
        return isinstance(v, int) and not isinstance(v, bool)

    need(isinstance(cfg["remote_host"], str) and cfg["remote_host"].strip(),
         "remote_host is required (hostname or IP address of the receiving machine)")
    need(not cfg["remote_host"].startswith("-"), "remote_host may not start with '-'")
    need(_HOST_RE.match(cfg["remote_host"]), "remote_host has invalid characters")
    need(cfg["remote_user"] is None or (isinstance(cfg["remote_user"], str)
                                         and _USER_RE.match(cfg["remote_user"])),
         "remote_user must be a plain user name (not starting with '-')")
    need(is_int(cfg["ssh_port"]) and 1 <= cfg["ssh_port"] <= 65535,
         "ssh_port must be an integer 1-65535")
    for k in ("ssh_key", "known_hosts_file", "sink_target", "sink_command", "flag_file",
              "stats_file", "switch_command"):
        need(cfg[k] is None or (isinstance(cfg[k], str) and cfg[k].strip()),
             "%s must be a non-empty string or null" % k)
    need(isinstance(cfg["ssh_options"], list) and all(isinstance(o, str) for o in cfg["ssh_options"]),
         "ssh_options must be a list of strings like \"Compression=no\"")
    for o in cfg["ssh_options"]:
        key = o.split("=", 1)[0].strip().lower()
        need("=" in o and key and not key.startswith("-"),
             "ssh_options entry %r must look like Key=value" % o)
        need(key not in _FORBIDDEN_OPTS,
             "ssh_options may not set %s: host-key verification stays on "
             "(use known_hosts_file to pin a host key file)" % key)
    need(isinstance(cfg["remote_dir"], str) and _REMOTE_PATH_RE.match(cfg["remote_dir"]),
         "remote_dir must be a path like ~/ssh-audio-bridge (letters, digits, . _ - /)")
    for k in ("sink_target", "flag_file", "stats_file"):
        need(cfg[k] is None or _ENV_SAFE_RE.match(cfg[k]),
             "%s has characters that are not allowed" % k)
    for k, lo, hi in (("sr", 8000, 192000), ("ch", 1, 8), ("chunk_ms", 1, 50),
                      ("target_ms", 20, 5000)):
        need(is_int(cfg[k]) and lo <= cfg[k] <= hi, "%s must be an integer %d-%d" % (k, lo, hi))
    need(isinstance(cfg["check_interval"], (int, float)) and not isinstance(cfg["check_interval"], bool)
         and cfg["check_interval"] >= 1, "check_interval must be a number >= 1")
    need(isinstance(cfg["auto_start"], bool), "auto_start must be true or false")
    need(cfg["source"] in ("device", "tone"), "source must be \"device\" or \"tone\"")
    for k in ("device", "log_dir", "app_title", "output_label", "bridge_label", "other_label"):
        need(isinstance(cfg[k], str) and cfg[k].strip(), "%s must be a non-empty string" % k)
    return cfg


def destination(cfg):
    return ("%s@%s" % (cfg["remote_user"], cfg["remote_host"]) if cfg["remote_user"]
            else cfg["remote_host"])


def ssh_argv(cfg, keepalive=False):
    """ssh invocation with host-key verification always enforced.

    The destination follows "--", so it can never be parsed as an option."""
    cmd = ["ssh", "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes",
           "-o", "ConnectTimeout=5"]
    if cfg["ssh_port"] != 22:
        cmd += ["-p", str(cfg["ssh_port"])]
    if cfg["ssh_key"]:
        cmd += ["-i", os.path.expanduser(cfg["ssh_key"]), "-o", "IdentitiesOnly=yes"]
    if cfg["known_hosts_file"]:
        cmd += ["-o", "UserKnownHostsFile=" + os.path.expanduser(cfg["known_hosts_file"])]
    for o in cfg["ssh_options"]:
        cmd += ["-o", o]
    if keepalive:
        cmd += ["-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"]
    return cmd + ["--", destination(cfg)]


def remote_command(cfg, extra_env=None):
    """The command the sender runs on the receiving machine (parsed by its shell).

    extra_env: additional (NAME, value) pairs placed first, e.g. for SAB_PRINT_CONFIG."""
    env = list(extra_env or [])
    env += [("SAB_RATE", str(cfg["sr"])), ("SAB_CHANNELS", str(cfg["ch"])),
            ("SAB_CHUNK_MS", str(cfg["chunk_ms"])), ("SAB_TARGET_MS", str(cfg["target_ms"]))]
    for key, name in (("sink_target", "SAB_SINK_TARGET"), ("flag_file", "SAB_FLAG_FILE"),
                      ("stats_file", "SAB_STATS_FILE"), ("sink_command", "SAB_SINK_CMD")):
        if cfg[key]:
            env.append((name, cfg[key]))
    script = cfg["remote_dir"].rstrip("/") + "/bridge/remote.sh"
    # remote_dir is validated to safe characters, so it is left unquoted for "~" expansion.
    return "env " + " ".join("%s=%s" % (k, shlex.quote(v)) for k, v in env) + " " + script


def switch_argv(cfg, action):
    if not cfg["switch_command"]:
        return None
    if action not in ("on", "off", "status"):
        raise ValueError("action must be on, off or status")
    return ssh_argv(cfg) + ["%s %s" % (cfg["switch_command"], action)]


# ---- ssh failure classification (C1) -------------------------------------------------
# Only ssh's own exit status (255) together with ssh's own message counts. The remote
# command's exit status and stderr travel through the same process, so "Permission
# denied" from a remote mkdir must not be read as an SSH login failure.
SSH_ERROR_RC = 255
_HOSTKEY_RE = re.compile(r"^(Host key verification failed\.|"
                         r"@ +WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! +@|"
                         r"No \S+ host key is known for )", re.M)
_AUTH_RE = re.compile(r"^\S+: Permission denied \(", re.M)


def classify_ssh_failure(returncode, stderr_text):
    """'hostkey', 'auth' or None (transient, or not an ssh failure at all)."""
    if returncode != SSH_ERROR_RC:
        return None
    if _HOSTKEY_RE.search(stderr_text or ""):
        return "hostkey"
    if _AUTH_RE.search(stderr_text or ""):
        return "auth"
    return None
