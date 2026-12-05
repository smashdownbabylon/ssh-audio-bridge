#!/usr/bin/env python3
"""Config helper for the shell tools (stdlib only).

    sabcfg.py [--config PATH] ssh               ssh argv, NUL-separated (ends with the destination)
    sabcfg.py [--config PATH] get KEY           one config value ("" for null)
    sabcfg.py [--config PATH] remote-command [--print]
                                                the sender's remote command; --print adds
                                                SAB_PRINT_CONFIG=1 (resolve settings, no audio)
    sabcfg.py [--config PATH] path              the config file that was used

Exits 78 with a message on a config error.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bridge import config as C  # noqa: E402


def main(argv):
    path = None
    if argv[:1] == ["--config"]:
        if len(argv) < 2:
            raise SystemExit(__doc__)
        path, argv = argv[1], argv[2:]
    if not argv:
        raise SystemExit(__doc__)
    try:
        cfg = C.load(path)
    except C.ConfigError as e:
        print("config error: %s" % e, file=sys.stderr)
        return 78
    cmd = argv[0]
    if cmd == "ssh":
        sys.stdout.write("".join(a + "\0" for a in C.ssh_argv(cfg)))
    elif cmd == "get" and len(argv) == 2 and argv[1] in C.DEFAULTS:
        v = cfg[argv[1]]
        print("" if v is None else v)
    elif cmd == "remote-command":
        extra = [("SAB_PRINT_CONFIG", "1")] if "--print" in argv[1:] else None
        print(C.remote_command(cfg, extra_env=extra))
    elif cmd == "path":
        print(cfg["_path"])
    else:
        raise SystemExit(__doc__)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
