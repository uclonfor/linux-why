import json

import pytest
from conftest import FakeRunner, put

from linux_why import cli
from linux_why.core.graph import Context
from linux_why.core.renderer import render
from linux_why.core.reports import report
from linux_why.utils.command import Result


def test_remove_queries_only(fs, monkeypatch, capsys):
    info = "Name : a\nVersion : 1\nInstall Reason : Explicitly installed\nRequired By : b c\n"
    runner = FakeRunner({("pacman", "-Qi", "--", "a"): Result(0, info)})
    ctx = Context("remove a", fs=fs, runner=runner)
    monkeypatch.setattr(cli, "Context", lambda *args: ctx)
    assert cli.main(["remove", "--json", "a"]) == 0
    attrs = json.loads(capsys.readouterr().out)["nodes"][0]["attributes"]
    assert attrs["direct_dependents"]["value"] == ["b", "c"]
    assert runner.calls == [["pacman", "-Qi", "--", "a"]]


@pytest.mark.parametrize("args", [["remove"], ["remove", "a*"], ["ram", "extra"]])
def test_invalid_report(args):
    with pytest.raises(SystemExit) as exc:
        cli.main(args)
    assert exc.value.code == 2


def test_orphan_empty_and_failure(fs):
    runner = FakeRunner({("pacman", "-Qdtq"): Result(1)})
    ctx = Context("orphans", fs=fs, runner=runner)
    assert report(ctx, "orphans") == 0
    assert ctx.graph.nodes["report:orphans"].attributes["packages"].value == []
    runner.responses[("pacman", "-Qdtq")] = Result(1, stderr="database error")
    ctx = Context("orphans", fs=fs, runner=runner)
    assert report(ctx, "orphans") == 3
    assert "packages" not in ctx.graph.nodes["report:orphans"].attributes


def test_ram_order_limit_and_missing(fs):
    for pid in range(1, 24):
        put(fs, f"/proc/{pid}/status", f"Name: app{pid}\nVmRSS: {pid * 1024} kB\n")
    put(fs, "/proc/24/status", "Name: kernel\n")
    put(fs, "/proc/25/status", "Name: broken\nVmRSS: nonsense\n")
    ctx = Context("ram", fs=fs, runner=FakeRunner())
    assert report(ctx, "ram") == 3
    assert len(ctx.graph.edges) == 20
    assert ctx.graph.edges[0].target == "process:23"
    assert "23.0 MiB  app23" in render(ctx.graph)
    assert ctx.graph.nodes["process:23"].attributes["rss_kib"].value == 23552


def test_doctor_partial(fs):
    put(fs, "/var/cache/pacman/pkg/test", "abc")
    fs.path("/usr/bin").mkdir(parents=True)
    fs.path("/usr/bin/bad").symlink_to("missing")
    runner = FakeRunner(
        {("pacman", "-Qdtq"): Result(0, "a\nb\n"), ("pacman", "-Qmq"): Result(0, "x\n")}
    )
    ctx = Context("doctor", fs=fs, runner=runner)
    assert report(ctx, "doctor") == 3
    attrs = ctx.graph.nodes["report:doctor"].attributes
    assert attrs["orphan_count"].value == 2
    assert attrs["foreign_count"].value == 1
    assert attrs["cache_bytes"].value == 3
    assert attrs["broken_bin_links"].value == ["bad"]
    assert "failed_services" not in attrs
