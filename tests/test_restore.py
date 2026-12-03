"""restore.sh на настоящих архивах (их собирает настоящий backup.sh): выборочное восстановление и список содержимого."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not shutil.which("zstd"), reason="нужен zstd")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    base = tmp_path_factory.mktemp("restore")
    home, app = base / "home", base / "app"
    proj = home / "projects"
    for d in ("alpha/src", "beta", "my proj ё"):
        (proj / d).mkdir(parents=True)
    app.mkdir()
    (proj / "alpha/src/main.py").write_text("A1\n")
    (proj / "alpha/src/util.py").write_text("A2\n")
    (proj / "alpha/big.bin").write_bytes(os.urandom(700_000))
    (proj / "beta/b.txt").write_text("B\n")
    (proj / "my proj ё/файл.txt").write_text("C\n")
    (proj / "README.md").write_text("top\n")
    (proj / "lnk").symlink_to("README.md")
    for f in ("backup.sh", "restore.sh", "excludes.default.txt"):
        shutil.copy(REPO / f, app / f)
    (app / "backup.sh").chmod(0o755)
    (app / "restore.sh").chmod(0o755)
    (app / "backup.conf").write_text("~/projects | items-p\n~/projects | whole-p | whole\n", encoding="utf-8")
    (app / "backup.env").write_text('VOLUME_SIZE="400K"\n', encoding="utf-8")
    env = {**os.environ, "HOME": str(home)}
    r = subprocess.run([str(app / "backup.sh"), "build"], cwd=app, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return {"base": base, "home": home, "app": app, "proj": proj, "env": env}


def restore(w, *args, check=None):
    r = subprocess.run([str(w["app"] / "restore.sh"), *map(str, args)], cwd=w["app"], env=w["env"], capture_output=True, text=True)
    if check is not None:
        assert (r.returncode == 0) == check, r.stdout + r.stderr
    return r


@pytest.mark.parametrize("src", ["items-p", "whole-p"])
def test_single_member_from_either_layout(world, src, tmp_path):
    """Тот же проект достаётся и из «элемент = архив», и из одного большого архива."""
    out = tmp_path / "o"
    restore(world, world["app"] / src, "--to", out, "--member", "alpha", check=True)
    assert (out / "alpha/src/main.py").read_text() == "A1\n"
    assert (out / "alpha/big.bin").read_bytes() == (world["proj"] / "alpha/big.bin").read_bytes()
    assert not (out / "beta").exists() and not (out / "README.md").exists() and not (out / "my proj ё").exists()


def test_subpath_file_unicode_and_spaces(world, tmp_path):
    out = tmp_path / "o"
    restore(world, world["app"] / "whole-p", "--to", out, "--member", "alpha/src", "--member", "my proj ё", "--member", "./README.md/", check=True)
    assert (out / "alpha/src/util.py").exists() and not (out / "alpha/big.bin").exists()
    assert (out / "my proj ё/файл.txt").read_text() == "C\n" and (out / "README.md").exists()


def test_symlink_member_keeps_link(world, tmp_path):
    out = tmp_path / "o"
    restore(world, world["app"] / "items-p", "--to", out, "--member", "lnk", check=True)
    assert (out / "lnk").is_symlink() and os.readlink(out / "lnk") == "README.md"


def test_missing_member_fails_with_clear_message(world, tmp_path):
    r = restore(world, world["app"] / "whole-p", "--to", tmp_path / "o", "--member", "нет-такого", check=False)
    assert r.returncode == 1 and "В архивах нет элемента: нет-такого" in r.stderr
    r = restore(world, world["app"] / "items-p", "--to", tmp_path / "o2", "--member", "нет-такого", check=False)
    assert "Ни один архив не соответствует" in r.stderr


def test_set_is_exact_not_substring(world, tmp_path):
    restore(world, world["app"] / "items-p", "--to", tmp_path / "o", "--set", "alpha", check=True)
    assert (tmp_path / "o/alpha").is_dir() and not (tmp_path / "o/beta").exists()
    r = restore(world, world["app"] / "items-p", "--to", tmp_path / "o2", "--set", "al", check=False)
    assert "Нет архивов с именами: al" in r.stderr and "alpha" in r.stderr          # подсказывает доступные имена
    restore(world, world["app"] / "items-p", "--to", tmp_path / "o3", "--only", "alp", check=True)   # --only — подстрока, как раньше
    assert (tmp_path / "o3/alpha").is_dir()


def test_list_depth_and_sizes(world):
    r = restore(world, world["app"] / "whole-p", "--list", "--depth", "1", check=True)
    rows = {ln.split("\t")[3]: ln.split("\t") for ln in r.stdout.splitlines()}
    assert set(rows) == {"alpha", "beta", "README.md", "lnk", "my proj ё"}
    assert rows["alpha"][1] == "d" and int(rows["alpha"][2]) > 700_000 and rows["README.md"][1:3] == ["f", "4"]
    assert all(v[0] == "whole-p" for v in rows.values())
    r2 = restore(world, world["app"] / "whole-p", "--list", "--depth", "2", check=True)
    paths = {ln.split("\t")[3] for ln in r2.stdout.splitlines()}
    assert {"alpha/big.bin", "alpha/src", "beta/b.txt"} <= paths


def test_list_single_set_of_items_layout(world):
    r = restore(world, world["app"] / "items-p", "--list", "--depth", "2", "--set", "alpha", check=True)
    lines = [ln.split("\t") for ln in r.stdout.splitlines()]
    assert {ln[0] for ln in lines} == {"alpha"} and "alpha/src" in {ln[3] for ln in lines}


def test_list_and_member_are_mutually_exclusive(world):
    assert restore(world, world["app"] / "whole-p", "--list", "--member", "alpha", check=False).returncode == 1


def test_skip_old_keeps_existing_files(world, tmp_path):
    out = tmp_path / "o"
    restore(world, world["app"] / "whole-p", "--to", out, "--member", "alpha/src", check=True)
    (out / "alpha/src/main.py").write_text("МОЁ\n")
    restore(world, world["app"] / "whole-p", "--to", out, "--member", "alpha/src", "--skip-old", check=True)
    assert (out / "alpha/src/main.py").read_text() == "МОЁ\n"
    restore(world, world["app"] / "whole-p", "--to", out, "--member", "alpha/src", check=True)
    assert (out / "alpha/src/main.py").read_text() == "A1\n"


def test_member_reads_only_matching_archives(world, tmp_path):
    """Повреждён архив beta, но восстанавливаем alpha: чужие тома не читаются и не проверяются."""
    vol = world["app"] / "items-p" / "beta.tar.zst.000"
    good = vol.read_bytes()
    vol.write_bytes(good[:20] + b"X" + good[21:])
    try:
        restore(world, world["app"] / "items-p", "--to", tmp_path / "o", "--member", "alpha", check=True)
        restore(world, world["app"] / "items-p", "--to", tmp_path / "o2", check=False)
        assert restore(world, world["app"] / "items-p", "--to", tmp_path / "o3", check=False).returncode == 1   # целиком — ловит
        assert restore(world, world["app"] / "items-p", "--to", tmp_path / "o4", "--member", "alpha", "--all-sets", check=False).returncode == 1
    finally:
        vol.write_bytes(good)


def test_test_mode_with_members_writes_nothing(world, tmp_path):
    r = restore(world, world["app"] / "whole-p", "--test", "--member", "alpha", check=True)
    assert "Режим --test" in r.stdout
    assert not any(tmp_path.iterdir())
    assert restore(world, world["app"] / "whole-p", "--test", "--member", "нет", check=False).returncode == 1


def test_original_uses_manifest_source_without_prompt_with_yes(world):
    r = restore(world, world["app"] / "whole-p", "--original", "--member", "README.md", "--skip-old", "-y", check=True)
    assert str(world["proj"]) in r.stdout and (world["proj"] / "README.md").read_text() == "top\n"


def test_noninteractive_sudo_never_prompts(world, tmp_path):
    """Из TUI: BACKUPUTIL_NONINTERACTIVE → sudo -n, поэтому без кэша пароля — быстрый отказ, а не зависание на tty."""
    if not shutil.which("sudo"):
        pytest.skip("нет sudo")
    env = {**world["env"], "BACKUPUTIL_NONINTERACTIVE": "1"}
    r = subprocess.run([str(world["app"] / "restore.sh"), str(world["app"] / "whole-p"), "--to", "/srv/нет-доступа", "--sudo",
                        "--member", "README.md"], cwd=world["app"], env=env, capture_output=True, text=True, timeout=60,
                       stdin=subprocess.DEVNULL)
    assert r.returncode != 0
