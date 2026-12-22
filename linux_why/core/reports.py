"""Read-only reports using the same graph and evidence format as direct queries."""

from linux_why.core.detector import validate
from linux_why.core.graph import Context
from linux_why.core.models import Claim, Node

REPORTS = {"doctor", "ram", "orphans", "remove"}


def package_names(ctx: Context, flag: str) -> list[str] | None:
    result = ctx.runner.run(["pacman", flag])
    if result.code == 1 and not (result.problem or result.stderr or result.stdout):
        return []
    if result.code or result.stderr.strip():
        ctx.warning(result.problem or result.stderr.strip() or f"pacman {flag} failed")
        return None
    return sorted(result.stdout.splitlines())


def packages(ctx: Context, root: Node, command: str, name: str) -> None:
    if ctx.packages.name != "pacman":
        ctx.warning("Package reports require the Arch pacman backend")
        return
    if command == "remove":
        pkg = ctx.packages.get(name)
        if ctx.packages.problem:
            ctx.warning(ctx.packages.problem)
        if pkg is None:
            if not ctx.graph.partial:
                root.attributes["status"] = Claim("Package not installed", "pacman -Qi")
            return
        for warning in pkg.warnings:
            ctx.warning(warning)
        root.attributes["install_reason"] = Claim(pkg.reason, pkg.evidence)
        if pkg.installed_size:
            root.attributes["installed_size"] = Claim(pkg.installed_size, pkg.evidence)
        if not pkg.warnings:
            root.attributes["direct_dependents"] = Claim(pkg.required_by, pkg.evidence)
        return
    names = package_names(ctx, "-Qdtq")
    if names is not None:
        root.attributes["orphan_count"] = Claim(len(names), "pacman -Qdtq")
        if command == "orphans":
            root.attributes["packages"] = Claim(names, "pacman -Qdtq")
    if command == "doctor":
        foreign = package_names(ctx, "-Qmq")
        if foreign is not None:
            root.attributes["foreign_count"] = Claim(len(foreign), "pacman -Qmq")


def doctor(ctx: Context, root: Node) -> None:
    result = ctx.runner.run(
        [
            "systemctl",
            "--no-pager",
            "--no-legend",
            "--plain",
            "list-units",
            "--failed",
            "-t",
            "service",
        ]
    )
    if result.code:
        ctx.warning(result.problem or result.stderr.strip() or "Failed services unavailable")
    else:
        failed = [line.split()[0] for line in result.stdout.splitlines() if line.strip()]
        root.attributes["failed_services"] = Claim(failed, "systemctl list-units --failed")
    locations = {"broken_bin_links": "/usr/bin", "cache_bytes": "/var/cache/pacman/pkg"}
    for field, directory in locations.items():
        if field == "cache_bytes" and ctx.packages.name != "pacman":
            continue
        try:
            paths = ctx.fs.path(directory).iterdir()
            if field == "cache_bytes":
                size = sum(p.stat().st_size for p in paths if not p.is_symlink() and p.is_file())
                root.attributes[field] = Claim(size, directory)
            else:
                broken = sorted(p.name for p in paths if p.is_symlink() and not p.exists())
                root.attributes[field] = Claim(broken, directory)
        except OSError:
            ctx.warning(f"Cannot inspect {directory}")


def ram(ctx: Context, root: Node) -> None:
    rows = []
    try:
        pids = ctx.pids()
    except OSError:
        ctx.warning("Process list unavailable")
        return
    for pid in pids:
        if ctx.runner.cancelled():
            ctx.warning("Memory scan cancelled")
            break
        path = f"/proc/{pid}/status"
        try:
            lines = ctx.fs.read(path).splitlines()
            data = dict(line.split(":", 1) for line in lines if ":" in line)
            if "VmRSS" not in data:
                continue
            size, unit = data["VmRSS"].split()
            if unit != "kB" or not size.isdecimal():
                raise ValueError
            rows.append((int(size), pid, data["Name"].strip()))
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, ValueError, KeyError):
            ctx.warning("Some process memory records are unavailable or malformed")
    root.attributes["processes_with_rss"] = Claim(len(rows), "/proc/*/status")
    for kib, pid, name in sorted(rows, reverse=True)[:20]:
        child = ctx.graph.node("process", pid, f"{kib / 1024:.1f} MiB  {name} (PID {pid})")
        source = f"/proc/{pid}/status"
        child.attributes["rss_kib"] = Claim(kib, source)
        child.attributes["name"] = Claim(name, source)
        ctx.graph.link(root, child, "RSS", source)


def report(ctx: Context, command: str, name: str = "") -> int:
    labels = {
        "doctor": "Local system checks",
        "ram": "Top 20 processes by RSS (shared pages may overlap)",
        "orphans": "Unrequired dependencies (review before removal)",
        "remove": f"Removal preview for {name} (direct dependents only, no changes)",
    }
    if command == "remove":
        validate("package", name)
    ctx.graph.detected_type = "report"
    root = ctx.graph.node("report", command, labels[command])
    ctx.graph.roots.append(root.id)
    if command == "ram":
        ram(ctx, root)
    else:
        packages(ctx, root, command, name)
        if command == "doctor":
            doctor(ctx, root)
    if ctx.graph.partial:
        return 3
    return 1 if "status" in root.attributes else 0
