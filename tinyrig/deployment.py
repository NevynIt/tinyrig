"""Optional host and container operations for a deployed factory."""

import asyncio
import json
import os

from . import bench, bench_shell, files, gitops, usb, usb_trace
from .config import integer
from .container_packages import APT_INSTALL, MANAGED_PACKAGES, PACKAGE_RECEIPT, package_names

LONG_OPERATIONS = {"bench.capture", "bench.run", "bench.shell"}
CONTROLS = {
    "bench.list", "bench.inspect", "bench.devices", "git.status", "git.authorize", "git.commit",
    "environment.packages.status", "environment.packages.set",
    "container.packages.drain", "container.packages.finish",
}


class Deployment:
    long_operations = LONG_OPERATIONS
    controls = CONTROLS

    def __init__(self, project, state):
        self.project = project
        self.state = state
        self.bench = (
            bench.load(state, project.repository)
            if any("bench" in seat.capabilities for seat in project.seats.values()) else bench.Registry({}, {})
        )
        self.bench_busy = False

    def inspect(self, seat):
        details = {}
        if "bench" in seat.capabilities:
            details.update(
                bench_commands={name: command.description for name, command in self.bench.commands.items()},
                bench_usb_ports=list(self.bench.ports),
            )
        if "bench_shell" in seat.capabilities:
            details.update(bench_shell_devices=[str(path) for path in bench_shell.devices()],
                           usb_trace_ports=usb_trace.ports())
        return details

    def command(self, name):
        if name not in self.bench.commands:
            raise ValueError("Unknown host bench command. Use the bench list tool.")
        return self.bench.commands[name]

    def start(self, op, args, actor):
        if self.bench_busy:
            raise ValueError("Another host bench command is running")
        port_name = args.get("port")
        port = self.bench.ports.get(port_name)
        if port_name is not None and (port is None or port.baud is None):
            raise ValueError("Choose a USB port configured for serial capture")
        if op == "bench.capture":
            work = usb.capture(port, integer(args["seconds"], "capture seconds", 1, 60))
        elif op == "bench.shell":
            work = bench_shell.run(self.state, actor, args["argv"], args.get("timeout", 30), args.get("trace_port"))
        else:
            command = self.command(args["name"])
            if command.task is not None:
                raise ValueError("Host command has a legacy task restriction. Review its deployment configuration.")
            work = bench.run(command, self.state, args.get("shared_file"), port)
        self.bench_busy = True
        return self.complete(work)

    async def complete(self, work):
        try:
            return await work
        finally:
            self.bench_busy = False

    async def handle(self, op, args, actor, store, quiesce):
        match op:
            case "bench.list":
                return [{"name": name, "description": command.description, "timeout": command.timeout,
                         "accepts_shared_file": command.accepts_shared_file, "available": command.task is None}
                        for name, command in self.bench.commands.items()]
            case "bench.inspect":
                return bench.inspect(self.command(args["name"]))
            case "bench.devices":
                return {name: usb.inventory(port) | {"baud": port.baud, "assert_dtr": port.assert_dtr}
                        for name, port in self.bench.ports.items()}
            case "git.status":
                return await self.git_status(actor)
            case "git.authorize" | "git.commit":
                return await self.git_commit(op, args, actor, store)
            case "environment.packages.status" | "environment.packages.set":
                return self.packages(op, args, actor, store)
            case "container.packages.drain" | "container.packages.finish":
                if actor != "human":
                    raise ValueError("The host launcher owns package rebuilds")
                if op.endswith(".drain"):
                    return {"ready": quiesce() and not self.bench_busy}
                self.finish_packages(args.get("error"), store)
                quiesce(seconds=0)
                return {"finished": True}

    async def git_status(self, actor):
        seat = self.project.seats.get(actor)
        if seat is None:
            raise ValueError("Use Git from the project folder for operator status")
        repo = self.project.repository
        scope = list(dict.fromkeys(root.relative_to(repo).as_posix() for root in seat.read + seat.write))
        if not scope:
            raise ValueError("Git status requires a readable repository directory")
        result = await asyncio.to_thread(gitops.status, repo, scope)
        visible = []
        for change in result["changes"]:
            try:
                path = files.file_path(self.project, seat, change["path"], write=False)
                if (repo / path).resolve() == repo / path:
                    visible.append(change)
            except (OSError, RuntimeError, ValueError):
                continue
        return result | {"changes": visible[:500], "truncated": len(visible) > 500}

    async def git_commit(self, op, args, actor, store):
        repo = self.project.repository
        if op == "git.authorize":
            seat = self.project.seats.get(args["seat"])
            if actor != "human" or seat is None or "git_commit" not in seat.capabilities:
                raise ValueError("The operator can authorize a seat with Git commit capability")
            paths = [files.file_path(self.project, seat, item, write=True).as_posix() for item in args["paths"]]
            if not paths:
                raise ValueError("Choose at least one path within this seat's writable scope")
            grant = {"seat": seat.name, "scope": paths, "target": await asyncio.to_thread(gitops.current, repo)}
            with store.db:
                store.save_setting(f"git_grant:{seat.name}", grant)
            return grant
        key = f"git_grant:{actor}"
        grant = store.setting(key)
        if not grant or grant.get("used_commit"):
            raise ValueError("One-time operator authorization is required for this local commit")
        message = args["message"].strip()
        if not message or len(message.encode("utf-8")) > 1024:
            raise ValueError("Commit message must be nonempty and at most 1 KiB")
        seat = self.project.seats[actor]
        for path in grant["scope"]:
            files.file_path(self.project, seat, path, write=True)
        result = await asyncio.to_thread(gitops.commit, repo, grant["scope"], grant["target"], message)
        with store.db:
            store.save_setting(key, grant | {"used_commit": result["head"]})
        return result

    def packages(self, op, args, actor, store):
        enabled = os.environ.get("TINYRIG_MANAGE_PACKAGES") == "1"
        installed = store.setting("managed_packages")
        manifest = self.state / MANAGED_PACKAGES
        if installed is None:
            installed = json.loads(manifest.read_text()) if manifest.is_file() else []
        pending = store.setting("package_request")
        if op.endswith(".status"):
            return {"enabled": enabled, "installed": installed, "request": pending}
        if not enabled or actor not in self.project.seats:
            raise ValueError("Package changes require the Environment seat in a managed container")
        packages = package_names(args["packages"])
        if pending and pending["state"] == "queued":
            raise ValueError("A package rebuild is already queued")
        if packages == installed:
            return {"state": "applied", "packages": packages}
        record = {"packages": packages, "seat": actor, "state": "queued"}
        with store.db:
            store.save_setting("package_request", record)
        return record

    @staticmethod
    def finish_packages(error, store):
        record = store.setting("package_request")
        if not record or record["state"] != "queued":
            return
        receipt = None
        if not error and record["packages"] and PACKAGE_RECEIPT.is_file():
            receipt = {
                "command": f"{APT_INSTALL} {' '.join(record['packages'])}",
                "exit_code": 0,
                "packages": [
                    dict(zip(("name", "version", "status"), row.split("\t"), strict=True))
                    for row in PACKAGE_RECEIPT.read_text().splitlines()
                ],
            }
        with store.db:
            store.save_setting("package_request", record | {
                "state": "failed" if error else "applied", "error": error, "receipt": receipt,
            })
            if not error:
                store.save_setting("managed_packages", record["packages"])
            body = f"Factory package rebuild failed: {error}" if error else (
                f"The factory restarted with these managed packages: {', '.join(record['packages']) or '(empty list)'}. "
                "Check the package receipt and verify the tools in the current container."
            )
            store.enqueue("tinyrig", record["seat"], body, kind="deployment")
