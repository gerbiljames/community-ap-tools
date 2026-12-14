import json
import subprocess

import pytest

from community_ap_tools.generate import rom_helper, roms
from community_ap_tools.generate.stage import StageError


def test_add_to_rom_dir_copies_without_overwriting(tmp_path):
    rom_dir = tmp_path / "roms"
    source = tmp_path / "dump.sfc"
    source.write_bytes(b"one")

    first = roms.add_to_rom_dir(source, rom_dir)
    assert first == rom_dir / "dump.sfc" and first.read_bytes() == b"one"

    source.write_bytes(b"two")
    second = roms.add_to_rom_dir(source, rom_dir)
    assert second == rom_dir / "dump (1).sfc" and second.read_bytes() == b"two"
    assert first.read_bytes() == b"one"


def test_add_to_rom_dir_leaves_files_already_in_it(tmp_path):
    rom_dir = tmp_path / "roms"
    (rom_dir / "sub").mkdir(parents=True)
    inside = rom_dir / "sub" / "game.z64"
    inside.write_bytes(b"rom")
    assert roms.add_to_rom_dir(inside, rom_dir) == inside
    assert sorted(p.name for p in rom_dir.rglob("*")) == ["game.z64", "sub"]


def test_add_to_rom_dir_needs_a_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        roms.add_to_rom_dir(tmp_path / "missing.sfc", tmp_path / "roms")
    with pytest.raises(FileNotFoundError):
        roms.add_to_rom_dir(tmp_path, tmp_path / "roms")


def _fake_run(stdout, seen):
    def run(cmd, **kwargs):
        seen.append((cmd, kwargs["cwd"], json.loads(open(cmd[2]).read())))
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
    return run


def test_check_roms_reads_the_helpers_answer(tmp_path, monkeypatch):
    need = {"setting": "lttp_options.rom_file", "games": ["A Link to the Past"],
            "description": "ALTTP v1.0 J ROM File", "file_name": "Zelda.sfc",
            "status": "missing", "path": None}
    seen = []
    monkeypatch.setattr(roms.subprocess, "run",
                        _fake_run(f"world noise\n{rom_helper.MARKER}{json.dumps([need])}\n", seen))

    [result] = roms.check_roms(tmp_path, {"Hollow Knight", "A Link to the Past"}, tmp_path / "roms")

    assert result.missing and result.games == ["A Link to the Past"]
    assert "ALTTP v1.0 J ROM File (Zelda.sfc)" in roms.describe(result)
    cmd, cwd, games = seen[0]
    assert cwd == tmp_path and cmd[3] == str(tmp_path / "roms")
    assert games == ["A Link to the Past", "Hollow Knight"]


def test_check_roms_reports_a_broken_helper(tmp_path, monkeypatch):
    monkeypatch.setattr(roms.subprocess, "run", _fake_run("Traceback\nImportError: nope\n", []))
    with pytest.raises(StageError, match="ImportError: nope"):
        roms.check_roms(tmp_path, {"Hollow Knight"}, tmp_path / "roms")


def test_statuses():
    def need(status):
        return roms.RomNeed("k", ["G"], "d", "f", status, None)
    assert [need(s).missing for s in ("ok", "found", "invalid", "missing")] == [False, False, True, True]
