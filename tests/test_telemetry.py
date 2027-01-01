from types import SimpleNamespace

from backend import telemetry


def test_cpu_usage_uses_counter_deltas_without_double_counting_guest_time(tmp_path, monkeypatch):
    stat = tmp_path / "stat"
    monkeypatch.setattr(telemetry, "CPU_STAT", stat)
    stat.write_text("cpu 100 0 20 300 10 0 5 0 10 0\ncpu0 100 0 20 300 10 0 5 0 10 0\n")
    before = telemetry._cpu_ticks()
    stat.write_text("cpu 135 0 20 360 15 0 5 0 20 0\n")
    after = telemetry._cpu_ticks()
    assert telemetry._cpu_load(before, after) == 35.0
    assert telemetry._cpu_load(after, after) is None
    assert telemetry._cpu_load(after, before) is None


def test_capacity_uses_available_memory_and_root_storage(tmp_path, monkeypatch):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 4096 kB\nMemFree: 512 kB\nMemAvailable: 3072 kB\n")
    monkeypatch.setattr(telemetry, "MEMINFO", meminfo)
    monkeypatch.setattr(telemetry, "_cpu_percent", 0.0)

    def root_usage(path):
        assert path == "/"
        return SimpleNamespace(used=500, total=1000)

    monkeypatch.setattr(telemetry, "disk_usage", root_usage)
    assert telemetry.read_host_telemetry() == {
        "cpu_percent": 0.0,
        "ram": {"used_bytes": 1024 ** 2, "total_bytes": 4 * 1024 ** 2},
        "storage": {"used_bytes": 500, "total_bytes": 1000},
    }
    meminfo.unlink()
    assert telemetry.read_host_telemetry()["ram"] is None
