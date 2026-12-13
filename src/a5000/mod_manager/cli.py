"""Command-line driver for the a5000 Mod Manager engine.

A thin wrapper over :class:`~src.a5000.mod_manager.camera_service.CameraService` for bring-up and
SD-mod management over the ext-cmd USB channel, usable against the emulator (``--socket H:P``) or a
real camera (default, via pyusb).  The GUI drives the same engine methods.

    python -m src.a5000.mod_manager.cli [--socket H:P] status
    python -m src.a5000.mod_manager.cli [--socket H:P] ensure   --injector a5kinject2 --loader mods_loader.so
    python -m src.a5000.mod_manager.cli [--socket H:P] list
    python -m src.a5000.mod_manager.cli [--socket H:P] import MY.MOD path/to/mod.mod
    python -m src.a5000.mod_manager.cli [--socket H:P] menu on
    python -m src.a5000.mod_manager.cli [--socket H:P] reapply
    python -m src.a5000.mod_manager.cli [--socket H:P] log
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .camera_service import CameraService, Payloads
from .extcmd import ExtCmdError


def _payloads(args: argparse.Namespace) -> Payloads:
    inj = Path(args.injector).read_bytes() if getattr(args, "injector", None) else None
    ldr = Path(args.loader).read_bytes() if getattr(args, "loader", None) else None
    return Payloads(injector=inj, loader=ldr)


def _emit(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="a5k-mod-manager", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", help="emulator A5KU address HOST:PORT (default: real camera via pyusb)")
    ap.add_argument("--injector", help="path to the built a5kinject2 binary (for push/ensure)")
    ap.add_argument("--loader", help="path to the built mods_loader.so (for push/ensure)")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("status", help="report channel, im.elf, loader and card state")
    sp.add_parser("push", help="push the injector (tmpfs) and loader (SD) to the camera")
    inj = sp.add_parser("inject", help="live-inject the loader into im.elf")
    inj.add_argument("--force", action="store_true", help="inject a fresh copy so the loader re-runs")
    sp.add_parser("ensure", help="push (if payloads) then inject the loader if not already mapped")
    sp.add_parser("list", help="list the .mod files on the card")
    imp = sp.add_parser("import", help="validate and push a .mod to the card")
    imp.add_argument("name")
    imp.add_argument("file")
    rm = sp.add_parser("remove", help="delete a .mod from the card")
    rm.add_argument("name")
    for flag in ("menu", "apply"):
        m = sp.add_parser(flag, help="turn the %s marker on/off" % flag.upper())
        m.add_argument("state", choices=["on", "off"])
    sp.add_parser("reapply", help="re-run the loader after a change (fresh inject)")
    sp.add_parser("log", help="print the loader log (LOADER.LOG)")
    return ap


def run(args: argparse.Namespace) -> int:
    svc = CameraService(payloads=_payloads(args), socket_addr=args.socket)
    svc.connect()
    try:
        if args.cmd == "status":
            _emit(svc.status().to_dict())
        elif args.cmd == "push":
            _emit(svc.push_loader())
        elif args.cmd == "inject":
            _emit(svc.inject_loader(force=args.force))
        elif args.cmd == "ensure":
            _emit(svc.ensure_loader())
        elif args.cmd == "list":
            _emit(svc.list_mods())
        elif args.cmd == "import":
            _emit(svc.import_mod_bytes(args.name, Path(args.file).read_bytes()))
        elif args.cmd == "remove":
            svc.remove_mod(args.name)
            _emit({"removed": args.name})
        elif args.cmd in ("menu", "apply"):
            on = args.state == "on"
            (svc.set_menu if args.cmd == "menu" else svc.set_apply)(on)
            _emit({args.cmd: on})
        elif args.cmd == "reapply":
            _emit(svc.reapply())
        elif args.cmd == "log":
            sys.stdout.write(svc.read_log())
    finally:
        svc.disconnect()
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except ExtCmdError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
